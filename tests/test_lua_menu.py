"""Exercise the actual /miner frame callback with MoonLoader and ImGui stubs."""
import unittest
from pathlib import Path

try:
    from lupa import luajit20, luajit21
except ImportError:
    luajit20 = luajit21 = None

setup = b"""
function script_name() end
function script_authors() end
function script_version() end
function getWorkingDirectory() return 'dummy' end
function renderCreateFont() return 1 end
function isSampAvailable() return true end
function wait() error('render started') end
function getDistanceBetweenCoords3d(x,y,z,a,b,c) return math.sqrt((x-a)^2+(y-b)^2+(z-c)^2) end
io.open = function() return nil end
commands, workers, messages = {}, {}, {}
function sampRegisterChatCommand(name, cb) commands[name] = cb end
function sampAddChatMessage() end
function print(message) messages[#messages+1] = message end
lua_thread = {create = function(task) workers[#workers+1] = task end}
local transcode = setmetatable({decode = function(_,v) return v end}, {__call=function(_,v) return v end})
package.preload.encoding = function() return {UTF8=transcode, CP1251=transcode} end
package.preload.inicfg = function() return {load=function(defaults) return defaults end,save=function() end} end
package.preload['lib.samp.events'] = function() return {} end
package.preload.memory = function() return {} end
package.preload.imgui = function()
    local function wrap(v) return {v=v} end
    return {ImBool=wrap,ImInt=wrap,ImFloat=wrap,ImBuffer=wrap,ImVec2=function() return {} end,
            ImVec4=function() return {} end}
end
"""

frames = b"""
local ok, failure = pcall(main)
assert(not ok and failure:find("render started",1,true), failure)
local im = require 'imgui'
local width, click, colors, vars, children, items = 810,nil,0,0,0,0
local style = setmetatable({Colors={}}, {__newindex=function(_,k,v)
    if k=='ChildRounding' then error('legacy') end
end})
im.GetStyle=function() return style end
im.Col=setmetatable({},{__index=function(_,k)
    if k=='Separator' or k=='Tab' then error('legacy') end
    return k
end})
im.Cond={FirstUseEver=1}; im.WindowFlags={NoCollapse=1}
im.StyleVar={FrameRounding=1,ItemSpacing=2}
im.GetWindowWidth=function() return width end
im.PushStyleColor=function(k) assert(k); colors=colors+1 end
im.PopStyleColor=function(n) colors=colors-(n or 1) end
im.PushStyleVar=function(k) assert(k); vars=vars+1 end
im.PopStyleVar=function(n) vars=vars-(n or 1) end
im.PushItemWidth=function() items=items+1 end
im.PopItemWidth=function() items=items-1 end
im.BeginChild=function() children=children+1; return true end
im.EndChild=function() children=children-1 end
im.Button=function(name)
    if click and name:find(click,1,true) then click=nil; return true end
    return false
end
im.Begin=function() return true end
for k in ('End SetNextWindowSize SetNextWindowPos Text TextWrapped TextColored TextDisabled Separator Spacing SameLine SliderInt SliderFloat InputText InputInt ProgressBar'):gmatch('%S+') do
    im[k]=function() return false end
end
function setGameKeyState() end
function setVirtualKeyDown() end
local function draw(id)
    click=id
    im.OnDrawFrame()
    assert(not click,id)
    assert(colors==0 and vars==0 and children==0 and items==0)
end
commands.miner()
for _,w in ipairs({810,600,440,340}) do
    width=w
    for i=1,8 do draw('##tab'..i) end
end
width=810
im.BeginChild=nil; im.EndChild=nil
draw('##tab3')
draw('##flyNow')
draw('##cancelFlight')
draw('##power')
draw('##session')
draw('##session')
draw('##power')
commands.miner()
assert(not im.ShowCursor)
"""


@unittest.skipIf(luajit20 is None, 'install lupa to test Lua menu')
class MenuTests(unittest.TestCase):
    def test_draw_tabs_resize_start_pause_and_stop(self):
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        for engine in (luajit20, luajit21):
            with self.subTest(engine=engine.__name__):
                lua = engine.LuaRuntime(encoding=None)
                lua.execute(setup)
                lua.execute(source, name=b'az_miner.lua')
                lua.execute(frames)
