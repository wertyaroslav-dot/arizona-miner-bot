"""Контракт Lua-скрипта (lua/az_miner.lua): статическая проверка ключевых правил этапов 1-2.

Lua-часть не запускается без GTA/MoonLoader, поэтому здесь проверяется исходник:
синтаксис (luaparser) и наличие/отсутствие ключевых конструкций; ручная проверка в игре описана в README.
"""
from __future__ import annotations

import unittest
from pathlib import Path

import luaparser.ast

ROOT = Path(__file__).resolve().parent.parent


class LuaContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.src = (ROOT / "lua" / "az_miner.lua").read_bytes().decode("cp1251")

    def test_syntax(self) -> None:
        luaparser.ast.parse(self.src)

    def test_compiles_under_moonloader_luajit(self) -> None:
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest("для проверки LuaJIT установите lupa")
        source = (ROOT / "lua" / "az_miner.lua").read_bytes()
        for engine in (luajit20, luajit21):
            with self.subTest(engine=engine.__name__):
                runtime = engine.LuaRuntime(encoding=None)
                runtime.compile(source, name=b"az_miner.lua")

    def test_shared_spot_state_used_by_hud_esp_api(self) -> None:
        s = self.src
        self.assertIn("SOON_WINDOW = 180,", s)
        self.assertIn("spotState = function(d, nowS, spawnT)", s)
        self.assertIn("return 'active', 0 end", s)
        self.assertIn("if eta > 0 then return 'mined', eta end", s)
        self.assertIn("return 'expired', eta", s)
        self.assertIn("return 'empty', 0", s)
        self.assertGreaterEqual(s.count("oreLib.spotState("), 3, "HUD, ESP и API должны использовать одну функцию состояния")
        # старый подсчёт «активно = d.ct == 0» в HUD убран
        self.assertNotIn("if d.ct == 0 then\n                        active = active + 1", s)
        self.assertIn("local st, eta = oreLib.spotState(d, now_s, spawnT)", s)   # HUD
        self.assertIn("local st, eta = oreLib.spotState(d, now, spawnT)", s)     # ESP
        self.assertIn("local st, eta = oreLib.spotState(d, nowS, spawnT)", s)    # API
        # подпись интервала прогноза в HUD и в API
        self.assertIn("Руды в очереди на спавн (0–%dс): %d", s)
        self.assertIn("kv('ores_soon_window', soonW)", s)
        self.assertIn("if eta <= soonW then soon = soon + 1 end", s)

    def test_scan_error_is_not_mining(self) -> None:
        s = self.src
        self.assertIn("local scanOk = pool ~= nil and pool.nSize ~= nil", s)
        self.assertIn("if oreLib.scan.ok ~= scanOk then", s)
        self.assertIn("if scanOk then", s)
        # обновление active/ct/timer выполняется только при успешном скане
        self.assertIn("if scanOk then oreLib.scan.lastOkAt = osclock() end\n            if scanOk then", s)
        self.assertIn("ошибка чтения пула объектов — данные о руде устарели, решения приостановлены", s)

    def test_confirmed_mining_vs_disappearance(self) -> None:
        s = self.src
        self.assertIn("local confirmed = (lastRewardKey == k) and (nowClk - lastRewardT < 8.0)", s)
        self.assertIn("d.timer = (confirmed or observed) and true or false", s)
        self.assertIn("d.timerSource = confirmed and 'confirmed' or (observed and 'observed' or nil)", s)
        self.assertIn("if wasMined and realInterval > 30 and realInterval < 1200 then", s)
        self.assertIn("d.timerSource ~= 'observed'", s)

    def test_reliable_command_queue_and_atomic_status(self) -> None:
        s = self.src
        for token in (
            "ai_queue.log", "ai_queue.state", "ai_ack", "MoveFileExA", "atomicWrite(",
            "processQueue", "processLegacy", "ackExists(id)", "runCommand(cmdText)", "writeAck(id, ok, res)",
            "kv('updated_at', os.time())", "kv('contract', 2)", "kv('ores_soon_window', soonW)",
            "kv('ores_mined', minedSpots)", "kv('scan', oreLib.scan.ok and 'ok' or 'error')",
            "kv('mined_total', mt)", "kv('spawn_samples', spawnSamples.count)",
        ):
            self.assertIn(token, s, token)
        # старый канал ai_cmd.txt по-прежнему поддерживается (совместимость)
        self.assertIn("ai_cmd.txt", s)
        # повторная строка с тем же id не выполняется дважды
        self.assertIn("if not ackExists(id) then", s)

    def test_admin_freeze_spec_stop(self) -> None:
        s = self.src
        self.assertIn("oreLib.adminStop = function(code, text)", s)
        self.assertIn("if oreLib.stop.reason then return end", s)
        self.assertIn("oreLib.adminStop('admin_freeze', text)", s)
        self.assertIn("oreLib.adminStop('admin_spec', text)", s)
        self.assertIn("ai_stop_report.txt", s)
        self.assertIn("setGameKeyState(1, 0); setGameKeyState(16, 0); setGameKeyState(2, 0); setGameKeyState(21, 0)", s)
        self.assertIn("ui.autoroute.v = false; ui.automine.v = false\n    cfg.adv.autoroute = false; cfg.main.automine = false", s)
        # снятие фриза не считается сигналом остановки
        self.assertIn("local admin = oreLib.adminNotice(notice)", s)
        self.assertIn("text:find('размороз', 1, true)", s)
        # причина остановки отображается в HUD/статусе
        self.assertIn("Стоп: %s", s)
        self.assertIn("kv('stop_reason', oreLib.stop.reason)", s)
        # ручной запуск сбрасывает причину остановки (только явное /mine или API mine_on)
        self.assertIn("oreLib.stop.reason = nil; oreLib.stop.at = 0; oreLib.stop.detail = nil", s)

    def test_deployed_copy_matches_project(self) -> None:
        deployed = Path(r"D:\SteamLibrary\Arizona Games Launcher\bin\arizona\moonloader\az_miner.lua")
        if not deployed.exists():
            self.skipTest("установленная копия скрипта недоступна")
        self.assertEqual(deployed.read_bytes(), (ROOT / "lua" / "az_miner.lua").read_bytes(),
                         "установленный в moonloader/az_miner.lua скрипт должен совпадать с lua/az_miner.lua")


if __name__ == "__main__":
    unittest.main()
