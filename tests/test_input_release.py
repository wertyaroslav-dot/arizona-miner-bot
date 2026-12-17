"""Э1.1: отпускание зажатых клавиш при паузе/потере фокуса/сворачивании/остановке и повторное определение движения."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from bot.gta_mem import Vec3
from bot.route import Route, RouteEvent, RoutePlayer
from bot.tasks.base import Context
from tests.helpers import (
    FakeInput, FakeMemory, attach_fake_memory, camera_yaw, make_engine, player_at,
)


class InputReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.mem = FakeMemory()
        self.mem.player_state = player_at(0.0, 0.0, 0.0)
        self.mem.cam_state = camera_yaw(0.0)  # смотрит на +X, руда впереди по +X
        self.mem.ores_list = [Vec3(10.0, 0.0, 0.0)]
        self.engine, self.cap = make_engine(Path(self.tmp.name))
        self.miner = attach_fake_memory(self.engine, self.mem)
        self.miner.activate(0.0)
        self.ctx = Context(input=self.engine.input, origin=(0, 0), size=(8, 8), is_foreground=True, now=0.0)

    def _tick(self, t: float) -> None:
        self.ctx.now = t
        self.miner.update(self.ctx, None)  # type: ignore[arg-type]

    def test_hold_w_then_pause_releases_and_resume_moves_again(self) -> None:
        self._tick(0.0)
        self.assertTrue(self.engine.input.is_held("w"), "на первом тике бот должен зажать W (бег к руде)")
        self.assertIn("w", self.miner.input.held_keys)

        # пауза
        self.engine._suspend("manual_pause")
        self.assertFalse(self.engine.input.is_held("w"), "пауза обязана отпустить W")
        self.assertFalse(self.miner._running, "флаг удержания W должен сброситься")
        self.assertEqual(self.engine.suspended_reason, "manual_pause")

        # движение на паузе не возобновляется, даже если тик задачи кто-то вызовет
        self.assertEqual(self.miner.decision_state(), "paused")

        # продолжение — задача заново определяет нужное движение
        self.engine._resume()
        self.assertIsNone(self.engine.suspended_reason)
        self._tick(0.5)
        self.assertTrue(self.engine.input.is_held("w"), "после продолжения бот снова идёт (W зажат)")
        self.assertTrue(self.miner._running)

    def test_focus_loss_and_minimize_release_keys(self) -> None:
        for reason in ("focus", "minimized", "chat_input"):
            self.mem.ores_list = [Vec3(10.0, 0.0, 0.0)]
            self.engine._resume()
            self._tick(1.0)
            self.assertTrue(self.engine.input.is_held("w"))
            self.engine._suspend(reason)
            self.assertEqual(self.engine.suspended_reason, reason)
            self.assertFalse(self.engine.input.is_held("w"), f"{reason}: W должна быть отпущена")
            self.assertFalse(self.miner._running)

    def test_engine_loop_focus_loss_and_return(self) -> None:
        import threading
        import time

        self.engine._running = True  # эмулируем запущенный движок без run() (без команд/сессий)
        self.engine._suspend("focus")
        self.assertFalse(self.engine.input.is_held("w"))
        # возврат фокуса: _resume вызывает on_resume задач
        self.engine._resume()
        self._tick(2.0)
        self.assertTrue(self.engine.input.is_held("w"))

    def test_stop_releases_held_keys(self) -> None:
        self._tick(0.0)
        self.assertTrue(self.engine.input.is_held("w"))
        self.engine.request_stop("manual", "тест")
        self.engine._stop_and_report()
        self.assertFalse(self.engine.input.is_held("w"), "остановка обязана отпустить все клавиши")
        self.assertFalse(self.miner._running)

    def test_request_stop_keeps_first_reason(self) -> None:
        self.engine.request_stop("admin_freeze", "первое")
        self.engine.request_stop("manual", "второе")
        self.assertEqual(self.engine.stop_reason, "admin_freeze")
        self.assertEqual(self.engine.stop_detail, "первое")

    def test_route_player_pause_resume_reapplies_held_keys(self) -> None:
        route = Route([RouteEvent(0.0, "key_down", key="w"), RouteEvent(0.2, "key_down", key="shift"),
                       RouteEvent(1.0, "key_up", key="shift"), RouteEvent(2.0, "key_up", key="w")], 2.5)
        player = RoutePlayer(route, loop=True)
        inp = FakeInput()
        self.assertTrue(player.step(0.0, inp))
        self.assertTrue(player.step(0.25, inp))
        self.assertEqual(inp.held_keys, frozenset({"w", "shift"}))
        player.pause(0.3, inp)
        self.assertEqual(inp.held_keys, frozenset(), "пауза маршрута отпускает клавиши")
        self.assertEqual(inp.count("up", "w"), 1)
        player.resume(0.5, inp)
        self.assertEqual(inp.held_keys, frozenset({"w", "shift"}), "продолжение заново зажимает нужные клавиши")
        self.assertGreaterEqual(inp.count("down", "w"), 2)


class InputControllerHeldTests(unittest.TestCase):
    def test_failed_release_can_be_retried(self) -> None:
        from unittest.mock import patch
        from bot.input_ctl import InputController

        ic = InputController()
        with patch("bot.input_ctl.pydirectinput.keyDown"), patch(
            "bot.input_ctl.pydirectinput.keyUp", side_effect=[OSError("test"), None]
        ):
            ic.key_down("w")
            with self.assertLogs("bot.input", level="ERROR"):
                self.assertEqual(ic.release_all(), [])
            self.assertTrue(ic.is_held("w"))
            self.assertEqual(ic.release_all(), ["w"])
            self.assertFalse(ic.is_held("w"))

    def test_dry_run_tracks_and_releases(self) -> None:
        from bot.input_ctl import InputController

        ic = InputController(dry_run=True)
        ic.key_down("w")
        ic.key_down("alt")
        self.assertEqual(ic.held_keys, frozenset({"w", "alt"}))
        self.assertTrue(ic.is_held("w"))
        released = ic.release_all()
        self.assertEqual(sorted(released), ["alt", "w"])
        self.assertEqual(ic.held_keys, frozenset())
        ic.key_up("w")  # повторный key_up безопасен
        self.assertEqual(ic.held_keys, frozenset())


if __name__ == "__main__":
    unittest.main()
