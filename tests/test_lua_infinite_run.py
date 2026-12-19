"""Exercise the memory flag lifecycle used by the Infinite Run toggle."""
import unittest
from pathlib import Path


class InfiniteRunTests(unittest.TestCase):
    def test_other_player_timer_observation_window(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        code = source[source.index(b'function oreLib.observedTimer('):source.index(b'function oreLib.startScanning()')]
        for engine in (luajit20, luajit21):
            lua = engine.LuaRuntime(encoding=None)
            lua.execute(b'oreLib={}\n'+code+b"""
                assert(oreLib.observedTimer(5, 10, 12))
                assert(not oreLib.observedTimer(5, 10, 14))
                assert(not oreLib.observedTimer(50, 10, 11))
                assert(not oreLib.observedTimer(5, nil, 11))
            """)

    def test_write_each_tick_and_restore_on_disable(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        code = source[source.index(b'oreLib.infiniteRun ='):source.index(b'function onScriptTerminate(')]
        for engine in (luajit20, luajit21):
            with self.subTest(engine=engine.__name__):
                lua = engine.LuaRuntime(encoding=None)
                lua.execute(b'''
                    oreLib={}; value=7; writes=0
                    memory={getint8=function(addr) assert(addr==0xB7CEE4); return value end,
                            setint8=function(addr,v) assert(addr==0xB7CEE4); value=v; writes=writes+1 end}
                '''+code+b'''
                    oreLib.infiniteRun.update(false); assert(value==7 and writes==0)
                    oreLib.infiniteRun.update(true); assert(value==1)
                    value=0; oreLib.infiniteRun.update(true); assert(value==1)
                    oreLib.infiniteRun.update(false); assert(value==7)
                    oreLib.infiniteRun.update(false); assert(writes==3)
                ''')
