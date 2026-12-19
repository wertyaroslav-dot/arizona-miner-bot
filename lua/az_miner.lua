script_name('Arizona Miner')
script_authors('ownedflow / adapted for python-bot project')
script_version('3.4.4-lua')
local imgui    = require 'imgui'
local encoding = require 'encoding'
local inicfg   = require 'inicfg'
local hook     = require 'lib.samp.events'
local memory   = require 'memory'
local ffi      = require 'ffi'
encoding.default = 'CP1251'
local u8  = encoding.UTF8
local cp1 = encoding.CP1251
-- Localized hot functions (faster lookups inside per-frame loops)
local floor, ceil = math.floor, math.ceil
local sin, sqrt, abs, pi = math.sin, math.sqrt, math.abs, math.pi
local mmin, mmax = math.min, math.max
local band, bor, lshift, rshift = bit.band, bit.bor, bit.lshift, bit.rshift
local getDist = getDistanceBetweenCoords3d
local sfmt = string.format
local osclock, ostime = os.clock, os.time
-- FFI and Memory
ffi.cdef[[
    typedef struct { float x, y, z; } RwV3d;
    typedef struct { RwV3d pos; float heading; } CSimpleTransform;
    typedef struct { uint32_t vtable; CSimpleTransform placement; void* matrix; } CPlaceable;
    typedef struct { uint32_t vtable; CSimpleTransform placement; void* pMatrix; void* pRwObject; uint32_t flags1; uint16_t nRandomSeed; uint16_t nModelIndex; void* pReferences; void* pStreamingLink; int16_t nScanCode; int8_t nIplIndex; uint8_t nAreaCode; int32_t nLodIndex; uint8_t nNumLodChildren; uint8_t nNumLodChildrenRendered; uint8_t nTypeStatus; uint8_t _pad; } CEntityMin;
    typedef union { struct { uint8_t nId : 7; uint8_t bEmpty : 1; }; uint8_t nValue; } tPoolObjectFlags;
    typedef struct { uintptr_t pObjects; tPoolObjectFlags* byteMap; int32_t nSize; int32_t nFirstFree; uint8_t bOwnsAllocations; uint8_t field_11; } CPool;
    typedef struct { RwV3d right; uint32_t flags1; RwV3d up; uint32_t flags2; RwV3d at; uint32_t flags3; RwV3d pos; uint32_t flags4; } CMatrixGTA;
]]
local function getObjectPool()
    local ptr = memory.getuint32(0xB7449C)
    if ptr == 0 then return nil end
    return ffi.cast('CPool*', ptr)
end
local function getObjectPosition(entityPtr)
    local ent = ffi.cast('CEntityMin*', entityPtr)
    if ent.pMatrix ~= nil then
        local mat = ffi.cast('CMatrixGTA*', ent.pMatrix)
        return mat.pos.x, mat.pos.y, mat.pos.z
    else
        return ent.placement.pos.x, ent.placement.pos.y, ent.placement.pos.z
    end
end
-- Constants
local ORE_MODEL = 3930
local DB_FILE = getWorkingDirectory() .. '\\config\\miner_db.dat'
local oreTextures = {
    ['cs_rockdetail2'] = 1,
    ['ab_flakeywall']  = 2,
    ['metalic128']     = 3,
    ['Strip_Gold']     = 4,
    ['gold128']        = 5,
}
local oreTypeTag = {
    [1] = u8'Камень',
    [2] = u8'Бронза',
    [3] = u8'Серебро',
    [4] = u8'Золото',
    [5] = u8'Металл'
}
local oreTypeColor = {
    [0] = 0xFFAAAAAA,
    [1] = 0xFFDDDDDD,
    [2] = 0xFF8899AA,
    [3] = 0xFF42F4DF,
    [4] = 0xFFFF7722,
    [5] = 0xFFFFDD00,
}
-- Config
local cfgDefault = {
    main = {
        cjrun = false,
        infrun = false,
        antifail = false,
        automine = false,
        fastwalk = false,
        walkspeed = 1.5,
        spawn_time = 380,
        esp_basic = true,
        render_lines = true,
        stats = false,
        hospital = true,
        hospital_radius = 12
    },
    adv = {
        esp_smart = false,
        autoroute = false,
        reconnect = true,
        restart_local = false,
        return_flight = false,
        forecast_patrol = true,
        turn_rate = 140,
        autohop = false,
        noafk = false,
        alt_gap = 0.6,
        hud_x = 100,
        hud_y = 650
    },
    price = {
        stone  = 0,
        bronze = 0,
        silver = 0,
        gold   = 0,
        metal  = 0
    },
    ores = {
        models = '3930',
        autolearn = true
    },
    routes = {
        list   = '',
        active = ''
    },
    auto = {
        eat_enabled = false, eat_method = 1, lunch_key = 0, eat_threshold = 30,
        auto_respond = false,
        auto_respond_text = '',
        auto_respond_delay = 3
    }
}
local cfg = inicfg.load(cfgDefault, 'miner_v2')
-- Older INIs may lack an entire section. Fill defaults before any UI or ore lookup.
if type(cfg) ~= 'table' then cfg = {} end
for section, defaults in pairs(cfgDefault) do
    if type(cfg[section]) ~= 'table' then cfg[section] = {} end
    for key, value in pairs(defaults) do
        if cfg[section][key] == nil then cfg[section][key] = value end
    end
end
-- inicfg can coerce values to numbers; force route fields to be strings (keep numeric names)
if type(cfg.routes) ~= 'table' then cfg.routes = { list = '', active = '' } end
cfg.routes.list   = (cfg.routes.list   ~= nil) and tostring(cfg.routes.list)   or ''
cfg.routes.active = (cfg.routes.active ~= nil) and tostring(cfg.routes.active) or ''
local function saveCfg() inicfg.save(cfg, 'miner_v2') end
local function tobool(v) return v == true or v == 1 or v == '1' or v == 'true' end
-- ===== Ore models: configurable list + auto-learn =====
local oreModelList = {}
local oreModelSet = {}
local function parseOreModels(s)
    oreModelList = {}; oreModelSet = {}
    for num in tostring(s or '3930'):gmatch('%d+') do
        local m = tonumber(num)
        if m and m ~= 19300 and not oreModelSet[m] then oreModelList[#oreModelList + 1] = m; oreModelSet[m] = true end
    end
    if #oreModelList == 0 then oreModelList = {3930}; oreModelSet[3930] = true end
end
parseOreModels(cfg.ores.models)
local oreLib = {
    isOre = function(m) return oreModelSet[m] == true end,
    add = function(m)
        if not m or m <= 0 or oreModelSet[m] then return false end
        oreModelList[#oreModelList + 1] = m; oreModelSet[m] = true
        cfg.ores.models = table.concat(oreModelList, ','); saveCfg()
        return true
    end,
    str = function() return table.concat(oreModelList, ',') end,
    learnEnabled = function() return tobool(cfg.ores.autolearn) end,
    -- Общие правила состояния точки (HUD, ESP и API используют одну и ту же функцию).
    -- 'active' — руда есть сейчас; 'mined' — добыта нами, таймер подтверждён (eta>0);
    -- 'expired' — таймер истёк (пора проверять); 'empty' — пустая/неизвестная точка без подтверждённого таймера.
    SOON_WINDOW = 180,
    spotState = function(d, nowS, spawnT)
        if d.active == true then return 'active', 0 end
        if d.timer == true and d.ct and d.ct > 0 then
            local eta = (d.ct + spawnT) - nowS
            if eta > 0 then return 'mined', eta end
            return 'expired', eta
        end
        return 'empty', 0
    end,
    scan = { ok = true, error = nil, lastOkAt = 0 },
    forecastToggle = imgui.ImBool(tobool(cfg.adv.forecast_patrol)),
    stop = { reason = nil, at = 0, detail = nil },
    recovery = { untilAt = 0, active = false },
    lastDigAttempt = -math.huge,
    patrol = { mode = 'idle' },
    navStats = {mode = 'idle', plans = 0, selected = 0, replans = 0, blocked = 0, pathMeters = 0},
    summary = { ready = 0, soon = 0, mined = 0, total = 0 },
}
-- Батчевый лог: строки копятся в памяти и пишутся одним разом (раньше был open/append/close
-- на каждое сообщение чата — при спаме Arizona это давало микро-фризы в главном потоке игры).
-- Объявляем после таблицы: внутри литерала local oreLib ещё не виден функциям.
oreLib.logBuf = {}
oreLib.log = function(msg)
    local buf = oreLib.logBuf
    buf[#buf + 1] = os.date('%H:%M:%S ') .. tostring(msg)
    if #buf >= 40 then oreLib.flushLog() end
end
oreLib.flushLog = function()
    local buf = oreLib.logBuf
    if #buf == 0 then return end
    local data = table.concat(buf, '\n') .. '\n'
    oreLib.logBuf = {}
    pcall(function()
        local f = io.open(getWorkingDirectory() .. '\\config\\ai_log.txt', 'a')
        if f then f:write(data); f:close() end
    end)
end
-- Ensure auto section exists
if type(cfg.auto) ~= 'table' then cfg.auto = { auto_respond = false, auto_respond_text = '', auto_respond_delay = 3 } end
-- Ensure ores section exists
if type(cfg.ores) ~= 'table' then cfg.ores = {} end
cfg.ores.models = (cfg.ores.models ~= nil) and tostring(cfg.ores.models) or '3930'
if cfg.ores.autolearn == nil then cfg.ores.autolearn = true end
if tonumber(cfg.adv.turn_rate) == nil then cfg.adv.turn_rate = 140 end
if cfg.adv.autohop == nil then cfg.adv.autohop = false end
if cfg.adv.noafk == nil then cfg.adv.noafk = false end
if tonumber(cfg.adv.alt_gap) == nil then cfg.adv.alt_gap = 0.6 end
if cfg.main.hospital == nil then cfg.main.hospital = true end
if tonumber(cfg.main.hospital_radius) == nil then cfg.main.hospital_radius = 12 end
-- ImGui vars
local imBool = imgui.ImBool
local imInt  = imgui.ImInt
local ui = {
    window      = imBool(false),
    cjrun       = imBool(tobool(cfg.main.cjrun)),
    infrun      = imBool(tobool(cfg.main.infrun)),
    antifail    = imBool(tobool(cfg.main.antifail)),
    automine    = imBool(tobool(cfg.main.automine)),
    fastwalk    = imBool(tobool(cfg.main.fastwalk)),
    walkspeed   = imgui.ImFloat(cfg.main.walkspeed),
    autohop     = imBool(tobool(cfg.adv.autohop)),
    noafk       = imBool(tobool(cfg.adv.noafk)),
    alt_gap     = imgui.ImFloat(tonumber(cfg.adv.alt_gap) or 0.6),
    spawn_time  = imInt(cfg.main.spawn_time),
    esp_basic   = imBool(tobool(cfg.main.esp_basic)),
    render_lines= imBool(tobool(cfg.main.render_lines)),
    stats       = imBool(tobool(cfg.main.stats)),
    esp_smart   = imBool(tobool(cfg.adv.esp_smart)),
    autoroute   = imBool(tobool(cfg.adv.autoroute)),
    p_stone     = imInt(cfg.price.stone),
    p_bronze    = imInt(cfg.price.bronze),
    p_silver    = imInt(cfg.price.silver),
    p_gold      = imInt(cfg.price.gold),
    p_metal     = imInt(cfg.price.metal),
    auto_respond = imBool(tobool(cfg.auto.auto_respond)),
    auto_respond_text = imgui.ImBuffer(256),
    auto_respond_delay = imInt(cfg.auto.auto_respond_delay or 3)
}
ui.bot_paused = false
-- ===== Hospital guard: выключение бота при попадании в больницу (в oreLib.hosp — не тратим upvalues) =====
do
    local H = {}
    local file = getWorkingDirectory() .. '\\config\\miner_hospital.dat'
    H.points = {}
    function H.load()
        H.points = {}
        local f = io.open(file, 'r')
        if not f then return end
        for line in f:lines() do
            local x, y, z = line:match('([%d%.%-]+)|([%d%.%-]+)|([%d%.%-]+)')
            if x then H.points[#H.points + 1] = { x = tonumber(x), y = tonumber(y), z = tonumber(z) } end
        end
        f:close()
    end
    function H.save()
        local f = io.open(file, 'w')
        if not f then return end
        for i = 1, #H.points do
            local pt = H.points[i]
            f:write(string.format('%.3f|%.3f|%.3f\n', pt.x, pt.y, pt.z))
        end
        f:close()
    end
    function H.add(x, y, z)
        for i = 1, #H.points do
            local pt = H.points[i]
            if getDist(x, y, z, pt.x, pt.y, pt.z) < 8.0 then return false end
        end
        H.points[#H.points + 1] = { x = x, y = y, z = z }
        H.save()
        return true
    end
    function H.isPos(x, y, z)
        local r = tonumber(cfg.main.hospital_radius) or 12.0
        for i = 1, #H.points do
            local pt = H.points[i]
            if getDist(x, y, z, pt.x, pt.y, pt.z) < r then return true end
        end
        return false
    end
    function oreLib.releaseInput()
        pcall(function()
            setGameKeyState(0, 0); setGameKeyState(1, 0); setGameKeyState(16, 0); setGameKeyState(2, 0); setGameKeyState(21, 0)
            setVirtualKeyDown(18, false)
            setVirtualKeyDown(0x20, false)
            setVirtualKeyDown(0x53, false)
            setVirtualKeyDown(0x57, false)
        end)
    end
    function H.disable(code, reason)
        if oreLib.stop.reason then return end
        oreLib.stop = {reason = code, at = ostime(), detail = reason}
        oreLib.releaseInput()
        ui.autoroute.v = false; ui.automine.v = false
        cfg.adv.autoroute = false; cfg.main.automine = false
        ui.bot_paused = false
        saveCfg()
        oreLib.log('[DISABLE] ' .. tostring(reason))
        sampAddChatMessage(u8:decode(u8'{FFAA00}[Miner] ') .. reason .. u8:decode(u8'. /mine - включить снова.'), -1)
    end
    H.load()
    oreLib.hosp = H
end
-- Pre-fill auto_respond_text buffer from config
if cfg.auto.auto_respond_text and cfg.auto.auto_respond_text ~= '' then
    pcall(function()
        local txt = u8(tostring(cfg.auto.auto_respond_text))
        ffi.copy(ui.auto_respond_text.v, txt)
    end)
end
-- Auto-respond state
local lastAutoRespondTime = 0
local autoRespondCooldown = cfg.auto.auto_respond_delay or 3
-- ============================================================
-- UI: neon theme + custom widgets (tabs, toggle switches)
-- ============================================================
local activeTab = 3
local TABS = {
    u8'Персонаж', u8'Подсветка', u8'Добыча', u8'База руды',
    u8'Таймеры', u8'Доход', u8'Маршруты', u8'Автоответ'
}
local COL_MINT    = imgui.ImVec4(0.45,0.93,0.81,1)
local COL_AMBER    = imgui.ImVec4(0.99,0.79,0.48,1)
local COL_ON   = imgui.ImVec4(0.10,0.36,0.32,1)
local COL_ONH  = imgui.ImVec4(0.13,0.44,0.39,1)
local COL_OFF  = imgui.ImVec4(0.16,0.19,0.24,1)
local COL_OFFH = imgui.ImVec4(0.22,0.26,0.32,1)
local COL_OK   = COL_MINT
local COL_WARN = COL_AMBER
local COL_DIM  = imgui.ImVec4(0.68,0.74,0.81,1)
local themeApplied = false
local function applyTheme()
    if imgui.SwitchContext then imgui.SwitchContext() end
    local s = imgui.GetStyle()
    -- MoonImGui 1.53 and mimgui expose different style fields.
    local function setStyle(name, value, legacyName)
        local ok = pcall(function() s[name] = value end)
        if not ok and legacyName then
            pcall(function() s[legacyName] = value end)
        end
    end
    setStyle('WindowRounding', 12)
    setStyle('ChildRounding', 10, 'ChildWindowRounding')
    setStyle('FrameRounding', 8)
    setStyle('PopupRounding', 8)
    setStyle('ScrollbarRounding', 10)
    setStyle('GrabRounding', 8)
    setStyle('WindowBorderSize', 1)
    setStyle('FrameBorderSize', 0)
    setStyle('WindowPadding', imgui.ImVec2(16, 14))
    setStyle('FramePadding', imgui.ImVec2(10, 6))
    setStyle('ItemSpacing', imgui.ImVec2(10, 8))
    setStyle('ItemInnerSpacing', imgui.ImVec2(8, 6))
    setStyle('ScrollbarSize', 12)
    setStyle('GrabMinSize', 10)
    setStyle('WindowTitleAlign', imgui.ImVec2(0.5, 0.5))
    local function C(name, r, g, b, a)
        local legacy = {ChildBg = 'ChildWindowBg', Separator = 'Column',
            SeparatorHovered = 'ColumnHovered', SeparatorActive = 'ColumnActive'}
        local ok, id = pcall(function() return imgui.Col[name] end)
        if (not ok or id == nil) and legacy[name] then
            ok, id = pcall(function() return imgui.Col[legacy[name]] end)
        end
        if ok and id ~= nil then
            pcall(function() s.Colors[id] = imgui.ImVec4(r,g,b,a) end)
        end
    end
    C('Text',                0.92, 0.96, 0.99, 1.00)
    C('TextDisabled',        0.40, 0.48, 0.56, 1.00)
    C('WindowBg',            0.045,0.065,0.090,0.98)
    C('ChildBg',             0.080,0.105,0.140,1.00)
    C('PopupBg',             0.040,0.050,0.075,0.98)
    C('Border',              0.35, 0.85, 0.73, 0.18)
    C('BorderShadow',        0.00, 0.00, 0.00, 0.00)
    C('FrameBg',             0.08, 0.10, 0.15, 1.00)
    C('FrameBgHovered',      0.10, 0.18, 0.26, 1.00)
    C('FrameBgActive',       0.35, 0.85, 0.73, 0.25)
    C('TitleBg',             0.025,0.030,0.050,1.00)
    C('TitleBgActive',       0.08, 0.12, 0.16, 1.00)
    C('TitleBgCollapsed',    0.025,0.030,0.050,0.75)
    C('Button',              0.08, 0.12, 0.18, 1.00)
    C('ButtonHovered',       0.17, 0.48, 0.43, 0.45)
    C('ButtonActive',        0.35, 0.85, 0.73, 0.60)
    C('Header',              0.08, 0.14, 0.20, 1.00)
    C('HeaderHovered',       0.35, 0.85, 0.73, 0.25)
    C('HeaderActive',        0.35, 0.85, 0.73, 0.40)
    C('CheckMark',           0.46, 0.93, 0.80, 1.00)
    C('SliderGrab',          0.35, 0.85, 0.73, 0.85)
    C('SliderGrabActive',    0.28, 0.78, 0.67, 1.00)
    C('Separator',           0.35, 0.85, 0.73, 0.15)
    C('SeparatorHovered',    0.35, 0.85, 0.73, 0.50)
    C('SeparatorActive',     0.28, 0.78, 0.67, 0.80)
    C('ScrollbarBg',         0.020,0.025,0.045,0.60)
    C('ScrollbarGrab',       0.08, 0.14, 0.20, 1.00)
    C('ScrollbarGrabHovered',0.35, 0.85, 0.73, 0.35)
    C('ScrollbarGrabActive', 0.28, 0.78, 0.67, 0.80)
    C('PlotHistogram',       0.35, 0.85, 0.73, 1.00)
    C('PlotHistogramHovered',0.28, 0.78, 0.67, 1.00)
    C('Tab',                 0.08, 0.12, 0.18, 1.00)
    C('TabHovered',          0.17, 0.48, 0.43, 0.45)
    C('TabActive',           0.28, 0.78, 0.67, 0.80)
end
-- ON/OFF pill toggle: colored button + label. Returns true when toggled.
-- Premium ON/OFF pill toggle with glow
local function uiToggle(label, var)
    local on = var.v
    local btnCol   = on and COL_ON  or COL_OFF
    local btnHover = on and COL_ONH or COL_OFFH
    local textLbl  = on and u8'Вкл' or u8'Выкл'
    imgui.PushStyleColor(imgui.Col.Button,        btnCol)
    imgui.PushStyleColor(imgui.Col.ButtonHovered, btnHover)
    imgui.PushStyleColor(imgui.Col.ButtonActive,  btnHover)
    imgui.PushStyleVar(imgui.StyleVar.FrameRounding, 12)
    local clicked = imgui.Button(textLbl .. '##' .. label, imgui.ImVec2(60, 26))
    imgui.PopStyleVar()
    imgui.PopStyleColor(3)
    imgui.SameLine()
    if on then
        imgui.TextColored(COL_MINT, label)
    else
        imgui.TextColored(COL_DIM, label)
    end
    if clicked then var.v = not var.v end
    return clicked
end
local function drawTabs(sidebar, width)
    local order = {3,1,2,7,4,5,6,8}
    local cols = sidebar and 1 or (width >= 475 and 4 or 2)
    local size = imgui.ImVec2(floor((width - 6*(cols-1))/cols), sidebar and 34 or 28)
    imgui.PushStyleVar(imgui.StyleVar.ItemSpacing, imgui.ImVec2(6,6))
    for pos,i in ipairs(order) do
        if (pos-1)%cols ~= 0 then imgui.SameLine() end
        if sidebar and (pos == 1 or pos == 5) then
            imgui.TextColored(COL_DIM, pos == 1 and u8'УПРАВЛЕНИЕ' or u8'ДАННЫЕ И ЧАТ')
        end
        local selected = activeTab == i
        imgui.PushStyleColor(imgui.Col.Button, selected and COL_ON or COL_OFF)
        imgui.PushStyleColor(imgui.Col.ButtonHovered, selected and COL_ONH or COL_OFFH)
        imgui.PushStyleColor(imgui.Col.Text, selected and COL_MINT or COL_DIM)
        if imgui.Button(TABS[i] .. '##tab' .. i, size) then activeTab = i end
        imgui.PopStyleColor(3)
    end
    imgui.PopStyleVar()
end
-- Database
local oreDB          = {}
local oreCount       = 0     -- maintained incrementally (no full scans to count)
local lastDbSaveTime = 0
local dbSavePending  = false
local oreSpawnFlash  = {}
local sessionStart   = osclock()
local spawnSamples   = { sum = 0, count = 0 }
-- Auto-route state
local routeBanned    = {}   -- key -> os.clock() when ban expires
local routeTarget    = nil  -- current target ore key
local RUN_SPEED      = 4.0  -- approx m/s for run
local ARRIVE_DIST    = 1.8  -- stop distance from ore
local STUCK_CHECK    = 1.8  -- seconds between stuck checks
local STUCK_MIN_MOVE = 0.5  -- min progress to not be stuck
local MAX_BOUNCE     = 3    -- bounce attempts before banning
local BAN_TIME       = 30.0 -- seconds to ignore a stuck ore
-- Границы шахты и признак сеточной метки: кладём в oreLib, чтобы не тратить upvalues main()
oreLib.inMine = function(x, y, z)
    return x >= 440.0 and x <= 760.0 and y >= 740.0 and y <= 1000.0 and z > -80.0 and z < 5.0
end
oreLib.isMarkerPos = function(x, y, z)
    local function snap(v) return abs(v * 8.0 - floor(v * 8.0 + 0.5)) < 0.01 end
    return snap(x) and snap(y) and snap(z)
end
local WAIT_AT_ORE    = 10.0 -- max seconds to wait for ore to be mined
-- ===== Patrol route (waypoints) + recorder =====
local recording  = false
local recRoute   = {}
local MINE_ROUTE = {
    {x=533.171,y=787.826,z=-20.385},
    {x=533.043,y=790.369,z=-20.476},
    {x=535.751,y=789.429,z=-20.161},
    {x=538.518,y=788.254,z=-19.833},
    {x=540.943,y=786.618,z=-19.528},
    {x=540.836,y=784.597,z=-19.478},
    {x=538.629,y=786.560,z=-19.770},
    {x=536.578,y=788.771,z=-20.054},
    {x=533.913,y=790.213,z=-20.379},
    {x=531.643,y=792.106,z=-20.624},
    {x=530.123,y=794.615,z=-21.177},
    {x=529.012,y=797.422,z=-21.722},
    {x=527.618,y=799.875,z=-22.362},
    {x=525.959,y=802.306,z=-23.000},
    {x=524.636,y=804.949,z=-23.688},
    {x=524.662,y=807.600,z=-24.596},
    {x=526.945,y=809.176,z=-25.589},
    {x=529.791,y=809.924,z=-26.093},
    {x=532.701,y=809.671,z=-26.398},
    {x=535.291,y=808.190,z=-26.024},
    {x=537.528,y=806.240,z=-25.488},
    {x=539.785,y=804.370,z=-24.979},
    {x=542.334,y=802.758,z=-24.562},
    {x=545.126,y=801.558,z=-24.403},
    {x=547.884,y=800.755,z=-24.994},
    {x=550.730,y=800.068,z=-25.695},
    {x=553.616,y=799.400,z=-26.407},
    {x=556.504,y=798.765,z=-27.120},
    {x=559.370,y=798.751,z=-27.844},
    {x=562.343,y=798.670,z=-28.157},
    {x=565.259,y=797.934,z=-28.226},
    {x=568.030,y=796.804,z=-28.466},
    {x=570.862,y=795.834,z=-28.706},
    {x=573.809,y=794.935,z=-28.953},
    {x=576.742,y=794.101,z=-29.220},
    {x=579.550,y=793.181,z=-29.601},
    {x=582.387,y=792.134,z=-29.935},
    {x=585.185,y=791.049,z=-30.265},
    {x=588.062,y=790.189,z=-30.602},
    {x=591.001,y=789.469,z=-30.945},
    {x=593.894,y=788.766,z=-31.283},
    {x=596.752,y=788.097,z=-31.617},
    {x=599.703,y=787.532,z=-31.961},
    {x=602.735,y=786.952,z=-32.077},
    {x=605.760,y=786.334,z=-32.085},
    {x=608.629,y=785.662,z=-32.084},
    {x=611.479,y=784.818,z=-32.083},
    {x=614.380,y=783.829,z=-32.083},
    {x=616.956,y=782.515,z=-32.084},
    {x=618.734,y=780.166,z=-32.089},
    {x=621.486,y=779.686,z=-31.915},
    {x=623.979,y=780.886,z=-31.688},
    {x=626.353,y=781.842,z=-31.474},
    {x=628.400,y=781.279,z=-31.325},
    {x=630.590,y=781.649,z=-31.153},
    {x=632.752,y=781.124,z=-30.996},
    {x=634.962,y=780.580,z=-30.836},
    {x=637.774,y=779.946,z=-30.632},
    {x=640.697,y=779.647,z=-30.414},
    {x=643.682,y=780.087,z=-30.225},
    {x=646.568,y=780.661,z=-30.224},
    {x=649.562,y=780.708,z=-30.226},
    {x=652.615,y=781.031,z=-30.225},
    {x=655.564,y=781.444,z=-30.225},
    {x=658.504,y=781.995,z=-30.221},
    {x=661.498,y=782.661,z=-30.221},
    {x=664.527,y=783.359,z=-30.231},
    {x=667.309,y=784.362,z=-30.231},
    {x=670.173,y=785.383,z=-30.231},
    {x=673.110,y=786.337,z=-30.227},
    {x=675.557,y=787.934,z=-30.229},
    {x=677.431,y=790.329,z=-30.229},
    {x=679.853,y=792.135,z=-30.226},
    {x=682.675,y=793.026,z=-30.227},
    {x=685.508,y=792.054,z=-30.232},
    {x=686.030,y=789.802,z=-30.239},
    {x=683.427,y=788.192,z=-30.240},
    {x=680.822,y=789.106,z=-30.235},
    {x=680.706,y=792.436,z=-30.226},
    {x=680.714,y=793.638,z=-30.223},
    {x=683.282,y=792.986,z=-30.227},
    {x=685.917,y=794.201,z=-30.222},
    {x=688.726,y=795.297,z=-30.234},
    {x=691.586,y=796.433,z=-30.235},
    {x=694.422,y=797.521,z=-30.236},
    {x=697.241,y=798.269,z=-30.238},
    {x=700.317,y=798.328,z=-30.239},
    {x=703.163,y=799.119,z=-30.243},
    {x=704.619,y=801.287,z=-30.243},
    {x=705.140,y=803.516,z=-30.241},
    {x=704.103,y=806.219,z=-30.235},
    {x=707.143,y=807.444,z=-30.239},
    {x=708.931,y=808.749,z=-30.241},
    {x=710.297,y=810.492,z=-30.241},
    {x=710.607,y=812.517,z=-30.241},
    {x=711.083,y=814.628,z=-30.241},
    {x=711.353,y=817.426,z=-30.240},
    {x=713.132,y=819.755,z=-30.245},
    {x=713.981,y=822.687,z=-30.245},
    {x=714.516,y=825.313,z=-30.236},
    {x=714.819,y=827.541,z=-30.235},
    {x=716.239,y=829.198,z=-30.237},
    {x=717.212,y=831.438,z=-30.238},
    {x=717.768,y=834.091,z=-30.242},
    {x=718.191,y=836.800,z=-30.242},
    {x=717.419,y=839.629,z=-30.239},
    {x=716.757,y=842.514,z=-30.231},
    {x=716.666,y=845.419,z=-30.231},
    {x=715.962,y=848.451,z=-30.229},
    {x=715.103,y=851.354,z=-30.225},
    {x=715.548,y=854.255,z=-30.225},
    {x=716.559,y=856.980,z=-30.227},
    {x=716.600,y=859.943,z=-29.662},
    {x=718.370,y=862.269,z=-29.121},
    {x=719.772,y=864.811,z=-28.552},
    {x=720.499,y=867.605,z=-27.960},
    {x=720.667,y=870.555,z=-27.360},
    {x=720.705,y=873.501,z=-26.901},
    {x=720.712,y=876.483,z=-26.800},
    {x=720.719,y=879.466,z=-26.600},
    {x=720.635,y=882.511,z=-26.545},
    {x=719.194,y=885.124,z=-26.623},
    {x=717.337,y=887.573,z=-26.742},
    {x=715.142,y=889.709,z=-26.932},
    {x=713.504,y=892.178,z=-27.121},
    {x=712.104,y=894.356,z=-27.318},
    {x=710.739,y=896.228,z=-27.751},
    {x=709.141,y=898.421,z=-28.418},
    {x=707.580,y=900.563,z=-29.200},
    {x=706.323,y=902.428,z=-29.877},
    {x=705.177,y=904.197,z=-30.518},
    {x=703.988,y=906.049,z=-30.629},
    {x=702.654,y=908.131,z=-30.578},
    {x=701.429,y=909.951,z=-30.545},
    {x=700.120,y=911.831,z=-30.537},
    {x=698.437,y=914.250,z=-30.526},
    {x=696.712,y=916.728,z=-30.436},
    {x=695.009,y=919.176,z=-30.347},
    {x=693.232,y=921.728,z=-30.254},
    {x=691.507,y=924.206,z=-30.192},
    {x=689.782,y=926.670,z=-30.191},
    {x=688.035,y=929.093,z=-30.191},
    {x=686.426,y=931.470,z=-30.191},
    {x=684.942,y=933.304,z=-30.185},
    {x=683.397,y=935.196,z=-30.190},
    {x=681.283,y=937.311,z=-30.200},
    {x=678.719,y=938.944,z=-30.206},
    {x=676.035,y=940.480,z=-30.452},
    {x=673.517,y=941.954,z=-31.272},
    {x=670.996,y=943.453,z=-32.101},
    {x=668.397,y=944.997,z=-32.673},
    {x=665.827,y=946.275,z=-33.503},
    {x=663.216,y=947.378,z=-34.312},
    {x=660.368,y=947.858,z=-34.804},
    {x=658.169,y=945.855,z=-35.040},
    {x=658.551,y=943.009,z=-35.671},
    {x=656.855,y=941.039,z=-36.077},
    {x=655.198,y=942.372,z=-35.709},
    {x=653.207,y=942.503,z=-35.634},
    {x=651.098,y=942.500,z=-35.590},
    {x=649.479,y=944.829,z=-35.211},
    {x=650.689,y=947.395,z=-35.017},
    {x=649.412,y=949.983,z=-34.809},
    {x=646.426,y=950.220,z=-34.778},
    {x=643.422,y=950.732,z=-34.727},
    {x=640.403,y=951.109,z=-34.823},
    {x=637.440,y=950.358,z=-34.997},
    {x=634.686,y=949.225,z=-35.186},
    {x=632.028,y=947.890,z=-35.394},
    {x=629.508,y=946.341,z=-35.592},
    {x=628.265,y=943.747,z=-36.247},
    {x=625.714,y=943.074,z=-36.609},
    {x=625.701,y=945.576,z=-35.920},
    {x=628.192,y=947.336,z=-35.569},
    {x=630.919,y=950.643,z=-35.182},
    {x=629.378,y=949.615,z=-35.324},
    {x=626.830,y=950.498,z=-35.235},
    {x=623.790,y=950.346,z=-35.195},
    {x=620.891,y=950.773,z=-34.644},
    {x=618.087,y=950.200,z=-34.265},
    {x=615.088,y=950.103,z=-33.779},
    {x=612.031,y=949.747,z=-33.324},
    {x=609.019,y=949.397,z=-33.144},
    {x=605.989,y=949.045,z=-33.019},
    {x=602.928,y=948.732,z=-32.895},
    {x=599.896,y=948.430,z=-32.591},
    {x=593.979,y=947.840,z=-31.806},
    {x=591.020,y=947.545,z=-31.451},
    {x=588.042,y=947.248,z=-31.098},
    {x=585.055,y=946.950,z=-30.789},
    {x=582.029,y=946.646,z=-30.725},
    {x=579.044,y=946.204,z=-30.657},
    {x=576.079,y=945.744,z=-30.576},
    {x=573.213,y=946.141,z=-30.491},
    {x=570.264,y=945.732,z=-30.384},
    {x=567.414,y=946.208,z=-30.301},
    {x=564.706,y=945.744,z=-30.053},
    {x=561.788,y=945.289,z=-29.391},
    {x=558.905,y=944.739,z=-28.726},
    {x=556.080,y=943.987,z=-28.052},
    {x=553.184,y=943.749,z=-27.397},
    {x=550.382,y=943.058,z=-26.713},
    {x=547.656,y=942.160,z=-26.026},
    {x=545.271,y=940.526,z=-25.344},
    {x=542.704,y=939.174,z=-24.648},
    {x=540.250,y=937.740,z=-24.016},
    {x=537.755,y=936.624,z=-24.017},
    {x=535.528,y=935.287,z=-24.016},
    {x=532.578,y=935.644,z=-24.176},
    {x=529.848,y=935.957,z=-24.460},
    {x=524.366,y=936.584,z=-24.716},
    {x=521.704,y=936.883,z=-25.308},
    {x=516.472,y=937.452,z=-25.478},
    {x=513.638,y=937.666,z=-26.788},
    {x=511.577,y=938.456,z=-27.153},
    {x=509.499,y=939.148,z=-27.514},
    {x=510.837,y=941.865,z=-27.010},
    {x=512.174,y=943.552,z=-26.603},
    {x=514.332,y=944.851,z=-26.081},
    {x=516.643,y=946.576,z=-25.490},
    {x=519.032,y=948.165,z=-24.872},
    {x=521.475,y=949.473,z=-24.228},
    {x=522.205,y=952.358,z=-23.789},
    {x=522.844,y=955.305,z=-23.549},
    {x=523.484,y=958.250,z=-23.378},
    {x=525.060,y=960.736,z=-23.051},
    {x=524.608,y=963.650,z=-23.074},
    {x=522.859,y=965.961,z=-23.337},
    {x=520.759,y=968.061,z=-23.667},
    {x=519.277,y=967.016,z=-23.949},
    {x=522.129,y=967.150,z=-23.443},
    {x=524.796,y=965.865,z=-23.030},
    {x=527.508,y=966.772,z=-22.664},
    {x=530.376,y=967.770,z=-22.278},
    {x=533.305,y=967.923,z=-21.879},
    {x=536.305,y=967.802,z=-21.468},
    {x=539.022,y=966.955,z=-21.093},
    {x=537.519,y=964.731,z=-21.287},
    {x=536.041,y=963.197,z=-21.481},
    {x=538.158,y=961.338,z=-21.182},
    {x=541.054,y=960.790,z=-20.784},
    {x=543.419,y=962.025,z=-20.467},
    {x=541.244,y=963.193,z=-20.770},
    {x=540.697,y=960.998,z=-20.834},
    {x=543.289,y=960.091,z=-20.475},
    {x=544.228,y=962.164,z=-20.358},
    {x=542.131,y=964.261,z=-20.655},
    {x=539.241,y=963.681,z=-21.046},
    {x=536.430,y=962.973,z=-21.426},
    {x=533.418,y=962.677,z=-21.836},
    {x=530.412,y=962.385,z=-22.245},
    {x=527.461,y=962.203,z=-22.647},
    {x=526.177,y=964.700,z=-22.835},
    {x=523.900,y=962.988,z=-23.212},
    {x=523.296,y=960.309,z=-23.371},
    {x=521.827,y=955.063,z=-23.578},
    {x=520.807,y=952.417,z=-24.077},
    {x=519.826,y=950.126,z=-24.511},
    {x=518.170,y=948.755,z=-24.995},
    {x=517.207,y=946.803,z=-25.364},
    {x=516.824,y=944.712,z=-25.631},
    {x=515.708,y=942.179,z=-26.077},
    {x=514.184,y=940.123,z=-26.553},
    {x=512.674,y=938.377,z=-26.951},
    {x=511.176,y=936.546,z=-27.269},
    {x=509.815,y=934.865,z=-27.584},
    {x=508.352,y=933.067,z=-28.074},
    {x=506.556,y=930.861,z=-28.676},
    {x=504.709,y=928.591,z=-29.295},
    {x=502.772,y=926.219,z=-29.356},
    {x=500.612,y=924.060,z=-29.249},
    {x=498.874,y=921.628,z=-29.491},
    {x=497.153,y=919.180,z=-30.037},
    {x=495.542,y=916.618,z=-30.350},
    {x=494.120,y=913.965,z=-30.691},
    {x=493.413,y=911.123,z=-30.792},
    {x=492.765,y=908.157,z=-30.808},
    {x=490.908,y=905.772,z=-30.670},
    {x=489.192,y=903.309,z=-30.654},
    {x=487.379,y=900.849,z=-30.629},
    {x=485.613,y=898.349,z=-30.611},
    {x=483.639,y=896.131,z=-30.558},
    {x=481.909,y=893.647,z=-30.541},
    {x=480.615,y=890.884,z=-30.435},
    {x=480.146,y=887.946,z=-30.417},
    {x=480.742,y=885.010,z=-30.463},
    {x=482.816,y=883.000,z=-30.586},
    {x=485.685,y=882.062,z=-30.687},
    {x=487.814,y=880.120,z=-30.952},
    {x=488.900,y=877.339,z=-31.246},
    {x=489.053,y=874.330,z=-31.178},
    {x=488.876,y=871.375,z=-31.188},
    {x=488.781,y=868.302,z=-31.213},
    {x=489.248,y=865.430,z=-30.679},
    {x=490.223,y=862.625,z=-30.209},
    {x=491.261,y=859.834,z=-29.955},
    {x=492.466,y=856.976,z=-29.879},
    {x=493.706,y=854.137,z=-29.821},
    {x=495.082,y=851.515,z=-29.879},
    {x=496.685,y=848.989,z=-29.698},
    {x=499.013,y=846.987,z=-29.426},
    {x=501.485,y=845.253,z=-29.268},
    {x=503.455,y=843.008,z=-29.088},
    {x=504.778,y=840.404,z=-28.327},
    {x=506.095,y=837.752,z=-27.508},
    {x=507.372,y=835.166,z=-26.590},
    {x=508.785,y=832.646,z=-25.873},
    {x=510.028,y=829.948,z=-25.097},
    {x=510.623,y=826.987,z=-24.663},
    {x=511.605,y=824.192,z=-24.488},
    {x=513.191,y=821.672,z=-24.413},
    {x=515.813,y=820.631,z=-24.628},
    {x=518.420,y=821.652,z=-25.032},
    {x=519.681,y=824.315,z=-25.444},
    {x=521.962,y=825.646,z=-25.842},
    {x=524.936,y=825.555,z=-26.177},
    {x=527.592,y=824.417,z=-26.371},
    {x=529.029,y=821.836,z=-26.479},
    {x=529.598,y=819.026,z=-26.477},
    {x=531.009,y=816.412,z=-26.601},
    {x=532.247,y=813.677,z=-26.690},
    {x=532.437,y=810.641,z=-26.478},
    {x=532.086,y=807.808,z=-25.785},
    {x=531.195,y=805.088,z=-24.649},
    {x=530.148,y=802.670,z=-23.218},
    {x=529.453,y=799.943,z=-22.363},
    {x=529.117,y=797.382,z=-21.711},
    {x=529.652,y=794.483,z=-21.160},
    {x=531.652,y=792.510,z=-20.663},
    {x=534.187,y=790.998,z=-20.374},
    {x=536.789,y=789.444,z=-20.052},
    {x=539.371,y=787.879,z=-19.732},
    {x=541.881,y=786.287,z=-19.419},
    {x=544.375,y=784.631,z=-19.105},
    {x=546.856,y=782.985,z=-18.813},
    {x=549.377,y=781.309,z=-18.555},
    {x=551.832,y=779.641,z=-18.316},
    {x=554.376,y=777.912,z=-18.077},
    {x=556.866,y=776.219,z=-17.843},
    {x=559.284,y=774.576,z=-17.561},
    {x=561.735,y=772.857,z=-17.250},
    {x=564.222,y=771.116,z=-16.935},
    {x=565.630,y=770.102,z=-16.364},
    {x=564.537,y=769.962,z=-16.864},
    {x=562.181,y=771.406,z=-17.156},
    {x=559.800,y=773.231,z=-17.463},
    {x=557.443,y=774.986,z=-17.766},
    {x=554.556,y=776.038,z=-18.059},
    {x=551.773,y=777.170,z=-18.319},
    {x=549.119,y=778.388,z=-18.568},
    {x=546.589,y=779.978,z=-18.825},
    {x=544.097,y=781.589,z=-19.080},
    {x=541.481,y=782.810,z=-19.356},
    {x=538.657,y=783.783,z=-19.684},
    {x=536.281,y=784.927,z=-19.969},
    {x=534.195,y=786.026,z=-20.223},
}
-- ----- Named multi-route storage -----
local recName = ''
local minetex = false
local lastMineKey, lastMineT = nil, 0
local lastRewardKey, lastRewardT = nil, 0

function oreLib.playerUnsteady()
    return isCharPlayingAnim(PLAYER_PED, 'FALL_fall')
        or isCharPlayingAnim(PLAYER_PED, 'FALL_collapse')
        or isCharPlayingAnim(PLAYER_PED, 'KO_shot_front')
        or isCharPlayingAnim(PLAYER_PED, 'KO_skid_front')
        or isCharPlayingAnim(PLAYER_PED, 'KO_skid_back')
end

-- Sample the centre and both sides of the player's path. A hit far ahead
-- is insufficient: there can be a gap between the player and that point.
function oreLib.groundCorridor(x, y, z, dx, dy, distance)
    if distance <= 0 or dx * dx + dy * dy < 0.001 then return false end
    local samples = math.max(1, math.ceil(distance / 0.65))
    for step = 1, samples do
        local ahead = distance * step / samples
        local cx, cy = x + dx * ahead, y + dy * ahead
        for offset = -1, 1 do
            local sx, sy = cx - dy * offset * 0.33, cy + dx * offset * 0.33
            local ok, hit = pcall(processLineOfSight, sx, sy, z + 0.6, sx, sy, z - 1.8,
                true, false, false, true, false, false, false, false)
            if not ok or not hit then return false end
        end
    end
    return true
end

function oreLib.cameraDirection()
    local cx, cy = getActiveCameraCoordinates()
    local tx, ty = getActiveCameraPointAt()
    local dx, dy = tx - cx, ty - cy
    local length = sqrt(dx * dx + dy * dy)
    if length < 0.01 then return end
    return dx / length, dy / length
end

function oreLib.cameraHeading(dx, dy)
    return (getHeadingFromVector2d(dx, dy) + 90) % 360
end

function oreLib.cameraStepSafe(key, distance)
    local x, y, z = getCharCoordinates(PLAYER_PED)
    local dx, dy = oreLib.cameraDirection()
    if not dx then return false end
    if key == 's' then dx, dy = -dx, -dy
    elseif key == 'a' then dx, dy = -dy, dx
    elseif key == 'd' then dx, dy = dy, -dx end
    return oreLib.groundCorridor(x, y, z, dx, dy, distance)
end

function oreLib.noteEdge(x, y, z, context)
    local now = osclock()
    if oreLib.lastEdgeAt and now - oreLib.lastEdgeAt < 3 then return end
    oreLib.lastEdgeAt = now
    oreLib.log(sfmt('[EDGE] направление вне безопасной поверхности (%s) X=%.2f Y=%.2f Z=%.2f',
        context, x, y, z))
end

local function freshOreScan()
    return oreLib.scan.ok and oreLib.scan.lastOkAt > 0 and osclock() - oreLib.scan.lastOkAt < 2.0
end
local function isOreOccupied(x, y, z, charsList)
    local ok, occ = pcall(function()
        local chars = charsList or getAllChars()
        for _, ped in ipairs(chars) do
            if ped ~= PLAYER_PED and doesCharExist(ped) then
                local cx, cy, cz = getCharCoordinates(ped)
                -- A passer-by several metres away does not occupy this rock.
                if getDist(cx, cy, cz, x, y, z) < 2.2 then return true end
            end
        end
        return false
    end)
    return ok and occ or false
end
local routeNameBuf
pcall(function() routeNameBuf = imgui.ImBuffer(40) end)
local function sanitizeName(n)
    n = tostring(n or '')
    n = n:gsub('[\\/:%*%?"<>|%c]', '')      -- strip illegal filename chars + control + '|'
    n = n:gsub('^%s+', ''):gsub('%s+$', '')   -- trim
    return n:sub(1, 40)
end
local function routeFileFor(name) return getWorkingDirectory() .. '\\config\\miner_route_' .. name .. '.dat' end
local function routesList()
    local t = {}
    for n in (cfg.routes.list or ''):gmatch('[^|]+') do t[#t + 1] = n end
    return t
end
local function routesSaveList(t) cfg.routes.list = table.concat(t, '|'); saveCfg() end
local function loadRouteFile(name)
    local fh = io.open(routeFileFor(name), 'r'); if not fh then return nil end
    local t = {}
    for line in fh:lines() do
        local x, y, z = line:match('([%d%.%-]+)|([%d%.%-]+)|([%d%.%-]+)')
        if x then t[#t + 1] = { x = tonumber(x), y = tonumber(y), z = tonumber(z) } end
    end
    fh:close()
    return t
end
local function saveRouteAs(name, pts)
    name = sanitizeName(name)
    if name == '' or not pts or #pts < 2 then return false end
    local fh = io.open(routeFileFor(name), 'w'); if not fh then return false end
    for i = 1, #pts do fh:write(string.format('%.3f|%.3f|%.3f\n', pts[i].x, pts[i].y, pts[i].z)) end
    fh:close()
    local lst, found = routesList(), false
    for _, n in ipairs(lst) do if n == name then found = true break end end
    if not found then lst[#lst + 1] = name; routesSaveList(lst) end
    MINE_ROUTE = pts
    cfg.routes.active = name; saveCfg()
    return true, name
end
local function selectRoute(name)
    local t = loadRouteFile(name)
    if t and #t > 1 then MINE_ROUTE = t; cfg.routes.active = name; saveCfg(); return true end
    return false
end
local function deleteRoute(name)
    os.remove(routeFileFor(name))
    local lst, out = routesList(), {}
    for _, n in ipairs(lst) do if n ~= name then out[#out + 1] = n end end
    routesSaveList(out)
    if cfg.routes.active == name then cfg.routes.active = ''; saveCfg() end
end
local function routeLoadActive()
    local a = cfg.routes.active
    if a and a ~= '' then
        local t = loadRouteFile(a)
        if t and #t > 1 then MINE_ROUTE = t end
    end
end
local function uiRouteName()
    local n = routeNameBuf and ffi.string(routeNameBuf.v) or ''
    if n ~= '' then n = u8:decode(n) end   -- text typed in ImGui is UTF-8 -> CP1251
    return sanitizeName(n)
end
-- Spatial grid index: cell size 4 units, merge threshold 2.0
local GRID_CELL = 4
local oreGrid   = {}
local function gridCell(v) return floor(v / GRID_CELL) end
local function gridAdd(k, x, y)
    local cx, cy = gridCell(x), gridCell(y)
    if not oreGrid[cx] then oreGrid[cx] = {} end
    if not oreGrid[cx][cy] then oreGrid[cx][cy] = {} end
    oreGrid[cx][cy][k] = true
end
-- Insert a new ore into DB + grid + counter in one place (keeps oreCount accurate)
local function oreInsert(k, rec)
    if oreDB[k] then return false end
    oreDB[k] = rec
    gridAdd(k, rec.x, rec.y)
    oreCount = oreCount + 1
    dbSavePending = true
    return true
end
-- Keep the spatial index aligned with live object coordinates.
local function oreSetPosition(k, rec, x, y, z)
    local oldX, oldY = gridCell(rec.x), gridCell(rec.y)
    local newX, newY = gridCell(x), gridCell(y)
    if oldX ~= newX or oldY ~= newY then
        local col = oreGrid[oldX]
        if col and col[oldY] then col[oldY][k] = nil end
        gridAdd(k, x, y)
    end
    if getDist(rec.x, rec.y, rec.z, x, y, z) > 0.05 then dbSavePending = true end
    rec.x, rec.y, rec.z = x, y, z
end
local function oreKey(x, y, z)
    local cx, cy = gridCell(x), gridCell(y)
    for dx = -1, 1 do
        local col = oreGrid[cx + dx]
        if col then
            for dy = -1, 1 do
                local cell = col[cy + dy]
                if cell then
                    for k in pairs(cell) do
                        local v = oreDB[k]
                        if v and getDist(x, y, z, v.x, v.y, v.z) < 2.0 then
                            return k
                        end
                    end
                end
            end
        end
    end
    return sfmt('%.1f_%.1f_%.1f', x, y, z)
end
-- Iterate ores within `radiusCells` grid cells around (px,py); calls fn(k, d).
-- Each ore lives in exactly one cell, so no de-duplication is needed.
local function forEachOreNear(px, py, radiusCells, fn)
    local pcx, pcy = gridCell(px), gridCell(py)
    for dx = -radiusCells, radiusCells do
        local col = oreGrid[pcx + dx]
        if col then
            for dy = -radiusCells, radiusCells do
                local cell = col[pcy + dy]
                if cell then
                    for k in pairs(cell) do
                        local d = oreDB[k]
                        if d then fn(k, d) end
                    end
                end
            end
        end
    end
end
-- Plan a visit using distance along the recorded loop. Only track points
-- with a reliable mining timestamp that are close to a route waypoint.
function oreLib.planPatrol(route, startIndex, entryDistance, now, spawnTime, blockedUntil, blockedRoute, clockNow)
    local best
    for _, direction in ipairs({1, -1}) do
        local index, distance = startIndex, entryDistance
        for _ = 1, #route do
            if distance > 140 or (blockedRoute and (blockedRoute[index] or 0) > clockNow) then break end
            local wp = route[index]
            forEachOreNear(wp.x, wp.y, 1, function(key, ore)
                if (blockedUntil[key] or 0) > now or math.abs(ore.z - wp.z) > 2.5 then return end
                local gap = getDist(wp.x, wp.y, wp.z, ore.x, ore.y, ore.z)
                if gap > 7 then return end
                local state, eta = oreLib.spotState(ore, now, spawnTime)
                if state ~= 'mined' and state ~= 'expired' then return end
                local travel = (distance + gap) / 4
                local waitTime = eta - travel
                if eta < -35 or waitTime > 8 then return end
                local score = math.max(eta, travel) + math.max(0, -eta) * 0.25 + gap * 0.4
                if not best or score < best.score or (score == best.score and key < best.key) then
                    best = {key = key, index = index, direction = direction, at = now + eta, score = score}
                end
            end)
            local nextIndex = (index - 1 + direction) % #route + 1
            local wpNext = route[nextIndex]
            if blockedRoute and (blockedRoute[nextIndex] or 0) > clockNow then break end
            local segment = getDist(wp.x, wp.y, wp.z, wpNext.x, wpNext.y, wpNext.z)
            if segment > 12 or math.abs(wpNext.z - wp.z) > 2.5 then break end
            distance = distance + segment
            index = nextIndex
        end
    end
    return best
end

local function dbLoad()
    local f = io.open(DB_FILE, 'r')
    if not f then return end
    for line in f:lines() do
        local p = {}
        for part in line:gmatch('[^|]+') do p[#p + 1] = tonumber(part) end
        if p[1] and p[2] and p[3] and p[4] and p[5] then
            local nx, ny, nz = p[1], p[2], p[3]
            if oreLib.inMine(nx, ny, nz) then
                local k = oreKey(nx, ny, nz)
                local _tm = (p[8] == 1) and p[5] and (os.time() - p[5] < 1800) or false
                oreInsert(k, { x=nx, y=ny, z=nz, ls=p[4], ct=p[5], type=p[6] or 0, locked = (p[7] == 1), timer = _tm, timerSource = (_tm and p[9] == 2) and 'observed' or (_tm and 'confirmed' or nil) })
            end
        end
    end
    f:close()
end
pcall(function()
    ffi.cdef[[ int MoveFileExA(const char* lpExistingFileName, const char* lpNewFileName, unsigned long dwFlags); ]]
end)
function oreLib.atomicWrite(path, content)
    local tmp = path .. '.tmp'
    local f = io.open(tmp, 'w')
    if not f then return false end
    local written = f:write(content)
    local closed = f:close()
    if not written or not closed then os.remove(tmp); return false end
    local ok, result = pcall(function() return ffi.C.MoveFileExA(tmp, path, 9) end)
    local moved = ok and result ~= 0
    if not moved then moved = os.rename(tmp, path) and true or false end
    if not moved then os.remove(tmp) end
    return moved
end
local function dbSave()
    local lines = {}
    for _, d in pairs(oreDB) do
        lines[#lines + 1] = sfmt('%.3f|%.3f|%.3f|%d|%d|%d|%d|%d|%d\n',
            d.x, d.y, d.z, d.ls or 0, d.ct or 0, d.type or 0, d.locked and 1 or 0, d.timer and 1 or 0, d.timerSource == 'observed' and 2 or (d.timer and 1 or 0))
    end
    return oreLib.atomicWrite(DB_FILE, table.concat(lines))
end
local function dbSaveDebounced()
    dbSavePending = true
end
local function dbExport()
    local t = os.date('*t')
    local fname = sfmt('%s\\config\\miner_export_%04d%02d%02d_%02d%02d%02d.dat',
        getWorkingDirectory(), t.year, t.month, t.day, t.hour, t.min, t.sec)
    local f = io.open(fname, 'w')
    if not f then
        sampAddChatMessage('{FF4444}[Miner] ' .. u8:decode(u8'Не удалось создать файл экспорта.'), -1)
        return
    end
    local count = 0
    for k, d in pairs(oreDB) do
        f:write(sfmt('%.3f|%.3f|%.3f|%d|%d|%d\n', d.x, d.y, d.z, d.ls or 0, d.ct or 0, d.type or 0))
        count = count + 1
    end
    f:close()
    sampAddChatMessage('{00FF00}[Miner] ' .. u8:decode(sfmt(u8'Экспортировано %d точек -> %s', count, fname)), -1)
end
local function dbImport(path)
    local f = io.open(path, 'r')
    if not f then
        sampAddChatMessage('{FF4444}[Miner] ' .. u8:decode(u8'Файл не найден: ') .. tostring(path), -1)
        return
    end
    local added = 0
    for line in f:lines() do
        local x,y,z,ls,ct,t = line:match('([%d%.%-]+)|([%d%.%-]+)|([%d%.%-]+)|(%d+)|(%d+)|(%d+)')
        if x then
            local nx, ny, nz = tonumber(x), tonumber(y), tonumber(z)
            local k = oreKey(nx, ny, nz)
            if oreInsert(k, { x=nx, y=ny, z=nz, ls=tonumber(ls), ct=tonumber(ct), type=tonumber(t) or 0 }) then
                added = added + 1
            end
        end
    end
    f:close()
    dbSave()
    sampAddChatMessage('{00FF00}[Miner] ' .. u8:decode(sfmt(u8'Импортировано %d новых точек.', added)), -1)
end
-- ESP rendering helpers
local font      = nil
local fontSmall = nil
local function applyDistAlpha(col, dist, minDist, maxDist)
    local t     = mmax(0.0, mmin(1.0, (dist - minDist) / (maxDist - minDist)))
    local alpha = floor(255 * (1.0 - t * 0.85))
    local origA = band(rshift(col, 24), 0xFF)
    local newA  = floor(origA * (alpha / 255))
    return bor(lshift(newA, 24), band(col, 0x00FFFFFF))
end
-- renderDrawCircle is not a core MoonLoader function in all builds;
-- emulate a circle with renderDrawPolygon (center x,y; size = diameter).
local function drawCircle(x, y, r, col)
    renderDrawPolygon(x, y, r * 2, r * 2, 24, 0.0, col)
end
local function drawEspMarker(sx, sy, col, txt, lineCol, drawLine, bsx, bsy, flashT, progress)
    local r = band(rshift(col, 16), 0xFF)
    local g = band(rshift(col, 8),  0xFF)
    local b = band(col, 0xFF)
    local a = band(rshift(col, 24), 0xFF)
    local pulse    = (flashT and flashT > 0.0) and (0.5 + 0.5 * sin(flashT * pi * 6)) or 1.0
    local markerR  = floor(7 + (flashT or 0.0) * 6)
    local flashA   = floor(a * (0.6 + 0.4 * pulse))
    local flashCol = bor(lshift(flashA, 24), band(col, 0x00FFFFFF))
    local darkA    = floor(flashA * 0.5)
    local borderCol = bor(
        lshift(darkA, 24),
        lshift(floor(r * 0.25), 16),
        lshift(floor(g * 0.25), 8),
        floor(b * 0.25)
    )
    drawCircle(sx, sy, markerR + 2, borderCol)
    drawCircle(sx, sy, markerR, flashCol)
    if txt and txt ~= '' then
        local ctxt = u8:decode(txt)   -- render fonts need CP1251, not UTF-8
        local tw = renderGetFontDrawTextLength(fontSmall, ctxt)
        local th = renderGetFontDrawHeight(fontSmall)
        local tx = sx - tw / 2
        local ty = sy + markerR + 4
        renderDrawBox(tx - 3, ty - 1, tw + 6, th + 2, 0xAA000000)
        renderFontDrawText(fontSmall, ctxt, tx, ty, flashCol)
        if progress then
            local barW = mmax(tw + 6, 60)
            local barH = 4
            local bx   = sx - barW / 2
            local by   = ty + th + 3
            renderDrawBox(bx, by, barW, barH, 0xAA000000)
            local fillA = band(rshift(flashCol, 24), 0xFF)
            local fillCol = bor(lshift(fillA, 24), band(flashCol, 0x00FFFFFF))
            renderDrawBox(bx, by, mmax(2, floor(barW * progress)), barH, fillCol)
        end
    end
    if drawLine and bsx and bsy then
        renderDrawLine(bsx, bsy, sx, sy, 1.5, lineCol)
    end
end
-- Auto-route: pick best target ore key
-- Priority: ready ore (ct==0) > ore that will be ready by the time we arrive > nearest respawning ore
-- ============================================================
-- Auto-respond: pick random phrase and send to /b
-- ============================================================
function sendRandomResponse()
    if not ui.auto_respond.v then return end
    local raw_msg = ffi.string(ui.auto_respond_text.v)
    if raw_msg == '' then return end
    local variants = {}
    for variant in string.gmatch(raw_msg, '([^,]+)') do
        variant = variant:gsub('^%s*(.-)%s*$', '%1')
        if variant ~= '' then
            table.insert(variants, variant)
        end
    end
    if #variants > 0 then
        local chosen = variants[math.random(1, #variants)]
        local decoded = u8:decode(chosen)
        sampSendChat('/b ' .. decoded)
        lastAutoRespondTime = osclock()
    end
end
local food = {
    enabled = imBool(tobool(cfg.auto.eat_enabled)),
    lunchKey = imInt(mmin(9, mmax(0, tonumber(cfg.auto.lunch_key) or 0))),
    method = imInt(mmin(7, mmax(1, tonumber(cfg.auto.eat_method) or 1))),
    threshold = imInt(mmin(99, mmax(1, tonumber(cfg.auto.eat_threshold) or 30))),
    names = {u8'Чипсы', u8'Рыба', u8'Оленина', u8'Мешок с мясом', u8'Холодильник', u8'Семейная квартира', u8'Комплексный обед'},
    commands = {'/cheeps', '/jfish', '/jmeat', '/meatbag'},
    dialogs = { [5] = {{7238,0},{174,1},{2431,2},{185,6}}, [6] = {{1825,6}} },
    nextAt = 0
}

function onReceivePacket(id, bs)
    if id ~= 220 or food.packetUnavailable then return end
    if not (raknetBitStreamGetReadOffset and raknetBitStreamSetReadOffset
        and raknetBitStreamGetNumberOfUnreadBits and raknetBitStreamIgnoreBits
        and raknetBitStreamReadInt8 and raknetBitStreamReadInt32 and raknetBitStreamReadString) then
        food.packetUnavailable = true
        print('[AutoEat] Satiety reader unavailable in this MoonLoader installation')
        return
    end
    local okOffset, offset = pcall(raknetBitStreamGetReadOffset, bs)
    if not okOffset then return end
    local ok, err = pcall(function()
        raknetBitStreamSetReadOffset(bs, 8)
        if raknetBitStreamGetNumberOfUnreadBits(bs) >= 72 and raknetBitStreamReadInt8(bs) == 17 then
            raknetBitStreamIgnoreBits(bs, 32)
            local length = raknetBitStreamReadInt32(bs)
            if length > 0 and length < 10000 and length * 8 <= raknetBitStreamGetNumberOfUnreadBits(bs) then
                local message = raknetBitStreamReadString(bs, length)
                message = message:gsub("[\r\n]", "")
                local value = tonumber(message:match("event%.arizonahud%.playerSatiety'%s*,%s*`%[(%d+)%]`"))
                if value and value <= 100 then food.value, food.at = value, osclock() end
            end
        end
    end)
    local restored = pcall(raknetBitStreamSetReadOffset, bs, offset)
    if not ok or not restored then
        food.packetUnavailable = true
        print('[AutoEat] Packet reader error: ' .. tostring(err or 'restore failed'))
    end
end

function food.tick()
    local now = osclock()
    if sampGetGamestate() ~= 3 then
        food.value, food.step = nil, nil
        return
    end
    if not food.enabled.v then food.step = nil; return end
    if ui.bot_paused or oreLib.stop.reason or oreLib.mining or isCharDead(PLAYER_PED)
        or isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant') or sampIsChatInputActive()
        or isPauseMenuActive() or ui.window.v then
        food.step = nil
        return
    end
    if food.step then
        if now > food.deadline then food.step = nil; return end
        if not sampIsDialogActive() then return end
        local step = food.sequence[food.step]
        local id = sampGetCurrentDialogId()
        if id ~= step[1] then return end
        sampSendDialogResponse(id, 1, step[2], '')
        food.step = food.sequence[food.step + 1] and food.step + 1 or nil
        food.deadline = now + 4
        return
    end
    if not food.value or food.value > food.threshold.v or now - food.at > 600
        or now < food.nextAt or sampIsDialogActive() then return end
    local method = food.method.v
    if method == 7 and food.lunchKey.v == 0 then return end
    -- Retain the last reading. Some HUDs send updates only when it changes.
    -- A longer cooldown avoids rapid repeated consumption on delayed updates.
    food.nextAt = now + 60
    oreLib.log('[FOOD] attempt: ' .. tostring(method))
    if method == 7 then
        local key = 0x30 + food.lunchKey.v
        local ok, err = pcall(function()
            setVirtualKeyDown(key, true)
            wait(100)
        end)
        pcall(setVirtualKeyDown, key, false)
        if not ok then oreLib.log('[FOOD] key error: ' .. tostring(err)) end
        return
    end
    if food.commands[method] then sampSendChat(food.commands[method]); return end
    food.sequence, food.step, food.deadline = food.dialogs[method], 1, now + 4
    if method == 5 then sampSendChat('/home')
    else
        setGameKeyState(21, 255)
        wait(100)
        setGameKeyState(21, 0)
    end
end

-- Only arm after an actual in-game spawn. Never store account credentials.
oreLib.link = {
    enabled=imgui.ImBool(tobool(cfg.adv.reconnect)),
    flight=imgui.ImBool(tobool(cfg.adv.return_flight)),
    localTime=imgui.ImBool(tobool(cfg.adv.restart_local)),
    blocked=true, state='startup', attempts=0
}
function oreLib.restartDelay(now, localTime)
    local t = os.date(localTime and '*t' or '!*t', now + (localTime and 0 or 10800))
    local sec = t.hour*3600+t.min*60+t.sec
    -- Classify the outage once. Crossing 06:00 must not exhaust the retry budget.
    return sec >= 17940 and math.max(0,18180-sec) or 0, sec >= 17940 and sec < 21600
end

-- One-shot travel uses the same preflight checks as a reconnect, without
-- changing the user's persistent reconnect or mining options.
function oreLib.requestFlight()
    local r=oreLib.link
    if r.locked or r.flying or r.manual or ui.bot_paused or oreLib.stop.reason then return false end
    r.requested=true
    return true
end

function oreLib.endManual(reason)
    local r=oreLib.link
    r.manual,r.requested,r.flying=nil,nil,nil
    r.stable,r.sent=nil,r.pending==true
    r.state=reason
    r.notice=reason
    oreLib.log('[LINK] manual flight '..reason)
end
-- Single local coordinate request with delayed verification.
function oreLib.teleportToMine()
    local r=oreLib.link
    if r.locked or r.flying or r.manual or r.pending or ui.bot_paused or oreLib.stop.reason then
        return false, 'busy'
    end
    if sampGetGamestate()~=3 or not doesCharExist(PLAYER_PED)
        or not sampIsLocalPlayerSpawned or not sampIsLocalPlayerSpawned()
        or isCharDead(PLAYER_PED) or isCharInAnyCar(PLAYER_PED)
        or sampIsDialogActive() or sampIsChatInputActive() or isPauseMenuActive() then
        return false, 'controls'
    end
    local target=MINE_ROUTE[1]
    if not target or not oreLib.inMine(target.x,target.y,target.z) then return false, 'badRoute' end
    r.manual,r.blocked=true,true
    r.state='teleport'
    oreLib.releaseInput()
    oreLib.scan.ok,oreLib.scan.lastOkAt=false,0
    local ok,err=pcall(function()
        lua_thread.create(function()
            local moved,problem=pcall(setCharCoordinates,PLAYER_PED,target.x,target.y,target.z)
            if moved then wait(1500) end
            if sampGetGamestate()~=3 then
                oreLib.lockFlight('teleport disconnected')
                return
            end
            local x,y,z=getCharCoordinates(PLAYER_PED)
            local success=moved and oreLib.arrivedAtMine(x,y,z)
            oreLib.endManual(success and 'teleported' or 'teleportFailed')
            oreLib.log('[LINK] teleport '..tostring(success)..' '..tostring(problem or ''))
        end)
    end)
    if not ok then
        oreLib.endManual('teleportFailed')
        oreLib.log('[LINK] teleport error '..tostring(err))
        return false,'teleportFailed'
    end
    return true
end

function oreLib.flightVector(x,y,z,target,altitude,phase)
    local dx,dy=target.x-x,target.y-y
    local dist=math.sqrt(dx*dx+dy*dy)
    if phase=='rise' and z>=altitude-1 then phase='cruise' end
    if phase=='cruise' and dist<=1.2 then phase='land' end
    local function limit(v,m) return math.max(-m,math.min(m,v)) end
    local scale=phase=='rise' and 0 or math.min(0.055,0.65/math.max(dist,0.001))
    local dz=phase=='land' and target.z-z or altitude-z
    local speed=phase=='land' and (dz < -8 and 0.26 or 0.075) or 0.36
    return dx*scale,dy*scale,limit(dz*0.06,speed),phase
end

function oreLib.lockFlight(reason)
    local r=oreLib.link
    r.manual,r.requested,r.notice=nil,nil,nil
    r.flying,r.pending,r.armed=nil,false,false
    r.locked,r.blocked,r.state=true,true,'locked'
    r.flight.v=false
    cfg.adv.return_flight=false
    ui.bot_paused=true
    oreLib.releaseInput()
    oreLib.log('[LINK] automatic return stopped: '..reason)
    saveCfg()
end

function oreLib.flightStep(now)
    local r=oreLib.link
    if not r.flying then return end
    if sampGetGamestate()~=3 then oreLib.lockFlight('disconnect');return end
    if not doesCharExist(PLAYER_PED) or not sampIsLocalPlayerSpawned()
        or isCharDead(PLAYER_PED) or isCharInAnyCar(PLAYER_PED) then
        if r.manual then oreLib.endManual('cancelled') end
        r.flying=nil
        return
    end
    local f=r.flying
    local x,y,z=getCharCoordinates(PLAYER_PED)
    if f.lastX and (x-f.lastX)^2+(y-f.lastY)^2+(z-f.lastZ)^2>225 then
        oreLib.lockFlight('position jump')
        return
    end
    f.lastX,f.lastY,f.lastZ=x,y,z
    local function stop(reason)
        r.flying=nil
        r.state=reason
        if r.manual then oreLib.endManual(reason) end
        oreLib.log('[LINK] flight '..reason)
        setCharVelocity(PLAYER_PED,0,0,0)
    end
    if getActiveInterior()~=0 then stop('interior');return end
    local auto=r.pending and r.flight.v and r.enabled.v and (ui.autoroute.v or ui.automine.v)
    if not (r.manual or auto) or ui.bot_paused or oreLib.stop.reason or now-f.start>240 then
        f.phase='abort'
    end
    local vx,vy,vz,phase=oreLib.flightVector(x,y,z,f.target,f.altitude,f.phase)
    f.phase=phase
    r.state=phase
    local function hit(tx,ty,tz)
        return processLineOfSight(x,y,z,tx,ty,tz,true,true,false,true,false,false,false,false)
    end
    if phase=='abort' then
        if hit(x,y,z-1.35) or z < -90 or now-f.start>330 then stop('obstacle');return end
        setCharVelocity(PLAYER_PED,0,0,hit(x,y,z-6) and -0.06 or -0.19)
        return
    end
    if phase=='land' and hit(x,y,z-1.35) then
        stop(math.abs(z-f.target.z)<2 and 'landed' or 'obstacle')
        return
    end
    if phase=='land' and z<f.target.z-0.8 then stop('obstacle');return end
    if phase~='land' and hit(x+vx*12,y+vy*12,z+vz*12+0.6) then
        f.phase='abort'
        setCharVelocity(PLAYER_PED,0,0,0)
        return
    end
    if phase=='land' and hit(x,y,z-6) then vz=math.max(vz,-0.06) end
    if now-f.sample>=4 then
        local moved=(x-f.x)^2+(y-f.y)^2+(z-f.z)^2
        if moved<0.25 then f.phase='abort';return end
        f.x,f.y,f.z,f.sample=x,y,z,now
    end
    setCharVelocity(PLAYER_PED,vx,vy,vz)
end

function oreLib.beginFlight(now,x,y,z)
    local r=oreLib.link
    if not setCharVelocity then r.state='velocity';return end
    if not getActiveInterior then r.state='interiorApi';return end
    if getActiveInterior()~=0 then r.state='interior';return end
    local target=MINE_ROUTE[1]
    if not target or not oreLib.inMine(target.x,target.y,target.z) then r.state='badRoute';return end
    local altitude=math.max(z+12,155)
    if processLineOfSight(x,y,z+0.4,x,y,altitude,true,true,false,true,false,false,false,false) then
        r.state='roof'
        return
    end
    r.sent=true
    r.flying={phase='rise',target=target,altitude=altitude,start=now,sample=now,x=x,y=y,z=z}
    r.state='rise'
    oreLib.log('[LINK] flight started')
end

function oreLib.arrivedAtMine(x,y,z)
    if not oreLib.inMine(x,y,z) or oreLib.playerUnsteady() then return false end
    for _,wp in ipairs(MINE_ROUTE) do
        if math.abs(wp.z-z)<2 and (x-wp.x)^2+(y-wp.y)^2<=100 then
            return processLineOfSight(x,y,z+0.25,x,y,z-1.6,true,false,false,true,false,false,false,false)
        end
    end
    return false
end

function oreLib.preflight(now)
    local r=oreLib.link
    if r.flying then return end
    if not sampIsLocalPlayerSpawned then r.state='spawnApi';return end
    if sampIsDialogActive() or sampIsChatInputActive() or isPauseMenuActive()
        or isCharDead(PLAYER_PED) or isCharInAnyCar(PLAYER_PED) then
        r.state,r.stable='controls',nil
        return
    end
    r.stable=r.stable or now
    if now-r.stable<3 then r.state='countdown';return end
    local x,y,z=getCharCoordinates(PLAYER_PED)
    if oreLib.arrivedAtMine(x,y,z) then return true end
    if not r.manual and not r.flight.v then r.state='travel'
    elseif not r.sent then oreLib.beginFlight(now,x,y,z) end
    return false
end

function oreLib.linkTick(now)
    local r=oreLib.link
    if r.locked then return end
    local state=sampGetGamestate()
    local online=state==3
    if not online and r.flying then oreLib.lockFlight('disconnect');return end
    local ready=online and doesCharExist(PLAYER_PED)
        and (not sampIsLocalPlayerSpawned or sampIsLocalPlayerSpawned())
    if r.requested then
        r.requested=nil
        if not ready or ui.bot_paused or oreLib.stop.reason or r.flying then
            r.notice='cancelled'
        else
            r.manual,r.blocked,r.sent,r.stable,r.notice=true,true,false,nil,nil
            oreLib.releaseInput()
            food.step=nil
            oreLib.scan.lastOkAt=0
            oreLib.log('[LINK] manual flight requested')
        end
    end
    if r.manual then
        if not ready or ui.bot_paused or oreLib.stop.reason then
            if r.flying and ready then r.flying.phase='abort';return end
            oreLib.endManual('cancelled')
        elseif not r.pending then
            if oreLib.preflight(now) then oreLib.endManual('already') end
            return
        end
    end
    local enabled=r.enabled.v and (ui.autoroute.v or ui.automine.v)
        and not ui.bot_paused and not oreLib.stop.reason
    if r.flying and online and ready and not r.manual and (not enabled or not r.flight.v) then
        r.flying.phase='abort'
        return
    end
    if not enabled and r.manual then oreLib.endManual('cancelled') end
    if not enabled then
        r.pending,r.sent,r.stable,r.armed=false,false,nil,false
        r.flying=nil
        r.attempts,r.restart=0,false
    end
    if not online then
        if r.state~='offline' and (not r.blocked or r.armed) then
            oreLib.releaseInput()
            food.step,food.value=nil,nil
            oreLib.scan.ok,oreLib.scan.lastOkAt=false,0
            for _,d in pairs(oreDB) do d.active=false end
            if dbSavePending then dbSavePending=not dbSave() end
        end
        r.blocked=true
        r.flying=nil
        r.stable=nil
        if r.armed and enabled then
            r.pending,r.armed,r.sent=true,false,false
            r.joinAt=nil
            r.restart=false
            r.nextAt=now+10
            oreLib.log('[LINK] disconnected')
        end
        if not r.pending then r.state='offline'; return end
        local delay,window=oreLib.restartDelay(now,r.localTime.v)
        if window and not r.restart and r.attempts<6 then
            r.restart=true
            oreLib.log('[LINK] extended restart retries enabled')
        end
        if delay>0 then
            r.nextAt=math.max(r.nextAt,now+delay)
            r.state='restart'
            return
        end
        if not r.host or not sampConnectToServer then r.state='unsupported'; return end
        if not r.restart and r.attempts>=6 then r.state='limit'; return end
        r.state='retry'
        if now<r.nextAt then return end
        if state==2 or state==4 then
            r.joinAt=r.joinAt or now
            if now-r.joinAt<60 then return end
        end
        r.joinAt=nil
        r.attempts=r.attempts+1
        local backoff=r.restart and (r.attempts<=30 and 60 or 120)
            or math.min(120,15*2^(r.attempts-1))
        r.nextAt=now+backoff
        local ok,result=pcall(sampConnectToServer,r.host,r.port)
        oreLib.log('[LINK] retry '..r.attempts..' request='..tostring(ok and result~=false))
        return
    end
    if not ready then
        if not r.blocked then oreLib.releaseInput() end
        r.flying=nil
        r.blocked,r.stable,r.state=true,nil,'spawn'
        return
    end
    local host,port
    if enabled and (r.pending or not r.armed) and sampGetCurrentServerAddress then
        host,port=sampGetCurrentServerAddress()
        port=tonumber(port)
        if not host or host=='' or not port or port<=0 then host=nil end
    end
    if r.pending then
        r.blocked=true
        if not host or host~=r.host or port~=r.port then
            r.flying=nil
            r.state='server'
            if host then ui.bot_paused=true; r.pending=false; r.manual=nil end
            return
        end
        if not oreLib.preflight(now) then return end
        if r.manual then oreLib.endManual('already') end
        oreLib.log('[LINK] mine reached')
        r.restart=false
        r.pending,r.sent,r.attempts,r.stable=false,false,0,nil
        oreLib.scan.lastOkAt=0
    end
    if enabled and not r.armed and host then
        r.host,r.port,r.armed=host,port,true
    end
    r.blocked=false
    r.state=enabled and (not r.host or not sampConnectToServer) and 'unsupported' or 'online'
end

function oreLib.linkMenu()
    local r=oreLib.link
    if uiToggle(u8'Автореконнект',r.enabled) then cfg.adv.reconnect=r.enabled.v; saveCfg() end
    if r.enabled.v then
        if uiToggle(u8'Время компьютера вместо МСК',r.localTime) then
            cfg.adv.restart_local=r.localTime.v; saveCfg()
        end
        imgui.TextWrapped(u8'Рестарт в 05:00. С 04:59 до 05:03 пауза, затем повтор каждые 1–2 минуты до входа.')
        if uiToggle(u8'Перелёт на шахту после входа',r.flight) then
            cfg.adv.return_flight=r.flight.v
            saveCfg()
        end
        imgui.TextWrapped(u8'Переключатель действует только после потери связи.')
    end
    if r.manual or r.requested then
        if imgui.Button(u8'Отменить перелёт##cancelFlight',imgui.ImVec2(-1,30)) then
            if r.flying then r.flying.phase='abort'
            else oreLib.endManual('cancelled') end
        end
    elseif not r.flying and not r.locked then
        if ui.bot_paused or oreLib.stop.reason then
            imgui.TextWrapped(u8'Для перелёта снимите паузу или устраните причину остановки.')
        elseif imgui.Button(u8'Лететь на шахту сейчас##flyNow',imgui.ImVec2(-1,30)) then
            oreLib.requestFlight()
        end
    end
    if not r.manual and not r.requested and not r.flying and not r.locked then
        if imgui.Button(u8'Телепорт на шахту##tpMine',imgui.ImVec2(-1,30)) then
            local ok,reason=oreLib.teleportToMine()
            if not ok then r.notice=reason end
        end
    end
    imgui.TextWrapped(u8'Полёт может привести к блокировке аккаунта. При разрыве в полёте или скачке координат возврат отключится.')
    local labels={teleport=u8'Проверка телепорта',teleported=u8'Шахта достигнута',teleportFailed=u8'Перемещение не подтверждено',busy=u8'Перемещение занято или бот на паузе',roof=u8'Сверху препятствие. Выйдите на открытое место',
        controls=u8'Закройте чат и диалоги, выйдите из транспорта',
        countdown=u8'Проверка перед взлётом (3 с)',already=u8'Вы уже на шахте',
        cancelled=u8'Полёт отменён',badRoute=u8'Первая точка маршрута вне шахты',
        velocity=u8'Недоступна функция setCharVelocity',interiorApi=u8'Недоступна функция getActiveInterior',
        spawnApi=u8'Недоступна функция sampIsLocalPlayerSpawned',locked=u8'Возврат остановлен. Нажмите Стоп, затем Запустить',abort=u8'Аварийное снижение',rise=u8'Взлёт',cruise=u8'Полёт к шахте',land=u8'Снижение',
        landed=u8'Посадка завершена',interior=u8'Выйдите из интерьера',
        obstacle=u8'Путь закрыт. Доберитесь до шахты вручную',startup=u8'Запуск',offline=u8'Нет соединения',restart=u8'Рестарт сервера',
        retry=u8'Повторное подключение',limit=u8'Лимит попыток',spawn=u8'Ожидание входа',
        travel=u8'Ожидание прибытия на шахту',online=u8'В игре',server=u8'Проверьте сервер',
        unsupported=u8'Недоступно подключение через SAMPFUNCS',error=u8'Ошибка подключения'}
    local label=labels[r.state] or r.state
    if not r.blocked and r.notice then label=labels[r.notice] or label end
    if r.state=='retry' or r.state=='restart' then
        local remaining=math.max(0,r.nextAt-ostime())
        label=label..sfmt(u8'   Попыток: %d',r.attempts)..(r.restart and '' or '/6')
        if remaining>0 then label=label..sfmt(u8'   Через %d с',remaining) end
    end
    imgui.TextColored(r.blocked and COL_WARN or COL_OK,label)
end

function oreLib.setSession(on)
    oreLib.link.locked=false
    oreLib.link.notice=nil
    if not on and (oreLib.link.manual or oreLib.link.requested) then
        if oreLib.link.flying then oreLib.link.flying.phase='abort'
        else oreLib.endManual('cancelled') end
    end
    ui.autoroute.v = on; ui.automine.v = on
    cfg.adv.autoroute = on; cfg.main.automine = on; saveCfg()
    oreLib.recovery.untilAt = 0
    if on then
        oreLib.lastDigAttempt = -math.huge
        ui.bot_paused = false
        oreLib.stop.reason = nil; oreLib.stop.at = 0; oreLib.stop.detail = nil
    else
        oreLib.releaseInput()
    end
    if on then
        sampAddChatMessage(u8:decode(u8'{00FF00}[Miner] Шахта ВКЛ: бег по кругу + авто-ALT. /bot - пауза, /miner - меню.'), -1)
    else
        sampAddChatMessage(u8:decode(u8'{FFAA00}[Miner] Шахта ВЫКЛ.'), -1)
    end
end

function oreLib.sessionHeader(width, panels)
    local running = ui.autoroute.v or ui.automine.v
    local paused = running and ui.bot_paused
    local status = not running and u8'Остановлен' or (paused and u8'Пауза' or u8'Работает')
    imgui.PushStyleColor(imgui.Col.Button, running and imgui.ImVec4(0.48,0.18,0.22,1) or COL_ON)
    imgui.PushStyleColor(imgui.Col.ButtonHovered, running and imgui.ImVec4(0.60,0.23,0.28,1) or COL_ONH)
    if imgui.Button((running and u8'Остановить' or u8'Запустить') .. '##power',imgui.ImVec2(120,32)) then
        oreLib.setSession(not running)
    end
    imgui.PopStyleColor(2)
    if running then
        imgui.SameLine()
        if imgui.Button(paused and u8'Продолжить##session' or u8'Пауза##session',imgui.ImVec2(110,32)) then
            ui.bot_paused = not ui.bot_paused
            if ui.bot_paused then oreLib.releaseInput() end
        end
    end
    if width >= 390 then imgui.SameLine() end
    imgui.TextColored(paused and COL_WARN or (running and COL_OK or COL_DIM),status)
    if width >= 590 then
        local t = floor(osclock()-sessionStart)
        imgui.SameLine()
        imgui.TextColored(COL_DIM,sfmt(u8'Сессия  %02d:%02d:%02d',floor(t/3600),floor(t/60)%60,t%60))
    end
    local stats, patrol = oreLib.summary, oreLib.patrol
    local total = 0
    for i=0,5 do total = total + (_G.minedStats[i] or 0) end
    local labels = {u8'Видно руды',u8'Таймеры',u8'До 3 минут',u8'Добыто'}
    local values = {stats.ready,stats.mined,stats.soon,total}
    local cols = width >= 580 and 4 or 2
    local w = floor((width - 10*(cols-1))/cols)
    for i=1,4 do
        if (i-1)%cols ~= 0 then imgui.SameLine() end
        if panels then imgui.BeginChild('##stat'..i,imgui.ImVec2(w,72),true) end
        imgui.TextColored(COL_DIM,labels[i])
        if not panels then imgui.SameLine() end
        imgui.TextColored(i==3 and COL_AMBER or COL_MINT,tostring(values[i] or 0))
        if panels then imgui.EndChild() end
    end
    if not running and oreLib.stop.detail and oreLib.stop.detail ~= '' then
        imgui.TextWrapped(sfmt(u8'Причина остановки: %s', u8(oreLib.stop.detail)))
    elseif running and oreLib.recovery.active then
        imgui.TextColored(COL_WARN, u8'Возврат к цели')
    elseif running and osclock() < oreLib.recovery.untilAt then
        imgui.TextColored(COL_WARN, u8'Жду, пока персонаж встанет')
    elseif not oreLib.scan.ok then
        imgui.TextColored(COL_WARN, u8'Скан шахты устарел')
    elseif running and not paused and patrol.mode == 'forecast' then
        imgui.TextColored(COL_MINT, sfmt(u8'Точка %d    До появления руды %d с',
            patrol.index, math.max(0, patrol.at - ostime())))
    end
end

function imgui.OnDrawFrame()
    if not ui.window.v then return end
    if not themeApplied then themeApplied = true; applyTheme() end
    imgui.ShowCursor = true
    local sw,sh = 1280,720
    if getScreenResolution then sw,sh=getScreenResolution() end
    local w,h = math.min(810,sw-32), math.min(620,sh-48)
    imgui.SetNextWindowSize(imgui.ImVec2(w,h), imgui.Cond.FirstUseEver)
    imgui.SetNextWindowPos(imgui.ImVec2(floor((sw-w)/2),floor((sh-h)/2)),imgui.Cond.FirstUseEver)
    if imgui.Begin('ARIZONA MINER    /    3.4.4###miner_dashboard', ui.window, imgui.WindowFlags.NoCollapse) == false then
        imgui.End()
        return
    end
    local width = imgui.GetWindowWidth()-54
    local panels = imgui.BeginChild and imgui.EndChild and width >= 360
    local sidebar = panels and width >= 680
    oreLib.sessionHeader(width,panels)
    imgui.Separator()
    if sidebar then imgui.BeginChild('##menu',imgui.ImVec2(178,0),true) end
    drawTabs(sidebar,sidebar and 134 or width)
    if sidebar then imgui.EndChild(); imgui.SameLine() end
    if panels then imgui.BeginChild('##settings'..activeTab,imgui.ImVec2(0,0),true) end
    imgui.TextColored(COL_MINT,TABS[activeTab])
    if activeTab ~= 3 and activeTab ~= 7 then
        local route = cfg.routes.active ~= '' and u8(cfg.routes.active) or u8'Встроенный'
        imgui.TextWrapped(sfmt(u8'Маршрут: %s',route))
    end
    imgui.Separator()
    imgui.Spacing()
    -- ===== Tab Content =====
    if activeTab == 1 then
        -- ===== Основное =====
        if uiToggle(u8'Автоеда', food.enabled) then
            cfg.auto.eat_enabled = food.enabled.v
            food.step = nil
            saveCfg()
        end
        if food.enabled.v then
            if food.packetUnavailable then
                imgui.TextWrapped(u8'Автоеда: недоступно чтение сытости. Проверьте moonloader.log.')
            elseif food.value then
                imgui.Text(sfmt(u8'Сытость: %d%% (порог %d%%)', food.value, food.threshold.v))
                if osclock() - food.at > 600 then
                    imgui.TextWrapped(u8'Данные сытости устарели. Ожидаю обновления HUD.')
                end
            else
                imgui.TextWrapped(u8'Автоеда: ожидаю обновление сытости от HUD.')
            end
            if imgui.Button(u8'Еда: ' .. food.names[food.method.v]) then
                food.method.v = food.method.v % #food.names + 1
                cfg.auto.eat_method = food.method.v
                food.step = nil
                saveCfg()
            end
            if food.method.v == 7 then
                imgui.TextWrapped(u8'Назначьте обед на цифровую клавишу в игре. Восстанавливает 50 голода.')
                if imgui.SliderInt(u8'Клавиша обеда (0 = выкл.)', food.lunchKey, 0, 9) then
                    cfg.auto.lunch_key = food.lunchKey.v
                    saveCfg()
                end
            end
            if imgui.SliderInt(u8'Сытость (%)', food.threshold, 1, 99) then
                cfg.auto.eat_threshold = food.threshold.v
                saveCfg()
            end
        end
        if uiToggle(u8'Бег CJ', ui.cjrun)                    then cfg.main.cjrun     = ui.cjrun.v;     saveCfg() end
        if uiToggle(u8'Бесконечный бег', ui.infrun)          then cfg.main.infrun    = ui.infrun.v;    saveCfg() end
        if uiToggle(u8'Прерывать анимацию падения', ui.antifail)           then cfg.main.antifail  = ui.antifail.v;  saveCfg() end
        if uiToggle(u8'Автодобыча (ALT)', ui.automine) then cfg.main.automine  = ui.automine.v;  saveCfg() end
        if uiToggle(u8'Своя скорость бега', ui.fastwalk)   then cfg.main.fastwalk  = ui.fastwalk.v;  saveCfg() end
        if ui.fastwalk.v then
            imgui.Spacing()
            imgui.PushItemWidth(200)
            if imgui.SliderFloat(u8'Скорость бега', ui.walkspeed, 1.0, 3.0, '%.2fx') then
                cfg.main.walkspeed = ui.walkspeed.v; saveCfg()
            end
            imgui.PopItemWidth()
        end
        if uiToggle(u8'Авто-прыжок при беге (Bhop)', ui.autohop) then cfg.adv.autohop = ui.autohop.v; saveCfg() end
        if uiToggle(u8'Анти-AFK (микро-шаг при простое)', ui.noafk) then cfg.adv.noafk = ui.noafk.v; saveCfg() end
        if ui.automine.v then
            imgui.Spacing()
            imgui.PushItemWidth(200)
            if imgui.SliderFloat(u8'Интервал ALT, с', ui.alt_gap, 0.25, 1.5, '%.2f с') then
                cfg.adv.alt_gap = ui.alt_gap.v; saveCfg()
            end
            imgui.PopItemWidth()
        end
    elseif activeTab == 2 then
        -- ===== ESP =====
        if uiToggle(u8'Подсветка руды до 150 м', ui.esp_basic) then cfg.main.esp_basic = ui.esp_basic.v; saveCfg() end
        if uiToggle(u8'Таймеры за пределами видимости', ui.esp_smart)    then cfg.adv.esp_smart  = ui.esp_smart.v;  saveCfg() end
        imgui.TextWrapped(u8'Для известных точек видно время до появления руды.')
        imgui.Spacing()
        if uiToggle(u8'Трассеры до руды (линии)', ui.render_lines) then cfg.main.render_lines = ui.render_lines.v; saveCfg() end
        if uiToggle(u8'Статистика руд (HUD)', ui.stats)            then cfg.main.stats        = ui.stats.v;        saveCfg() end
        imgui.Spacing()
        imgui.PushItemWidth(130)
        if imgui.InputInt(u8'Спавн таймер (сек)', ui.spawn_time) then cfg.main.spawn_time = ui.spawn_time.v; saveCfg() end
        imgui.PopItemWidth()
    elseif activeTab == 3 then
        -- ===== Авто =====
        oreLib.linkMenu()
        imgui.Separator()
        if uiToggle(u8'Авто-маршрут', ui.autoroute) then cfg.adv.autoroute = ui.autoroute.v; saveCfg() end
        local forecast = oreLib.forecastToggle
        if uiToggle(u8'Патруль по таймерам руды', forecast) then
            cfg.adv.forecast_patrol = forecast.v; saveCfg()
        end
        imgui.TextWrapped(u8'Бот идёт к доступной руде. Пока её нет, он продолжает круг с учётом таймеров.')
        imgui.Spacing()
        imgui.Separator()
        imgui.Spacing()
        if uiToggle(u8'Автодобыча (ALT)', ui.automine) then cfg.main.automine = ui.automine.v; saveCfg() end
        imgui.TextWrapped(u8'Авто-копает руду рядом, имитируя нажатие ALT.')
        imgui.Spacing(); imgui.Separator(); imgui.Spacing()
        local an = (cfg.routes.active ~= '' and u8(cfg.routes.active)) or u8'стандартный'
        imgui.TextWrapped(sfmt(u8'Активный маршрут: %s (%d точек)', an, #MINE_ROUTE))
        imgui.TextWrapped(u8'Запись, выбор и удаление маршрутов — на вкладке "Маршруты".')
    elseif activeTab == 4 then
        -- ===== База =====
        imgui.TextColored(COL_MINT, sfmt(u8'Точек в базе: %d', oreCount))
        imgui.TextColored(COL_AMBER, sfmt(u8'Модели руды: %s', oreLib.str()))
        imgui.TextWrapped(u8'Новую модель можно добавить в чате: /oreadd <номер> (или она определится сама при добыче).')
        imgui.Spacing()
        imgui.TextColored(COL_DIM, sfmt(u8'Примерных таймеров: %d', oreLib.summary.observed or 0))
        if imgui.Button(u8'Экспорт базы', imgui.ImVec2(-1, 30)) then dbExport() end
        if imgui.Button(u8'Импорт (слияние)', imgui.ImVec2(-1, 30)) then
            dbImport(getWorkingDirectory() .. '\\config\\miner_import.dat')
        end
        imgui.Spacing()
        imgui.TextDisabled(u8'Для импорта положи файл в config\\miner_import.dat')
    elseif activeTab == 5 then
        -- ===== Таймер (авто-калибровка) =====
        if spawnSamples.count > 0 then
            local avg = floor(spawnSamples.sum / spawnSamples.count)
            imgui.Text(sfmt(u8'Замеров: %d    Среднее: %dс    Текущий: %dс',
                spawnSamples.count, avg, cfg.main.spawn_time))
            imgui.Spacing()
            imgui.ProgressBar(mmin(1.0, spawnSamples.count / 3), imgui.ImVec2(-1, 18),
                sfmt('%d/3', spawnSamples.count))
            imgui.Spacing()
            if spawnSamples.count >= 3 then
                imgui.TextColored(COL_OK, u8'Таймер откалиброван автоматически')
            else
                imgui.TextColored(COL_AMBER, u8'Накапливаем замеры...')
            end
        else
            imgui.TextDisabled(u8'Нет замеров. Играй — скрипт сам замеряет время респавна.')
        end
        imgui.Spacing()
        if imgui.Button(u8'Сбросить замеры', imgui.ImVec2(-1, 26)) then
            spawnSamples.sum   = 0
            spawnSamples.count = 0
        end
    elseif activeTab == 6 then
        -- ===== Доход =====
        imgui.TextWrapped(u8'Задай цену за 1 шт. каждого типа руды. Доход считается из добытого за сессию.')
        imgui.Spacing()
        imgui.PushItemWidth(140)
        if imgui.InputInt(u8'Камень',  ui.p_stone)  then cfg.price.stone  = ui.p_stone.v;  saveCfg() end
        if imgui.InputInt(u8'Бронза',  ui.p_bronze) then cfg.price.bronze = ui.p_bronze.v; saveCfg() end
        if imgui.InputInt(u8'Серебро', ui.p_silver) then cfg.price.silver = ui.p_silver.v; saveCfg() end
        if imgui.InputInt(u8'Золото',  ui.p_gold)   then cfg.price.gold   = ui.p_gold.v;   saveCfg() end
        if imgui.InputInt(u8'Металл',  ui.p_metal)  then cfg.price.metal  = ui.p_metal.v;  saveCfg() end
        imgui.PopItemWidth()
        imgui.Spacing(); imgui.Separator(); imgui.Spacing()
        local pr = { cfg.price.stone, cfg.price.bronze, cfg.price.silver, cfg.price.gold, cfg.price.metal }
        local income, total = 0, _G.minedStats[0] or 0
        for i = 1, 5 do
            local m = _G.minedStats[i] or 0
            total  = total + m
            income = income + m * (pr[i] or 0)
        end
        local hrs = mmax(0.0167, (osclock() - sessionStart) / 3600.0)
        imgui.TextColored(COL_MINT, sfmt(u8'Доход за сессию: %d', income))
        imgui.TextColored(COL_AMBER, sfmt(u8'Доход в час: %.0f', income / hrs))
        imgui.TextDisabled(sfmt(u8'Добыто всего: %d шт.', total))
    elseif activeTab == 7 then
        -- ===== Маршруты =====
        local an = (cfg.routes.active ~= '' and u8(cfg.routes.active)) or u8'стандартный'
        imgui.TextWrapped(sfmt(u8'Активный: %s  (%d точек)', an, #MINE_ROUTE))
        imgui.Spacing()
        if recording then
            imgui.TextColored(COL_AMBER, sfmt(u8'ЗАПИСЬ... точек: %d', #recRoute))
            if imgui.Button(u8'Остановить и сохранить', imgui.ImVec2(-1, 30)) then
                recording = false
                local nm = uiRouteName()
                if nm == '' then nm = u8:decode(u8'маршрут') .. tostring(#routesList() + 1) end
                if #recRoute > 1 and saveRouteAs(nm, recRoute) then
                    sampAddChatMessage(u8:decode(u8'{00FF00}[Miner] Маршрут сохранён: ') .. nm .. u8:decode(sfmt(u8' (%d точек)', #recRoute)), -1)
                else
                    sampAddChatMessage(u8:decode(u8'{FF4444}[Miner] Мало точек, маршрут не сохранён'), -1)
                end
            end
        else
            if routeNameBuf then
                imgui.Text(u8'Имя нового маршрута:')
                imgui.PushItemWidth(-1)
                pcall(imgui.InputText, '##rname', routeNameBuf)
                imgui.PopItemWidth()
            end
            if imgui.Button(u8'Записать маршрут', imgui.ImVec2(-1, 30)) then
                recRoute = {}; recording = true
                sampAddChatMessage(u8:decode(u8'{00FFFF}[Miner] Запись маршрута началась. Пробеги круг и нажми "Остановить и сохранить".'), -1)
            end
            imgui.TextDisabled(u8'Имя можно задать в чате: /minerec имя  (стоп: /minerec)')
        end
        imgui.Spacing(); imgui.Separator(); imgui.Spacing()
        imgui.TextColored(COL_MINT, u8'Сохранённые маршруты:')
        imgui.Spacing()
        local lst = routesList()
        if #lst == 0 then
            imgui.TextDisabled(u8'Пока нет. Запиши первый маршрут выше.')
        else
            for i = 1, #lst do
                local nm = lst[i]
                local isAct = (cfg.routes.active == nm)
                if isAct then
                    imgui.PushStyleColor(imgui.Col.Button, COL_ON)
                    imgui.PushStyleColor(imgui.Col.ButtonHovered, COL_ONH)
                    imgui.PushStyleColor(imgui.Col.ButtonActive, COL_ONH)
                end
                if imgui.Button(((isAct and u8'> ' or '') .. u8(nm)) .. '##sel' .. i, imgui.ImVec2(-66, 26)) then
                    selectRoute(nm)
                end
                if isAct then imgui.PopStyleColor(3) end
                imgui.SameLine()
                if imgui.Button('X##del' .. i, imgui.ImVec2(54, 26)) then
                    deleteRoute(nm)
                end
            end
        end
    elseif activeTab == 8 then
        -- ===== Авто-ответ =====
        imgui.TextColored(COL_MINT, u8'Авто-ответ в /b чат')
        imgui.Spacing()
        if uiToggle(u8'Включить авто-ответ', ui.auto_respond) then
            cfg.auto.auto_respond = ui.auto_respond.v
            saveCfg()
        end
        imgui.Spacing()
        if ui.auto_respond.v then
            imgui.TextColored(COL_OK, u8'Статус: Активен')
        else
            imgui.TextColored(COL_DIM, u8'Статус: Отключен')
        end
        imgui.Spacing()
        imgui.Separator()
        imgui.Spacing()
        imgui.TextColored(COL_AMBER, u8'Фразы для ответа:')
        imgui.Spacing()
        imgui.PushItemWidth(-1)
        imgui.TextDisabled(u8'Пример: Я тут, да здесь...')
        if imgui.InputText('##auto_resp_str', ui.auto_respond_text) then
            local raw = ffi.string(ui.auto_respond_text.v)
            cfg.auto.auto_respond_text = u8:decode(raw)
            saveCfg()
        end
        imgui.PopItemWidth()
        imgui.Spacing()
        imgui.TextColored(COL_DIM, u8'Укажите варианты через запятую,')
        imgui.TextColored(COL_DIM, u8'бот выберет один случайно.')
        imgui.Spacing()
        imgui.Separator()
        imgui.Spacing()
        imgui.TextColored(COL_AMBER, u8'Настройки:')
        imgui.Spacing()
        imgui.PushItemWidth(200)
        if imgui.SliderInt(u8'Задержка (сек)##autodelay', ui.auto_respond_delay, 1, 15) then
            cfg.auto.auto_respond_delay = ui.auto_respond_delay.v
            autoRespondCooldown = ui.auto_respond_delay.v
            saveCfg()
        end
        imgui.PopItemWidth()
        imgui.Spacing()
        imgui.Separator()
        imgui.Spacing()
        imgui.PushStyleColor(imgui.Col.Button, COL_ON)
        imgui.PushStyleColor(imgui.Col.ButtonHovered, COL_ONH)
        imgui.PushStyleColor(imgui.Col.ButtonActive, imgui.ImVec4(0.35, 0.85, 0.73, 1.00))
        if imgui.Button(u8'Отправить сейчас##mansend', imgui.ImVec2(-1, 32)) then
            sendRandomResponse()
        end
        imgui.PopStyleColor(3)
        imgui.Spacing()
        imgui.TextColored(COL_DIM, u8'Авто-ответ срабатывает при')
        imgui.TextColored(COL_DIM, u8'входящем сообщении в /b чат.')
    end
    if panels then imgui.EndChild() end
    imgui.End()
end
_G.minedStats = _G.minedStats or { [0]=0, [1]=0, [2]=0, [3]=0, [4]=0, [5]=0 }
local WALK_ANIMS = {
    {'PED', 'WALK_player'}, {'PED', 'WALK_civi'}, {'PED', 'WALK_fat'}, {'PED', 'WALK_old'},
    {'PED', 'WALK_armed'}, {'PED', 'WALK_start'}, {'PED', 'RUN_player'}, {'PED', 'RUN_civi'},
    {'PED', 'RUN_fat'}, {'PED', 'RUN_old'}, {'PED', 'RUN_armed'}, {'PED', 'sprint_civi'},
    {'PED', 'sprint_panic'}, {'PED', 'JOG_playerA'}, {'PED', 'WOMAN_walksexy'},
    {'PED', 'WOMAN_walkshop'}, {'PED', 'WOMAN_runsexy'}, {'PED', 'WOMAN_runfat'},
}
-- Draw a single ore's ESP. Defined once (not per-frame) to avoid closure allocations.
local function drawOreEsp(k, d, px, py, pz, now)
    local dist = getDist(px, py, pz, d.x, d.y, d.z)
    if dist >= 150.0 then return end
    local dtype   = d.type or 0
    local spawnT  = tonumber(cfg.main.spawn_time) or 380
    local st, eta = oreLib.spotState(d, now, spawnT)
    local active  = (st == 'active')
    local tag     = oreTypeTag[dtype] or u8'Руда'
    local baseCol = oreTypeColor[dtype] or 0xFFFFFFFF
    local remain    = (st == 'mined') and eta or 0
    local timerKnown = (st == 'mined')
    local drawIt, txt, col, lineCol, drawLine, progress = false, '', 0xFFFFFFFF, 0xFFFFFFFF, false, nil
    if active then
        if ui.esp_basic.v or ui.esp_smart.v then
            drawIt = true
            txt    = sfmt('%s [%.0fm]', tag, dist)
            col    = applyDistAlpha(baseCol, dist, 5.0, 150.0)
            if ui.render_lines.v then
                drawLine = true
                lineCol  = applyDistAlpha(0xFF00FF00, dist, 5.0, 150.0)
            end
        end
    elseif ui.esp_smart.v then
        -- Точки спавна. Таймер показываем ТОЛЬКО если руду добыли (d.timer == true).
        if timerKnown and remain > -60 then
            drawIt = true
            local rawProgress = mmax(0.0, mmin(1.0, 1.0 - remain / spawnT))
            if remain > 60 then
                col = applyDistAlpha(0xAAFFFFFF, dist, 5.0, 150.0)
            elseif remain > 15 then
                col = applyDistAlpha(0xAAFFFF00, dist, 5.0, 150.0)
            elseif remain > 0 then
                col = applyDistAlpha(0xAAAA00FF, dist, 5.0, 150.0)
            else
                col = applyDistAlpha(0xAAFF0000, dist, 5.0, 150.0)
                rawProgress = 1.0
            end
            txt = sfmt('%s: спавн %dс [%.0fm]', tag, mmax(0, floor(remain)), dist)
            progress = rawProgress
            if ui.render_lines.v then
                drawLine = true
                lineCol  = col
            end
        else
            drawIt = true
            col = applyDistAlpha(0x66CCCCCC, dist, 5.0, 150.0)
            txt = sfmt('%s [%.0fm]', u8'точка спавна', dist)
        end
    end
    if not drawIt then return end
    local sx, sy
    if isPointOnScreen(d.x, d.y, d.z, 0.0) then
        sx, sy = convert3DCoordsToScreen(d.x, d.y, d.z)
    end
    if not sx and drawLine then
        local cx, cy, cz = getActiveCameraCoordinates()
        local tx, ty, tz = getActiveCameraPointAt()
        local fx, fy, fz = tx-cx, ty-cy, tz-cz
        local dx, dy, dz = d.x-cx, d.y-cy, d.z-cz
        local dot = fx*dx + fy*dy + fz*dz
        if dot > 0.1 then
            local fLen = sqrt(fx*fx + fy*fy + fz*fz)
            fx, fy, fz = fx/fLen, fy/fLen, fz/fLen
            local rx2, ry2 = fy, -fx
            local rLen = sqrt(rx2*rx2 + ry2*ry2)
            rx2, ry2 = rx2/rLen, ry2/rLen
            local ux, uy, uz = ry2*fz, -rx2*fz, rx2*fy - ry2*fx
            local projF = fx*dx + fy*dy + fz*dz
            local projR = rx2*dx + ry2*dy
            local projU = ux*dx + uy*dy + uz*dz
            local resX, resY = getScreenResolution()
            local tanH   = math.tan(70.0 * pi / 360.0)
            local aspect = resX / resY
            sx = resX/2.0 + (projR / (projF * tanH * aspect)) * (resX/2.0)
            sy = resY/2.0 - (projU / (projF * tanH)) * (resY/2.0)
        end
    end
    if sx and sy then
        local bsx, bsy
        if drawLine then
            bsx, bsy = convert3DCoordsToScreen(px, py, pz - 1.0)
        end
        local flashT = 0.0
        local ft = oreSpawnFlash[k]
        if ft then
            local elapsed = osclock() - ft
            if elapsed < 1.5 then
                flashT = 1.0 - elapsed / 1.5
            else
                oreSpawnFlash[k] = nil
            end
        end
        drawEspMarker(sx, sy, col, txt, lineCol, drawLine, bsx, bsy, flashT, progress)
    end
end
-- Остановка сессии по официальному уведомлению администратора (фриз/наблюдение).
-- Повторное уведомление не создаёт второй отчёт; снятие фриза не возобновляет бота — только /mine вручную.
oreLib.adminStop = function(code, text)
    if oreLib.stop.reason then return end
    oreLib.stop.reason = code
    oreLib.stop.at = os.time()
    oreLib.stop.detail = tostring(text or '')
    oreLib.releaseInput()
    ui.autoroute.v = false; ui.automine.v = false
    cfg.adv.autoroute = false; cfg.main.automine = false
    ui.bot_paused = false
    saveCfg()
    local px, py, pz = 0, 0, 0
    pcall(function() px, py, pz = getCharCoordinates(PLAYER_PED) end)
    local detail = oreLib.stop.detail:gsub('[\r\n]+', ' ')
    local rep_txt = 'reason=' .. code .. '\ntime=' .. tostring(oreLib.stop.at) .. '\ndetail=' .. detail
        .. '\nplayer=' .. string.format('%.2f,%.2f,%.2f', px, py, pz) .. '\n'
    pcall(function()
        local f = io.open(getWorkingDirectory() .. '\\config\\ai_stop_report.txt', 'w')
        if f then f:write(rep_txt); f:close() end
    end)
    oreLib.log('[STOP] ' .. code .. ': ' .. detail)
    local label = (code == 'admin_freeze') and 'заморозка администратором' or 'наблюдение администратора (спек)'
    sampAddChatMessage(u8:decode(u8'{FF4444}[Miner] Остановка: ') .. label .. u8:decode(u8'. Сессия завершена. /mine - запустить вручную.'), -1)
end
-- Keep each startup phase below the LuaJIT closure upvalue limit.
function oreLib.initialize()
    font      = renderCreateFont('Arial', 10, 5)
    fontSmall = renderCreateFont('Arial', 9, 5)
    sampRegisterChatCommand('miner', function() ui.window.v = not ui.window.v; imgui.ShowCursor = ui.window.v end)
    sampRegisterChatCommand('mine', function()
        oreLib.setSession(not (ui.autoroute.v and ui.automine.v))
    end)
    sampRegisterChatCommand('bot', function()
        ui.bot_paused = not ui.bot_paused
        if ui.bot_paused then
            sampAddChatMessage(u8:decode(u8'{FFAA00}[Miner] Пауза - движение остановлено. /bot - продолжить.'), -1)
        else
            sampAddChatMessage(u8:decode(u8'{00FF00}[Miner] Продолжаю.'), -1)
        end
    end)
    sampRegisterChatCommand('status', function()
        local line = sfmt(u8'[Miner] шахта: %s | пауза: %s | модели руды: %s | точек в базе: %d',
            (ui.autoroute.v and not ui.bot_paused) and u8'ВКЛ' or u8'ВЫКЛ',
            ui.bot_paused and u8'ДА' or u8'НЕТ',
            oreLib.str(), oreCount)
        sampAddChatMessage(u8:decode(line), -1)
        sampAddChatMessage(sfmt('[Miner] NAV 3.1: %s | timers %d | paths %d | replans %d | blocks %d',
            oreLib.navStats.mode, oreLib.summary.mined or 0, oreLib.navStats.selected,
            oreLib.navStats.replans, oreLib.navStats.blocked), -1)
        if oreLib.stop.detail and oreLib.stop.detail ~= '' then
            sampAddChatMessage('{FFAA00}[Miner] ' .. oreLib.stop.detail, -1)
        end
    end)
    sampRegisterChatCommand('minediag', function()
        oreLib.flushLog()
        local base = getWorkingDirectory() .. '\\config\\'
        local out = io.open(base .. 'miner_diagnostic.txt', 'w')
        if not out then
            sampAddChatMessage('[Miner] Cannot write miner_diagnostic.txt', -1)
            return
        end
        local x, y, z = getCharCoordinates(PLAYER_PED)
        out:write('version=3.4.4\n', 'time=', tostring(ostime()), '\n',
            sfmt('player=%.1f,%.1f,%.1f\n', x, y, z),
            'link_state=',oreLib.link.state,' manual=',tostring(oreLib.link.manual==true),
            ' pending=',tostring(oreLib.link.pending==true),' auto_flight=',tostring(oreLib.link.flight.v),
            ' last=',tostring(oreLib.link.notice or '-'),'\n',
            'food_enabled=',tostring(food.enabled.v),' method=',tostring(food.method.v),
            ' threshold=',tostring(food.threshold.v),' satiety=',tostring(food.value or 'unknown'),
            ' age=',tostring(food.at and (osclock()-food.at) or 'unknown'),
            ' packet_error=',tostring(food.packetUnavailable==true),'\n',
            'ore_models=', oreLib.str(), '\n',
            'scan=', oreLib.scan.ok and 'ok' or 'error', '\n',
            'scan_age=', tostring(osclock() - (oreLib.scan.lastOkAt or 0)), '\n',
            'route=', tostring(oreLib.patrol.mode), '\n',
            'nav=', tostring(oreLib.navStats.mode), '\n')
        local log = io.open(base .. 'ai_log.txt', 'r')
        local ring, count = {}, 0
        if log then
            for line in log:lines() do
                if line:find('[FOOD]', 1, true) or line:find('[LINK]', 1, true) or line:find('[ORE-CHECK]', 1, true) or line:find('[SPAWN]', 1, true)
                    or line:find('[TARGET]', 1, true) or line:find('[SCAN]', 1, true)
                    or line:find('[EDGE]', 1, true) or line:find('[NAV]', 1, true) then
                    count = count + 1
                    ring[(count - 1) % 500 + 1] = line
                end
            end
            log:close()
        end
        out:write('\n--- recent navigation events ---\n')
        for n = math.max(1, count - 499), count do
            out:write(ring[(n - 1) % 500 + 1], '\n')
        end
        out:close()
        sampAddChatMessage('[Miner] Diagnostic saved: moonloader/config/miner_diagnostic.txt', -1)
    end)
    sampRegisterChatCommand('oreadd', function(arg)
        local m = tonumber(tostring(arg or ''):match('%d+') or '')
        if m and oreLib.add(m) then
            sampAddChatMessage(u8:decode(sfmt(u8'{00FF00}[Miner] Модель руды %d добавлена. Модели: %s', m, oreLib.str())), -1)
        elseif m and oreLib.isOre(m) then
            sampAddChatMessage(u8:decode(sfmt(u8'{AAAAAA}[Miner] Модель %d уже в списке: %s', m, oreLib.str())), -1)
        else
            sampAddChatMessage(u8:decode(u8'{FF4444}[Miner] Использование: /oreadd 19906'), -1)
        end
    end)
    sampRegisterChatCommand('hospadd', function()
        local x, y, z = getCharCoordinates(PLAYER_PED)
        if oreLib.hosp.add(x, y, z) then
            sampAddChatMessage(u8:decode(u8'{00FF00}[Miner] Точка больницы добавлена (радиус ') .. tostring(tonumber(cfg.main.hospital_radius) or 12) .. ')', -1)
        else
            sampAddChatMessage(u8:decode(u8'{AAAAAA}[Miner] Точка больницы уже есть рядом.'), -1)
        end
    end)
    sampRegisterChatCommand('minetex', function()
        minetex = not minetex
        if minetex then
            sampAddChatMessage(u8:decode(u8'{00FFFF}[Miner] Отладка текстур ВКЛ — подойди к руде, имена текстур появятся в чате.'), -1)
        else
            sampAddChatMessage(u8:decode(u8'{AAAAAA}[Miner] Отладка текстур ВЫКЛ'), -1)
        end
    end)
    sampRegisterChatCommand('minerec', function(arg)
        arg = sanitizeName(arg or '')
        if recording then
            recording = false
            local nm = (arg ~= '' and arg) or (recName ~= '' and recName) or (u8:decode(u8'маршрут') .. tostring(#routesList() + 1))
            if #recRoute > 1 then
                local ok, saved = saveRouteAs(nm, recRoute)
                if ok then
                    sampAddChatMessage(u8:decode(u8'{00FF00}[Miner] Маршрут сохранён: ') .. saved .. u8:decode(sfmt(u8' (%d точек)', #recRoute)), -1)
                else
                    sampAddChatMessage(u8:decode(u8'{FF4444}[Miner] Не удалось сохранить маршрут'), -1)
                end
            else
                sampAddChatMessage(u8:decode(u8'{FF4444}[Miner] Мало точек, маршрут не сохранён'), -1)
            end
        else
            recRoute = {}; recName = arg; recording = true
            sampAddChatMessage(u8:decode(u8'{00FFFF}[Miner] Запись ВКЛ. Пробеги круг и введи /minerec для сохранения.'), -1)
        end
    end)
    dbLoad()
    local bundledRouteName = 'штатный патруль'
    if not loadRouteFile(bundledRouteName) then
        local previousRoute = cfg.routes.active
        saveRouteAs(bundledRouteName, MINE_ROUTE)
        if previousRoute and previousRoute ~= '' and previousRoute ~= bundledRouteName then
            selectRoute(previousRoute)
        end
    else
        routeLoadActive()
    end
    if ui.cjrun.v  then setAnimGroupForChar(PLAYER_PED, 'PLAYER') end
    do
        local logPath = getWorkingDirectory() .. '\\config\\ai_log.txt'
        local lf = io.open(logPath, 'r')
        if lf then
            local sz = lf:seek('end') or 0
            lf:close()
            if sz > 3 * 1024 * 1024 then os.remove(logPath) end
        end
    end
end

function oreLib.observedTimer(distance, observedAt, now)
    return distance <= 45 and observedAt ~= nil and now >= observedAt and now - observedAt <= 3
end

function oreLib.startScanning()
    -- Background DB thread
    lua_thread.create(function()
        local nearTrack = {}
        local prevPx, prevPy = nil, nil
        local prevMining = false
        local nearbyMining = {}
        local sfmt = string.format
        while true do
            wait(ui.autoroute.v and not ui.bot_paused and 90 or 500)
            while oreLib.link.blocked do
                nearTrack,nearbyMining,prevMining,prevPx,prevPy={},{},false,nil,nil
                wait(250)
            end
            local pool = getObjectPool()
            local curNear = {}
            local ppx, ppy, ppz = getCharCoordinates(PLAYER_PED)
            local playerAlive = not isCharDead(PLAYER_PED)
            local still = prevPx ~= nil and (abs(ppx - prevPx) + abs(ppy - prevPy)) < 1.2
            local miningNow = isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant')
            local activeNow = {}
            local scanOk = pool ~= nil and pool.nSize ~= nil and pool.nSize > 0 and pool.nSize <= 12000
                and pool.pObjects ~= nil and pool.byteMap ~= nil
            if scanOk then
                for i = 0, pool.nSize - 1 do
                    if band(pool.byteMap[i].nValue, 0x80) == 0 then
                        local ptr = pool.pObjects + i * 0x19C
                        local ent = ffi.cast('CEntityMin*', ptr)
                        local model = ent.nModelIndex
                        local x, y, z = getObjectPosition(ptr)
                        if x ~= 0 then
                            if oreLib.isOre(model) then
                                if oreLib.inMine(x, y, z) then
                                    local k = oreKey(x, y, z)
                                    if not oreInsert(k, { x=x, y=y, z=z, ls=ostime(), ct=0, type=0 }) then
                                        oreSetPosition(k, oreDB[k], x, y, z)
                                    end
                                    activeNow[k] = true
                                    curNear[sfmt('%.1f|%.1f|%.1f', x, y, z)] = model
                                end
                            elseif model == 19300 and oreLib.inMine(x, y, z) and oreLib.isMarkerPos(x, y, z) then
                                -- 19300 (blankmodel) — невидимая метка точки месторождения (НЕ руда):
                                -- только заводим/уточняем точку в базе, активность не выставляем.
                                local k = oreKey(x, y, z)
                                -- Existing records retain the real ore coordinates.
                                oreInsert(k, { x=x, y=y, z=z, ls=ostime(), ct=0, type=0 })
                            elseif playerAlive then
                                local dx, dy = x - ppx, y - ppy
                                if dx*dx + dy*dy < 12.25 and abs(z - ppz) < 2.5 then
                                    curNear[sfmt('%.1f|%.1f|%.1f', x, y, z)] = model
                                end
                            end
                        end
                    end
                end
            end
            -- Состояние скана: успешный скан (даже пустой) отличается от ошибки чтения пула.
            if oreLib.scan.ok ~= scanOk then
                oreLib.scan.ok = scanOk
                if scanOk then
                    oreLib.scan.error = nil
                    oreLib.log('[SCAN] пул объектов снова читается — состояние руды снова актуально')
                else
                    oreLib.scan.error = 'пул объектов недоступен (getObjectPool вернул nil или некорректный заголовок)'
                    oreLib.log('[SCAN] ошибка чтения пула объектов — данные о руде устарели, решения приостановлены')
                end
            end
            if scanOk then oreLib.scan.lastOkAt = osclock() end
            if scanOk then
                -- Авто-определение модели руды: игрок стоял рядом, играла анимация добычи, объект исчез -> запоминаем модель
                if still and playerAlive and (miningNow or prevMining) and oreLib.learnEnabled() and next(nearTrack) ~= nil then
                    for key, model in pairs(nearTrack) do
                        if curNear[key] == nil and not oreLib.isOre(model) then
                            local tx, ty, tz = key:match('([%d%.%-]+)|([%d%.%-]+)|([%d%.%-]+)')
                            tx, ty, tz = tonumber(tx), tonumber(ty), tonumber(tz)
                            if tx and ty and tz then
                                local ddx, ddy = tx - ppx, ty - ppy
                                if ddx*ddx + ddy*ddy < 16.0 and abs(tz - ppz) < 3.0 then
                                    if oreLib.add(model) then
                                        sampAddChatMessage(u8:decode(u8'{00FF00}[Miner] Руда определена: модель ') .. tostring(model) .. u8:decode(u8' (ore_models: ') .. oreLib.str() .. ')', -1)
                                    end
                                end
                            end
                        end
                    end
                end
                -- Активные руды — по фактическому наличию камней (3930) в пуле (activeNow).
                -- d.active — есть ли руда сейчас; d.timer — таймер респавна ТОЛЬКО для подтверждённой добычи нами.
                local px, py, pz = getCharCoordinates(PLAYER_PED)
                local changed = false
                local nowS = ostime()
                local nowClk = osclock()
                -- Record another player's mining animation near an active ore.
                -- A mere disappearance may be streaming, so it is not enough.
                pcall(function()
                    for _, ped in ipairs(getAllChars()) do
                        if ped ~= PLAYER_PED and doesCharExist(ped)
                            and isCharPlayingAnim(ped, 'BOMBER_plant') then
                            local x, y, z = getCharCoordinates(ped)
                            forEachOreNear(x, y, 2, function(key, ore)
                                if ore.active == true and getDist(x, y, z, ore.x, ore.y, ore.z) <= 3.5 then
                                    nearbyMining[key] = nowClk
                                end
                            end)
                        end
                    end
                end)
                for k, d in pairs(oreDB) do
                    local distToOre = getDist(px, py, pz, d.x, d.y, d.z)
                    if distToOre < 230.0 then
                        local isActive = activeNow[k] or false
                        local wasActive = d.active
                        d.active = isActive
                        if isActive then
                            if wasActive ~= true then
                                d.spawnAt = nowClk
                                routeBanned[k] = nil
                                if distToOre <= 12 then
                                    oreLib.log(sfmt('[SPAWN] %s distance=%.1f dz=%.1f', k, distToOre, d.z - pz))
                                end
                            end
                            d.ls = nowS
                            if d.ct ~= 0 then
                                local wasMined = (d.timer == true and d.timerSource ~= 'observed')
                                local realInterval = nowS - d.ct
                                if wasMined and realInterval > 30 and realInterval < 1200 then
                                    spawnSamples.sum   = spawnSamples.sum + realInterval
                                    spawnSamples.count = spawnSamples.count + 1
                                    if spawnSamples.count >= 3 then
                                        local avg = floor(spawnSamples.sum / spawnSamples.count)
                                        if abs(avg - cfg.main.spawn_time) > 5 then
                                            cfg.main.spawn_time  = avg
                                            ui.spawn_time.v      = avg
                                            saveCfg()
                                        end
                                    end
                                end
                                d.ct = 0
                                oreSpawnFlash[k] = osclock()
                                changed = true
                            end
                            if d.timer then d.timer = false; d.timerSource = nil; changed = true end
                            -- Keep the recent observation while the ore is still
                            -- present; the animation can end before disappearance.
                        else
                            if wasActive == true then
                                -- Руда была и исчезла (скан успешный). Различаем:
                                -- подтверждённая добыча игроком (наша цель и недавно жали ALT) -> таймер респавна;
                                -- просто исчезновение (другой игрок/десинк) -> пустая точка без прогноза.
                                d.ct = nowS
                                local confirmed = (lastRewardKey == k) and (nowClk - lastRewardT < 8.0)
                                local observed = oreLib.observedTimer(distToOre, nearbyMining[k], nowClk)
                                d.timer = (confirmed or observed) and true or false
                                d.timerSource = confirmed and 'confirmed' or (observed and 'observed' or nil)
                                if observed and not confirmed then
                                    oreLib.log(sfmt('[TIMER] observed player mining %s (estimate)', k))
                                end
                                nearbyMining[k] = nil
                                if confirmed then lastRewardKey = nil end
                                changed = true
                            elseif d.ct == 0 then
                                d.ct = nowS          -- впервые видим пустую точку: без таймера до первой добычи
                                d.timer = false
                                changed = true
                            end
                        end
                    else
                        d.active = false
                        nearbyMining[k] = nil
                    end
                end
                if changed then dbSaveDebounced() end
            end
            nearTrack = curNear
            prevPx, prevPy = ppx, ppy
            prevMining = miningNow
            -- Flush pending writes even when the most recent scan failed.
            if dbSavePending and (osclock() - lastDbSaveTime) > 5.0 then
                dbSavePending = not dbSave()
                lastDbSaveTime = osclock()
            end
        end
    end)
    -- Auto-Mine Thread
    lua_thread.create(function()
        local lastMine, lastAnimationAt = 0, -math.huge
        while true do
            wait(50)
            while oreLib.link.blocked do wait(250) end
            local now = osclock()
            if ui.automine.v and not ui.autoroute.v and isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant') then
                lastAnimationAt = now
            end
            if not food.step and now - lastAnimationAt >= 2.5 and freshOreScan() and ui.automine.v and not ui.autoroute.v and not ui.bot_paused
                and not isCharDead(PLAYER_PED) and not isCharInAnyCar(PLAYER_PED)
                and not oreLib.playerUnsteady() and not sampIsChatInputActive()
                and not sampIsDialogActive() and not isPauseMenuActive() then
                local px, py, pz = getCharCoordinates(PLAYER_PED)
                -- Only scan the grid cells around the player (ore must be < 3m).
                local near = false
                local pcx, pcy = gridCell(px), gridCell(py)
                for dx = -1, 1 do
                    local col = oreGrid[pcx + dx]
                    if col then
                        for dy = -1, 1 do
                            local cell = col[pcy + dy]
                            if cell then
                                for k in pairs(cell) do
                                    local d = oreDB[k]
                                    if d and d.active == true and getDist(px, py, pz, d.x, d.y, d.z) < 3.0 then
                                        near = true
                                    end
                                end
                            end
                        end
                    end
                end
                local trigger = near and (now - lastMine) > 1.2
                local sx, sy, sz = getCharVelocity(PLAYER_PED)
                local speed      = sqrt(sx*sx + sy*sy)
                if trigger and speed < 0.05 and not isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant') then
                    oreLib.lastDigAttempt = now
                    setGameKeyState(21, 255)
                    setVirtualKeyDown(18, true)
                    wait(100)
                    setVirtualKeyDown(18, false)
                    setGameKeyState(21, 0)
                    lastMine = osclock()
                end
            end
        end
    end)
end

-- Route edges are recorded walks, not a fully connected XY map. Never plan a
-- shortcut across two nearby points that may be on opposite sides of a ledge.
oreLib.nav = {}

-- GTA left stick: right is positive X, forward is negative Y. Project
-- the chosen world direction onto the current camera basis each frame.
function oreLib.nav.oreAxes(cx, cy, dx, dy)
    if not cx or not cy then return end
    local right, forward = cy*dx-cx*dy, cx*dx+cy*dy
    local norm = math.sqrt(right*right + forward*forward)
    if norm < 0.001 then return end
    return math.floor(128*right/norm+0.5), math.floor(-128*forward/norm+0.5)
end
function oreLib.nav.routePath(route, first, last, blocked, now)
    if not route or #route == 0 or not first or not last then return nil end
    local best
    for _, direction in ipairs({1, -1}) do
        local index, cost, indices = first, 0, {}
        for _ = 1, #route do
            if index == last then
                if not best or cost < best.length then
                    best = {indices = indices, length = cost, direction = direction}
                end
                break
            end
            local nextIndex = (index - 1 + direction) % #route + 1
            if blocked and (blocked[nextIndex] or 0) > (now or 0) then break end
            local a, b = route[index], route[nextIndex]
            local dx, dy, dz = b.x - a.x, b.y - a.y, b.z - a.z
            local segment = math.sqrt(dx * dx + dy * dy + dz * dz)
            if segment > 12 or math.abs(dz) > 2.5 then break end
            cost = cost + segment
            indices[#indices + 1] = nextIndex
            index = nextIndex
        end
    end
    return best
end

-- Prefix distances let ore scoring compare both directions in constant time.
-- The detailed waypoint list is built only after a target has been selected.
function oreLib.nav.routeMetrics(route, blocked, now)
    local length, bad = {[1] = 0}, {[1] = 0}
    for i = 1, #route do
        local nextIndex = i % #route + 1
        local a, b = route[i], route[nextIndex]
        local dx, dy, dz = b.x - a.x, b.y - a.y, b.z - a.z
        local segment = math.sqrt(dx * dx + dy * dy + dz * dz)
        local invalid = segment > 12 or math.abs(dz) > 2.5
            or (blocked and ((blocked[i] or 0) > now or (blocked[nextIndex] or 0) > now))
        length[i + 1] = length[i] + segment
        bad[i + 1] = bad[i] + (invalid and 1 or 0)
    end
    return {length = length, bad = bad, total = length[#route + 1],
        badTotal = bad[#route + 1]}
end

function oreLib.nav.routeCost(metrics, first, last)
    if first == last then return 0, 1 end
    local length, bad = metrics.length, metrics.bad
    local forward, badForward
    if last > first then
        forward = length[last] - length[first]
        badForward = bad[last] - bad[first]
    else
        forward = metrics.total - length[first] + length[last]
        badForward = metrics.badTotal - bad[first] + bad[last]
    end
    local reverse, badReverse = metrics.total - forward, metrics.badTotal - badForward
    if badForward == 0 and (badReverse > 0 or forward <= reverse) then return forward, 1 end
    if badReverse == 0 then return reverse, -1 end
    return nil
end

function oreLib.nav.routeAnchors(route, x, y, z, reach, laneClear, blocked, now, withObjects)
    local near = {}
    for i, wp in ipairs(route) do
        if math.abs(wp.z - z) <= 1.8 and (not blocked or (blocked[i] or 0) <= now) then
            local dx, dy = wp.x - x, wp.y - y
            local distance = math.sqrt(dx * dx + dy * dy)
            if distance <= reach then
                near[#near + 1] = {index = i, distance = distance, wp = wp}
            end
        end
    end
    table.sort(near, function(a, b) return a.distance < b.distance end)
    local result = {}
    for i = 1, math.min(8, #near) do
        local a = near[i]
        if laneClear(x, y, z, a.wp.x, a.wp.y, a.wp.z, withObjects) then
            result[#result + 1] = a
            if #result >= 2 then break end
        end
    end
    return result
end

function oreLib.nav.planOre(route, px, py, pz, ore, laneClear, blocked, now, cachedEntries, metrics, checkedDirect)
    local dx, dy = ore.x - px, ore.y - py
    local straight = math.sqrt(dx * dx + dy * dy)
    if not checkedDirect and straight <= 20 and laneClear(px, py, pz, ore.x, ore.y, ore.z, false) then
        return {mode = 'direct', score = straight}
    end
    if #route == 0 then return nil end
    local entries = cachedEntries or oreLib.nav.routeAnchors(
        route, px, py, pz, 10, laneClear, blocked, now, true)
    -- Test the final leg in the direction the player will actually walk.
    local exits = oreLib.nav.routeAnchors(
        route, ore.x, ore.y, ore.z, 7,
        function(x, y, z, tx, ty, tz)
            return laneClear(tx, ty, tz, x, y, z, false)
        end, blocked, now, false)
    local best
    for _, entry in ipairs(entries) do
        for _, exit in ipairs(exits) do
            local pathLength, direction, indices
            if metrics then
                pathLength, direction = oreLib.nav.routeCost(metrics, entry.index, exit.index)
            else
                local path = oreLib.nav.routePath(route, entry.index, exit.index, blocked, now)
                if path then
                    pathLength, direction, indices = path.length, path.direction, path.indices
                end
            end
            if pathLength then
                local score = entry.distance + pathLength + exit.distance
                if not best or score < best.score then
                    best = {mode = 'route', score = score, entry = entry.index,
                        indices = indices, direction = direction}
                end
            end
        end
    end
    return best
end

-- Nearby targets bypass route planning and its negative cache.
function oreLib.nav.pickCloseOre(candidates, x, y, z, radius, now, banned, occupied, clear, exclude)
    local eligible = {}
    for _, item in ipairs(candidates) do
        local ore, key = item.ore, item.key
        local dx, dy = ore.x - x, ore.y - y
        local squared = dx * dx + dy * dy
        if key ~= exclude and ore.active == true and math.abs(ore.z - z) <= 1.8
            and (banned[key] or 0) <= now and squared <= radius*radius then
            item.squared = squared
            eligible[#eligible+1] = item
        end
    end
    table.sort(eligible, function(a,b)
        if a.squared == b.squared then return a.key < b.key end
        return a.squared < b.squared
    end)
    for _, item in ipairs(eligible) do
        local ore = item.ore
        if not occupied(ore) and clear(x,y,z,ore.x,ore.y,ore.z,false) then
            return item.key
        end
    end
end

-- Keep walking through modest turns and avoid sprint switching each frame.
function oreLib.nav.movementDecision(alignment, wasMoving, wasSprinting, close, allowSprint, distance, sprintSafe, patrol, ore)
    local startAlignment = close and 0.96 or 0.94
    local keepAlignment = close and 0.86 or (patrol and 0.40 or 0.82)
    if alignment < (wasMoving and keepAlignment or startAlignment) then
        return false, false
    end
    local sprintAlignment = wasSprinting and 0.95 or 0.985
    local sprintDistance = ore and (wasSprinting and 2.7 or 3.5) or (wasSprinting and 4 or 6)
    local sprint = allowSprint and distance > sprintDistance
        and alignment >= sprintAlignment and sprintSafe
    return true, sprint
end

-- Aim a fixed distance along the polyline, interpolating inside the
-- last segment so the steering target moves continuously through bends.
function oreLib.nav.patrolAim(route, index, nextIndex, x, y, z, ahead, blocked, now, clear)
    local first = route[index]
    local point = first
    local left = ahead - math.sqrt((first.x-x)^2 + (first.y-y)^2)
    for _ = 1, math.min(8, #route-1) do
        if left <= 0 then break end
        local ni = nextIndex(index)
        local b = route[ni]
        local dx, dy, dz = b.x-point.x, b.y-point.y, b.z-point.z
        local length = math.sqrt(dx*dx+dy*dy)
        if length > 12 or math.abs(dz)>1.8 or (blocked[ni] or 0)>now then break end
        local t = math.min(1, left / math.max(length, 0.001))
        local tx, ty, tz = point.x+t*dx, point.y+t*dy, point.z+t*dz
        local ux, uy = tx-x, ty-y
        local fx, fy = first.x-x, first.y-y
        -- Keep the next waypoint inside the arrival radius of the chord.
        local proj = math.min(1, math.max(0, (fx*ux+fy*uy)/math.max(0.001,ux*ux+uy*uy)))
        if (fx-ux*proj)^2+(fy-uy*proj)^2 > 2.6^2 then break end
        point = {x=tx,y=ty,z=tz}
        index, left = ni, left-length
    end
    if point ~= first and clear(x,y,z,point.x,point.y,point.z,true) then return point end
    return first
end

function oreLib.nav.findReturnStep(trail, cursor, x, y, z, laneClear)
    while cursor > 0 do
        local step = trail[cursor]
        cursor = cursor - 1
        local dx, dy, dz = x - step.x, y - step.y, z - step.z
        local distance = math.sqrt(dx * dx + dy * dy + dz * dz)
        if distance > 2 and distance <= 15
            and laneClear(x, y, z, step.x, step.y, step.z, true) then
            return step, cursor
        end
    end
    return nil, cursor
end

function oreLib.startNavigation()
    -- Auto-Route Thread (HYBRID: follow patrol route + detour to ready ores; raycast "eyes")
    lua_thread.create(function()
        local DETOUR_RADIUS = 85.0   -- divert to a ready ore within this range of us
        local ROUTE_ARRIVE  = 3.0    -- waypoint "reached" distance
        local PROBE         = 2.4    -- "eyes" look-ahead distance (m)
        -- ---- camera-steer running ----
        local curAngle, tgtAngle, camActive = 0.0, 0.0, false
        local detourKey = nil
        local navBlocked = {}
        local activeRoute = MINE_ROUTE
        local navBlockedVersion = 0
        local orePlanCache = {}
        local trail, recoveringRoute = {}, false
        local movingForward, sprinting = false, false
        local function rememberStep(x, y, z)
            if recoveringRoute then return end
            local last = trail[#trail]
            if not last then
                trail[1] = {x = x, y = y, z = z}
                return
            end
            local distance = getDist(x, y, z, last.x, last.y, last.z)
            if distance >= 1.5 and distance <= 4 and abs(z - last.z) <= 1.2 then
                trail[#trail + 1] = {x = x, y = y, z = z}
                if #trail > 80 then table.remove(trail, 1) end
            end
        end
        local function routeAllowed()
            return not oreLib.link.blocked and ui.autoroute.v and not food.step and not ui.bot_paused and not isCharDead(PLAYER_PED)
                and not isCharInAnyCar(PLAYER_PED) and not sampIsChatInputActive()
                and not sampIsDialogActive() and not isPauseMenuActive()
        end
        local function canNavigate()
            return activeRoute == MINE_ROUTE and routeAllowed() and osclock() >= oreLib.recovery.untilAt and not oreLib.playerUnsteady()
        end

        local function setTargetAngle(a)
            tgtAngle = a
            while tgtAngle > 360 do tgtAngle = tgtAngle - 360 end
            while tgtAngle < 0   do tgtAngle = tgtAngle + 360 end
        end
        local lastCamT = osclock()
        local function smoothCam(ore)
            local nowT = osclock()
            local dt = nowT - lastCamT
            lastCamT = nowT
            if dt <= 0 then dt = 0.016 elseif dt > 0.12 then dt = 0.12 end
            local diff = tgtAngle - curAngle
            while diff > 180  do diff = diff - 360 end
            while diff < -180 do diff = diff + 360 end
            local maxRate = tonumber(cfg.adv.turn_rate) or 140.0
            local k = 1.0 - math.exp(-dt / (ore and 0.09 or 0.16))
            local step = diff * k
            local maxStep = maxRate * dt
            if step > maxStep then step = maxStep elseif step < -maxStep then step = -maxStep end
            curAngle = curAngle + step
            while curAngle > 360 do curAngle = curAngle - 360 end
            while curAngle < 0   do curAngle = curAngle + 360 end
            pcall(setCameraPositionUnfixed, 0, math.rad(curAngle - 90))
            camActive = true
        end
        local function syncCamAngle()
            pcall(function()
                local cx, cy, cz = getActiveCameraCoordinates()
                local tx, ty, tz = getActiveCameraPointAt()
                local dx, dy = tx - cx, ty - cy
                if abs(dx) + abs(dy) > 0.01 then
                    curAngle = oreLib.cameraHeading(dx, dy)
                end
            end)
        end
        local function stopMoving()
            movingForward, sprinting = false, false
            setGameKeyState(0, 0); setGameKeyState(1, 0); setGameKeyState(16, 0); setGameKeyState(2, 0)
        end
        local function recoverSideways(side)
            stopMoving()
            local key = side < 0 and 'a' or 'd'
            if not canNavigate() or not oreLib.cameraStepSafe(key, 1.5) then return end
            setGameKeyState(2, side)
            wait(250)
            setGameKeyState(2, 0)
        end
        local function releaseCam()
            if not camActive then return end
            stopMoving(); pcall(restoreCamera); camActive = false
        end
        -- ---- "eyes": ray ahead at chest height for walls / rock objects ----
        local function rayClearAhead(px, py, pz, vx, vy, dist, withObjects)
            local ok, hit = pcall(function()
                return (processLineOfSight(px, py, pz + 0.8,
                    px + vx * dist, py + vy * dist, pz + 0.8,
                    true, true, false, withObjects == true, false, false, false, false))
            end)
            return ok and not hit
        end
        local avoidSign = 1
        local avoidPoint = nil
        local avoidAngles = {24, 48, 72, 96, 120}
        local function chooseHeading(cx, cy, cz, dx, dy, withObjects, distance, context, closeApproach)
            local now = osclock()
            -- Recheck the direct line before following an old avoidance turn.
            if context == 'ore' and avoidPoint
                and rayClearAhead(cx,cy,cz,dx,dy,mmin(PROBE,distance),withObjects)
                and oreLib.groundCorridor(cx,cy,cz,dx,dy,mmin(1.4,distance)) then
                avoidPoint = nil
                return dx,dy
            end
            if avoidPoint and avoidPoint.context == context and now < avoidPoint.untilAt then
                local ax, ay = avoidPoint.x - cx, avoidPoint.y - cy
                local remaining = sqrt(ax * ax + ay * ay)
                if remaining > 0.6 then
                    ax, ay = ax / remaining, ay / remaining
                    local probe = mmin(PROBE, remaining)
                    if rayClearAhead(cx, cy, cz, ax, ay, probe, withObjects)
                        and oreLib.groundCorridor(cx, cy, cz, ax, ay, mmin(1.4, remaining)) then
                        return ax, ay
                    end
                end
            end
            avoidPoint = nil
            local groundDistance = mmin(1.4, distance)
            local sightDistance = mmin(PROBE, distance)
            if rayClearAhead(cx, cy, cz, dx, dy, sightDistance, withObjects)
                and oreLib.groundCorridor(cx, cy, cz, dx, dy, groundDistance) then
                return dx, dy
            end
            oreLib.noteEdge(cx, cy, cz, context)
            for _, mag in ipairs(avoidAngles) do
                if closeApproach and mag > 48 then break end
                for _, sign in ipairs({avoidSign, -avoidSign}) do
                    local r = math.rad(mag * sign)
                    local rx = dx * math.cos(r) - dy * math.sin(r)
                    local ry = dx * math.sin(r) + dy * math.cos(r)
                    if rayClearAhead(cx, cy, cz, rx, ry, sightDistance, withObjects)
                        and oreLib.groundCorridor(cx, cy, cz, rx, ry, groundDistance) then
                        avoidSign = sign
                        avoidPoint = {x = cx + rx * sightDistance, y = cy + ry * sightDistance,
                            context = context, untilAt = now + 2.2}
                        return rx, ry
                    end
                end
            end
        end
        local function faceDirection(vx, vy, ore)
            local ux, uy = oreLib.cameraDirection()
            local desired = oreLib.cameraHeading(vx, vy)
            if ux then
                local actual = oreLib.cameraHeading(ux, uy)
                local correction = (desired - actual + 180) % 360 - 180
                setTargetAngle(curAngle + correction)
            else
                setTargetAngle(desired)
            end
            smoothCam(ore)
            ux, uy = oreLib.cameraDirection()
            return ux and ux * vx + uy * vy or -1
        end

        local function steerAndMove(cx, cy, cz, vx, vy, distance, allowSprint, context, closeApproach)
            if not vx or not vy or abs(vx) + abs(vy) < 0.001 then
                stopMoving()
                return 'blocked'
            end
            local patrol = context:sub(1, 6) == 'route '
            local ore = context == 'ore'
            local alignment = faceDirection(vx, vy, ore)
            local side, forward
            if ore then
                local ax, ay = oreLib.cameraDirection()
                side, forward = oreLib.nav.oreAxes(ax, ay, vx, vy)
                if not side then stopMoving(); return 'turning' end
                -- The stick is aimed at the chosen direction, independently of camera yaw.
                alignment = 1
            end
            if patrol and movingForward and alignment < 0.82 then
                local ax, ay = oreLib.cameraDirection()
                if not ax or not rayClearAhead(cx, cy, cz, ax, ay, 1.6, true) then
                    stopMoving()
                    return 'turning'
                end
            end
            local walk = oreLib.nav.movementDecision(alignment, movingForward, sprinting,
                closeApproach, false, distance, false, patrol, ore)
            if not walk then
                stopMoving()
                return 'turning'
            end
            -- Check ground along the commanded movement, then current velocity.
            local function safeStep(length)
                if ore then return oreLib.groundCorridor(cx,cy,cz,vx,vy,length) end
                return oreLib.cameraStepSafe('w', length)
            end
            if not safeStep(mmin(1.4, distance)) then
                stopMoving()
                oreLib.noteEdge(cx, cy, cz, context)
                return 'blocked'
            end
            local mx, my = getCharVelocity(PLAYER_PED)
            local velocity = sqrt(mx * mx + my * my)
            if velocity > 0.08 and (mx * vx + my * vy) / velocity < 0.90
                and not oreLib.groundCorridor(cx, cy, cz, mx / velocity, my / velocity, 1.2) then
                stopMoving()
                oreLib.noteEdge(cx, cy, cz, context)
                return 'blocked'
            end
            local sprintSafe = allowSprint and distance > (ore and 2.7 or 4) and alignment >= 0.95
                and safeStep(3.2)
                and (not ore or rayClearAhead(cx,cy,cz,vx,vy,mmin(distance,3.2),not closeApproach))
            local shouldMove, nextSprint = oreLib.nav.movementDecision(alignment, movingForward, sprinting,
                closeApproach, allowSprint, distance, sprintSafe, patrol, ore)
            movingForward, sprinting = shouldMove, nextSprint
            setGameKeyState(0, side or 0)
            setGameKeyState(1, forward or (sprinting and -255 or -128))
            setGameKeyState(16, sprinting and 1 or 0)
            return 'moving'
        end
        -- Use short, checked links to the recorded route. This avoids treating
        -- an ore across a cliff as a nearby target just because XY is close.
        local function laneClear(x, y, z, tx, ty, tz, withObjects, oreTarget)
            if abs(tz - z) > 1.8 then return false end
            local dx, dy = tx - x, ty - y
            local distance = sqrt(dx * dx + dy * dy)
            if distance < 0.2 then return true end
            dx, dy = dx / distance, dy / distance
            -- Ore targets only require reaching mining distance. Probing inside
            -- the rock often reports no floor or a wall at the target itself.
            local probeDistance = oreTarget and mmax(0, distance - 1.0) or distance
            if probeDistance <= 0.2 then return true end
            return rayClearAhead(x, y, z, dx, dy, probeDistance, withObjects)
                and oreLib.groundCorridor(x, y, z, dx, dy, probeDistance)
        end
        local lastFullSearch = -math.huge
        local closeDiagnostics = {}
        local directChoice
        local function closeReadyOreKey(px, py, pz, radius, exclude)
            if not freshOreScan() then return nil end
            local candidates = {}
            forEachOreNear(px, py, ceil(radius / GRID_CELL), function(key, ore)
                if ore.active == true then candidates[#candidates + 1] = {key = key, ore = ore} end
            end)
            local chars
            local now = osclock()
            local chosen = oreLib.nav.pickCloseOre(candidates, px, py, pz, radius, now,
                routeBanned, function(ore)
                    if not chars then chars = getAllChars() end
                    return isOreOccupied(ore.x, ore.y, ore.z, chars)
                end, function(x, y, z, tx, ty, tz, objects)
                    return laneClear(x, y, z, tx, ty, tz, objects, true)
                end, exclude)
            if not chosen and not exclude then
                for _, item in ipairs(candidates) do
                    local ore, key = item.ore, item.key
                    local distance = getDist(px, py, pz, ore.x, ore.y, ore.z)
                    if distance <= radius and (not closeDiagnostics[key] or now - closeDiagnostics[key] >= 5) then
                        local reason
                        if abs(ore.z - pz) > 1.8 then reason = 'height'
                        elseif (routeBanned[key] or 0) > now then reason = 'cooldown'
                        else
                            if not chars then chars = getAllChars() end
                            if isOreOccupied(ore.x, ore.y, ore.z, chars) then reason = 'occupied'
                            elseif not laneClear(px, py, pz, ore.x, ore.y, ore.z, false, true) then reason = 'path_blocked' end
                        end
                        if reason then
                            closeDiagnostics[key] = now
                            oreLib.log(sfmt('[ORE-CHECK] %s dist=%.1f dz=%.1f reason=%s', key, distance, ore.z-pz, reason))
                        end
                    end
                end
            end
            if chosen and not exclude then
                local d = oreDB[chosen]
                directChoice = {key=chosen, at=now, scan=oreLib.scan.lastOkAt,
                    x=px,y=py,z=pz,tx=d.x,ty=d.y,tz=d.z}
            end
            return chosen
        end
        local function nearbyReadyOreKey(px, py, pz, radius)
            if not freshOreScan() then return nil end
            local close = closeReadyOreKey(px, py, pz, radius or 12)
            if close then return close end
            if radius then return nil end
            local clk = osclock()
            if clk - lastFullSearch < 0.4 then return nil end
            lastFullSearch = clk
            local candidates = {}
            for k, d in pairs(oreDB) do
                if d.active == true and abs(d.z - pz) < 4.5
                    and (routeBanned[k] or 0) <= clk then
                    local dist = getDist(px, py, pz, d.x, d.y, d.z)
                    if dist < (radius or DETOUR_RADIUS) then
                        candidates[#candidates + 1] = {key = k, ore = d, distance = dist}
                    end
                end
            end
            table.sort(candidates, function(a, b) return a.distance < b.distance end)
            local best, bestCost, entries, metrics = nil, math.huge, nil, nil
            local charsList, newChecks = nil, 0
            for _, item in ipairs(candidates) do
                if item.distance >= bestCost then break end
                if not charsList then charsList = getAllChars() end
                local d = item.ore
                if not isOreOccupied(d.x, d.y, d.z, charsList) then
                    local cached = orePlanCache[item.key]
                    local plan
                    if cached and cached.ore == d and cached.route == MINE_ROUTE
                        and cached.version == navBlockedVersion and cached.spawnAt == d.spawnAt
                        and cached.tx == d.x and cached.ty == d.y and cached.tz == d.z
                        and clk - cached.at < (cached.result and 1.2 or 4.0)
                        and getDist(px, py, pz, cached.x, cached.y, cached.z) < 3.0 then
                        plan = cached.result
                    else
                        -- Cap expensive raycasts per frame; rejected spots stay cached.
                        if newChecks >= 3 then break end
                        newChecks = newChecks + 1
                        if item.distance <= 20 and laneClear(px, py, pz, d.x, d.y, d.z, false, true) then
                            plan = {mode = 'direct', score = item.distance}
                        else
                            if not entries then
                                entries = oreLib.nav.routeAnchors(MINE_ROUTE, px, py, pz, 10,
                                    laneClear, navBlocked, clk, true)
                            end
                            if not metrics then
                                metrics = oreLib.nav.routeMetrics(MINE_ROUTE, navBlocked, clk)
                            end
                            plan = oreLib.nav.planOre(MINE_ROUTE, px, py, pz, d,
                                function(x, y, z, tx, ty, tz, objects)
                                    local target = not objects and getDist(tx, ty, tz, d.x, d.y, d.z) < 0.1
                                    return laneClear(x, y, z, tx, ty, tz, objects, target)
                                end, navBlocked, clk, entries, metrics, item.distance <= 20)
                        end
                        oreLib.navStats.plans = oreLib.navStats.plans + 1
                        orePlanCache[item.key] = {result = plan or false, ore = d,
                            route = MINE_ROUTE, version = navBlockedVersion, spawnAt = d.spawnAt, at = clk,
                            x = px, y = py, z = pz, tx = d.x, ty = d.y, tz = d.z}
                    end
                    if plan and plan.score < bestCost and plan.score < 140 then
                        best, bestCost = item.key, plan.score
                    end
                end
            end
            return best
        end
        local function nearestRouteIdx(px, py, pz)
            local anchors = oreLib.nav.routeAnchors(MINE_ROUTE, px, py, pz, 20,
                laneClear, navBlocked, osclock(), true)
            return anchors[1] and anchors[1].index or nil
        end
        local function runToCoord(tx, ty, tz, arriveDist, retarget, targetKey, isWaypoint)
            local started = osclock()
            local bestDist, lastProgress, lastOreCheck = math.huge, started, -math.huge
            local sideStepUsed, lastScanAt, issued = false, nil, false
            while canNavigate() do
                local now = osclock()
                local cx, cy, cz = getCharCoordinates(PLAYER_PED)
                rememberStep(cx, cy, cz)
                local target = targetKey and oreDB[targetKey]
                if target and not isWaypoint then
                    tx, ty, tz = target.x, target.y, target.z
                end
                local dx, dy = tx - cx, ty - cy
                local distance = sqrt(dx * dx + dy * dy)
                local dz = abs(tz - cz)
                if targetKey and not freshOreScan() then stopMoving(); return 'abort' end
                if targetKey and (not oreDB[targetKey] or not oreDB[targetKey].active) then
                    stopMoving(); return 'gone'
                end

                local scanAt = oreLib.scan.lastOkAt
                local checkDue = now - lastOreCheck >= 0.12 or scanAt ~= lastScanAt
                lastScanAt = scanAt
                if not targetKey and recoveringRoute and checkDue then
                    lastOreCheck = now
                    local nearby = closeReadyOreKey(cx, cy, cz, 12)
                    if nearby then
                        stopMoving()
                        return 'retarget', nearby
                    end
                elseif targetKey and checkDue then
                    lastOreCheck = now
                    if target and isOreOccupied(target.x, target.y, target.z) then
                        stopMoving(); return 'occupied'
                    end
                    if retarget and target then
                        local targetDistance = getDist(cx, cy, cz, target.x, target.y, target.z)
                        if targetDistance > 3.5 then
                            local closeOre = closeReadyOreKey(cx, cy, cz, math.min(10, targetDistance - 2), targetKey)
                            if closeOre then
                                stopMoving()
                                oreLib.log('[TARGET] nearby spawn interrupts distant approach: ' .. closeOre)
                                return 'retarget'
                            end
                        end
                    end
                    -- A route may have been necessary earlier. Leave it as soon as
                    -- a safe direct leg to the same ore opens.
                    if isWaypoint and target
                        and (target.x-cx)^2+(target.y-cy)^2 <= 12^2
                        and laneClear(cx,cy,cz,target.x,target.y,target.z,false,true) then
                        return 'direct'
                    end
                end

                local closeApproach = distance < 6
                if distance > 0.01 then dx, dy = dx / distance, dy / distance end
                if distance <= arriveDist and dz <= 1.8
                    and (isWaypoint or distance <= 0.2
                        or rayClearAhead(cx, cy, cz, dx, dy, mmax(0.1, distance - 0.5), false)) then
                    if isWaypoint then return 'arrived' end
                    stopMoving()
                    -- Mining uses proximity and ALT. Camera yaw is not a measure
                    -- of character facing when the stick has two active axes.
                    return 'arrived'
                else
                    local context = targetKey and (isWaypoint and 'approach' or 'ore') or 'return'
                    local vx, vy = chooseHeading(cx, cy, cz, dx, dy, not closeApproach, distance, context, closeApproach)
                    local movement = steerAndMove(cx, cy, cz, vx, vy, distance, distance > 4 or (targetKey and not isWaypoint and distance > 2.7), context, closeApproach)
                    if movement == 'blocked' then return 'stuck' end
                    if movement == 'moving' and target and not issued and not isWaypoint then
                        issued = true
                        oreLib.log(sfmt('[TARGET] %s first_input_ms=%.0f dist=%.1f',
                            targetKey,1000*(osclock()-started),distance))
                    end
                end

                local remaining = sqrt(distance * distance + dz * dz)
                if remaining < bestDist - 0.25 then
                    bestDist, lastProgress = remaining, now
                elseif now - lastProgress > 3.5 then
                    if closeApproach or sideStepUsed then stopMoving(); return 'stuck' end
                    sideStepUsed, lastProgress = true, now
                    recoverSideways(avoidSign < 0 and -128 or 128)
                    avoidSign = -avoidSign
                end
                if now - started > (targetKey and 18 or 6) then
                    stopMoving(); return 'timeout'
                end
                wait(0)
            end
            stopMoving(); return 'abort'
        end

        local function returnToRoute()
            if recoveringRoute then return false end
            recoveringRoute = true
            oreLib.recovery.active = true
            oreLib.navStats.mode = 'return'
            oreLib.log('[NAV] returning to recorded patrol route')
            local started, cursor, reached, nearby = osclock(), #trail, false, nil
            for _ = 1, 10 do
                if not canNavigate() or osclock() - started > 12 then break end
                local x, y, z = getCharCoordinates(PLAYER_PED)
                local anchor = nearestRouteIdx(x, y, z)
                if anchor then
                    local wp = MINE_ROUTE[anchor]
                    local result, key = runToCoord(wp.x, wp.y, wp.z, 2.4, false, nil, true)
                    if result == 'retarget' then nearby = key; break end
                    if result == 'arrived' then
                        reached = true
                        break
                    end
                    if result == 'abort' then break end
                    x, y, z = getCharCoordinates(PLAYER_PED)
                    navBlocked[anchor] = osclock() + 15
                    navBlockedVersion = navBlockedVersion + 1
                end
                local nextStep
                nextStep, cursor = oreLib.nav.findReturnStep(trail, cursor, x, y, z, laneClear)
                if not nextStep then break end
                local result, key = runToCoord(nextStep.x, nextStep.y, nextStep.z, 2.0, false, nil, true)
                if result == 'retarget' then nearby = key; break end
                if result ~= 'arrived' then break end
            end
            stopMoving()
            recoveringRoute = false
            oreLib.recovery.active = false
            if nearby then
                oreLib.log('[NAV] return interrupted by nearby ore ' .. nearby)
                return 'ore'
            end
            if reached then oreLib.log('[NAV] rejoined patrol route')
            else oreLib.log('[NAV] no safe path back to patrol yet') end
            return reached
        end
        local function recoverPatrol()
            -- The main loop revalidates the target before committing to it.
            if returnToRoute() then return end
            for _ = 1, 16 do
                if not canNavigate() then return end
                local x, y, z = getCharCoordinates(PLAYER_PED)
                local key = closeReadyOreKey(x, y, z, 12)
                if key then
                    oreLib.log('[NAV] retry delay interrupted by nearby ore ' .. key)
                    return
                end
                wait(125)
            end
        end
        local function walkToOre(tgtKey, keepTarget)
            local d = oreDB[tgtKey]
            if not d or not d.active then stopMoving(); return false end
            avoidPoint = nil
            local selectedAt = osclock()
            local st = 'no_path'
            for retry = 1, 2 do
                local px, py, pz = getCharCoordinates(PLAYER_PED)
                local checked = directChoice
                directChoice = nil
                local plan
                if retry == 1 and not keepTarget and checked and checked.key == tgtKey
                    and checked.scan == oreLib.scan.lastOkAt and osclock()-checked.at < 0.03
                    and checked.x == px and checked.y == py and checked.z == pz
                    and checked.tx == d.x and checked.ty == d.y and checked.tz == d.z then
                    plan = {mode='direct',score=getDist(px,py,pz,d.x,d.y,d.z)}
                else
                    plan = oreLib.nav.planOre(MINE_ROUTE, px, py, pz, d,
                        function(x, y, z, tx, ty, tz, objects)
                            local target = not objects and getDist(tx, ty, tz, d.x, d.y, d.z) < 0.1
                            return laneClear(x, y, z, tx, ty, tz, objects, target)
                        end, navBlocked, osclock())
                end
                if not plan then break end
                if retry == 1 then
                    oreLib.log(sfmt('[TARGET] %s mode=%s dist=%.1f seen_ms=%.0f plan_ms=%.0f',
                        tgtKey,plan.mode,getDist(px,py,pz,d.x,d.y,d.z),
                        1000*(selectedAt-(d.spawnAt or selectedAt)),1000*(osclock()-selectedAt)))
                end
                oreLib.navStats.mode = plan.mode
                oreLib.navStats.selected = oreLib.navStats.selected + 1
                oreLib.navStats.pathMeters = oreLib.navStats.pathMeters + plan.score
                st = 'arrived'
                if plan.mode == 'route' then
                    oreLib.log(sfmt('[NAV] ore %s via route %d, %d points, %.1f m',
                        tgtKey, plan.direction, #plan.indices, plan.score))
                    local targets = {plan.entry}
                    for _, index in ipairs(plan.indices) do targets[#targets + 1] = index end
                    local pos = 1
                    while pos <= #targets and canNavigate() do
                        local cx, cy, cz = getCharCoordinates(PLAYER_PED)
                        local wp = MINE_ROUTE[targets[pos]]
                        if getDist(cx, cy, cz, wp.x, wp.y, wp.z) <= 2.4 then
                            pos = pos + 1
                        else
                            -- Skip dense waypoints only when the whole shortcut is safe.
                            local aim = pos
                            for j = pos + 1, mmin(pos + 4, #targets) do
                                local nextWp = MINE_ROUTE[targets[j]]
                                if getDist(cx, cy, cz, nextWp.x, nextWp.y, nextWp.z) <= 7
                                    and laneClear(cx, cy, cz, nextWp.x, nextWp.y, nextWp.z, true) then
                                    aim = j
                                end
                            end
                            local goal = MINE_ROUTE[targets[aim]]
                            st = runToCoord(goal.x, goal.y, goal.z, 2.4, not keepTarget, tgtKey, true)
                            if st == 'direct' then
                                avoidPoint = nil
                                st = 'arrived'
                                break
                            end
                            if st ~= 'arrived' then
                                if st == 'stuck' or st == 'timeout' then
                                    navBlocked[targets[aim]] = osclock() + 30
                                    navBlockedVersion = navBlockedVersion + 1
                                    oreLib.navStats.blocked = oreLib.navStats.blocked + 1
                                    oreLib.log(sfmt('[NAV] blocked waypoint %d for 30 s', targets[aim]))
                                end
                                break
                            end
                            pos = aim + 1
                        end
                    end
                    if not canNavigate() then st = 'abort' end
                end
                if st == 'arrived' then
                    st = runToCoord(d.x, d.y, d.z, 1.0, not keepTarget, tgtKey)
                end
                if st == 'arrived' or st == 'gone' or st == 'occupied'
                    or st == 'retarget' or st == 'abort' then break end
                if retry == 1 then
                    oreLib.navStats.replans = oreLib.navStats.replans + 1
                    oreLib.log(sfmt('[NAV] replanning ore %s after %s', tgtKey, st))
                end
            end
            if st ~= 'arrived' then stopMoving() end
            if st == 'stuck' or st == 'timeout' or st == 'no_path' then
                routeBanned[tgtKey] = osclock() + BAN_TIME
            end
            -- Selection checks occupancy again every time, including after a passer-by leaves.
            if st == 'occupied' then routeBanned[tgtKey] = osclock() + 0.35 end
            if st == 'retarget' then routeBanned[tgtKey] = osclock() + 1 end
            oreLib.log(sfmt('[TARGET] %s: %s (%.1f, %.1f, %.1f)', tgtKey, st, d.x, d.y, d.z))
            oreLib.log(sfmt('[TARGET] %s approach_ms=%.0f result=%s',tgtKey,1000*(osclock()-selectedAt),st))
            return st == 'arrived'
        end
        local function stepBackAndReturn(tgtKey)
            local d = oreDB[tgtKey]
            stopMoving()
            if not d or not canNavigate() or not freshOreScan() then return end
            if not oreLib.cameraStepSafe('s', 1.8) then return end
            setGameKeyState(1, 128)
            wait(250)
            setGameKeyState(1, 0)
            if canNavigate() and freshOreScan() and d.active then
                runToCoord(d.x, d.y, d.z, 1.0, false, tgtKey)
            end
        end
        local mineDurEst = 0
        local function mineAt(tgtKey, td, attempt)
            local started = osclock()
            local attemptT, altT = started, -math.huge
            local altGap = math.max(0.25, tonumber(cfg.adv.alt_gap) or 0.6)
            local stallT = mineDurEst > 0 and math.min(15, math.max(4, mineDurEst * 0.5)) or 8
            local lastAnimationAt, animationStartedAt, absentSince, staleSince
            local repositions = 0
            local settleTime = 2.5
            stopMoving()

            while routeAllowed() and oreDB[tgtKey] == td do
                local now = osclock()
                local px, py, pz = getCharCoordinates(PLAYER_PED)
                local distance = getDist(px, py, pz, td.x, td.y, td.z)
                local animating = isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant')
                if animating then
                    animationStartedAt = animationStartedAt or now
                    attempt.hasStarted = true
                    lastAnimationAt = now
                end

                if oreLib.playerUnsteady() or distance > 3.5 then
                    oreLib.releaseInput()
                    oreLib.recovery.untilAt = now + 1.0
                    oreLib.log(sfmt('[RECOVERY] перемещение или падение: цель %s, дистанция %.1f м', tgtKey, distance))
                    return 'interrupted'
                end
                if attempt.rewardAt and not animating then
                    local duration = attempt.rewardAt - (animationStartedAt or started)
                    if duration >= 0.8 then
                        mineDurEst = mineDurEst > 0 and (mineDurEst * 0.6 + duration * 0.4) or duration
                    end
                    routeBanned[tgtKey] = now + 4
                    oreLib.log(sfmt('[MINE] награда подтверждена за %.1f с', now - started))
                    return
                end
                if animating and now - animationStartedAt >= 120 then
                    routeBanned[tgtKey] = now + 20
                    oreLib.log('[MINE] анимация не закончилась за 120 с')
                    return
                end

                if not freshOreScan() then
                    staleSince = staleSince or now
                    if not animating and now - math.max(staleSince, lastAnimationAt or staleSince) >= 6 then
                        oreLib.log('[MINE] скан не восстановился, возвращаюсь на маршрут')
                        return
                    end
                else
                    staleSince = nil
                    absentSince = td.active ~= true and (absentSince or now) or nil
                    if not animating then
                        if absentSince then
                            if now - math.max(absentSince, lastAnimationAt or absentSince) >= settleTime then
                                routeBanned[tgtKey] = now + 4
                                oreLib.log('[MINE] руда исчезла без подтверждённой награды')
                                return
                            end
                        elseif lastAnimationAt then
                            if now - lastAnimationAt >= settleTime then
                                oreLib.recovery.untilAt = now + 1
                                oreLib.log('[RECOVERY] анимация завершилась без сообщения о добыче')
                                return 'interrupted'
                            end
                        elseif now - attemptT >= stallT then
                            if repositions >= 2 then
                                routeBanned[tgtKey] = now + 20
                                oreLib.log('[MINE] анимация добычи не началась после повторных попыток')
                                return
                            end
                            repositions = repositions + 1
                            oreLib.log(sfmt('[MINE] добыча не началась, повторный подход %d', repositions))
                            stepBackAndReturn(tgtKey)
                            attemptT, altT = osclock(), -math.huge
                        elseif now - altT > altGap + math.random() * 0.25 then
                            attempt.hasStarted = true
                            lastMineKey, lastMineT = tgtKey, now
                            oreLib.lastDigAttempt = now
                            setGameKeyState(21, 255)
                            setVirtualKeyDown(18, true)
                            wait(90 + math.random(0, 40))
                            setVirtualKeyDown(18, false)
                            setGameKeyState(21, 0)
                            altT = osclock()
                        end
                    end
                end
                wait(80)
            end
        end

        local function returnToOre(tgtKey, td, attempt)
            local deadline = osclock() + 8
            while routeAllowed() and oreDB[tgtKey] == td and osclock() < deadline do
                if attempt.rewardAt then return 'rewarded' end
                if canNavigate() and freshOreScan() then
                    if not td.active then return 'gone' end
                    local x, y, z = getCharCoordinates(PLAYER_PED)
                    if abs(td.z - z) > 3.5 or getDist(x, y, z, td.x, td.y, td.z) > 18 then
                        return 'too_far'
                    end
                    syncCamAngle()
                    local arrived = walkToOre(tgtKey, true)
                    if attempt.rewardAt then return 'rewarded' end
                    if not routeAllowed() then return 'stopped' end
                    if arrived and oreDB[tgtKey] == td then return 'arrived' end
                    return 'unreachable'
                end
                wait(100)
            end
            return routeAllowed() and 'expired' or 'stopped'
        end

        local function waitAndMine(tgtKey)
            local td = oreDB[tgtKey]
            if not td then return end
            local retries, maxRetries = 0, 2
            local attempt = {key = tgtKey}
            oreLib.mining = attempt
            oreLib.log(sfmt('[MINE] start (%.1f,%.1f,%.1f)', td.x, td.y, td.z))
            while mineAt(tgtKey, td, attempt) == 'interrupted' do
                if retries >= maxRetries then
                    routeBanned[tgtKey] = osclock() + 20
                    oreLib.log('[RECOVERY] лимит повторных подходов, выбираю новую цель')
                    break
                end
                retries = retries + 1
                oreLib.recovery.active = true
                oreLib.log(sfmt('[RECOVERY] возврат к цели %s, попытка %d/%d', tgtKey, retries, maxRetries))
                local result = returnToOre(tgtKey, td, attempt)
                oreLib.recovery.active = false
                if result ~= 'arrived' then
                    if result ~= 'stopped' then
                        local cooldown = result == 'rewarded' and 4 or 20
                        routeBanned[tgtKey] = math.max(routeBanned[tgtKey] or 0, osclock() + cooldown)
                    end
                    oreLib.log(sfmt('[RECOVERY] завершение повторного подхода: %s (%s)', tgtKey, result))
                    break
                end
                attempt = {key = tgtKey}
                oreLib.mining = attempt
            end
            oreLib.mining = nil
        end
        -- ---- smooth route follower (look-ahead, never stops between dense points) ----
        local LOOKAHEAD = 7.0
        local routeIdx, direction, lastReachedIdx = 1, 1, 1
        local lastPlanAt, plan, plannedRoute = 0, nil, nil
        local forecastBlocked = {}
        local holdUntil = nil
        local function setPatrol(mode)
            oreLib.navStats.mode = mode
            oreLib.patrol = plan and mode == 'forecast'
                and {mode = mode, index = plan.index, at = plan.at}
                or {mode = mode}
        end
        local function nextWaypoint(index, steps)
            return (index - 1 + direction * (steps or 1)) % #MINE_ROUTE + 1
        end
        local function followRoute()
            local lastCheck = osclock()
            local lpx, lpy  = getCharCoordinates(PLAYER_PED)
            local oreT, bounces, lastOffRouteCheck, lastScan = -1, 0, 0, nil
            local idxTimer, prevIdx, bestDistance = osclock(), routeIdx, math.huge
            while canNavigate() do
                if #MINE_ROUTE == 0 then stopMoving(); return 'abort' end
                if plannedRoute ~= MINE_ROUTE or routeIdx > #MINE_ROUTE then
                    local x, y, z = getCharCoordinates(PLAYER_PED)
                    routeIdx, direction = nearestRouteIdx(x, y, z), 1
                    if not routeIdx then stopMoving(); return 'no_route_entry' end
                    lastReachedIdx = routeIdx
                    trail = {}
                    plan, plannedRoute, lastPlanAt = nil, MINE_ROUTE, 0
                end
                local cx, cy, cz = getCharCoordinates(PLAYER_PED)
                rememberStep(cx, cy, cz)
                -- detour to a ready ore nearby?
                if oreLib.scan.lastOkAt ~= lastScan or osclock() - oreT >= 0.09 then
                    oreT, lastScan = osclock(), oreLib.scan.lastOkAt
                    local k = nearbyReadyOreKey(cx, cy, cz)
                    if k then
                        plan, holdUntil = nil, nil
                        setPatrol('ore')
                        detourKey = k
                        -- Hand off in this frame. Steering checks alignment before continuing.
                        return 'ore'
                    end
                    local now = ostime()
                    if not tobool(cfg.adv.forecast_patrol) or not freshOreScan() then
                        plan, holdUntil = nil, nil
                    elseif plan and (not oreDB[plan.key] or not oreDB[plan.key].timer or now > plan.at + 40) then
                        plan = nil
                    end
                    if not plan and tobool(cfg.adv.forecast_patrol) and freshOreScan() and now - lastPlanAt >= 2 then
                        lastPlanAt = now
                        local wp = MINE_ROUTE[routeIdx]
                        local entry = getDist(cx, cy, cz, wp.x, wp.y, wp.z)
                        plan = oreLib.planPatrol(MINE_ROUTE, routeIdx, entry, now,
                            tonumber(cfg.main.spawn_time) or 380, forecastBlocked, navBlocked, osclock())
                        if plan and plan.direction ~= direction then
                            -- Keep the current patrol direction. Sudden reversals
                            -- while walking make the character turn around repeatedly.
                            plan = nil
                        elseif plan then
                            holdUntil = nil
                        end
                    end
                    setPatrol(plan and 'forecast' or 'patrol')
                end
                -- advance past waypoints already reached
                local g1, waiting = 0, false
                while g1 < #MINE_ROUTE
                      and getDist(cx, cy, cz, MINE_ROUTE[routeIdx].x, MINE_ROUTE[routeIdx].y, MINE_ROUTE[routeIdx].z) < ROUTE_ARRIVE do
                    if plan and routeIdx == plan.index then
                        local now = ostime()
                        -- Keep patrolling; a future spawn is only a forecast.
                        holdUntil = nil
                        forecastBlocked[plan.key] = now + 45
                        plan = nil
                        setPatrol('patrol')
                    end
                    lastReachedIdx = routeIdx
                    routeIdx = nextWaypoint(routeIdx)
                    g1 = g1 + 1
                end
                -- A recorded route can double back over itself. Skip a short
                -- zigzag only when the full direct corridor is traversable.
                if not waiting then
                    local initial = MINE_ROUTE[routeIdx]
                    local cursor, travelled = routeIdx, getDist(cx, cy, cz, initial.x, initial.y, initial.z)
                    local shortcut
                    for _ = 1, 6 do
                        local nextIndex = nextWaypoint(cursor)
                        local a, b = MINE_ROUTE[cursor], MINE_ROUTE[nextIndex]
                        local segment = getDist(a.x, a.y, a.z, b.x, b.y, b.z)
                        if segment > 12 or abs(a.z - b.z) > 2.5
                            or (navBlocked[nextIndex] or 0) > osclock() then break end
                        travelled = travelled + segment
                        local direct = getDist(cx, cy, cz, b.x, b.y, b.z)
                        if direct <= 6 and travelled > direct + 2.5
                            and laneClear(cx, cy, cz, b.x, b.y, b.z, true) then
                            shortcut = nextIndex
                        end
                        if travelled > 16 then break end
                        cursor = nextIndex
                    end
                    if shortcut then
                        routeIdx = shortcut
                        prevIdx, idxTimer, bestDistance = routeIdx, osclock(), math.huge
                        oreLib.log(sfmt('[NAV] skipped route zigzag to waypoint %d', routeIdx))
                    end
                end
                -- Reverse along the recorded route when the next waypoint stops
                -- getting closer. Skipping ahead could cut across a wall or ledge.
                local wp = MINE_ROUTE[routeIdx]
                local wpDistance = getDist(cx, cy, cz, wp.x, wp.y, wp.z)
                if wpDistance > 18 and osclock() - lastOffRouteCheck > 0.7 then
                    lastOffRouteCheck = osclock()
                    local nearest = nearestRouteIdx(cx, cy, cz)
                    if not nearest then
                        stopMoving()
                        return 'off_route'
                    end
                    if nearest ~= routeIdx then
                        routeIdx, lastReachedIdx = nearest, nearest
                        plan, holdUntil = nil, nil
                        wp = MINE_ROUTE[routeIdx]
                        wpDistance = getDist(cx, cy, cz, wp.x, wp.y, wp.z)
                        prevIdx, idxTimer, bestDistance = routeIdx, osclock(), math.huge
                        oreLib.log(sfmt('[NAV] rejoined patrol at waypoint %d', routeIdx))
                    end
                end
                if waiting or routeIdx ~= prevIdx or wpDistance < bestDistance - 0.5 then
                    prevIdx, idxTimer, bestDistance = routeIdx, osclock(), wpDistance
                elseif osclock() - idxTimer > 7.0 then
                    if plan then
                        forecastBlocked[plan.key] = ostime() + 45
                        plan = nil
                        setPatrol('patrol')
                    end
                    navBlocked[routeIdx] = osclock() + 30
                    navBlockedVersion = navBlockedVersion + 1
                    oreLib.navStats.blocked = oreLib.navStats.blocked + 1
                    if routeIdx == lastReachedIdx then stopMoving(); return 'no_route_entry' end
                    oreLib.log(sfmt('[NAV] blocked patrol waypoint %d; reacquire route', routeIdx))
                    stopMoving()
                    return 'no_route_entry'
                end
                -- aim at a point a few metres further along -> continuous running
                local tw = oreLib.nav.patrolAim(MINE_ROUTE, routeIdx, nextWaypoint,
                    cx, cy, cz, LOOKAHEAD, navBlocked, osclock(), laneClear)
                -- eyes: clear direction toward the look-ahead point
                local dx, dy = tw.x - cx, tw.y - cy
                local dl = sqrt(dx * dx + dy * dy)
                if dl > 0 then dx, dy = dx / dl, dy / dl end
                local movement = 'waiting'
                if waiting then
                    stopMoving()
                else
                    local context = 'route ' .. routeIdx
                    local vx, vy = chooseHeading(cx, cy, cz, dx, dy, true, dl, context)
                    movement = steerAndMove(cx, cy, cz, vx, vy, dl, true, context)
                end
                -- stuck detection by actual player movement
                if movement ~= 'moving' then
                    lpx, lpy, lastCheck = cx, cy, osclock()
                elseif (osclock() - lastCheck) >= STUCK_CHECK then
                    if getDist(cx, cy, 0, lpx, lpy, 0) < STUCK_MIN_MOVE then
                        bounces = bounces + 1
                        recoverSideways((bounces % 2 == 0) and -128 or 128)
                        if bounces >= MAX_BOUNCE then
                            if plan then forecastBlocked[plan.key] = ostime() + 45 end
                            plan = nil
                            setPatrol('patrol')
                            navBlocked[routeIdx] = osclock() + 30
                            navBlockedVersion = navBlockedVersion + 1
                            oreLib.navStats.blocked = oreLib.navStats.blocked + 1
                            oreLib.log(sfmt('[NAV] patrol stuck at waypoint %d; reacquire route', routeIdx))
                            stopMoving()
                            return 'no_route_entry'
                        end
                    else
                        bounces = 0
                    end
                    lpx, lpy = cx, cy
                    lastCheck = osclock()
                end
                wait(0)
            end
            stopMoving(); return 'abort'
        end
        -- ---- hybrid main loop ----
        local resync, wasActive = true, false
        while true do
            if activeRoute ~= MINE_ROUTE then
                activeRoute = MINE_ROUTE
                navBlocked, orePlanCache, trail, forecastBlocked = {}, {}, {}, {}
                plan, plannedRoute, holdUntil, avoidPoint = nil, nil, nil, nil
                resync = true
            end
            if canNavigate() then
                local px, py, pz = getCharCoordinates(PLAYER_PED)
                if not wasActive then resync = true; wasActive = true; syncCamAngle() end
                local oreKey = nearbyReadyOreKey(px, py, pz)
                if oreKey then
                    plan = nil
                    setPatrol('ore')
                    routeTarget = oreKey
                    if walkToOre(oreKey) then waitAndMine(oreKey) end
                    resync = true                       -- recompute nearest waypoint after detour
                elseif #MINE_ROUTE > 0 then
                    if resync then
                        routeIdx = nearestRouteIdx(px, py, pz)
                        lastReachedIdx = routeIdx
                        if routeIdx then
                            trail = {}
                            rememberStep(px, py, pz)
                        end
                        resync = false
                    end
                    routeTarget = nil
                    local st
                    if routeIdx then st = followRoute()
                    else
                        stopMoving()
                        oreLib.patrol = {mode = 'return'}
                        recoverPatrol()
                        resync = true
                    end
                    if st == 'no_route_entry' or st == 'off_route' then
                        recoverPatrol()
                        resync = true
                    end
                    if st == 'ore' and detourKey then
                        local k = detourKey; detourKey = nil
                        routeTarget = k
                        if walkToOre(k) then waitAndMine(k) end
                        resync = true
                    end
                else
                    wait(500)
                end
            else
                plan = nil
                setPatrol('idle')
                releaseCam()
                wasActive = false
                wait(300)
            end
            wait(0)
        end
    end)
    -- Доп. функции: авто-прыжок при беге (bhop) и анти-AFK (микро-шаг при простое)
    lua_thread.create(function()
        local lastJump = 0
        local anchorX, anchorY, anchorZ, idleSince = nil, nil, nil, nil
        while true do
            wait(120)
            while oreLib.link.blocked do wait(250) end
            local ok, err = pcall(function()
                if ui.bot_paused or oreLib.stop.reason or isCharDead(PLAYER_PED) or isCharInAnyCar(PLAYER_PED) then
                    anchorX, anchorY, anchorZ, idleSince = nil, nil, nil, nil
                    return
                end
                if sampIsChatInputActive() or sampIsDialogActive() or isPauseMenuActive() then return end
                local px, py, pz = getCharCoordinates(PLAYER_PED)
                local vx, vy, vz = getCharVelocity(PLAYER_PED)
                local spd = sqrt(vx * vx + vy * vy)
                if ui.autohop.v and spd > 2.0 and (osclock() - lastJump) > (0.22 + math.random() * 0.16)
                   and not isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant')
                   and oreLib.groundCorridor(px, py, pz, vx / spd, vy / spd, 4.0) then
                    setVirtualKeyDown(0x20, true)
                    wait(45)
                    setVirtualKeyDown(0x20, false)
                    lastJump = osclock()
                end
                if ui.noafk.v then
                    if anchorX == nil then
                        anchorX, anchorY, anchorZ, idleSince = px, py, pz, osclock()
                    elseif getDist(px, py, pz, anchorX, anchorY, anchorZ) > 1.2 then
                        anchorX, anchorY, anchorZ, idleSince = px, py, pz, osclock()
                    elseif (osclock() - idleSince) > 25.0 and not isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant')
                        and oreLib.cameraStepSafe('d', 1.0) then
                        -- микро-шаг вбок и обратно: персонаж остаётся на месте, активность для анти-AFK идёт
                        setGameKeyState(2, 96)
                        wait(110)
                        if ui.bot_paused or oreLib.stop.reason or not oreLib.cameraStepSafe('a', 1.0) then
                            setGameKeyState(2, 0)
                            return
                        end
                        setGameKeyState(2, -96)
                        wait(110)
                        setGameKeyState(2, 0)
                        anchorX, anchorY, anchorZ, idleSince = nil, nil, nil, nil
                    end
                else
                    anchorX, anchorY, anchorZ, idleSince = nil, nil, nil, nil
                end
            end)
            if not ok then oreLib.log('[EXTRA-ERR] ' .. tostring(err)) end
        end
    end)
end

function oreLib.startServices()
    -- Route recorder: samples the path while recording is on
    lua_thread.create(function()
        while true do
            wait(300)
            while oreLib.link.blocked do wait(250) end
            food.tick()
            if recording and not isCharDead(PLAYER_PED) then
                local x, y, z = getCharCoordinates(PLAYER_PED)
                local n = #recRoute
                if n == 0 or getDist(x, y, z, recRoute[n].x, recRoute[n].y, recRoute[n].z) >= 2.0 then
                    recRoute[n + 1] = { x = x, y = y, z = z }
                end
            end
        end
    end)
    -- AI control API (контракт 2):
    --   ai_queue.log + ai_ack/<id>.txt — надёжная доставка команд (id, подтверждение, повтор не выполняет дважды);
    --   ai_cmd.txt — старый канал (совместимость, без подтверждения);
    --   ai_status.txt — снимок статуса с updated_at, публикуется атомарно (temp + MoveFileExA).
    lua_thread.create(function()
        local cfgDir = getWorkingDirectory() .. '\\config\\'
        local legacyCmdFile = cfgDir .. 'ai_cmd.txt'
        local queueFile     = cfgDir .. 'ai_queue.log'
        local stateFile     = cfgDir .. 'ai_queue.state'
        local ackDir        = cfgDir .. 'ai_ack\\'
        local statusFile    = cfgDir .. 'ai_status.txt'
        local atomicWrite = oreLib.atomicWrite
        local setMap = {
            ['adv.autoroute']    = function(v) ui.autoroute.v = (v ~= 0); cfg.adv.autoroute = (v ~= 0) end,
            ['adv.esp_smart']    = function(v) ui.esp_smart.v = (v ~= 0); cfg.adv.esp_smart = (v ~= 0) end,
            ['adv.turn_rate']    = function(v) cfg.adv.turn_rate = v end,
            ['adv.autohop']      = function(v) ui.autohop.v = (v ~= 0); cfg.adv.autohop = (v ~= 0) end,
            ['adv.noafk']        = function(v) ui.noafk.v = (v ~= 0); cfg.adv.noafk = (v ~= 0) end,
            ['adv.alt_gap']      = function(v) ui.alt_gap.v = v; cfg.adv.alt_gap = v end,
            ['main.automine']    = function(v) ui.automine.v = (v ~= 0); cfg.main.automine = (v ~= 0) end,
            ['main.esp_basic']   = function(v) ui.esp_basic.v = (v ~= 0); cfg.main.esp_basic = (v ~= 0) end,
            ['main.render_lines']= function(v) ui.render_lines.v = (v ~= 0); cfg.main.render_lines = (v ~= 0) end,
            ['main.stats']       = function(v) ui.stats.v = (v ~= 0); cfg.main.stats = (v ~= 0) end,
            ['main.spawn_time']  = function(v) cfg.main.spawn_time = v; ui.spawn_time.v = v end,
            ['main.walkspeed']   = function(v) ui.walkspeed.v = v; cfg.main.walkspeed = v end,
            ['main.fastwalk']    = function(v) ui.fastwalk.v = (v ~= 0); cfg.main.fastwalk = (v ~= 0) end,
            ['main.cjrun']       = function(v) ui.cjrun.v = (v ~= 0); cfg.main.cjrun = (v ~= 0) end,
            ['main.infrun']      = function(v) ui.infrun.v = (v ~= 0); cfg.main.infrun = (v ~= 0) end,
            ['main.antifail']    = function(v) ui.antifail.v = (v ~= 0); cfg.main.antifail = (v ~= 0) end,
            ['main.hospital']    = function(v) cfg.main.hospital = (v ~= 0) end,
            ['main.hospital_radius'] = function(v) cfg.main.hospital_radius = v end,
        }
        local function runCommand(cmdText)
            cmdText = cmdText:gsub('\r', ''):gsub('^%s+', ''):gsub('%s+$', '')
            if cmdText == '' or cmdText:sub(1, 1) == '#' then return true, 'ignored' end
            local cmd, rest = cmdText:match('^(%S+)%s*(.*)$')
            cmd = (cmd or ''):lower()
            if cmd == 'set' then
                local key, val = rest:match('^(%S+)%s*=%s*(%S+)$')
                if key and setMap[key] and tonumber(val) then
                    setMap[key](tonumber(val)); saveCfg()
                    return true, 'set ' .. key .. '=' .. val
                end
                return false, 'неизвестный ключ или значение: ' .. tostring(rest)
            elseif cmd == 'oreadd' then
                local m = tonumber(rest:match('%d+') or '')
                if m then
                    local added = oreLib.add(m)
                    return true, (added and 'добавлена модель ' or 'уже в списке: ') .. tostring(m)
                end
                return false, 'нужен номер модели'
            elseif cmd == 'pause' then
                ui.bot_paused = true; oreLib.releaseInput(); return true, 'пауза'
            elseif cmd == 'resume' then
                ui.bot_paused = false; return true, 'продолжено'
            elseif cmd == 'mine_on' then
                ui.autoroute.v = true; ui.automine.v = true
                cfg.adv.autoroute = true; cfg.main.automine = true; ui.bot_paused = false
                oreLib.stop.reason = nil; oreLib.stop.at = 0; oreLib.stop.detail = nil
                oreLib.recovery.untilAt = 0
                saveCfg()
                return true, 'шахта включена (ручной запуск)'
            elseif cmd == 'mine_off' then
                oreLib.releaseInput()
                ui.autoroute.v = false; ui.automine.v = false
                cfg.adv.autoroute = false; cfg.main.automine = false; saveCfg()
                return true, 'шахта выключена'
            elseif cmd == 'hospadd' then
                local hx, hy, hz = getCharCoordinates(PLAYER_PED)
                oreLib.hosp.add(hx, hy, hz)
                return true, 'точка больницы добавлена'
            elseif cmd == 'save' then
                saveCfg(); return true, 'конфиг сохранён'
            end
            return false, 'неизвестная команда: ' .. tostring(cmdText)
        end
        local ackDirReady = false
        local function ensureAckDir()
            if ackDirReady then return end
            local probe = io.open(ackDir .. '.probe', 'w')
            if probe then probe:close(); os.remove(ackDir .. '.probe'); ackDirReady = true; return end
            os.execute('mkdir "' .. ackDir:gsub('\\$', '') .. '" >nul 2>nul')
            ackDirReady = true
        end
        local function writeAck(id, ok, result)
            local written, result = pcall(function()
                ensureAckDir()
                local res = tostring(result or ''):gsub('[\r\n]+', ' ')
                local txt = 'id=' .. id .. '\nok=' .. (ok and '1' or '0') .. '\nresult=' .. res .. '\ntime=' .. tostring(ostime()) .. '\n'
                return atomicWrite(ackDir .. id .. '.txt', txt)
            end)
            return written and result
        end
        local stateOffset = nil
        do
            local f = io.open(stateFile, 'r')
            if f then
                local s = tonumber(f:read('*n')); f:close()
                if s and s >= 0 then stateOffset = s end
            end
        end
        local function saveOffset(off)
            stateOffset = off
            atomicWrite(stateFile, tostring(off))
        end
        local function ackExists(id)
            local af = io.open(ackDir .. id .. '.txt', 'r')
            if af then af:close(); return true end
            return false
        end
        local pendingAck
        local function processQueue()
            local f = io.open(queueFile, 'rb')
            if not f then return end
            local size = f:seek('end') or 0
            local off = stateOffset
            if off == nil then
                -- первый запуск без файла состояния: читаем журнал с начала (команды до старта не теряются;
                -- уже подтверждённые дубли пропускаются по ack-файлам)
                off = 0
                saveOffset(off)
            end
            if size < off then off = 0 end
            if size == off then f:close(); return end
            f:seek('set', off)
            local data = f:read(size - off)
            f:close()
            if not data or data == '' then return end
            local pos, consumed = 1, 0
            while true do
                local nl = data:find('\n', pos, true)
                if not nl then break end
                local line = data:sub(pos, nl - 1):gsub('\r', '')
                pos = nl + 1
                if line ~= '' then
                    local id, cmdText = line:match('^(%S+)%s+(.-)%s*$')
                    if id and cmdText and cmdText ~= '' then
                        if not ackExists(id) then
                            if not pendingAck or pendingAck.id ~= id then
                                local ok, result = runCommand(cmdText)
                                pendingAck = {id = id, ok = ok, result = result}
                            end
                            local ok, res = pendingAck.ok, pendingAck.result
                            if not writeAck(id, ok, res) then break end
                            pendingAck = nil
                            oreLib.log('[CMD] ' .. id .. ' ' .. cmdText .. ' -> ' .. (ok and 'ok' or 'fail') .. ' ' .. tostring(res))
                        end
                    end
                end
                consumed = nl
            end
            if consumed > 0 then saveOffset(off + consumed) end
        end
        local function processLegacy()
            local f = io.open(legacyCmdFile, 'r')
            if not f then return end
            local data = f:read('*a'); f:close()
            if not data or data == '' then return end
            for line in data:gmatch('[^\n]+') do
                line = line:gsub('\r', ''):gsub('^%s+', ''):gsub('%s+$', '')
                if line ~= '' and line:sub(1, 1) ~= '#' then
                    local ok, res = runCommand(line)
                    oreLib.log('[LEGACY-CMD] ' .. line .. ' -> ' .. (ok and 'ok' or 'fail') .. ' ' .. tostring(res))
                end
            end
            local w = io.open(legacyCmdFile, 'w'); if w then w:write(''); w:close() end
        end
        local function buildStatus()
            local px,py,pz=0,0,0
            if not oreLib.link.blocked then px,py,pz=getCharCoordinates(PLAYER_PED) end
            local ready, soon, total, minedSpots, expired, observedTimers = 0, 0, 0, 0, 0, 0
            local nowS = ostime()
            local spawnT = tonumber(cfg.main.spawn_time) or 380
            local soonW = oreLib.SOON_WINDOW or 180
            for k, d in pairs(oreDB) do
                total = total + 1
                local st, eta = oreLib.spotState(d, nowS, spawnT)
                if st == 'active' then ready = ready + 1
                elseif st == 'mined' then
                    minedSpots = minedSpots + 1
                    if d.timerSource == 'observed' then observedTimers = observedTimers + 1 end
                    if eta <= soonW then soon = soon + 1 end
                elseif st == 'expired' then expired = expired + 1 end
            end
            local out = {}
            local function kv(k, v) out[#out + 1] = k .. '=' .. tostring(v) end
            kv('alive', 1)
            kv('updated_at', os.time())
            kv('contract', 2)
            kv('paused', ui.bot_paused and 1 or 0)
            kv('autoroute', ui.autoroute.v and 1 or 0)
            kv('automine', ui.automine.v and 1 or 0)
            kv('esp_smart', ui.esp_smart.v and 1 or 0)
            kv('esp_basic', ui.esp_basic.v and 1 or 0)
            kv('stats', ui.stats.v and 1 or 0)
            kv('spawn_time', tonumber(cfg.main.spawn_time) or 380)
            kv('turn_rate', tonumber(cfg.adv.turn_rate) or 140)
            kv('walkspeed', ui.walkspeed.v)
            kv('autohop', ui.autohop.v and 1 or 0)
            kv('noafk', ui.noafk.v and 1 or 0)
            kv('alt_gap', tonumber(cfg.adv.alt_gap) or 0.6)
            kv('ore_models', oreLib.str())
            kv('ores_total', total)
            kv('ores_ready', ready)
            kv('ores_soon', soon)
            kv('ores_soon_window', soonW)
            kv('ores_mined', minedSpots)
            kv('ores_timers_memory', minedSpots)
            kv('ores_timers_observed', observedTimers)
            kv('ores_expired', expired)
            local mt = 0
            for i = 0, 5 do mt = mt + (_G.minedStats and _G.minedStats[i] or 0) end
            kv('mined_total', mt)
            local tnames = { 'mined_stone', 'mined_bronze', 'mined_silver', 'mined_gold', 'mined_metal' }
            for i = 1, 5 do kv(tnames[i], (_G.minedStats and _G.minedStats[i]) or 0) end
            kv('spawn_samples', spawnSamples.count)
            kv('connection',oreLib.link.state)
            kv('reconnect_attempts',oreLib.link.attempts)
            kv('restart_retries',oreLib.link.restart and 1 or 0)
            kv('scan', oreLib.scan.ok and 'ok' or 'error')
            kv('scan_ok_at', floor(oreLib.scan.lastOkAt or 0))
            if oreLib.scan.error then kv('scan_error', oreLib.scan.error) end
            if oreLib.stop.reason then
                kv('stop_reason', oreLib.stop.reason)
                kv('stop_at', oreLib.stop.at or 0)
                kv('stop_detail', (oreLib.stop.detail or ''):gsub('[\r\n]+', ' '))
            end
            kv('recovering', (oreLib.recovery.active or osclock() < oreLib.recovery.untilAt) and 1 or 0)
            kv('player_x', string.format('%.2f', px))
            kv('player_y', string.format('%.2f', py))
            kv('player_z', string.format('%.2f', pz))
            kv('route', cfg.routes.active or '')
            kv('patrol_mode', oreLib.patrol.mode)
            kv('nav_mode', oreLib.navStats.mode)
            kv('nav_plans', oreLib.navStats.plans)
            kv('nav_selected', oreLib.navStats.selected)
            kv('nav_replans', oreLib.navStats.replans)
            kv('nav_blocked', oreLib.navStats.blocked)
            kv('nav_path_meters', sfmt('%.1f', oreLib.navStats.pathMeters))
            if oreLib.patrol.mode == 'forecast' then
                kv('patrol_waypoint', oreLib.patrol.index)
                kv('patrol_spawn_eta', math.max(0, oreLib.patrol.at - nowS))
            end
            oreLib.summary = {ready = ready, soon = soon, mined = minedSpots, total = total, observed = observedTimers}
            kv('hospital_guard', tobool(cfg.main.hospital) and 1 or 0)
            kv('hospital_points', #oreLib.hosp.points)
            kv('in_hospital', oreLib.hosp.isPos(px, py, pz) and 1 or 0)
            return table.concat(out, '\n') .. '\n'
        end
        oreLib.log('[API] thread started (contract 2)')
        local beat = 0
        while true do
            wait(300)
            beat = beat + 1
            local okLoop, errLoop = pcall(function()
                pcall(oreLib.flushLog)
                local _ok, _err = pcall(processQueue)
                if not _ok then oreLib.log('[API-ERR] queue: ' .. tostring(_err)) end
                local _ok2, _err2 = pcall(processLegacy)
                if not _ok2 then oreLib.log('[API-ERR] legacy: ' .. tostring(_err2)) end
                local okStatus, statusData = pcall(buildStatus)
                if okStatus then
                    atomicWrite(statusFile, statusData)
                else
                    oreLib.log('[API-ERR] status: ' .. tostring(statusData))
                end
                if beat % 100 == 0 then oreLib.log('[API] alive beat ' .. tostring(beat)) end
            end)
            if not okLoop then oreLib.log('[API-ERR] loop: ' .. tostring(errLoop)) end
        end
    end)
    -- Confirm state across two samples before ending an active session.
    lua_thread.create(function()
        local deadSamples, hospitalSamples = 0, 0
        while true do
            wait(250)
            local ok,err=pcall(oreLib.linkTick,ostime())
            if not ok then
                if oreLib.link.state~='error' then
                    oreLib.releaseInput()
                    oreLib.log('[LINK] '..tostring(err))
                end
                oreLib.link.blocked,oreLib.link.state=true,'error'
            end
            if not oreLib.link.blocked and tobool(cfg.main.hospital) and (ui.autoroute.v or ui.automine.v) then
                local px, py, pz = getCharCoordinates(PLAYER_PED)
                if isCharDead(PLAYER_PED) then
                    deadSamples = deadSamples + 1
                else
                    deadSamples = 0
                end
                local inHospital = not oreLib.inMine(px, py, pz) and oreLib.hosp.isPos(px, py, pz)
                if inHospital and not isCharPlayingAnim(PLAYER_PED, 'BOMBER_plant')
                    and osclock() - oreLib.lastDigAttempt >= 4 then
                    hospitalSamples = hospitalSamples + 1
                else
                    hospitalSamples = 0
                end
                if deadSamples >= 2 then
                    oreLib.hosp.disable('death', 'Вы погибли — бот выключен')
                elseif hospitalSamples >= 2 then
                    oreLib.hosp.disable('hospital', 'Персонаж в сохранённой точке больницы')
                end
            else
                deadSamples, hospitalSamples = 0, 0
            end
        end
    end)
end

-- Infinite Run uses the same game flag as the supplied MoonLoader script.
-- Restore the value that was present before enabling on disable/unload.
oreLib.infiniteRun = {active = false}
function oreLib.infiniteRun.update(enabled)
    local state = oreLib.infiniteRun
    if enabled then
        if not state.active then
            state.previous = memory.getint8(0xB7CEE4)
            state.active = true
        end
        memory.setint8(0xB7CEE4, 1)
    elseif state.active then
        memory.setint8(0xB7CEE4, state.previous)
        state.active = false
        state.previous = nil
    end
end

function onScriptTerminate(script, quitGame)
    if script == thisScript() then
        pcall(oreLib.releaseInput)
        pcall(oreLib.infiniteRun.update, false)
        if dbSavePending then pcall(dbSave) end
        pcall(oreLib.flushLog)
    end
end

function oreLib.render()
    -- Main Render Loop
    local R_CELLS    = ceil(150 / GRID_CELL)  -- grid radius covering the 150m draw range
    local statsTxt   = ''
    local statsLines = 8
    local statsT     = 0
    local miniText, miniAt = '', 0
    local navNames = {patrol = u8'круг', forecast = u8'таймер',
        ['return'] = u8'возврат', ore = u8'руда', direct = u8'прямо',
        route = u8'маршрут', idle = u8'ожидание'}
    while true do
        wait(0)
        imgui.Process = ui.window.v
        while oreLib.link.blocked do
            oreLib.infiniteRun.update(false)
            if oreLib.link.flying then
                local ok,err=pcall(oreLib.flightStep,ostime())
                if not ok then
                    if oreLib.link.manual then oreLib.endManual('error') end
                    oreLib.link.flying=nil
                    oreLib.link.state='error'
                    oreLib.log('[LINK] flight: '..tostring(err))
                end
            end
            wait(oreLib.link.flying and 0 or 100)
            imgui.Process = ui.window.v
        end
        oreLib.infiniteRun.update(ui.infrun.v)
        local px, py, pz = getCharCoordinates(PLAYER_PED)
        if ui.antifail.v and isCharPlayingAnim(PLAYER_PED, 'FALL_collapse') then
            clearCharTasksImmediately(PLAYER_PED)
        end
        if ui.fastwalk.v and ui.walkspeed.v > 1.0 and not isCharDead(PLAYER_PED) and not isCharInAnyCar(PLAYER_PED) then
            for i = 1, #WALK_ANIMS do
                local name = WALK_ANIMS[i][2]
                if isCharPlayingAnim(PLAYER_PED, name) then
                    setCharAnimSpeed(PLAYER_PED, name, ui.walkspeed.v)
                end
            end
        end
        if ui.autoroute.v and not ui.stats.v then
            local rx, ry = getScreenResolution()
            if osclock() - miniAt > 0.5 then
                miniText = sfmt(u8'Таймеры: %d (чужие ~%d)\nСкоро: %d  |  %s',
                    oreLib.summary.mined or 0, oreLib.summary.observed or 0, oreLib.summary.soon or 0,
                    navNames[oreLib.navStats.mode] or oreLib.navStats.mode or 'patrol')
                miniAt = osclock()
            end
            renderDrawBox(rx - 260, ry / 2 - 110, 250, 42, 0xAA000000)
            renderFontDrawText(font, u8:decode(miniText), rx - 250, ry / 2 - 104, 0xFFFFFFFF)
        end
        if ui.stats.v then
            local rx, ry = getScreenResolution()
            local sx     = rx - 250
            local sy     = ry / 2 - 100
            -- Stats change slowly; rebuild the (whole-DB) summary at most twice per second.
            if (osclock() - statsT) > 0.5 then
                local c, active, waitingCount, minedCount, expiredCount = 0, 0, 0, 0, 0
                local now_s     = ostime()
                local spawnT    = tonumber(cfg.main.spawn_time) or 380
                local soonW     = oreLib.SOON_WINDOW or 180
                for k, d in pairs(oreDB) do
                    c = c + 1
                    local st, eta = oreLib.spotState(d, now_s, spawnT)
                    if st == 'active' then
                        active = active + 1
                    elseif st == 'mined' then
                        minedCount = minedCount + 1
                        if eta <= soonW then waitingCount = waitingCount + 1 end
                    elseif st == 'expired' then
                        expiredCount = expiredCount + 1
                    end
                end
                local totalMined = 0
                for i = 0, 5 do totalMined = totalMined + _G.minedStats[i] end
                local sessionHours = mmax(0.0167, (osclock() - sessionStart) / 3600.0)
                local orePerHour   = totalMined / sessionHours
                local avgSpawn     = (spawnSamples.count > 0) and (spawnSamples.sum / spawnSamples.count) or 0
                local priceArr = { cfg.price.stone, cfg.price.bronze, cfg.price.silver, cfg.price.gold, cfg.price.metal }
                local income = 0
                for i = 1, 5 do income = income + (_G.minedStats[i] or 0) * (priceArr[i] or 0) end
                local txt = u8'СТАТИСТИКА РУД\n'
                txt = txt .. sfmt(u8'Добыто за сессию: %d (%.1f/ч)\n', totalMined, orePerHour)
                if income > 0 then
                    txt = txt .. sfmt(u8'Доход: %d (%.0f/ч)\n', income, income / sessionHours)
                end
                if totalMined > 0 then
                    for i = 1, 5 do
                        if _G.minedStats[i] > 0 then
                            txt = txt .. sfmt(' - %s: %d\n', oreTypeTag[i] or '?', _G.minedStats[i])
                        end
                    end
                    if _G.minedStats[0] > 0 then
                        txt = txt .. sfmt(u8' - Неизвестно: %d\n', _G.minedStats[0])
                    end
                end
                txt = txt .. '\n'
                if avgSpawn > 0 then
                    txt = txt .. sfmt(u8'Сред. время респа: %dс (%d замеров)\n', floor(avgSpawn), spawnSamples.count)
                end
                txt = txt .. sfmt(u8'Руды в очереди на спавн (0–%dс): %d\n', soonW, waitingCount)
                txt = txt .. sfmt(u8'Таймеров руды в памяти: %d\n', minedCount)
                txt = txt .. sfmt(u8'Всего точек в базе: %d\n', c)
                txt = txt .. sfmt(u8'Активно (сейчас): %d\n', active)
                if ui.autoroute.v then
                    txt = txt .. sfmt(u8'Авто-маршрут: цель %s\n', routeTarget and 'есть' or 'нет')
                end
                local extraLines = 0
                if not oreLib.scan.ok then
                    txt = txt .. u8'Скан пула: ОШИБКА — данные устарели\n'
                    extraLines = extraLines + 1
                end
                if oreLib.stop.reason then
                    local sreason = oreLib.stop.reason
                    if sreason == 'admin_freeze' then sreason = u8'заморозка администратором'
                    elseif sreason == 'admin_spec' then sreason = u8'наблюдение (спек)'
                    else sreason = tostring(sreason) end
                    txt = txt .. sfmt(u8'Стоп: %s\n', sreason)
                    extraLines = extraLines + 1
                end
                local lines = 9
                if income > 0 then lines = lines + 1 end
                if totalMined > 0 then
                    for i = 1, 5 do if _G.minedStats[i] > 0 then lines = lines + 1 end end
                    if _G.minedStats[0] > 0 then lines = lines + 1 end
                end
                if avgSpawn > 0 then lines = lines + 1 end
                if ui.autoroute.v then lines = lines + 1 end
                lines = lines + extraLines
                statsTxt   = txt
                statsLines = lines
                statsT     = osclock()
            end
            renderDrawBox(sx - 10, sy - 10, 250, statsLines * 15 + 10, 0xAA000000)
            renderFontDrawText(font, u8:decode(statsTxt), sx, sy, 0xFFFFFFFF)   -- CP1251 for render font
        end
        -- ESP: only walk the grid cells within the 150m draw range around the player,
        -- instead of iterating the entire database every frame.
        if ui.esp_basic.v or ui.esp_smart.v then
            local now = ostime()
            local pcx, pcy = gridCell(px), gridCell(py)
            for dx = -R_CELLS, R_CELLS do
                local col = oreGrid[pcx + dx]
                if col then
                    for dy = -R_CELLS, R_CELLS do
                        local cell = col[pcy + dy]
                        if cell then
                            for k in pairs(cell) do
                                local d = oreDB[k]
                                if d then drawOreEsp(k, d, px, py, pz, now) end
                            end
                        end
                    end
                end
            end
        end
    end
end

function main()
    while not isSampAvailable() do wait(0) end
    oreLib.initialize()
    oreLib.startScanning()
    oreLib.startNavigation()
    oreLib.startServices()
    print('Arizona Miner 3.4.4: Loaded successfully (/miner, /mine)')
    oreLib.render()
end
function hook.onSetObjectMaterial(objectId, data)
    if data and data.textureName then
        local tName = data.textureName
        if minetex then
            local _o = sampGetObjectHandleBySampId(objectId)
            if _o and doesObjectExist(_o) and oreLib.isOre(getObjectModel(_o)) then
                sampAddChatMessage('{AAAAAA}[tex] ' .. tostring(tName) .. ' => ' .. tostring(oreTextures[tName] or 0), -1)
            end
        end
        local oType = oreTextures[tName]
        if oType then
            local obj = sampGetObjectHandleBySampId(objectId)
            if obj and doesObjectExist(obj) and oreLib.isOre(getObjectModel(obj)) then
                local _, x, y, z = getObjectCoordinates(obj)
                local k = oreKey(x, y, z)
                if not oreInsert(k, { x=x, y=y, z=z, ls=ostime(), ct=0, type=oType }) then
                    -- ore objects carry several textures (base rock + the type one);
                    -- a specific type (2..5) always wins, never downgrade back to stone(1)
                    local d = oreDB[k]
                    if not d.locked then            -- game-text-confirmed type is authoritative
                        local cur = d.type or 0
                        if oType > 1 or cur == 0 then d.type = oType end
                    end
                end
                dbSaveDebounced()
            end
        end
    end
end
-- Reliable ore type from the mining game-text ("metal + 1", "bronze + 2", ...).
-- The mined spot is tagged + locked so the ambiguous texture detection can't change it,
-- and mined amounts are counted here (accurate per type).
function hook.onDisplayGameText(style, time, text)
    if type(text) == 'string' then oreLib.log('[GT] ' .. text) end
    if type(text) ~= 'string' then return end
    local t = text:lower():gsub('~[%w_]+~', ''):gsub('{%x%x%x%x%x%x}', '')
    local name, count = t:match('^%s*(%a+)%s*%+%s*(%d+)%s*$')
    local typ = ({stone = 1, bronze = 2, silver = 3, gold = 4, metal = 5})[name]
    local amt = tonumber(count)
    if not typ or not amt or amt < 1 then return end
    _G.minedStats[typ] = (_G.minedStats[typ] or 0) + amt
    -- tag the ore we just mined (nearest spot)
    -- which ore did we just mine? prefer the bot's active mining target,
    -- else the ore we are standing right on (tight radius) -- avoids tagging the next ore
    local key
    local px, py, pz = getCharCoordinates(PLAYER_PED)
    local attempt = oreLib.mining
    local target = attempt and oreDB[attempt.key]
    if target and attempt.hasStarted and getDist(px, py, pz, target.x, target.y, target.z) <= 3.5 then
        key = attempt.key
        attempt.rewardAt = attempt.rewardAt or osclock()
    elseif lastMineKey and oreDB[lastMineKey] and (osclock() - lastMineT) < 6.0 then
        local recent = oreDB[lastMineKey]
        if getDist(px, py, pz, recent.x, recent.y, recent.z) <= 3.5 then key = lastMineKey end
    end
    if not key then
        local best, bd = nil, 3.5
        for k, d in pairs(oreDB) do
            local dist = getDist(px, py, pz, d.x, d.y, d.z)
            if dist < bd then bd = dist; best = k end
        end
        key = best
    end
    if key and oreDB[key] then
        local spot = oreDB[key]
        if spot.active then
            lastRewardKey, lastRewardT = key, osclock()
        elseif spot.ct and spot.ct > 0 and os.time() - spot.ct <= 3 then
            spot.timer = true
            spot.timerSource = 'confirmed'
        end
        oreDB[key].type   = typ
        oreDB[key].locked = true
        dbSaveDebounced()
    end
end
-- ============================================================
-- Hook: auto-respond to incoming /b chat messages
-- ============================================================
function oreLib.lowerGameText(text)
    -- SA-MP chat uses CP1251. Lua's string.lower may only handle ASCII.
    return (text:lower():gsub('[\192-\223]', function(char)
        return string.char(char:byte() + 32)
    end):gsub('\168', '\184'))
end

function oreLib.noticeText(text)
    local normalized = oreLib.lowerGameText(text)
    normalized = normalized:gsub('{%x%x%x%x%x%x%x%x}', ''):gsub('{%x%x%x%x%x%x}', '')
    normalized = normalized:gsub('^%s+', ''):gsub('%s+$', '')
    normalized = normalized:gsub('^%[сервер%]%s*[:%-]?%s*', '')
    return normalized:gsub('^%[администрация%]%s*[:%-]?%s*', '')
end

function oreLib.adminNotice(text)
    if text:find('снят', 1, true) or text:find('размороз', 1, true)
        or text:find('окончен', 1, true) or text:find('завершен', 1, true)
        or text:find('завершён', 1, true) or text:find('?', 1, true) then return end

    local passive = text:gsub('^вы были ', 'вы ')
    if passive:match('^вы заморожены администратором[%s%.!]') or passive == 'вы заморожены администратором' then
        return 'freeze'
    end

    local action = text:match('^администратор%s+(.+)$')
    if action then
        -- An optional nickname and player ID can precede the action.
        if not action:match('^заморозил%s') and not action:match('^наблюдает%s')
            and not action:match('^начал%s') and not action:match('^следит%s') then
            local tail, count = action:gsub('^[%w_.%-]+%[%d+%]%s+', '', 1)
            action = count > 0 and tail or action:gsub('^[%w_.%-]+%s+', '', 1)
        end
        local sentence = action .. ' '
        if sentence:match('^заморозил вас[%s%.!]') then return 'freeze' end
        if sentence:match('^начал наблюдение за вами[%s%.!]') or sentence:match('^наблюдает за вами[%s%.!]')
            or sentence:match('^следит за вами[%s%.!]') then return 'spec' end
    end
    if text == 'за вами наблюдает администратор'
        or text:match('^за вами наблюдает администратор[%s%.!]') then return 'spec' end
end

function oreLib.isHospitalNotice(text)
    if text:find('?', 1, true) then return false end
    return text:find('^вы попали в больниц') or text:find('^вы находитесь в больниц')
        or text:find('^вас доставили в больниц') or text:find('^вас доставили в госпитал')
end

function oreLib.isMissingToolNotice(text)
    return (text:find('купить у лари', 1, true) or text:find('купите у лари', 1, true))
        and (text:find('инструмент', 1, true) or text:find('кирк', 1, true))
end

function hook.onServerMessage(color, text)
    if type(text) == 'string' then oreLib.log('[CHAT] ' .. text) end
    if type(text) == 'string' and (ui.autoroute.v or ui.automine.v) then
        local notice = oreLib.noticeText(text)
        local admin = oreLib.adminNotice(notice)
        if admin == 'freeze' then
            oreLib.adminStop('admin_freeze', text)
        elseif admin == 'spec' then
            oreLib.adminStop('admin_spec', text)
        elseif tobool(cfg.main.hospital) and oreLib.isHospitalNotice(notice) then
            local hx, hy, hz = getCharCoordinates(PLAYER_PED)
            if isCharDead(PLAYER_PED) or (not oreLib.inMine(hx, hy, hz) and oreLib.hosp.isPos(hx, hy, hz)) then
                oreLib.hosp.disable('hospital', 'Подтверждена госпитализация')
            else
                oreLib.log('[HOSPITAL] уведомление без подтверждения по состоянию игрока: ' .. text)
            end
        elseif osclock() - oreLib.lastDigAttempt < 4 and oreLib.isMissingToolNotice(notice) then
            oreLib.log('[NOTOOL] ' .. text)
            oreLib.hosp.disable('missing_tool', 'Нет кирки для добычи (купите у Лари)')
            return
        end
    end
    if not ui.auto_respond.v then return end
    if type(text) ~= 'string' then return end
    -- Detect /b (OOC) messages by format: (( ... ))
    local isOOC = false
    if text:find('^%(%( ') or text:find('^%(%(') then
        isOOC = true
    end
    if not isOOC then return end
    -- Skip own messages
    local ok, myId = pcall(function() return select(2, sampGetPlayerIdByCharHandle(PLAYER_PED)) end)
    if ok and myId then
        local myNick = sampGetPlayerNickname(myId)
        if myNick then
            local sender = text:match('^%(%(? ?([%w_]+)')
            if sender and sender == myNick then return end
        end
    end
    -- Cooldown check
    if (osclock() - lastAutoRespondTime) < autoRespondCooldown then return end
    -- Send with natural delay
    lua_thread.create(function()
        wait(math.random(800, 2500))
        sendRandomResponse()
    end)
end