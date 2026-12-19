"""Regression: cache HUD satiety before AutoEat is enabled."""
import unittest
from pathlib import Path

class FoodTests(unittest.TestCase):
    def test_malformed_packet_restores_offset(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest('lupa unavailable')
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        packet = source[source.index(b'function onReceivePacket('):source.index(b'function food.tick(')]
        for engine in (luajit20, luajit21):
            lua=engine.LuaRuntime(encoding=None)
            lua.execute(b"""
                food={enabled={v=true}}
                function print() end
                offset=13
                function raknetBitStreamGetReadOffset() return offset end
                function raknetBitStreamSetReadOffset(_,v) offset=v end
                function raknetBitStreamGetNumberOfUnreadBits() return 1000 end
                function raknetBitStreamIgnoreBits() end
                function raknetBitStreamReadInt8() return 17 end
                function raknetBitStreamReadInt32() return 20 end
                function raknetBitStreamReadString() error('bad packet') end
            """+packet+b"""
                onReceivePacket(220,0)
                assert(offset==13 and food.packetUnavailable)
            """)

    def test_enable_uses_previous_hud_update(self):
        try:
            from lupa import luajit20, luajit21
        except ImportError:
            self.skipTest("lupa unavailable")
        source = (Path(__file__).parents[1] / 'lua/az_miner.lua').read_bytes()
        section = source[source.index(b'local food = {'):source.index(b'oreLib.link = {')]
        for engine in (luajit20, luajit21):
            lua = engine.LuaRuntime(encoding=None)
            lua.execute(b"""
                function wrap(v) return {v=v} end
                imBool,imInt=wrap,wrap
                mmin,mmax=math.min,math.max
                tobool=function(v) return v==true end
                u8=function(v) return v end
                cfg={auto={}}
                ui={window={v=false}}
                oreLib={stop={}, log=function() end}
                time=0
                osclock=function() return time end
                function sampGetGamestate() return 3 end
                function isCharDead() return false end
                function isCharPlayingAnim() return false end
                function sampIsChatInputActive() return false end
                function sampIsDialogActive() return false end
                function isPauseMenuActive() return false end
                function sampSendChat(command) sent=command end
                offset=0
                function raknetBitStreamGetReadOffset() return offset end
                function raknetBitStreamSetReadOffset(_,v) offset=v end
                function raknetBitStreamGetNumberOfUnreadBits() return 1000 end
                function raknetBitStreamIgnoreBits() end
                function raknetBitStreamReadInt8() return 17 end
                function raknetBitStreamReadInt32() return #message end
                function raknetBitStreamReadString() return message end
                message="123 event.arizonahud.playerSatiety', `[1]`"
            """)
            lua.execute(section+b"""
                onReceivePacket(220,0)
                assert(food.value==1 and offset==0)
                food.tick()
                assert(food.value==1 and sent==nil)
                food.enabled.v=true
                time=200
                food.tick()
                assert(sent=='/cheeps')
                sent=nil
                food.method.v=3
                time=230
                food.tick()
                assert(sent==nil)
                time=261
                food.tick()
                assert(sent=='/jmeat')
                sent=nil
                message="event.arizonahud.playerSatiety', `[80]`"
                onReceivePacket(220,0)
                time=322
                food.tick()
                assert(sent==nil and food.value==80)
            """)
