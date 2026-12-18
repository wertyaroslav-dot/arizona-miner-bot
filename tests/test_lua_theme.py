"""Reproduce the strict style-field behavior of old MoonImGui."""
import unittest
from pathlib import Path

class ThemeTests(unittest.TestCase):
    def test_theme_handles_old_and_new_style_fields(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest("lupa unavailable")
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        theme = source[source.index(b'local function applyTheme()'):source.index(b'local function uiToggle(')]
        for engine in (luajit20, luajit21):
            for old in (True, False):
                with self.subTest(engine=engine.__name__, old=old):
                    lua = engine.LuaRuntime(encoding=None)
                    lua.execute(b"""
                        values = {}
                        oldStyle = false
                        imgui = {Col={}, ImVec2=function(x,y) return {x,y} end,
                            ImVec4=function(r,g,b,a) return {r,g,b,a} end}
                        local style = setmetatable({Colors={}}, {
                            __newindex=function(_,key,value)
                                if oldStyle and (key=='ChildRounding' or key=='PopupRounding'
                                    or key=='WindowBorderSize' or key=='FrameBorderSize') then
                                    error('bad style field '..key)
                                end
                                values[key]=value
                            end})
                        imgui.GetStyle=function() return style end
                    """)
                    lua.globals().oldStyle = old
                    lua.execute(theme + b'\napplyTheme()')
                    field = b'ChildWindowRounding' if old else b'ChildRounding'
                    self.assertEqual(lua.globals()[b'values'][field], 10)
                    self.assertEqual(lua.globals()[b'values'][b'WindowRounding'], 12)
