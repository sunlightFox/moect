"""LAN HTTP server bundled with Moect (starts with the app by default).

  GET  /api/health -> {"ok": true, "app": "Moect"}   (no token)
  GET  /m          read-only mobile report page (password lock, no token,
                   no settings, no download)
  GET  /api/report?date=YYYY-MM-DD  (no token, read-only)
                   -> {"ok": true, "result": excel_data}  总账单/结算/明细
  POST /api/call   header X-Moect-Token, JSON {"action": ..., "payload": {...}}
                   -> {"ok": true, "result": ...} / {"ok": false, "error": "..."}
  GET  /api/export.xlsx?date=YYYY-MM-DD  (X-Moect-Token header or ?token=)
                   -> one workbook: 总账单 / 结算账单 / 账明细
Only `state` and `bookkeeping_*` actions are allowed over /api/call,
minus destructive desktop-only ones such as bookkeeping_clear_all.
"""
import hmac
import json
import socket
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

MAX_BODY_BYTES = 200_000
DENIED_ACTIONS = {"bookkeeping_clear_all", "bookkeeping_parse_all",
                  "bookkeeping_ai_pair", "bookkeeping_adjudicate_pair",
                  "bookkeeping_ai_review_mismatches",
                  "bookkeeping_export_html",
                  "bookkeeping_save_settings",
                  "bookkeeping_progress",
                  "bookkeeping_server_auto_run",
                  "bookkeeping_api_history"}


def action_allowed(action):
    if not isinstance(action, str) or action in DENIED_ACTIONS:
        return False
    return action == "state" or action.startswith("bookkeeping_")


def lan_ip():
    """Best-effort LAN address of this machine, '' when undetectable."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return ""
    finally:
        sock.close()


class _Handler(BaseHTTPRequestHandler):
    server_version = "MoectApi/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send_json(self, status, body):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _token_ok(self, query):
        token = self.headers.get("X-Moect-Token") or \
            (query.get("token") or [""])[0]
        return hmac.compare_digest(str(token), self.server.api_token)

    def do_GET(self):
        parsed = urlparse(self.path)
        path, query = parsed.path, parse_qs(parsed.query)
        if path == "/api/health":
            self._send_json(200, {"ok": True, "app": "Moect"})
        elif path in ("/m", "/m/"):
            self._send_mobile()
        elif path == "/api/report":
            self._send_report((query.get("date") or [None])[0])
        elif path == "/api/export.xlsx":
            if not self._token_ok(query):
                self._send_json(401, {"ok": False, "error": "令牌不正确"})
                return
            self._send_excel((query.get("date") or [None])[0])
        else:
            self._send_json(404, {"ok": False, "error": "接口不存在"})

    def _send_mobile(self):
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent.parent))
        for candidate in (base / "core" / "mobile.html",
                          Path(__file__).with_name("mobile.html")):
            if candidate.is_file():
                page = candidate.read_text(encoding="utf-8")
                pin_hash = ""
                try:
                    settings = (self.server.api_service
                                .config["bookkeeping"]["settings"])
                    pin_hash = str(settings.get("mobile_pin_hash") or "")
                except Exception:
                    pin_hash = ""
                if not all(c in "0123456789abcdef" for c in pin_hash) \
                        or len(pin_hash) != 64:
                    pin_hash = ""
                anchor = "<script>\nconst $="
                if anchor in page:
                    page = page.replace(
                        anchor,
                        "<script>window.__REPORT_PIN_HASH__="
                        + json.dumps(pin_hash) + ";</script>\n" + anchor, 1)
                data = page.encode("utf-8")
                break
        else:
            self._send_json(404, {"ok": False, "error": "手机页不存在"})
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_report(self, day):
        """Read-only report data for the mobile page; no token, and it
        can only read — writes still go through token-checked /api/call."""
        try:
            result = self.server.api_service.bookkeeping_excel_data(
                {"date": day} if day else {})
        except Exception as error:
            self._send_json(200, {"ok": False,
                                  "error": str(error) or "读取失败"})
            return
        self._send_json(200, {"ok": True, "result": result})

    def _send_excel(self, day):
        service = self.server.api_service
        try:
            data, day = service.bookkeeping_excel_bytes(day)
        except Exception as error:
            self._send_json(200, {"ok": False,
                                  "error": str(error) or "导出失败"})
            return
        filename = quote(f"Moect账单-{day}.xlsx")
        self.send_response(200)
        self.send_header(
            "Content-Type",
            "application/vnd.openxmlformats-officedocument."
            "spreadsheetml.sheet")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{filename}")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        if self.path.split("?", 1)[0] != "/api/call":
            self._send_json(404, {"ok": False, "error": "接口不存在"})
            return
        token = self.headers.get("X-Moect-Token") or ""
        if not hmac.compare_digest(token, self.server.api_token):
            self._send_json(401, {"ok": False, "error": "令牌不正确"})
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(400, {"ok": False, "error": "请求过大或为空"})
            return
        try:
            request = json.loads(self.rfile.read(length).decode("utf-8"))
            action = request.get("action")
            payload = request.get("payload") or {}
            if not isinstance(payload, dict):
                raise ValueError("请求无效")
            # Mirror service.check_request_size's payload cap.
            if len(json.dumps(payload)) > 100_000:
                raise ValueError("请求过大")
        except (ValueError, UnicodeDecodeError, AttributeError) as error:
            self._send_json(400, {"ok": False,
                                  "error": str(error) or "请求无效"})
            return
        if not action_allowed(action):
            self._send_json(403, {"ok": False,
                                  "error": "该操作不允许通过手机 API 调用"})
            return
        try:
            result = self.server.api_service.call(action, payload)
        except Exception as error:
            self._send_json(200, {"ok": False,
                                  "error": str(error) or "操作失败"})
            return
        self._send_json(200, {"ok": True, "result": result})


class ApiServer:
    """Threaded HTTP server bound to all interfaces (LAN access)."""

    def __init__(self, service, port, token):
        self.service = service
        self.port = int(port)
        self.token = str(token or "")
        self._httpd = None
        self._thread = None

    @property
    def running(self):
        return self._httpd is not None

    @property
    def actual_port(self):
        return self._httpd.server_address[1] if self._httpd else self.port

    def start(self):
        if self._httpd is not None:
            return
        httpd = ThreadingHTTPServer(("0.0.0.0", self.port), _Handler)
        httpd.daemon_threads = True
        httpd.api_service = self.service
        httpd.api_token = self.token
        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever, name="moect-api-server", daemon=True)
        self._thread.start()

    def stop(self):
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            httpd.shutdown()
            httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None
