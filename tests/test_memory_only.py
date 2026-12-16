"""Работа от памяти игры: miner читает память GTA без захвата экрана/фокуса; экранные задачи ждут."""
from __future__ import annotations

import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from bot import gta_mem
from bot.config import load_config
from bot.gta_mem import Vec3
from bot.tasks.base import Task, TaskSlot
from tests.helpers import (
    ROOT, FakeMemory, attach_fake_memory, camera_yaw, make_engine, player_at,
)


def _wait_until(predicate, timeout: float = 4.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class _ScreenTask(Task):
    """Экранная задача-заглушка: фиксирует вызовы паузы/продолжения/обновления."""

    name = "screen_dummy"
    memory_only = False

    def __init__(self) -> None:
        self.paused: list[str] = []
        self.resumed: list[str] = []
        self.updates = 0

    def update(self, ctx, frame) -> None:
        self.updates += 1

    def on_pause(self, now: float, reason: str) -> None:
        self.paused.append(reason)

    def on_resume(self, now: float, reason: str) -> None:
        self.resumed.append(reason)


class MemoryOnlyEngineTests(unittest.TestCase):
    def setUp(self) -> None:
        import tempfile

        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.mem = FakeMemory()
        self.mem.player_state = player_at(0.0, 0.0, 0.0)
        self.mem.cam_state = camera_yaw(0.0)
        self.mem.ores_list = [Vec3(10.0, 0.0, 0.0)]
        self.engine, self.cap = make_engine(self.dir)
        self.miner = attach_fake_memory(self.engine, self.mem)
        self.screen = _ScreenTask()
        self.engine.slots.append(TaskSlot("screen_dummy", self.screen, True, None))

    def _run(self):
        th = threading.Thread(target=self.engine.run, name="test-engine-mem", daemon=True)
        th.start()
        return th

    def _stop(self, th) -> None:
        self.engine.request_stop("manual", "тест")
        th.join(timeout=5.0)
        self.assertFalse(th.is_alive())

    def test_miner_reads_memory_when_window_minimized(self) -> None:
        self.cap.foreground = False
        with mock.patch.object(self.cap, "grab", return_value=None):  # окно свёрнуто/не найдено
            th = self._run()
            try:
                self.assertTrue(_wait_until(lambda: self.engine.input.is_held("w")),
                                "miner должен идти к руде по памяти даже без кадра (окно свёрнуто)")
                self.assertIsNotNone(self.miner._target)
                self.assertEqual(self.miner.decision_state(), "approach")
                # экранная задача при этом на паузе и не обновляется
                self.assertIn("minimized", self.screen.paused)
                self.assertEqual(self.screen.updates, 0, "экранная задача не должна работать без кадра")
                self.assertIsNotNone(self.mem.ores_calls and True)
            finally:
                self._stop(th)

    def test_focus_loss_pauses_screen_tasks_only(self) -> None:
        self.cap.foreground = False  # кадр есть, но окно не в фокусе
        th = self._run()
        try:
            self.assertTrue(_wait_until(lambda: self.engine.input.is_held("w")),
                            "miner работает по памяти и без фокуса окна")
            self.assertTrue(_wait_until(lambda: "focus" in self.screen.paused))
            self.assertEqual(self.screen.updates, 0)
            self.assertEqual(self.engine.suspended_reason, None, "глобальной паузы нет")
            # возвращаем фокус — экранная задача продолжает работу, on_resume вызван один раз
            self.cap.foreground = True
            self.assertTrue(_wait_until(lambda: self.screen.updates > 0))
            self.assertEqual(self.screen.resumed, ["focus"])
            # сворачиваем окно — снова пауза только экранной задачи, miner продолжает
            self.cap.foreground = True
            with mock.patch.object(self.cap, "grab", return_value=None):
                self.assertTrue(_wait_until(lambda: "minimized" in self.screen.paused))
                calls_before = self.mem.ores_calls
                self.assertTrue(_wait_until(lambda: self.mem.ores_calls > calls_before),
                                "miner продолжает сканировать память при свёрнутом окне")
        finally:
            self._stop(th)

    def test_manual_pause_still_pauses_everything(self) -> None:
        th = self._run()
        try:
            self.assertTrue(_wait_until(lambda: self.engine.input.is_held("w")))
            self.engine.set_paused(True)
            self.assertTrue(_wait_until(lambda: not self.engine.input.is_held("w")))
            self.assertEqual(self.engine.suspended_reason, "manual_pause")
            self.assertFalse(self.engine.input.is_held("w"))
            self.engine.set_paused(False)
            self.assertTrue(_wait_until(lambda: self.engine.input.is_held("w")),
                            "после снятия паузы miner снова идёт")
        finally:
            self._stop(th)


class GamePidDiscoveryTests(unittest.TestCase):
    def test_config_regex_matches_window_titles(self) -> None:
        import re

        cfg = load_config(ROOT / "config.yaml")
        rx = re.compile(cfg["window_title"], re.IGNORECASE)
        for title in ("Arizona", "Arizona RP", "GTA: San Andreas", "SA-MP 0.3.7"):
            self.assertTrue(rx.search(title), title)
        self.assertNotIn("Chrome_WidgetWin_1".lower(), " ".join(gta_mem._GTA_CLASS_PARTS))
        self.assertIn("grand theft auto", gta_mem._GTA_CLASS_PARTS)
        self.assertIn("chrome_widgetwin", gta_mem._BROWSER_CLASS_PARTS)

    def test_find_game_pid_prefers_gta_class_over_launcher(self) -> None:
        windows = [
            # hwnd, class, title, iconic, pid
            (1, "Chrome_WidgetWin_1", "Arizona", False, 500),               # лаунчер с тем же заголовком
            (2, "Grand theft auto San Andreas", "Arizona", False, 900),     # игровое окно
        ]
        by_hwnd = {w[0]: w for w in windows}

        def fake_enum(cb, _param):
            for w in windows:
                cb(w[0], None)

        with mock.patch.object(gta_mem.win32gui, "EnumWindows", side_effect=fake_enum), \
                mock.patch.object(gta_mem.win32gui, "IsWindowVisible", side_effect=lambda h: True), \
                mock.patch.object(gta_mem.win32gui, "GetClassName", side_effect=lambda h: by_hwnd[h][1]), \
                mock.patch.object(gta_mem.win32gui, "GetWindowText", side_effect=lambda h: by_hwnd[h][2]), \
                mock.patch.object(gta_mem.win32gui, "IsIconic", side_effect=lambda h: by_hwnd[h][3]), \
                mock.patch.object(gta_mem.win32process, "GetWindowThreadProcessId",
                                  side_effect=lambda h: (0, by_hwnd[h][4])):
            self.assertEqual(gta_mem.find_game_pid("Arizona RP|Arizona|GTA: San Andreas|SA-MP"), 900)

    def test_find_game_pid_accepts_minimized_game_window(self) -> None:
        windows = [(7, "Grand theft auto San Andreas", "Arizona", True, 1234)]

        def fake_enum(cb, _param):
            for w in windows:
                cb(w[0], None)

        with mock.patch.object(gta_mem.win32gui, "EnumWindows", side_effect=fake_enum), \
                mock.patch.object(gta_mem.win32gui, "IsWindowVisible", side_effect=lambda h: True), \
                mock.patch.object(gta_mem.win32gui, "GetClassName", side_effect=lambda h: windows[0][1]), \
                mock.patch.object(gta_mem.win32gui, "GetWindowText", side_effect=lambda h: windows[0][2]), \
                mock.patch.object(gta_mem.win32gui, "IsIconic", side_effect=lambda h: True), \
                mock.patch.object(gta_mem.win32process, "GetWindowThreadProcessId", side_effect=lambda h: (0, 1234)):
            self.assertEqual(gta_mem.find_game_pid("Arizona RP|Arizona|GTA: San Andreas|SA-MP"), 1234)


if __name__ == "__main__":
    unittest.main()
