"""Exercise the MoonLoader navigation planner on small mine maps in LuaJIT."""
from __future__ import annotations

import unittest
from pathlib import Path

try:
    from lupa import luajit20, luajit21
except ImportError:  # Optional developer dependency.
    luajit20 = luajit21 = None

ROOT = Path(__file__).resolve().parent.parent


def planner_source() -> bytes:
    source = (ROOT / 'lua' / 'az_miner.lua').read_bytes()
    start = source.index(b'oreLib.nav = {}')
    end = source.index(b'function oreLib.startNavigation()', start)
    return source[start:end]


@unittest.skipIf(luajit20 is None, 'install lupa to run LuaJIT navigation tests')
class NavigationTests(unittest.TestCase):
    def run_lua(self, scenario: bytes) -> None:
        for engine in (luajit20, luajit21):
            with self.subTest(engine=engine.__name__):
                lua = engine.LuaRuntime(encoding=None)
                lua.execute(b'oreLib = {}\n' + planner_source() + scenario)

    def test_route_graph_never_crosses_broken_edge(self) -> None:
        self.run_lua(b'''
            local route = {
                {x=0,y=0,z=0}, {x=2,y=0,z=0},
                {x=30,y=0,z=0}, {x=30,y=2,z=0},
                {x=20,y=2,z=0}, {x=10,y=2,z=0}, {x=0,y=2,z=0}
            }
            local path = oreLib.nav.routePath(route, 1, 4)
            assert(path and path.direction == -1 and #path.indices == 4)
            assert(path.indices[1] == 7 and path.indices[4] == 4)
            local blocked = {[6] = 100}
            assert(oreLib.nav.routePath(route, 1, 4, blocked, 20) == nil)
            assert(oreLib.nav.routePath(route, 1, 4, blocked, 101) ~= nil)
        ''')

    def test_ore_across_wall_uses_recorded_walk(self) -> None:
        self.run_lua(b'''
            local route = {
                {x=0,y=0,z=0}, {x=0,y=3,z=0}, {x=5,y=3,z=0},
                {x=10,y=3,z=0}, {x=10,y=0,z=0},
                {x=5,y=-3,z=0}, {x=0,y=-3,z=0}
            }
            local ore = {x=10,y=0,z=0}
            local function lane(x,y,z,tx,ty,tz)
                if math.abs(z-tz) > 1.8 then return false end
                local d = math.sqrt((x-tx)^2+(y-ty)^2)
                if d > 0.2 then return false end
                return true
            end
            local plan = oreLib.nav.planOre(route, 0,0,0, ore, lane, {}, 0)
            assert(plan and plan.mode == 'route' and plan.entry == 1)
            assert(plan.direction == -1 and #plan.indices == 3)
            assert(plan.indices[1] == 7 and plan.indices[3] == 5)
            local alternate = oreLib.nav.planOre(route, 0,0,0, ore, lane, {[6]=100}, 20)
            assert(alternate and alternate.direction == 1)
            assert(alternate.indices[1] == 2 and alternate.indices[4] == 5)
        ''')

    def test_same_floor_direct_and_separate_floor_rejected(self) -> None:
        self.run_lua(b'''
            local route = {{x=0,y=0,z=0}, {x=3,y=0,z=0}, {x=6,y=0,z=0}}
            local function lane(x,y,z,tx,ty,tz)
                return math.abs(z-tz) <= 1.8
            end
            local direct = oreLib.nav.planOre(route, 0,0,0, {x=2,y=1,z=0}, lane, {}, 0)
            assert(direct and direct.mode == 'direct' and direct.score < 3)
            local upper = oreLib.nav.planOre(route, 0,0,0, {x=2,y=1,z=5}, lane, {}, 0)
            assert(upper == nil)
        ''')


if __name__ == '__main__':
    unittest.main()
