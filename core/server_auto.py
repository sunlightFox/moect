"""Server auto-run: open desktop WeChat on schedule, click 登录,
wait for the user to confirm on their phone, then sync + recognise
+ report, and close WeChat again.

The state machine (ServerAutoRunner) is platform-neutral and driven
through a small driver/hooks interface so it can be unit-tested with
mocks.  WindowsWeChatDriver implements the driver on Windows with
ctypes (window enumeration, BM_CLICK / coordinate click fallback,
WM_CLOSE); on other platforms every step raises a clear error
instead of pretending to work.

No account password is ever stored or typed: the phone confirmation
is always the user's own tap, this module only waits for it.
"""
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

STEP_LABELS = {
    "launch": "启动微信",
    "click_login": "点击登录",
    "wait_confirm": "等待手机确认登录",
    "sync_parse": "同步并识别出账",
    "report": "生成报告",
    "close_wechat": "关闭微信",
}

# A scheduled slot may start up to this late (Moect was busy / just
# started); after that it is skipped for the day, never caught up
# the next morning.
SLOT_WINDOW = timedelta(hours=3)

DEFAULT_TIMES = ["21:30"]


class ServerAutoError(ValueError):
    """A step failed; ``step`` names which one for the status UI."""

    def __init__(self, step, message):
        super().__init__(message)
        self.step = step


def parse_times(raw):
    """Normalise run times to a sorted list of 'HH:MM' strings.

    Accepts a list or a comma/space separated string.  Invalid
    entries are dropped; an empty result falls back to 21:30 so an
    enabled schedule always has a time."""
    if isinstance(raw, str):
        raw = re.split(r"[,，\s]+", raw)
    times = []
    for entry in raw or []:
        match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(entry).strip())
        if not match:
            continue
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            continue
        value = f"{hour:02d}:{minute:02d}"
        if value not in times:
            times.append(value)
    return sorted(times) or list(DEFAULT_TIMES)


def normalize_config(settings):
    """Server-auto config out of the bookkeeping settings dict."""
    settings = settings if isinstance(settings, dict) else {}

    def _int(key, default, lo, hi):
        try:
            value = int(settings.get(key))
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, value))

    return {
        "enabled": bool(settings.get("server_auto_enabled")),
        "times": parse_times(settings.get("server_auto_times")),
        "wechat_path": str(settings.get("server_auto_wechat_path")
                           or "")[:500].strip(),
        "confirm_timeout_minutes": _int(
            "server_auto_confirm_timeout_minutes", 10, 1, 120),
        "close_wechat": bool(settings.get(
            "server_auto_close_wechat", True)),
        "export_html": bool(settings.get("server_auto_export_html")),
        "export_dir": str(settings.get("server_auto_export_dir")
                          or "")[:500].strip(),
        "start_on_boot": bool(settings.get(
            "server_auto_start_on_boot")),
    }


def normalize_status(raw):
    raw = raw if isinstance(raw, dict) else {}
    steps = []
    for step in raw.get("steps") or []:
        if isinstance(step, dict) and step.get("step") in STEP_LABELS:
            steps.append({
                "step": step["step"],
                "label": STEP_LABELS[step["step"]],
                "status": step.get("status")
                if step.get("status") in
                ("pending", "running", "done", "failed", "skipped")
                else "pending",
                "at": str(step.get("at") or "")[:30],
                "detail": str(step.get("detail") or "")[:500],
            })
    return {
        "running": bool(raw.get("running")),
        "step": raw.get("step") if raw.get("step") in STEP_LABELS else "",
        "steps": steps,
        "trigger": str(raw.get("trigger") or "")[:50],
        "started_at": str(raw.get("started_at") or "")[:30],
        "finished_at": str(raw.get("finished_at") or "")[:30],
        "last_result": str(raw.get("last_result") or "")[:500],
        "last_error": str(raw.get("last_error") or "")[:500],
        "last_slot": str(raw.get("last_slot") or "")[:30],
        "report_path": str(raw.get("report_path") or "")[:500],
    }


def due_slot(now, times, last_slot):
    """The 'YYYY-MM-DD HH:MM' slot due at ``now``, or ''.

    A slot is due from its time until SLOT_WINDOW later, once per
    day; ``last_slot`` (persisted) stops a restart re-running it."""
    today = now.date().isoformat()
    for value in parse_times(times):
        hour, minute = (int(part) for part in value.split(":"))
        start = now.replace(hour=hour, minute=minute, second=0,
                            microsecond=0)
        slot = f"{today} {value}"
        if start <= now < start + SLOT_WINDOW and slot != last_slot:
            return slot
    return ""


def next_run(now, times):
    """Next scheduled datetime strictly after ``now`` (for display)."""
    candidates = []
    for value in parse_times(times):
        hour, minute = (int(part) for part in value.split(":"))
        candidate = now.replace(hour=hour, minute=minute, second=0,
                                microsecond=0)
        if candidate <= now:
            candidate += timedelta(days=1)
        candidates.append(candidate)
    return min(candidates)


# ------------------------------------------------------------ detection

_WECHAT_EXE_NAMES = ("Weixin.exe", "WeChat.exe")


def wechat_path_candidates(environ=None):
    environ = os.environ if environ is None else environ
    roots = [environ.get("ProgramFiles"), environ.get("ProgramFiles(x86)"),
             environ.get("LOCALAPPDATA"), environ.get("ProgramW6432")]
    candidates = []
    for root in roots:
        if not root:
            continue
        for folder in ("Tencent\\Weixin", "Tencent\\WeChat",
                       "Weixin", "WeChat"):
            for exe in _WECHAT_EXE_NAMES:
                candidates.append(os.path.join(root, folder, exe))
    return candidates


def _registry_wechat_path():
    if sys.platform != "win32":
        return ""
    try:
        import winreg
    except ImportError:
        return ""
    keys = [
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Weixin.exe"),
        (winreg.HKEY_LOCAL_MACHINE,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WeChat.exe"),
        (winreg.HKEY_CURRENT_USER,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\Weixin.exe"),
        (winreg.HKEY_CURRENT_USER,
         r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\WeChat.exe"),
    ]
    for hive, subkey in keys:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, None)
        except OSError:
            continue
        if value and os.path.isfile(value):
            return value
    return ""


def detect_wechat_path(configured="", environ=None, exists=os.path.isfile):
    """Configured path wins; otherwise registry, then common folders."""
    configured = str(configured or "").strip()
    if configured:
        return configured if exists(configured) else ""
    found = _registry_wechat_path()
    if found:
        return found
    for candidate in wechat_path_candidates(environ):
        if exists(candidate):
            return candidate
    return ""


# ------------------------------------------------------------ autostart

AUTOSTART_VALUE = "Moect"


def autostart_command(executable=None, argv0=None):
    """Command line for the HKCU Run entry (frozen exe, or python)."""
    executable = executable or sys.executable
    if getattr(sys, "frozen", False):
        return f'"{executable}"'
    script = os.path.abspath(argv0 or sys.argv[0])
    return f'"{executable}" "{script}"'


def set_autostart(enabled, command=None):
    """Write/remove the Windows Run entry.  Returns a status string;
    raises ServerAutoError off Windows so the UI can say so plainly."""
    if sys.platform != "win32":
        raise ServerAutoError(
            "launch", "开机自启只支持 Windows，当前系统无法设置。")
    import winreg
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Run"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0,
                        winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, AUTOSTART_VALUE, 0, winreg.REG_SZ,
                              command or autostart_command())
            return "已设置开机自启（当前用户登录时启动 Moect）"
        try:
            winreg.DeleteValue(key, AUTOSTART_VALUE)
        except FileNotFoundError:
            pass
        return "已取消开机自启"


# --------------------------------------------------------- Windows driver

class WindowsWeChatDriver:
    """Drive the desktop WeChat window with ctypes/user32.

    Login-window heuristic: WeChat 4.x shows a small login window
    (avatar + 进入微信 button) before phone confirmation and a large
    main window after.  The click tries, in order: a child window
    whose text is 登录/进入微信 (BM_CLICK), then a coordinate click
    at the login button's usual spot.  Both are best-effort and the
    runner retries while waiting, reporting clearly if no login
    window ever appears."""

    PROCESS_NAMES = ("Weixin.exe", "WeChat.exe")
    LOGIN_TEXTS = ("进入微信", "登录", "登 录")

    def __init__(self, platform=None):
        self.platform = platform or sys.platform
        self.process = None
        self.launched_by_us = False

    # -- platform guard
    def _require_windows(self):
        if self.platform != "win32":
            raise ServerAutoError(
                "launch",
                "服务器自动运行需要 Windows 桌面微信，"
                f"当前系统（{self.platform}）不支持自动打开微信。")

    # -- process
    def is_running(self):
        if self.platform != "win32":
            return False
        try:
            out = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, timeout=15).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return any(name.lower() in out.lower()
                   for name in self.PROCESS_NAMES)

    def launch(self, path):
        self._require_windows()
        if self.is_running():
            self.launched_by_us = False
            return "微信已在运行，直接使用现有窗口"
        if not path:
            raise ServerAutoError(
                "launch",
                "没找到桌面微信程序，请在设置里填写微信程序路径"
                "（如 C:\\Program Files\\Tencent\\Weixin\\Weixin.exe）。")
        if not os.path.isfile(path):
            raise ServerAutoError(
                "launch", f"微信程序路径不存在：{path}，请在设置里改对。")
        try:
            self.process = subprocess.Popen(
                [path], cwd=os.path.dirname(path) or None)
        except OSError as error:
            raise ServerAutoError(
                "launch", f"启动微信失败：{error}") from error
        self.launched_by_us = True
        return f"已启动微信（{path}）"

    # -- windows
    def _windows(self):
        """[(hwnd, title, class, (left, top, right, bottom))] for
        visible top-level windows that look like WeChat's."""
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        def callback(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            title = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title, length + 1)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            text = f"{title.value} {cls.value}"
            if any(mark in text for mark in
                   ("微信", "Weixin", "WeChat", "WeChatMainWnd")):
                found.append((hwnd, title.value, cls.value,
                              (rect.left, rect.top, rect.right,
                               rect.bottom)))
            return True

        enum_proc = ctypes.WINFUNCTYPE(
            ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumWindows(enum_proc(callback), 0)
        return found

    @staticmethod
    def _is_login_window(rect):
        width, height = rect[2] - rect[0], rect[3] - rect[1]
        return 0 < width <= 560 and 0 < height <= 760

    def is_logged_in(self):
        if self.platform != "win32" or not self.is_running():
            return False
        try:
            windows = self._windows()
        except Exception:
            return False
        # A large main window and no small login window = logged in.
        has_main = any(not self._is_login_window(rect)
                       for _h, _t, _c, rect in windows)
        has_login = any(self._is_login_window(rect)
                        for _h, _t, _c, rect in windows)
        return has_main and not has_login

    def click_login(self):
        """One click attempt.  Returns a description, or '' when no
        login window is on screen yet (caller retries)."""
        self._require_windows()
        import ctypes
        user32 = ctypes.windll.user32
        for hwnd, _title, _cls, rect in self._windows():
            if not self._is_login_window(rect):
                continue
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.3)
            # 1) A real button child with login text: BM_CLICK.
            button = self._find_login_button(hwnd)
            if button:
                user32.SendMessageW(button, 0x00F5, 0, 0)  # BM_CLICK
                return "已点击微信「登录」按钮"
            # 2) Coordinate fallback: the 进入微信 button sits centred
            #    below the avatar, roughly 74% down the login window.
            x = (rect[0] + rect[2]) // 2
            y = rect[1] + int((rect[3] - rect[1]) * 0.74)
            user32.SetCursorPos(x, y)
            user32.mouse_event(0x0002, 0, 0, 0, 0)  # LEFTDOWN
            user32.mouse_event(0x0004, 0, 0, 0, 0)  # LEFTUP
            return "已点击微信登录按钮位置（坐标点击）"
        return ""

    def _find_login_button(self, parent):
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        found = []

        def callback(hwnd, _lparam):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                text = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, text, length + 1)
                if text.value.strip() in self.LOGIN_TEXTS:
                    found.append(hwnd)
                    return False
            return True

        enum_proc = ctypes.WINFUNCTYPE(
            ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
        user32.EnumChildWindows(parent, enum_proc(callback), 0)
        return found[0] if found else None

    def close(self):
        """Graceful close: WM_CLOSE every WeChat window, wait, then
        terminate only the process we launched if it lingers."""
        if self.platform != "win32":
            return "当前系统不支持自动关闭微信"
        import ctypes
        user32 = ctypes.windll.user32
        for hwnd, _t, _c, _r in self._windows():
            user32.PostMessageW(hwnd, 0x0010, 0, 0)  # WM_CLOSE
        deadline = time.time() + 15
        while time.time() < deadline and self.is_running():
            time.sleep(0.5)
        if not self.is_running():
            return "微信已关闭"
        if self.process is not None and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
            return "微信未响应关闭，已结束其进程"
        return "微信仍在运行（可能有未确认的弹窗），请手动关闭"


# ------------------------------------------------------------ state machine

class ServerAutoRunner:
    """One full run.  Hooks are callables supplied by the service:

    - ``sync_parse()`` -> summary dict (sync + recognise, waits)
    - ``export_report()`` -> path str (only when export enabled)
    - ``on_status(status_dict)`` persisted/shown by the service
    ``sleep``/``now`` are injectable for tests."""

    def __init__(self, config, driver, sync_parse, export_report=None,
                 on_status=None, sleep=time.sleep, now=datetime.now,
                 poll_seconds=3, clock=time.time):
        self.config = config
        self.driver = driver
        self.sync_parse = sync_parse
        self.export_report = export_report
        self.on_status = on_status or (lambda status: None)
        self.sleep = sleep
        self.now = now
        self.poll_seconds = poll_seconds
        self.clock = clock
        self.status = normalize_status(None)

    def _stamp(self):
        return self.now().strftime("%Y-%m-%d %H:%M:%S")

    def _set_step(self, step, status, detail=""):
        entry = next((s for s in self.status["steps"]
                      if s["step"] == step), None)
        if entry is None:
            entry = {"step": step, "label": STEP_LABELS[step],
                     "status": "pending", "at": "", "detail": ""}
            self.status["steps"].append(entry)
        entry["status"] = status
        entry["at"] = self._stamp()
        if detail:
            entry["detail"] = detail[:500]
        if status == "running":
            self.status["step"] = step
        self.on_status(normalize_status(self.status))

    def _run_step(self, step, fn):
        self._set_step(step, "running")
        try:
            detail = fn() or ""
        except ServerAutoError:
            raise
        except Exception as error:
            raise ServerAutoError(step, str(error)) from error
        self._set_step(step, "done", str(detail))
        return detail

    def run(self, trigger="manual"):
        self.status = normalize_status({
            "running": True, "trigger": trigger,
            "started_at": self._stamp(),
            "steps": [{"step": step, "status": "pending"}
                      for step in STEP_LABELS]})
        self.on_status(normalize_status(self.status))
        summary = {}
        error = None
        try:
            path = detect_wechat_path(self.config.get("wechat_path"))
            self._run_step("launch", lambda: self.driver.launch(path))
            already = self.driver.is_logged_in()
            if already:
                self._set_step("click_login", "skipped",
                               "微信已登录，无需点击登录")
                self._set_step("wait_confirm", "skipped",
                               "微信已登录，无需手机确认")
            else:
                self._wait_for_login()
            summary = self._run_step("sync_parse", self._sync_parse)
            if self.config.get("export_html") and self.export_report:
                report = self._run_step("report", self.export_report)
                self.status["report_path"] = str(report or "")[:500]
            else:
                self._set_step("report", "done",
                               "手机报告页面已更新（未导出 HTML 文件）")
        except ServerAutoError as exc:
            error = exc
            self._set_step(exc.step, "failed", str(exc))
        finally:
            self._close_wechat()
            self.status["running"] = False
            self.status["step"] = ""
            self.status["finished_at"] = self._stamp()
            if error is not None:
                self.status["last_error"] = (
                    f"{STEP_LABELS.get(error.step, error.step)}失败："
                    f"{error}")[:500]
                self.status["last_result"] = ""
            else:
                self.status["last_error"] = ""
                self.status["last_result"] = self._summarize(summary)
            self.on_status(normalize_status(self.status))
        if error is not None:
            raise error
        return {"summary": summary if isinstance(summary, dict) else {},
                "status": normalize_status(self.status)}

    def _sync_parse(self):
        result = self.sync_parse() or {}
        if isinstance(result, dict) and result.get("sync_error"):
            # Parsing on a stale snapshot after a failed sync would
            # silently report old bills as today's; fail loudly.
            raise ServerAutoError(
                "sync_parse",
                f"同步微信消息失败：{result['sync_error']}")
        return result

    def _wait_for_login(self):
        """Click 登录 whenever the login window shows, then wait for
        the user's phone confirmation until the timeout."""
        timeout = max(1, int(self.config.get(
            "confirm_timeout_minutes") or 10)) * 60
        deadline = self.clock() + timeout
        clicked = ""
        saw_login_window = False
        self._set_step("click_login", "running", "等待微信登录窗口…")
        self._set_step("wait_confirm", "running",
                       "请在手机上确认登录（等待中）")
        while True:
            if self.driver.is_logged_in():
                self._set_step("click_login", "done",
                               clicked or "微信已进入主界面")
                self._set_step("wait_confirm", "done",
                               "手机确认完成，微信已登录")
                return
            attempt = self.driver.click_login()
            if attempt:
                saw_login_window = True
                if attempt != clicked:
                    clicked = attempt
                    self._set_step("click_login", "running", clicked)
            if self.clock() >= deadline:
                if not saw_login_window:
                    raise ServerAutoError(
                        "click_login",
                        "一直没等到微信登录窗口：请确认服务器桌面没有"
                        "锁屏、微信能正常打开，再重试。")
                raise ServerAutoError(
                    "wait_confirm",
                    f"等待手机确认登录超时（{timeout // 60} 分钟），"
                    "本次未同步识别；请在手机上确认后重新运行。")
            self.sleep(self.poll_seconds)

    def _close_wechat(self):
        if not self.config.get("close_wechat"):
            self._set_step("close_wechat", "skipped",
                           "设置里未开启完成后关闭微信")
            return
        if not getattr(self.driver, "launched_by_us", False):
            self._set_step("close_wechat", "skipped",
                           "微信不是本次启动的，不关闭")
            return
        try:
            detail = self.driver.close()
            self._set_step("close_wechat", "done", str(detail or ""))
        except Exception as error:
            # A failed close must be visible but must not mask the
            # run's real result.
            self._set_step("close_wechat", "failed", str(error))

    @staticmethod
    def _summarize(summary):
        if isinstance(summary, dict) and summary.get("sessions") is not None:
            text = (f"解析 {summary.get('succeeded', 0)}/"
                    f"{summary.get('sessions', 0)} 个会话，新增 "
                    f"{summary.get('bills_recorded', 0)} 笔账")
            if summary.get("failures"):
                text += f"，失败：{'、'.join(summary['failures'])}"
            return text[:500]
        return "完成"
