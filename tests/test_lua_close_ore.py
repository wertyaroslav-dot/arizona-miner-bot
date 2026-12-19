"""Exercise the normal target selector and approach loop with a nearby spawn."""
import unittest
from pathlib import Path


class CloseOreTests(unittest.TestCase):
    def test_ore_probe_stops_before_rock_but_route_checks_full_length(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        lane = source[source.index(b'        local function laneClear('):source.index(b'        local lastFullSearch')]
        for engine in (luajit20, luajit21):
            lua = engine.LuaRuntime(encoding=None)
            lua.execute(b"""
                abs,sqrt,mmax=math.abs,math.sqrt,math.max
                oreLib={groundCorridor=function(x,y,z,dx,dy,d) return d<=3.1 end}
                function rayClearAhead(x,y,z,dx,dy,d) return d<=3.1 end
            """+lane+b"""
                assert(laneClear(0,0,0,4,0,0,false,true))
                assert(not laneClear(0,0,0,4,0,0,true,false))
                assert(not laneClear(0,0,0,4,0,0,false,false))
                assert(not laneClear(0,0,0,4,0,3,false,true))
            """)

    def test_live_position_moves_spatial_index_across_grid_cells(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        index = source[source.index(b'local GRID_CELL ='):source.index(b'-- Plan a visit using distance')]
        for engine in (luajit20, luajit21):
            lua = engine.LuaRuntime(encoding=None)
            lua.execute(b"""
                floor,ceil=math.floor,math.ceil
                oreDB={};oreCount=0;dbSavePending=false
                sfmt=string.format
                function getDist(x,y,z,a,b,c) return math.sqrt((x-a)^2+(y-b)^2+(z-c)^2) end
            """+index+b"""
                assert(oreInsert('ore',{x=3.9,y=0,z=0}))
                oreSetPosition('ore',oreDB.ore,4.2,0,0)
                local seen=0
                forEachOreNear(4.2,0,0,function(k,d) assert(k=='ore' and d.x==4.2);seen=seen+1 end)
                assert(seen==1)
                assert(oreGrid[0][0].ore==nil)
            """)

    def test_passerby_does_not_block_nearby_ore(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        occupied = source[source.index(b'local function isOreOccupied('):source.index(b'local routeNameBuf')]
        for engine in (luajit20, luajit21):
            lua=engine.LuaRuntime(encoding=None)
            lua.execute(b"""
                PLAYER_PED=1
                function getAllChars() return {1,2} end
                function doesCharExist() return true end
                function getCharCoordinates() return otherX,0,0 end
                function getDist(x,y,z,a,b,c) return math.sqrt((x-a)^2+(y-b)^2+(z-c)^2) end
            """+occupied+b"""
                otherX=4; assert(not isOreOccupied(0,0,0))
                otherX=1; assert(isOreOccupied(0,0,0))
            """)

    def test_arrival_checks_path_and_does_not_wait_for_camera(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        approach = source[source.index(b'        local function runToCoord('):source.index(b'        local function returnToRoute(')]
        for engine in (luajit20, luajit21):
            lua = engine.LuaRuntime(encoding=None)
            lua.execute(b"""
                abs,sqrt,mmax=math.abs,math.sqrt,math.max
                oreLib={scan={}}
                oreDB={ore={x=1.8,y=0,z=0,active=true}}
                function osclock() return 1 end
                function canNavigate() return true end
                function getCharCoordinates() return 0,0,0 end
                function rememberStep() end
                function freshOreScan() return true end
                function isOreOccupied() return false end
                function stopMoving() stopped=true end
                function faceDirection() error("unnecessary camera wait") end
                function rayClearAhead(x,y,z,dx,dy,d) return d<=1.4 end
            """+approach+b"""
                assert(runToCoord(1.8,0,0,1.8,false,'ore',false)=='arrived')
                assert(stopped)
            """)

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
            oreLib = {scan={},log=function() end}
            ceil,abs,sqrt = math.ceil,math.abs,math.sqrt
            GRID_CELL=4; sfmt=string.format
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

    def run_recovery(self, checks):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest("lupa unavailable")
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        code = source[source.index(b'        local function runToCoord('):source.index(b'        local function walkToOre(')]
        setup = b"""
            abs,sqrt,mmax=math.abs,math.sqrt,math.max
            oreLib={scan={},recovery={},navStats={},nav={},log=function() end}
            trail={}; navBlocked={}; navBlockedVersion=0
            MINE_ROUTE={{x=9,y=0,z=0}}
            oreDB={ore={x=0.1,y=0,z=0,active=true}}
            tick=0
            function osclock() return tick/1000 end
            function wait(ms) tick=tick+math.max(ms,50); assert(tick<=2100) end
            function getCharCoordinates() return 0,0,0 end
            function rememberStep() end
            function canNavigate() return true end
            function freshOreScan() return true end
            function isOreOccupied() return false end
            function stopMoving() stopped=true end
            function laneClear() return false end
            function nearestRouteIdx() return anchor end
            function oreLib.nav.findReturnStep() return step,0 end
            function closeReadyOreKey(x,y,z,r)
                assert(r==12)
                if tick>=spawn then return 'ore' end
            end
            function chooseHeading() return 1,0 end
            function steerAndMove() return 'moving' end
        """
        for engine in (luajit20, luajit21):
            with self.subTest(engine=engine.__name__):
                engine.LuaRuntime(encoding=None).execute(setup+code+checks)

    def test_return_interrupted_without_blocking_waypoint(self):
        self.run_recovery(b"""
            anchor=1; spawn=100
            recoverPatrol()
            assert(tick==150 and stopped and not recoveringRoute)
            assert(not oreLib.recovery.active and not next(navBlocked))
        """)

    def test_trail_return_interrupted(self):
        self.run_recovery(b"""
            step=MINE_ROUTE[1]; spawn=100
            recoverPatrol()
            assert(tick==150 and stopped and not oreLib.recovery.active)
        """)

    def test_retry_sleep_wakes_on_spawn_and_keeps_backoff_otherwise(self):
        self.run_recovery(b"""
            spawn=300; recoverPatrol(); assert(tick==375)
            tick=0; spawn=math.huge; recoverPatrol(); assert(tick==2000)
        """)

    def test_live_position_only_replaces_final_goal(self):
        self.run_recovery(b"""
            assert(runToCoord(9,0,0,1,false,'ore')=='arrived')
            assert(tick==0)
            function steerAndMove() return 'blocked' end
            assert(runToCoord(9,0,0,1,false,'ore',true)=='stuck')
        """)
