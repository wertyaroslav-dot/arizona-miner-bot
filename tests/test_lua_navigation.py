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

    def test_exit_corridor_is_checked_toward_ore(self):
        self.run_lua(b'''
            local route={{x=0,y=0,z=0},{x=5,y=0,z=0},{x=10,y=0,z=0}}
            local ore={x=10,y=0,z=0}
            local function lane(x,y,z,tx,ty,tz,objects)
                if objects then return x==0 and tx==0 end
                return tx==10 and x==10
            end
            local plan=oreLib.nav.planOre(route,0,0,0,ore,lane,{},0)
            assert(plan and plan.mode=='route' and plan.entry==1)
            assert(plan.indices[#plan.indices]==3)
        ''')

    def test_fast_route_scores_match_detailed_paths(self) -> None:
        self.run_lua(b'''
            local route = {}
            for i = 1, 24 do
                local angle = (i - 1) * 2 * math.pi / 24
                route[i] = {x=20*math.cos(angle), y=20*math.sin(angle), z=0}
            end
            for _, blocked in ipairs({{}, {[4]=100}, {[4]=100,[17]=100}}) do
                local metrics = oreLib.nav.routeMetrics(route, blocked, 20)
                for first = 1, #route do
                    for last = 1, #route do
                        if (blocked[first] or 0) <= 20 and (blocked[last] or 0) <= 20 then
                            local detailed = oreLib.nav.routePath(route, first, last, blocked, 20)
                            local fast, direction = oreLib.nav.routeCost(metrics, first, last)
                            assert((detailed == nil) == (fast == nil), string.format("nil mismatch %d %d", first, last))
                            if detailed then
                                assert(math.abs(detailed.length - fast) < 0.00001, string.format("cost %d %d %.3f %.3f", first, last, detailed.length, fast))
                            end
                        end
                    end
                end
            end
        ''')

    def test_clear_direct_lane_with_and_without_route(self) -> None:
        self.run_lua(b'''
            local ore = {x=16,y=0,z=0}
            for _, route in ipairs({{}, {{x=0,y=0,z=0},{x=8,y=0,z=0},{x=16,y=0,z=0}}}) do
                local plan = oreLib.nav.planOre(route,0,0,0,ore,function() return true end,{},0)
                assert(plan and plan.mode == 'direct' and plan.score == 16)
            end
        ''')

    def test_small_turns_keep_walking_and_sprint_has_hysteresis(self):
        self.run_lua(b'''
            local move, sprint = oreLib.nav.movementDecision(0.99, false, false, false, true, 10, true)
            assert(move and sprint)
            move, sprint = oreLib.nav.movementDecision(0.96, true, sprint, false, true, 10, true)
            assert(move and sprint)
            move, sprint = oreLib.nav.movementDecision(0.90, true, sprint, false, true, 10, true)
            assert(move and not sprint)
            move, sprint = oreLib.nav.movementDecision(0.80, true, sprint, false, true, 10, true)
            assert(not move and not sprint)
            move, sprint = oreLib.nav.movementDecision(0.99, true, true, false, true, 10, false)
            assert(move and not sprint)
        ''')

    def test_return_trail_skips_unreachable_steps(self) -> None:
        self.run_lua(b'''
            local trail = {
                {x=0,y=0,z=0}, {x=2,y=0,z=0},
                {x=4,y=0,z=0}, {x=6,y=0,z=0}
            }
            local function safe(x,y,z,tx,ty,tz)
                return tx < 6 and math.abs(tz-z) < 1
            end
            local step, cursor = oreLib.nav.findReturnStep(trail, #trail, 7,0,0, safe)
            assert(step and step.x == 4 and cursor == 2)
            step, cursor = oreLib.nav.findReturnStep(trail, cursor, 4.5,0,0, safe)
            assert(step and step.x == 2 and cursor == 1)
            step, cursor = oreLib.nav.findReturnStep(trail, cursor, 2.5,0,0, safe)
            assert(step and step.x == 0 and cursor == 0)
            step = oreLib.nav.findReturnStep(trail, cursor, 0,0,0, safe)
            assert(step == nil)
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

    def test_round_corner_progress_and_safe_fallback(self):
        self.run_lua(b"""
            local route={{x=4,y=0,z=0},{x=4,y=8,z=0},{x=0,y=0,z=0}}
            local function aim(x,blocked,safe)
                return oreLib.nav.patrolAim(route,1,function(i) return i+1 end,
                    x,0,0,7,blocked,1,function(...) return safe end)
            end
            assert(aim(0,{},true).y==3)
            assert(aim(0.5,{},true).y==3.5)
            assert(aim(0,{},false)==route[1])
            assert(aim(0,{[2]=2},true)==route[1])
            route[2].z=4
            assert(aim(0,{},true)==route[1])
        """)

    def test_patrol_can_keep_moving_through_turn_but_not_reverse(self):
        self.run_lua(b"""
            local decide=oreLib.nav.movementDecision
            local moving,sprint=decide(0.55,true,true,false,true,7,true,true,false)
            assert(moving and not sprint)
            assert(not decide(-0.2,true,true,false,true,7,true,true,false))
            assert(not decide(0.55,true,false,true,true,4,true,false,true))
        """)

    def test_ore_sprint_brakes_before_arrival(self):
        self.run_lua(b"""
            local decide=oreLib.nav.movementDecision
            local _,start=decide(1,true,false,true,true,3.8,true,false,true)
            local _,keep=decide(1,true,start,true,true,3,true,false,true)
            local _,brake=decide(1,true,keep,true,true,2.6,true,false,true)
            local _,unsafe=decide(1,true,keep,true,true,4,false,false,true)
            assert(start and keep and not brake and not unsafe)
        """)


if __name__ == '__main__':
    unittest.main()
