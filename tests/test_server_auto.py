"""Server auto-run state machine tests (mocked WeChat driver)."""
import unittest
from datetime import datetime

from core import bookkeeping as bk
from core import server_auto
from core.server_auto import ServerAutoError, ServerAutoRunner


class FakeDriver:
    def __init__(self, logged_in_after_clicks=None, already=False,
                 click_result="已点击微信「登录」按钮",
                 launch_error=None, close_error=None):
        self.launched_by_us = False
        self.logged_in_after_clicks = logged_in_after_clicks
        self.already = already
        self.click_result = click_result
        self.launch_error = launch_error
        self.close_error = close_error
        self.clicks = 0
        self.closed = False
        self.launched_path = None

    def launch(self, path):
        if self.launch_error:
            raise self.launch_error
        self.launched_path = path
        self.launched_by_us = True
        return "已启动微信"

    def is_logged_in(self):
        if self.already:
            return True
        return (self.logged_in_after_clicks is not None
                and self.clicks >= self.logged_in_after_clicks)

    def click_login(self):
        self.clicks += 1
        return self.click_result

    def close(self):
        if self.close_error:
            raise self.close_error
        self.closed = True
        return "微信已关闭"


def make_runner(driver, config=None, sync=None, export=None,
                statuses=None):
    merged = server_auto.normalize_config({
        "server_auto_enabled": True,
        "server_auto_wechat_path": __file__,  # exists: launch path ok
        "server_auto_confirm_timeout_minutes": 1,
        **(config or {})})
    return ServerAutoRunner(
        merged, driver,
        sync or (lambda: {"sessions": 2, "succeeded": 2,
                          "bills_recorded": 3, "failures": []}),
        export_report=export,
        on_status=(statuses.append if statuses is not None
                   else lambda status: None),
        sleep=lambda _seconds: None, poll_seconds=0)


class ConfigAndScheduleTests(unittest.TestCase):
    def test_parse_times(self):
        self.assertEqual(server_auto.parse_times("21:30, 9:05"),
                         ["09:05", "21:30"])
        self.assertEqual(server_auto.parse_times(["25:00", "bad"]),
                         ["21:30"])
        self.assertEqual(server_auto.parse_times(None), ["21:30"])

    def test_settings_round_trip(self):
        settings = bk.normalize_settings({
            "server_auto_enabled": True,
            "server_auto_times": "21:30,08:00",
            "server_auto_wechat_path": r"C:\Weixin\Weixin.exe",
            "server_auto_confirm_timeout_minutes": 999,
            "server_auto_close_wechat": False,
            "server_auto_export_html": True,
            "server_auto_export_dir": r"D:\报告",
            "server_auto_start_on_boot": True}, None)
        self.assertTrue(settings["server_auto_enabled"])
        self.assertEqual(settings["server_auto_times"],
                         ["08:00", "21:30"])
        self.assertEqual(settings["server_auto_confirm_timeout_minutes"],
                         120)
        self.assertFalse(settings["server_auto_close_wechat"])
        config = server_auto.normalize_config(settings)
        self.assertTrue(config["export_html"])
        self.assertTrue(config["start_on_boot"])
        # Defaults: off, 21:30, close WeChat, no password anywhere.
        default = bk.normalize_settings({}, None)
        self.assertFalse(default["server_auto_enabled"])
        self.assertEqual(default["server_auto_times"], ["21:30"])
        self.assertTrue(default["server_auto_close_wechat"])

    def test_due_slot_window_and_once(self):
        times = ["21:30"]
        at = lambda h, m: datetime(2026, 12, 23, h, m)
        self.assertEqual(server_auto.due_slot(at(21, 29), times, ""), "")
        self.assertEqual(server_auto.due_slot(at(21, 30), times, ""),
                         "2026-12-23 21:30")
        self.assertEqual(
            server_auto.due_slot(at(22, 0), times, "2026-12-23 21:30"),
            "")
        self.assertEqual(server_auto.due_slot(at(23, 59), times, ""),
                         "2026-12-23 21:30")
        # Past the 3h window: skipped, not caught up next morning.
        self.assertEqual(
            server_auto.due_slot(datetime(2026, 12, 24, 1, 0), times, ""),
            "")

    def test_detect_path(self):
        self.assertEqual(
            server_auto.detect_wechat_path(
                r"C:\custom\Weixin.exe",
                exists=lambda p: p == r"C:\custom\Weixin.exe"),
            r"C:\custom\Weixin.exe")
        self.assertEqual(
            server_auto.detect_wechat_path(r"C:\missing\Weixin.exe",
                                           exists=lambda p: False), "")
        env = {"ProgramFiles": r"C:\Program Files"}
        found = server_auto.detect_wechat_path(
            "", environ=env,
            exists=lambda p: "Weixin" in p and p.endswith("Weixin.exe"))
        self.assertIn("Weixin", found)

    def test_autostart_unsupported_off_windows(self):
        if server_auto.sys.platform == "win32":
            self.skipTest("Windows: registry write not exercised")
        with self.assertRaises(ServerAutoError):
            server_auto.set_autostart(True)


class RunnerTests(unittest.TestCase):
    def test_full_flow_click_wait_sync_report_close(self):
        statuses = []
        driver = FakeDriver(logged_in_after_clicks=2)
        runner = make_runner(
            driver, {"server_auto_export_html": True},
            export=lambda: r"D:\报告\Moect账单.html", statuses=statuses)
        result = runner.run(trigger="manual")
        self.assertEqual(driver.clicks, 2)
        self.assertTrue(driver.closed)
        steps = {s["step"]: s["status"]
                 for s in result["status"]["steps"]}
        self.assertEqual(steps, {
            "launch": "done", "click_login": "done",
            "wait_confirm": "done", "sync_parse": "done",
            "report": "done", "close_wechat": "done"})
        self.assertIn("新增 3 笔账", result["status"]["last_result"])
        self.assertEqual(result["status"]["report_path"],
                         r"D:\报告\Moect账单.html")
        self.assertFalse(result["status"]["running"])
        self.assertTrue(statuses)  # status pushed at every step

    def test_already_logged_in_skips_click_and_close(self):
        driver = FakeDriver(already=True)
        driver.launched_by_us = False
        # launch() would flip launched_by_us; simulate pre-running
        # WeChat by a driver whose launch reports existing window.
        original = driver.launch

        def launch(path):
            driver.launched_by_us = False
            return "微信已在运行"
        driver.launch = launch
        result = make_runner(driver).run()
        steps = {s["step"]: s["status"]
                 for s in result["status"]["steps"]}
        self.assertEqual(steps["click_login"], "skipped")
        self.assertEqual(steps["wait_confirm"], "skipped")
        self.assertEqual(steps["close_wechat"], "skipped")
        self.assertFalse(driver.closed)

    def test_confirm_timeout_fails_and_closes(self):
        driver = FakeDriver(logged_in_after_clicks=None)
        runner = make_runner(driver)
        ticks = iter([0, 30, 61, 62, 63])
        runner.clock = lambda: next(ticks, 999)
        with self.assertRaises(ServerAutoError) as caught:
            runner.run()
        self.assertEqual(caught.exception.step, "wait_confirm")
        self.assertIn("超时", str(caught.exception))
        self.assertTrue(driver.closed)
        self.assertIn("等待手机确认登录失败",
                      runner.status["last_error"])

    def test_no_login_window_error(self):
        driver = FakeDriver(logged_in_after_clicks=None,
                            click_result="")
        runner = make_runner(driver)
        ticks = iter([0, 61, 62])
        runner.clock = lambda: next(ticks, 999)
        with self.assertRaises(ServerAutoError) as caught:
            runner.run()
        self.assertEqual(caught.exception.step, "click_login")
        self.assertIn("锁屏", str(caught.exception))

    def test_sync_error_fails_loudly(self):
        driver = FakeDriver(already=True)
        runner = make_runner(
            driver, sync=lambda: {"sessions": 0, "sync_error": "断网"})
        with self.assertRaises(ServerAutoError) as caught:
            runner.run()
        self.assertEqual(caught.exception.step, "sync_parse")
        self.assertIn("断网", str(caught.exception))

    def test_close_disabled_and_close_failure_visible(self):
        driver = FakeDriver(logged_in_after_clicks=1)
        result = make_runner(
            driver, {"server_auto_close_wechat": False}).run()
        steps = {s["step"]: s["status"]
                 for s in result["status"]["steps"]}
        self.assertEqual(steps["close_wechat"], "skipped")
        self.assertFalse(driver.closed)

        driver = FakeDriver(logged_in_after_clicks=1,
                            close_error=RuntimeError("关不掉"))
        result = make_runner(driver).run()  # run itself still succeeds
        steps = {s["step"]: s for s in result["status"]["steps"]}
        self.assertEqual(steps["close_wechat"]["status"], "failed")
        self.assertIn("关不掉", steps["close_wechat"]["detail"])


class ServiceIntegrationTests(unittest.TestCase):
    def make_service(self):
        import ctypes
        import sys
        import threading
        from unittest.mock import MagicMock
        if not hasattr(ctypes, "windll"):
            ctypes.windll = MagicMock()
        for name in ("psutil", "Cryptodome", "Cryptodome.Cipher",
                     "Cryptodome.Util", "Cryptodome.Util.Padding",
                     "imageio_ffmpeg", "pysilk", "pilk", "pyzipper",
                     "webview", "clr_loader", "pythonnet"):
            sys.modules.setdefault(name, MagicMock())
        from core.service import Service
        service = object.__new__(Service)
        service.lock = threading.RLock()
        service.config = {"bookkeeping": bk.normalize_state(None),
                          "export_dir": "/tmp"}
        service.library = None
        service._bk_progress = {}
        service._bk_jobs = {}
        service._bk_jobs_lock = threading.Lock()
        service._server_auto_lock = threading.Lock()
        service._server_auto_thread = None
        service._api_server = None
        service._api_server_error = ""
        service.save = lambda reconcile=True: None
        return service

    def test_manual_run_background_and_no_duplicate(self):
        import threading
        service = self.make_service()
        started = threading.Event()
        release = threading.Event()

        def slow_run(trigger):
            started.set()
            release.wait(10)
            return {}
        service._server_auto_run_sync = slow_run
        first = service.bookkeeping_server_auto_run({})
        self.assertFalse(first["already_running"])
        self.assertTrue(started.wait(5))
        second = service.bookkeeping_server_auto_run({})
        self.assertTrue(second["already_running"])
        release.set()
        service._server_auto_thread.join(5)
        third = service.bookkeeping_server_auto_run({})
        self.assertFalse(third["already_running"])
        service._server_auto_thread.join(5)

    def test_scheduler_tick_claims_slot_once(self):
        service = self.make_service()
        service.config["bookkeeping"]["settings"].update(
            server_auto_enabled=True, server_auto_times=["21:30"])
        runs = []
        service._server_auto_run_sync = \
            lambda trigger: runs.append(trigger) or {}
        now = datetime(2026, 12, 23, 21, 31)
        service._server_auto_tick(now)
        service._server_auto_thread.join(5)
        service._server_auto_tick(now)  # same slot: no re-run
        self.assertEqual(len(runs), 1)
        self.assertIn("schedule 2026-12-23 21:30", runs[0])
        # Server auto on -> plain 21:30 parse stands down.
        service._scheduler_tick(now)
        self.assertEqual(len(runs), 1)

    def test_status_in_state_and_progress(self):
        service = self.make_service()
        state = service.bookkeeping_state()
        self.assertIn("server_auto", state)
        self.assertFalse(state["server_auto"]["enabled"])
        self.assertIn("server_auto", service.bookkeeping_progress())
        from core.api_server import action_allowed
        self.assertFalse(action_allowed("bookkeeping_server_auto_run"))


if __name__ == "__main__":
    unittest.main()
