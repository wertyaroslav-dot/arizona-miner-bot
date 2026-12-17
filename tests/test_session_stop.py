"""Э2.1/Э2.7/Э2.5: общий механизм остановки сессии, фриз/спек, лимиты, отчёт (JSON/CSV)."""
from __future__ import annotations

import csv
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from bot.errors import ConfigError
from bot.gta_mem import Vec3
from bot.session import (
    STOP_ADMIN_FREEZE,
    STOP_ADMIN_SPEC,
    STOP_LIMIT_FAILURES,
    STOP_LIMIT_MINED,
    STOP_LIMIT_TIME,
    STOP_MANUAL,
    SessionLimits,
    SessionTracker,
    reason_label,
)
from bot.signals import AdminSignalMonitor
from tests.helpers import FakeMemory, attach_fake_memory, camera_yaw, make_engine, player_at


def _wait_until(predicate, timeout: float = 4.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return False


class StopMechanismTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.mem = FakeMemory()
        self.mem.player_state = player_at(0.0, 0.0, 0.0)
        self.mem.cam_state = camera_yaw(0.0)
        self.mem.ores_list = [Vec3(10.0, 0.0, 0.0)]

    def _start(self):
        engine, cap = make_engine(self.dir)
        miner = attach_fake_memory(engine, self.mem)
        th = threading.Thread(target=engine.run, name="test-engine", daemon=True)
        th.start()
        self.assertTrue(_wait_until(lambda: engine.running and engine.input.is_held("w")), "движок не начал движение с зажатой W")
        return engine, miner, th

    def _reports(self) -> list[Path]:
        return sorted(self.dir.glob("session_*.json"))

    def test_freeze_stops_with_w_held_releases_keys_and_writes_single_report(self) -> None:
        engine, miner, th = self._start()
        self.assertTrue(engine.input.is_held("w"))
        engine.notify_admin_signal("freeze", "Вы были заморожены администратором Vasya")
        self.assertTrue(engine._stop_event.is_set(), "фриз должен немедленно завершить сессию")
        th.join(timeout=5.0)
        self.assertFalse(th.is_alive())
        self.assertFalse(engine.running)
        self.assertFalse(engine.input.is_held("w"), "W должна быть отпущена при остановке")
        self.assertEqual(engine.stop_reason, STOP_ADMIN_FREEZE)
        reports = self._reports()
        self.assertEqual(len(reports), 1, "должен сохраниться ровно один отчёт")
        data = json.loads(reports[0].read_text(encoding="utf-8"))
        self.assertEqual(data["end_reason"], "admin_freeze")
        self.assertIn("заморозка", data["end_reason_label"].lower())
        self.assertIn("Vasya", data["end_detail"])
        self.assertGreater(data["duration_s"], 0.0)
        self.assertEqual(data["confirmed_mined"], 0)
        self.assertEqual(len(list(self.dir.glob("session_*.csv"))), 1)
        self.assertTrue(any(e.kind == "admin" for e in engine.journal.events))
        self.assertTrue(any(e.kind == "stop" for e in engine.journal.events))
        self.assertIn("заморозка", engine.last_stop_text)
        self.assertTrue(any("причина остановки" in line for line in engine.status_lines()))

        # повторное уведомление не создаёт второй отчёт и не плодит события
        admin_events = sum(1 for e in engine.journal.events if e.kind == "admin")
        engine.notify_admin_signal("freeze", "повторное уведомление")
        engine._stop_and_report()
        self.assertEqual(len(self._reports()), 1)
        self.assertEqual(sum(1 for e in engine.journal.events if e.kind == "admin"), admin_events)
        self.assertEqual(engine.stop_reason, STOP_ADMIN_FREEZE)

    def test_spec_signal_uses_same_stop_mechanism(self) -> None:
        engine, miner, th = self._start()
        engine.notify_admin_signal("spec", "Администратор наблюдает за вами")
        th.join(timeout=5.0)
        self.assertFalse(engine.running)
        self.assertEqual(engine.stop_reason, STOP_ADMIN_SPEC)
        self.assertFalse(engine.input.is_held("w"))
        data = json.loads(self._reports()[0].read_text(encoding="utf-8"))
        self.assertEqual(data["end_reason"], "admin_spec")

    def test_unfreeze_does_not_auto_resume_only_manual_start(self) -> None:
        engine, miner, th = self._start()
        engine.notify_admin_signal("freeze", "Вы заморожены")
        th.join(timeout=5.0)
        self.assertFalse(engine.running)
        # «фриз снят»: снятие фриза не должно возобновлять сессию
        self.assertIsNone(AdminSignalMonitor(None).classify("Заморозка снята администратором"))
        engine.notify_admin_signal("freeze", "заморозка снята")
        engine.set_paused(False)
        self.assertFalse(engine.running)
        self.assertEqual(engine.stop_reason, STOP_ADMIN_FREEZE)
        # только явный ручной запуск начинает новую сессию
        th2 = threading.Thread(target=engine.run, name="test-engine-2", daemon=True)
        th2.start()
        self.assertTrue(_wait_until(lambda: engine.running))
        engine.request_stop(STOP_MANUAL, "тест")
        th2.join(timeout=5.0)
        self.assertFalse(engine.running)
        self.assertEqual(engine.stop_reason, STOP_MANUAL)
        self.assertEqual(len(self._reports()), 2)

    def test_manual_stop_and_command_and_hotkey_reasons(self) -> None:
        engine, cap = make_engine(self.dir)
        engine.request_stop(STOP_MANUAL, "кнопка Стоп")
        self.assertEqual(engine.stop_reason, STOP_MANUAL)
        engine2, _ = make_engine(self.dir)
        engine2.handle_command("/bot off", "stop")
        self.assertEqual(engine2.stop_reason, "command")
        self.assertTrue(engine2._stop_event.is_set())


class LimitsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_limits_disabled_by_default(self) -> None:
        lim = SessionLimits.from_cfg(None)
        self.assertFalse(lim.enabled)
        engine, _ = make_engine(self.dir)
        engine.session.add_confirmed()
        engine.session.add_failure()
        engine._check_limits(0.0)
        self.assertFalse(engine._stop_event.is_set(), "по умолчанию лимиты отключены")

    def test_confirmed_mined_limit(self) -> None:
        engine, _ = make_engine(self.dir, extra={"session_limits": {"enabled": True, "max_confirmed": 2}})
        engine.session.start(0.0, wall=time.time())
        engine.session.add_confirmed()
        engine._check_limits(0.0)
        self.assertFalse(engine._stop_event.is_set())
        engine.session.add_confirmed()
        engine._check_limits(0.0)
        self.assertTrue(engine._stop_event.is_set())
        self.assertEqual(engine.stop_reason, STOP_LIMIT_MINED)
        self.assertIn("2", engine.stop_detail)

    def test_time_limit(self) -> None:
        engine, _ = make_engine(self.dir, extra={"session_limits": {"enabled": True, "max_duration_min": 1}})
        engine.session.start(0.0, wall=time.time())
        engine._check_limits(120.0)
        self.assertEqual(engine.stop_reason, STOP_LIMIT_TIME)
        self.assertIn("1", engine.stop_detail)

    def test_consecutive_failures_limit_and_reset_on_success(self) -> None:
        engine, _ = make_engine(self.dir, extra={"session_limits": {"enabled": True, "max_consecutive_failures": 2}})
        engine.session.start(0.0, wall=time.time())
        engine.session.add_failure()
        engine._check_limits(0.0)
        self.assertFalse(engine._stop_event.is_set())
        engine.session.add_confirmed()  # успех сбрасывает счётчик неудач
        engine.session.add_failure()
        engine._check_limits(0.0)
        self.assertFalse(engine._stop_event.is_set())
        engine.session.add_failure()
        engine._check_limits(0.0)
        self.assertEqual(engine.stop_reason, STOP_LIMIT_FAILURES)

    def test_limits_validation(self) -> None:
        with self.assertRaises(ConfigError):
            SessionLimits.from_cfg({"enabled": "yes"})
        with self.assertRaises(ConfigError):
            SessionLimits.from_cfg({"enabled": True, "max_duration_min": 1.5})
        lim = SessionLimits.from_cfg({"enabled": True, "max_duration_min": 30, "max_confirmed": 100, "max_consecutive_failures": 5})
        self.assertEqual((lim.max_duration_min, lim.max_confirmed, lim.max_consecutive_failures), (30.0, 100, 5))


class SignalMonitorTests(unittest.TestCase):
    def test_tail_file_classification(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "log.txt"
        path.write_text("старая строка: вы заморожены когда-то\n", encoding="utf-8")
        mon = AdminSignalMonitor(path)
        self.assertIsNone(mon.poll(), "старые строки не читаются")
        with path.open("a", encoding="utf-8") as fh:
            fh.write("Игрок: привет\n")
        self.assertIsNone(mon.poll())
        with path.open("a", encoding="utf-8") as fh:
            fh.write("[Сервер] Вы были заморожены администратором Ivan\n")
        sig = mon.poll()
        self.assertIsNotNone(sig)
        self.assertEqual(sig[0], "freeze")
        with path.open("a", encoding="utf-8") as fh:
            fh.write("Заморозка снята\n")
        self.assertIsNone(mon.poll(), "снятие фриза — не сигнал остановки")
        with path.open("a", encoding="utf-8") as fh:
            fh.write("Администратор Ivan начал наблюдение за вами\n")
        sig = mon.poll()
        self.assertIsNotNone(sig)
        self.assertEqual(sig[0], "spec")
        # недописанная строка ждёт завершения
        with path.open("a", encoding="utf-8") as fh:
            fh.write("Вы заморож")
        self.assertIsNone(mon.poll())
        with path.open("a", encoding="utf-8") as fh:
            fh.write("ены администратором\n")
        sig = mon.poll()
        self.assertIsNotNone(sig)
        self.assertEqual(sig[0], "freeze")

    def test_lag_stuck_focus_are_not_admin_signals(self) -> None:
        mon = AdminSignalMonitor(None)
        for text in ("окно игры не в фокусе", "нет подтверждения", "застрял", "проверка связи", "AFK 00:20"):
            self.assertIsNone(mon.classify(text))

    def test_generic_mining_and_chat_text_does_not_stop(self) -> None:
        mon = AdminSignalMonitor(None)
        for text in (
            "Руда заморожена. Повторите попытку.", "Игрок: Администратор наблюдает за вами",
            "[Реклама] Фриз, больница, режим наблюдения", "Вы заморожены",
            "Вы были заморожены администратором?", "Заморозка снята",
            "Администратор Ivan заморозил другого игрока", "Администратор Ivan завершил наблюдение за вами",
        ):
            with self.subTest(text=text):
                self.assertIsNone(mon.classify(text))

    def test_moonloader_log_supports_cp1251_and_split_utf8(self) -> None:
        mon = AdminSignalMonitor(None)
        raw = "18:22:05 [CHAT] {FFAA00}[Сервер] Вы были заморожены администратором Ivan\n"
        self.assertEqual(mon.poll_bytes(raw.encode("cp1251"))[0], "freeze")
        raw = "18:22:10 [CHAT] Администратор Ivan[42] начал наблюдение за вами\n".encode()
        split = raw.index("А".encode()) + 1
        self.assertIsNone(mon.poll_bytes(raw[:split]))
        self.assertEqual(mon.poll_bytes(raw[split:])[0], "spec")

    def test_engine_monitor_polls_file(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        log = d / "ai_log.txt"
        log.write_text("", encoding="utf-8")
        eng, _ = make_engine(d, extra={"admin_signals": {"enabled": True, "source_file": str(log)}})
        self.assertIsNotNone(eng.admin_monitor)
        with log.open("a", encoding="utf-8") as fh:
            fh.write("Вы были заморожены администратором\n")
        sig = eng.admin_monitor.poll()
        self.assertEqual(sig[0], "freeze")
        eng.notify_admin_signal(*sig)
        self.assertEqual(eng.stop_reason, STOP_ADMIN_FREEZE)


class ReportTests(unittest.TestCase):
    def test_tracker_report_json_and_csv(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        tr = SessionTracker()
        tr.start(now=0.0, wall=1000.0)
        tr.tick(10.0, moving=True)
        tr.tick(25.0, moving=False)
        tr.add_confirmed("stone")
        tr.add_confirmed("stone")
        tr.add_failure()
        tr.add_confirmed("metal")
        data = tr.finish("admin_freeze", "тест", wall=1100.0)
        self.assertAlmostEqual(data["duration_s"], 100.0)
        self.assertAlmostEqual(data["moving_s"], 10.0)
        self.assertAlmostEqual(data["idle_s"], 90.0)
        self.assertEqual(data["confirmed_mined"], 3)
        self.assertAlmostEqual(data["confirmed_per_hour"], 108.0)
        self.assertEqual(data["ore_types"], {"stone": 2, "metal": 1})
        self.assertEqual(data["end_reason"], "admin_freeze")
        self.assertIn("заморозка", data["end_reason_label"].lower())
        self.assertEqual(data["max_consecutive_failures"], 1)
        jp = tr.write_json(d / "rep.json")
        cp = tr.write_csv(d / "rep.csv")
        self.assertEqual(json.loads(jp.read_text(encoding="utf-8"))["confirmed_mined"], 3)
        with cp.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["confirmed_mined"], "3")
        self.assertEqual(rows[0]["end_reason"], "admin_freeze")
        self.assertEqual(rows[0]["ore_stone"], "2")
        self.assertEqual(rows[0]["ore_gold"], "")
        self.assertIn("duration_s", rows[0])

    def test_reason_labels(self) -> None:
        self.assertIn("ручная", reason_label(STOP_MANUAL))
        self.assertIn("спек", reason_label(STOP_ADMIN_SPEC))
        self.assertIn("лимит", reason_label(STOP_LIMIT_TIME))


if __name__ == "__main__":
    unittest.main()
