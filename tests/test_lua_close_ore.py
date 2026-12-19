"""Exercise the normal target selector and approach loop with a nearby spawn."""
import unittest
from pathlib import Path


class CloseOreTests(unittest.TestCase):
    def test_spawn_bypasses_cached_failure_and_interrupts_waypoint(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        planner = source[source.index(b'oreLib.nav = {}'):source.index(b'function oreLib.startNavigation()')]
        selector = source[source.index(b'        local lastFullSearch ='):source.index(b'        local function nearestRouteIdx(')]
        approach = source[source.index(b'        local function runToCoord('):source.index(b'        local function returnToRoute(')]
        setup = b'''
            oreLib = {log=function() end}
            ceil,abs,sqrt = math.ceil,math.abs,math.sqrt
            GRID_CELL=4
            routeBanned={blocked=999}
            oreDB={far={x=100,y=0,z=0,active=true},
                   near={x=2,y=0,z=0,active=true},
                   blocked={x=1,y=0,z=0,active=true},
                   upper={x=0.5,y=0,z=5,active=true}}
            orePlanCache={near={result=false,at=1}}
            function freshOreScan() return true end
            function osclock() return 1 end
            function getDist(x,y,z,a,b,c) return math.sqrt((x-a)^2+(y-b)^2+(z-c)^2) end
            function forEachOreNear(x,y,r,fn)
                for key,ore in pairs(oreDB) do fn(key,ore) end
            end
            function getAllChars() return {} end
            function isOreOccupied() return false end
            function laneClear() return true end
            function canNavigate() return true end
            function getCharCoordinates() return 0,0,0 end
            function rememberStep() end
            function stopMoving() stopped=true end
            MINE_ROUTE={}
        '''
        checks = b'''
            assert(nearbyReadyOreKey(0,0,0) == 'near')
            assert(closeReadyOreKey(0,0,0,5,'near') == nil)
            local result=runToCoord(3,0,0,2.4,true,'far',true)
            assert(result=='retarget' and stopped)
            oreDB.near.active=false
            assert(closeReadyOreKey(0,0,0,5) == nil)
        '''
        for engine in (luajit20,luajit21):
            with self.subTest(engine=engine.__name__):
                lua=engine.LuaRuntime(encoding=None)
                lua.execute(setup+planner+selector+approach+checks)
