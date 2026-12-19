"""Run the real selector and approach loop against a camera-relative stick model."""
from pathlib import Path
import unittest

try:
    from lupa import luajit20, luajit21
except ImportError:
    luajit20 = luajit21 = None

SOURCE = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()


def controller(source):
    return (source[source.index(b'oreLib.nav = {}'):source.index(b'function oreLib.startNavigation()')]
            + source[source.index(b'        local DETOUR_RADIUS'):source.index(b'        local function stepBackAndReturn')])


SETUP = b"""
abs,ceil,sqrt,mmin,mmax,sfmt=math.abs,math.ceil,math.sqrt,math.min,math.max,string.format
cfg={adv={turn_rate=140}}
ui={autoroute={v=true}}; food={}; MINE_ROUTE={}; routeBanned={}; GRID_CELL=4; BAN_TIME=30
function no() return false end
function yes() return true end
isCharDead,isCharInAnyCar,sampIsChatInputActive,sampIsDialogActive,isPauseMenuActive=no,no,no,no,no
freshOreScan,isOreOccupied,processLineOfSight=yes,no,no
oreLib={link={blocked=false},scan={lastOkAt=1},navStats={selected=0,pathMeters=0,replans=0},recovery={untilAt=0},
    log=function() end, groundCorridor=yes, cameraStepSafe=yes, playerUnsteady=no, noteEdge=no}
function getDist(x,y,z,a,b,c) return sqrt((x-a)^2+(y-b)^2+(z-c)^2) end
function getAllChars() return {} end
function forEachOreNear(x,y,r,fn) for k,d in pairs(oreDB) do fn(k,d) end end
function getCharCoordinates() return px,py,0 end
function getCharVelocity() return 0,0 end
function oreLib.cameraDirection() return math.cos(yaw),math.sin(yaw) end
function oreLib.cameraHeading(x,y) return math.deg(math.atan2(y,x)) end
function setCameraPositionUnfixed(_,angle) yaw=angle+math.pi/2 end
function setGameKeyState(k,v) keys[k]=v end
function osclock() return 1+frame/fps end
function reset(angle,rate,distance)
    keys={[0]=0,[1]=0}; frame=0; fps=rate; yaw=0; px=0; py=0; first=nil
    oreDB={rock={active=true,x=distance*math.cos(angle),y=distance*math.sin(angle),z=0}}
end
function wait(ms)
    assert(ms==0 and frame<fps*5)
    local ax,ay=oreLib.cameraDirection()
    local side,forward=keys[0]/128,math.min(1,-keys[1]/128)
    local step=(keys[16]==1 and 7 or 4)/fps
    if not first and (forward~=0 or side~=0) then first=frame end
    px=px+(ax*forward+ay*side)*step
    py=py+(ay*forward-ax*side)*step
    frame=frame+1
end
reset(0,60,8)
"""


@unittest.skipIf(luajit20 is None, 'install lupa to test Lua steering')
class SteeringTests(unittest.TestCase):
    def simulate(self, checks):
        for engine in (luajit20, luajit21):
            with self.subTest(engine=engine.__name__):
                engine.LuaRuntime(encoding=None).execute(SETUP + controller(SOURCE) + checks)

    def test_all_bearings_start_on_first_frame_and_arrive(self):
        self.simulate(b"""
            oreLib.nav.planOre=function() error('redundant planner') end
            for _,rate in ipairs({30,60,120}) do
                for _,d in ipairs({1.2,4,8,11.9}) do
                    for a=0,345,15 do
                        reset(math.rad(a),rate,d)
                        curAngle,lastCamT=0,1
                        assert(nearbyReadyOreKey(0,0,0)=='rock')
                        assert(walkToOre('rock'))
                        assert(first==0 and keys[0]==0 and keys[1]==0 and keys[16]==0)
                        assert(getDist(px,py,0,oreDB.rock.x,oreDB.rock.y,0)<=1)
                    end
                end
            end
        """)

    def test_new_wall_or_missing_ground_prevents_step(self):
        self.simulate(b"""
            reset(math.pi/2,60,5)
            assert(nearbyReadyOreKey(0,0,0)=='rock')
            oreLib.groundCorridor=no
            assert(not walkToOre('rock'))
            assert(first==nil and keys[0]==0 and keys[1]==0)
            oreLib.groundCorridor=yes
            routeBanned={}
            assert(nearbyReadyOreKey(0,0,0)=='rock')
            processLineOfSight=yes
            assert(not walkToOre('rock'))
            assert(first==nil and keys[0]==0 and keys[1]==0)
        """)

    def test_leave_waypoint_when_direct_lane_opens(self):
        self.simulate(b"""
            reset(math.pi,60,6)
            assert(runToCoord(9,0,0,2.4,true,'rock',true)=='direct')
            assert(frame==0)
        """)

    def test_nearest_first_limits_raycast_work(self):
        self.simulate(b"""
            local checks=0
            local candidates={}
            for i=10,1,-1 do candidates[#candidates+1]={key=i,ore={x=i,y=0,z=0,active=true}} end
            local k=oreLib.nav.pickCloseOre(candidates,0,0,0,12,1,{},no,
                function(...) checks=checks+1; return checks>1 end)
            assert(k==2 and checks==2)
        """)
