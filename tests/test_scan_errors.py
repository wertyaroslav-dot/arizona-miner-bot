"""Э1.3: ошибка чтения пула != «руды нет» и != добыча; различаем исчезновение и подтверждённую добычу."""
from __future__ import annotations

import unittest

from bot.gta_mem import Vec3
from bot.journal import DecisionJournal
from bot.session import SessionTracker
from bot.tasks.base import Context
from tests.helpers import FakeMemory, camera_yaw, make_miner, player_at


class ScanErrorTests(unittest.TestCase):
    def _setup(self, ore_pos: Vec3, player_pos: Vec3, **overrides):
        mem = FakeMemory()
        mem.player_state = player_at(player_pos.x, player_pos.y, player_pos.z)
        mem.cam_state = camera_yaw(0.0)
        mem.ores_list = [ore_pos]
        task, inp = make_miner(mem, overrides)
        journal = DecisionJournal()
        task.set_journal(journal)
        session = SessionTracker()
        session.start(0.0, wall=1000.0)
        task.set_session(session)
        ctx = Context(input=inp, origin=(0, 0), size=(8, 8), is_foreground=True, now=0.0)
        return mem, task, inp, journal, session, ctx

    def _tick(self, ctx, task, t):
        ctx.now = t
        task.update(ctx, None)  # type: ignore[arg-type]

    def test_ore_visible_scan_failed_same_ore_visible_again(self) -> None:
        mem, task, inp, journal, session, ctx = self._setup(Vec3(10.0, 0.0, 0.0), Vec3(0.0, 0.0, 0.0))
        self._tick(ctx, task, 0.0)
        self.assertEqual(task.decision_state(), "approach")
        self.assertTrue(inp.is_held("w"), "бот идёт к руде")

        # скан не удался
        mem.fail = "pool"
        self._tick(ctx, task, 0.5)
        self.assertTrue(task._stale)
        self.assertFalse(task._scan_ok)
        self.assertEqual(task.decision_state(), "stale")
        self.assertFalse(inp.is_held("w"), "на время ошибки чтения движение приостановлено")
        self.assertIsNotNone(task._target, "цель не теряется из-за ошибки чтения")
        self.assertEqual(task.cycles, 0, "ошибка чтения не увеличивает счётчик добычи")
        self.assertEqual(session.confirmed_mined, 0)
        self.assertEqual(task._scan_stats["error"], 1)
        self.assertTrue(any(e.kind == "scan" and "не удалось прочитать пул" in e.reason for e in journal.events))

        # та же руда снова видна — состояние восстановилось, бот снова идёт
        mem.fail = None
        self._tick(ctx, task, 1.0)
        self.assertFalse(task._stale)
        self.assertTrue(task._scan_ok)
        self.assertEqual(task.decision_state(), "approach")
        self._tick(ctx, task, 1.1)
        self.assertTrue(inp.is_held("w"), "после восстановления чтения бот снова идёт к той же руде")
        self.assertEqual(task.cycles, 0)
        self.assertEqual(session.confirmed_mined, 0)
        self.assertEqual(task._scan_stats["empty"], 0)

    def test_scan_error_while_digging_is_not_mining_and_does_not_start_timer(self) -> None:
        mem, task, inp, journal, session, ctx = self._setup(
            Vec3(1.0, 0.0, 0.0), Vec3(0.0, 0.0, 0.0), dig_timeout=1.0, dig_retry=0.4,
        )
        self._tick(ctx, task, 0.0)
        self.assertEqual(task.decision_state(), "dig")
        self.assertEqual(inp.count("key", "alt"), 1, "добыча началась (ALT нажат)")
        # руда исчезает из пула, но чтение пула ломается: это НЕ подтверждённая добыча
        mem.ores_list = []
        mem.fail = "pool"
        for t in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
            self._tick(ctx, task, t)
        self.assertEqual(task.decision_state(), "stale")
        self.assertEqual(task.cycles, 0, "ошибка чтения не должна засчитываться как добыча")
        self.assertEqual(session.confirmed_mined, 0)
        self.assertIsNotNone(task._target, "цель не брошена из-за ошибки чтения")
        self.assertNotIn(task._target.key, task._bans, "таймаут добычи не должен сработать во время ошибки чтения")
        # чтение восстановилось, руды нет (пустой, но успешный скан) — теперь это подтверждённая добыча (2 скана)
        mem.fail = None
        self._tick(ctx, task, 3.5)
        self.assertFalse(task._stale)
        self.assertEqual(task.cycles, 0, "после одного свежего скана ещё не подтверждено (нужно 2)")
        self._tick(ctx, task, 4.0)
        self.assertEqual(task.cycles, 1, "подтверждённая добыча после confirm_scans свежих сканов")
        self.assertEqual(session.confirmed_mined, 0)
        self.assertEqual(session.unverified_mined, 1)
        self.assertTrue(any(e.kind == "mined" for e in journal.events))

    def test_scan_error_does_not_start_respawn_timer_in_lua_logic_contract(self) -> None:
        """В Python-модели таймер респавна не ведётся; проверяем, что ошибка чтения не меняет cycles/confirmed и
        не создаёт событий 'mined'. (Lua-часть контракта проверяется тестом test_lua_contract.py.)"""
        mem, task, inp, journal, session, ctx = self._setup(Vec3(10.0, 0.0, 0.0), Vec3(0.0, 0.0, 0.0))
        self._tick(ctx, task, 0.0)
        mem.fail = "ores"
        self._tick(ctx, task, 0.5)
        self._tick(ctx, task, 1.0)
        self.assertEqual(task.cycles, 0)
        self.assertEqual([e for e in journal.events if e.kind == "mined"], [])

    def test_disappearance_without_digging_is_not_confirmed_mining(self) -> None:
        mem, task, inp, journal, session, ctx = self._setup(Vec3(10.0, 0.0, 0.0), Vec3(0.0, 0.0, 0.0))
        self._tick(ctx, task, 0.0)
        self.assertEqual(task.decision_state(), "approach")
        mem.ores_list = []  # руда исчезла (другой игрок / десинк), мы не копали
        self._tick(ctx, task, 0.5)
        self.assertIsNotNone(task._target, "один скан — ещё не подтверждение")
        self._tick(ctx, task, 1.0)
        self.assertIsNone(task._target, "цель снята после confirm_scans свежих сканов без руды")
        self.assertEqual(task.cycles, 0, "исчезновение без добычи не засчитывается как добыча")
        self.assertEqual(session.confirmed_mined, 0)
        self.assertTrue(any(e.kind == "target" and ("без нашей добычи" in e.reason or "без нашей добычи" in e.detail) for e in journal.events))
        self.assertFalse(any(e.kind == "mined" for e in journal.events))

    def test_successful_empty_scan_is_valid_not_error(self) -> None:
        mem = FakeMemory()
        mem.player_state = player_at(0.0, 0.0, 0.0)
        mem.cam_state = camera_yaw(0.0)
        mem.ores_list = []
        task, inp = make_miner(mem)
        journal = DecisionJournal()
        task.set_journal(journal)
        ctx = Context(input=inp, origin=(0, 0), size=(8, 8), is_foreground=True, now=0.0)
        self._tick(ctx, task, 0.0)
        self.assertTrue(task._scan_ok)
        self.assertFalse(task._stale)
        self.assertEqual(task.decision_state(), "idle")
        self.assertEqual(task._scan_stats, {"ok": 0, "empty": 1, "error": 0})
        self.assertFalse(any(e.kind == "scan" for e in journal.events))

    def test_gta_memory_pool_read_error_is_distinguished(self) -> None:
        from bot.gta_mem import GtaMemory, MemoryReadError, ProcessMemory

        class BrokenPM:
            def u32(self, addr):
                return 0  # нулевой указатель пула

            def read(self, addr, size):
                return None

        mem = GtaMemory.__new__(GtaMemory)
        mem.pm = BrokenPM()  # type: ignore[assignment]
        mem.pid = 0
        with self.assertRaises(MemoryReadError):
            mem.ores((3930,))
        # корректный, но пустой пул — это успешный пустой результат, а не ошибка
        class EmptyPoolPM:
            def __init__(self):
                self.header = (0x1000).to_bytes(4, "little") * 1

            def u32(self, addr):
                return 0x2000

            def read(self, addr, size):
                import struct
                if addr == 0x2000:
                    # pObjects=0x3000, pBytemap=0x4000, nSize=4, firstFree=-1
                    return struct.pack("<IIIi", 0x3000, 0x4000, 4, -1) + b"\x00\x00\x00\x00"
                if addr == 0x4000:
                    return b"\x80\x80\x80\x80"  # все слоты свободны
                if addr == 0x3000:
                    return b"\x00" * (4 * 0x19C)
                return None

        mem.pm = EmptyPoolPM()  # type: ignore[assignment]
        self.assertEqual(mem.ores((3930,)), [])
        self.assertEqual(mem.objects(), [])


if __name__ == "__main__":
    unittest.main()
