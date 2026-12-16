-- Compatibility shim: old MoonImGui-style API (require 'imgui') on top of mimgui 1.7.x.
-- Used by az_miner.lua. Provides ImBool/ImInt/ImFloat/ImBuffer wrappers with .v,
-- imgui.Process / imgui.OnDrawFrame emulation and unwraps old-style variables in widgets.
local real = require 'mimgui'
local new = real.new

local M = {}
local drawFn, frame = nil, nil
local process = false

local function unwrap(v)
    if type(v) == 'table' and v.__cdata ~= nil then return v.__cdata end
    return v
end

local WRAP_MT = {
    __index = function(self, k)
        if k == 'v' then return self.__cdata[0] end
    end,
    __newindex = function(self, k, val)
        if k == 'v' then self.__cdata[0] = val end
    end,
}

local function wrap(cd)
    return setmetatable({__cdata = cd}, WRAP_MT)
end

local function num(v, default)
    local n = tonumber(v)
    if n == nil then return default end
    return n
end

M.ImBool = function(v)
    local b = (v == true or v == 1 or v == '1' or v == 'true')
    return wrap(new.bool(b))
end
M.ImInt = function(v) return wrap(new.int(num(v, 0))) end
M.ImFloat = function(v) return wrap(new.float(num(v, 0.0))) end
M.ImVec2 = real.ImVec2 or real.new.ImVec2
M.ImVec4 = real.ImVec4 or real.new.ImVec4

function M.PushStyleVar(idx, val)
    if type(val) == 'number' then
        return real.PushStyleVarFloat(idx, val)
    end
    return real.PushStyleVarVec2(idx, val)
end

function M.ImBuffer(size)
    local n = num(size, 256)
    local cd = new.char[n]()
    return setmetatable({__cdata = cd, __size = n, __buffer = true}, {
        __index = function(self, k)
            if k == 'v' then return self.__cdata end
        end,
    })
end

-- widgets that take old-style wrapper objects
function M.Checkbox(label, v)
    return real.Checkbox(label, unwrap(v))
end

function M.SliderFloat(label, v, vmin, vmax, fmt, power)
    return real.SliderFloat(label, unwrap(v), vmin, vmax, fmt, power)
end

function M.SliderInt(label, v, vmin, vmax, fmt)
    return real.SliderInt(label, unwrap(v), vmin, vmax, fmt)
end

function M.InputInt(label, v, step, step_fast, flags)
    return real.InputInt(label, unwrap(v), step, step_fast, flags)
end

function M.InputText(label, buf, ...)
    local cd = unwrap(buf)
    local size = nil
    if type(buf) == 'table' then size = buf.__size end
    return real.InputText(label, cd, size, ...)
end

function M.Begin(name, p_open, flags)
    return real.Begin(name, unwrap(p_open), flags)
end

local function ensureFrame()
    if frame ~= nil then return end
    frame = real.OnFrame(
        function() return process == true and drawFn ~= nil end,
        function()
            if drawFn ~= nil then drawFn() end
        end)
    frame.HideCursor = false
end

setmetatable(M, {
    __index = function(_, k)
        if k == 'Process' then return process end
        if k == 'ShowCursor' then return nil end
        return real[k]
    end,
    __newindex = function(t, k, v)
        if k == 'OnDrawFrame' then
            drawFn = v
        elseif k == 'Process' then
            process = v and true or false
            if process then ensureFrame() end
        elseif k == 'ShowCursor' then
            -- mimgui shows cursor automatically while the menu frame is active
        else
            rawset(t, k, v)
        end
    end,
})

return M
