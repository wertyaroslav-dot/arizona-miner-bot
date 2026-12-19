"""Simulate server time, reconnection, spawn and arrival without a network."""
from pathlib import Path
import unittest

try:
    from lupa import luajit20, luajit21
except ImportError:
    luajit20 = luajit21 = None

SRC = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
LINK = SRC[SRC.index(b'oreLib.link = {'):SRC.index(b'function oreLib.linkMenu()')]
SETUP = b"""
cfg={adv={reconnect=true,restart_local=false,return_flight=true}}
imgui={ImBool=function(v) return {v=v} end}
tobool=function(x) return x end
function saveCfg() end
function no() return false end
function yes() return true end
MINE_ROUTE={{x=0,y=0,z=0}};processLineOfSight=yes
food={};oreDB={rock={active=true}}
ui={autoroute={v=true},automine={v=true}}
oreLib={playerUnsteady=no,stop={},scan={ok=true,lastOkAt=30},releaseInput=function() released=true end,
 log=no,inMine=function(x,y,z) return x==0 and y==0 and z==0 end}
state=3;host='example.invalid';port=7777; attempts=0; sent=0
function sampGetGamestate() return state end
function sampGetCurrentServerAddress() return host,port end
function sampConnectToServer(h,p) assert(h==host and p==port); attempts=attempts+1 end
function getActiveInterior() return 0 end
function setCharVelocity(a,x,y,z) sent=sent+1;vx,vy,vz=x,y,z end
doesCharExist=yes;sampIsLocalPlayerSpawned=yes
sampIsDialogActive=no;sampIsChatInputActive=no;isPauseMenuActive=no
isCharDead=no;isCharInAnyCar=no
function getCharCoordinates() return arrived and 0 or 100,0,0 end
"""


@unittest.skipIf(luajit20 is None, 'install lupa')
class ReconnectTests(unittest.TestCase):
    def simulate(self, checks):
        for engine in (luajit20, luajit21):
            with self.subTest(engine=engine.__name__):
                lua = engine.LuaRuntime(encoding=None)
                lua.execute(SETUP + LINK + b'local tick,r=oreLib.linkTick,oreLib.link\n' + checks)

    def test_restart_moscow_and_return(self):
        self.simulate(b"""
            tick(7100); tick(7200); assert(attempts==0 and not r.blocked)
            state=0;tick(7201);tick(7379)
            assert(r.blocked and released and not oreLib.scan.ok and not oreDB.rock.active)
            assert(r.state=='restart' and attempts==0)
            tick(7380); assert(attempts==1)
            state=3; sampIsDialogActive=yes; tick(7390); tick(7400); assert(sent==0)
            processLineOfSight=no; sampIsDialogActive=no; tick(7401); tick(7404);tick(7405)
            assert(r.flying and r.blocked)
            oreLib.flightStep(7405)
            assert(sent==1 and vz>0)
            state=0;tick(7411);tick(7900);assert(not r.flying and r.blocked and r.locked and attempts==1)
        """)

    def test_no_forced_disconnect_or_initial_login(self):
        self.simulate(b"""
            state=0;tick(100);tick(500);assert(attempts==0)
            state=3;tick(7100);tick(7210);tick(7500)
            assert(sent==0 and attempts==0 and not r.blocked)
        """)

    def test_retry_limit_and_pause(self):
        self.simulate(b"""
            tick(1);state=0;tick(2);tick(11);assert(attempts==0)
            for i=1,10 do tick(i*150) end
            assert(attempts==6 and r.state=='limit')
            ui.bot_paused=true;tick(1600);state=3;tick(1601);tick(1605)
            assert(sent==0 and ui.bot_paused)
        """)

    def test_different_server(self):
        self.simulate(b"""
            tick(1);state=0;tick(2);state=3;host='other.invalid';tick(10);tick(15)
            assert(sent==0 and ui.bot_paused)
        """)

    def test_manual_return_and_already_at_mine(self):
        self.simulate(b"""
            r.flight.v=false
            tick(1);state=0;tick(2);state=3;tick(10);tick(20)
            assert(r.blocked and sent==0)
            arrived=true;tick(21);assert(not r.blocked)
            r.flight.v=true
            state=0;tick(22);state=3;tick(30);tick(40)
            assert(not r.blocked and sent==0)
        """)

    def test_disabled_stop(self):
        self.simulate(b"""
            tick(1);oreLib.stop.reason='hospital';state=0;tick(2);tick(100)
            assert(attempts==0)
            oreLib.stop.reason=nil; r.enabled.v=false;state=3;tick(110);state=0;tick(120);tick(200)
            assert(attempts==0)
        """)

    def test_require_ground_near_route(self):
        self.simulate(b"""
            arrived=true
            assert(oreLib.arrivedAtMine(0,0,0))
            assert(not oreLib.arrivedAtMine(0,0,6))
            assert(not oreLib.arrivedAtMine(20,0,0))
            processLineOfSight=no
            assert(not oreLib.arrivedAtMine(0,0,0))
        """)

    def test_flight_full_cycle(self):
        self.simulate(b"""
            local x,y,z=600,-800,10
            function getCharCoordinates() return x,y,z end
            function oreLib.inMine(a,b,c) return math.abs(a)<10 and math.abs(b)<10 and math.abs(c)<2 end
            function processLineOfSight(a,b,c,d,e,h) return h<=-1 end
            tick(1);state=0;tick(2);state=3;tick(15);tick(19)
            assert(r.flying)
            local stages={}
            for frame=1,7200 do
                local t=19+frame/60
                oreLib.flightStep(t)
                stages[r.state]=true
                x=x+vx*50/60;y=y+vy*50/60;z=z+vz*50/60
                if not r.flying then tick(t);break end
                assert(r.blocked)
            end
            assert(stages.rise and stages.cruise and stages.land and stages.landed)
            assert(not r.blocked and r.state=='online')
        """)

    def test_no_takeoff_indoors_or_through_roof(self):
        self.simulate(b"""
            tick(1);state=0;tick(2);state=3;tick(15)
            function getActiveInterior() return 1 end
            tick(19);assert(not r.flying and r.state=='interior')
            function getActiveInterior() return 0 end
            tick(20);assert(not r.flying and r.state=='roof' and not r.sent)
            assert(sent==0 and r.blocked)
            processLineOfSight=no;tick(21);assert(r.flying and r.state=='rise')
        """)

    def test_controlled_descent_after_obstruction(self):
        self.simulate(b"""
            processLineOfSight=no
            tick(1);state=0;tick(2);state=3;tick(5);tick(9)
            assert(r.flying)
            processLineOfSight=yes
            oreLib.flightStep(9)
            assert(r.flying.phase=='abort')
            processLineOfSight=no
            oreLib.flightStep(10)
            assert(vz<0 and vx==0 and vy==0)
            processLineOfSight=yes
            oreLib.flightStep(11)
            assert(not r.flying and r.state=='obstacle' and r.blocked)
        """)

    def test_position_jump_stops_flight_without_resending(self):
        self.simulate(b"""
            processLineOfSight=no
            tick(1);state=0;tick(2);state=3;tick(5);tick(9)
            oreLib.flightStep(9)
            arrived=true
            oreLib.flightStep(10)
            assert(r.locked and not r.flight.v and not cfg.adv.return_flight)
            assert(ui.bot_paused and sent==1)
            state=0;tick(20);tick(1000);assert(attempts==0)
        """)

    def test_long_restart_and_normal_limit_after_recovery(self):
        for minute in (10, 20, 45, 120):
            with self.subTest(minutes=minute):
                self.simulate(b"""
                    local up=7200+60*%d
                    tick(7100); state=0; tick(7200)
                    local last
                    for t=7201,up+120 do
                        local before=attempts
                        tick(t)
                        if attempts>before then
                            if not last then assert(t==7380)
                            else assert(t-last==(before<=30 and 60 or 120)) end
                            last=t
                            if t>=up then break end
                        end
                    end
                    assert(last>=up and attempts>6 and r.restart)
                    state=3;arrived=true;tick(last+1);tick(last+4)
                    assert(not r.blocked and not r.restart and r.attempts==0)
                    state=0;tick(20000)
                    for i=1,10 do tick(20000+i*150) end
                    assert(r.attempts==6 and r.state=='limit')
                """ % minute)

    def test_late_disconnect_and_cancellation(self):
        self.simulate(b"""
            tick(7700); state=0;tick(7800)
            for i=1,12 do tick(7800+i*60) end
            assert(r.restart and attempts==12)
            ui.bot_paused=true;tick(8600);tick(9000)
            assert(not r.pending and not r.restart and attempts==12)
        """)

    def test_manual_takeoff_without_reconnect_or_mining(self):
        self.simulate(b"""
            r.enabled.v=false;r.flight.v=false;ui.autoroute.v=false;ui.automine.v=false
            tick(1);assert(oreLib.requestFlight());tick(2)
            assert(r.manual and r.blocked and not r.pending)
            processLineOfSight=no;tick(4);assert(not r.flying)
            tick(5);assert(r.flying and not oreLib.requestFlight())
            oreLib.flightStep(5);assert(sent==1 and vz>0)
            local x,y,z=100,0,0
            function getCharCoordinates() return x,y,z end
            function processLineOfSight(a,b,c,d,e,h) return h<=-1 end
            for frame=1,5400 do
                local t=5+frame/60
                if frame%15==0 then tick(t) end
                oreLib.flightStep(t)
                x=x+vx*50/60;y=y+vy*50/60;z=z+vz*50/60
                if not r.flying then tick(t);break end
            end
            assert(r.notice=='landed' and not r.locked)
            assert(not r.manual and not r.blocked and not r.flying)
            assert(not ui.autoroute.v and not ui.automine.v and not r.flight.v and not r.enabled.v)
        """)

    def test_preflight_guards_and_cancel(self):
        self.simulate(b"""
            r.locked=true;assert(not oreLib.requestFlight());r.locked=false
            ui.bot_paused=true;assert(not oreLib.requestFlight());ui.bot_paused=false
            tick(1);assert(oreLib.requestFlight());sampIsDialogActive=yes;tick(2)
            assert(r.state=='controls')
            sampIsDialogActive=no;tick(4);setCharVelocity=nil;tick(7)
            assert(r.state=='velocity' and not r.flying)
            oreLib.endManual('cancelled');tick(8);assert(not r.blocked and not r.manual)
            arrived=true;assert(oreLib.requestFlight());tick(9);tick(12)
            assert(r.notice=='already' and not r.flying and sent==0)
        """)
