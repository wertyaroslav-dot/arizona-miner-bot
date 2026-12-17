"""Э2.2/Э2.3/Э2.5: журнал решений, запись сессии и офлайн-воспроизведение, пример записи со сбоем."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bot.gta_mem import Vec3
from bot.journal import DecisionJournal
from bot.recording import ReplayReport, load_recording, replay_file
from tests.helpers import FakeMemory, build_failure_example, camera_yaw, make_miner, player_at

ROOT = Path(__file__).resolve().parent.parent


class JournalTests(unittest.TestCase):
    def test_repeated_state_and_target_logged_once(self) -> None:
        j = DecisionJournal()
        self.assertTrue(j.set_state("бегу к руде", (0.0, 0.0, 0.0), "выбрана цель"))
        self.assertFalse(j.set_state("бегу к руде", (1.0, 0.0, 0.0), "повтор"))
        self.assertFalse(j.set_state("бегу к руде"))
        self.assertEqual(sum(1 for e in j.events if e.kind == "state"), 1)
        self.assertTrue(j.set_target((10.0, 0.0, 0.0), "ближайшая руда"))
        self.assertFalse(j.set_target((10.0, 0.0, 0.0), "та же цель"))
        self.assertTrue(j.set_target(None, "руда добыта"))
        self.assertEqual(sum(1 for e in j.events if e.kind == "target"), 2)
        snap = j.snapshot()
        self.assertEqual(snap["state"], "бегу к руде")
        self.assertIsNone(snap["target"])
        self.assertEqual(len(snap["events"]), 3)
        ev = snap["events"][-1]
        self.assertIn("time", ev)
        self.assertIn("reason", ev)
        self.assertIn("kind", ev)

    def test_event_has_time_coords_reason(self) -> None:
        j = DecisionJournal()
        ev = j.event("scan", "не удалось прочитать пул объектов", coords=Vec3(1.5, 2.5, -3.5), detail="MemoryReadError")
        d = ev.to_dict()
        self.assertEqual(d["coords"], [1.5, 2.5, -3.5])
        self.assertEqual(d["kind"], "scan")
        self.assertEqual(d["detail"], "MemoryReadError")
        self.assertRegex(d["time"], r"^\d\d:\d\d:\d\d$")
        self.assertIn("(1.5, 2.5, -3.5)", ev.line())

    def test_miner_records_occupied_and_focus_events(self) -> None:
        mem = FakeMemory()
        mem.player_state = player_at(0.0, 0.0, 0.0)
        mem.cam_state = camera_yaw(0.0)
        mem.ores_list = [Vec3(10.0, 0.0, 0.0)]
        mem.peds_list = [Vec3(10.5, 0.2, 0.0)]  # другой игрок у руды
        task, inp = make_miner(mem, {"occupied_radius": 4.0})
        j = DecisionJournal()
        task.set_journal(j)
        from bot.tasks.base import Context
        ctx = Context(input=inp, origin=(0, 0), size=(8, 8), is_foreground=True, now=0.0)
        task.update(ctx, None)  # type: ignore[arg-type]
        self.assertTrue(any(e.kind == "target" and "занята другим игроком" in e.reason for e in j.events))
        # повторное сканирование занятой точки не плодит события
        n_occ = sum(1 for e in j.events if "занята" in e.reason)
        for t in (0.5, 1.0, 1.5):
            ctx.now = t
            task.update(ctx, None)  # type: ignore[arg-type]
        self.assertEqual(sum(1 for e in j.events if "занята" in e.reason), n_occ)


class RecordingReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "session.jsonl"

    def test_record_and_replay_with_failure(self) -> None:
        task, journal, mem, inp, ctx = build_failure_example(self.path)
        self.assertEqual(task.cycles, 1, "в сценарии подтверждена одна добыча (после восстановления чтения)")
        self.assertTrue(self.path.exists())
        header, steps = load_recording(self.path)
        self.assertEqual(header["kind"], "header")
        self.assertIn("miner", header["config"])
        self.assertGreaterEqual(len(steps), 10)
        # в записи есть результаты сканов (успешные/пустые/ошибка) и решения
        scans = [s.get("scan") for s in steps if "scan" in s]
        self.assertTrue(any(sc["ok"] for sc in scans))
        self.assertTrue(any(not sc["ok"] for sc in scans))
        self.assertTrue(any(sc["ok"] and sc["ores"] == [] for sc in scans))
        self.assertTrue(all("state" in s and "target" in s and "action" in s for s in steps))

        report: ReplayReport = replay_file(self.path, config_dir=ROOT)
        self.assertEqual(report.steps, len(steps))
        self.assertEqual(report.mismatches, [], "воспроизведение должно совпадать с записью")
        self.assertEqual(report.desync, [])
        changes = "\n".join(report.changes)
        self.assertIn("бегу к руде", changes)
        self.assertIn("добыча", changes)
        self.assertIn("ошибка чтения пула", changes)
        self.assertIn("цель → нет", changes)
        reasons = "\n".join(f"{e['kind']}: {e['reason']} {e.get('detail', '')}" for e in report.events)
        self.assertIn("не удалось прочитать пул объектов", reasons)
        self.assertIn("чтение пула восстановлено", reasons)
        self.assertIn("руда исчезла без подтверждения награды", reasons)
        # на шаге ошибки чтения W должна быть отпущена (действие в записи)
        stale_steps = [s for s in steps if s.get("state") == "stale"]
        self.assertTrue(stale_steps)
        self.assertTrue(all(s["action"]["run"] is False for s in stale_steps))

    def test_replay_cli_command(self) -> None:
        build_failure_example(self.path)
        out = subprocess.run(
            [sys.executable, "-m", "bot", "replay", str(self.path)],
            cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("шагов:", out.stdout)
        self.assertIn("изменения решения", out.stdout)
        self.assertIn("ошибка чтения пула", out.stdout)
        self.assertIn("OK", out.stdout.splitlines()[-1])

    def test_committed_example_recording(self) -> None:
        example = ROOT / "sessions" / "example_failure.jsonl"
        self.assertTrue(example.exists(), "в репозитории должен быть пример записи со сбоем")
        report = replay_file(example, config_dir=ROOT)
        self.assertEqual(report.mismatches, [])
        self.assertGreaterEqual(report.steps, 10)
        self.assertTrue(any("ошибка чтения пула" in c for c in report.changes))


if __name__ == "__main__":
    unittest.main()
