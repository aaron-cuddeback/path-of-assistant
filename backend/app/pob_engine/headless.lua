-- Headless host for the user's installed Path of Building 2.
-- Stubs the SimpleGraphic API so PoB2's own calc modules run without a window,
-- never runs the updater, and never writes settings back into the install.

local callbackTable = { }
local mainObject
function runCallback(name, ...)
	if callbackTable[name] then return callbackTable[name](...)
	elseif mainObject and mainObject[name] then return mainObject[name](mainObject, ...) end
end
function SetCallback(name, func) callbackTable[name] = func end
function GetCallback(name) return callbackTable[name] end
function SetMainObject(obj) mainObject = obj end

local imageHandleClass = { }
imageHandleClass.__index = imageHandleClass
function NewImageHandle() return setmetatable({ }, imageHandleClass) end
function imageHandleClass:Load() self.valid = true end
function imageHandleClass:Unload() self.valid = false end
function imageHandleClass:IsValid() return self.valid end
function imageHandleClass:SetLoadingPriority() end
function imageHandleClass:ImageSize() return 1, 1 end

function RenderInit() end
function GetScreenSize() return 1920, 1080 end
function GetScreenScale() return 1 end
function GetDPIScaleOverridePercent() return 0 end
function SetDPIScaleOverridePercent() end
function SetClearColor() end
function SetDrawLayer() end
function SetViewport() end
function SetDrawColor() end
function DrawImage() end
function DrawImageQuad() end
function DrawString() end
function DrawStringWidth() return 1 end
function DrawStringCursorIndex() return 0 end
function StripEscapes(text) return text:gsub("%^%d", ""):gsub("%^x%x%x%x%x%x%x", "") end
function GetAsyncCount() return 0 end
function NewFileSearch() end
function SetWindowTitle() end
function GetCursorPos() return 0, 0 end
function SetCursorPos() end
function ShowCursor() end
function IsKeyDown() return false end
function Copy() end
function Paste() return "" end
function Deflate() return "" end
function Inflate() return "" end
function GetTime() return math.floor(os.clock() * 1000) end
function GetScriptPath() return "" end
function GetRuntimePath() return "" end
-- A throwaway user path so PoB2 never reads or writes the real Settings.xml
function GetUserPath() return POA_USER_PATH or "" end
function MakeDir() end
function RemoveDir() end
function SetWorkDir() end
function GetWorkDir() return "" end
function LaunchSubScript() end
function AbortSubScript() end
function IsSubScriptRunning() return false end
function GetSubScript() end
function LoadModule(fileName, ...)
	fileName = fileName:gsub("\\", "/")
	if not fileName:match("%.lua") then fileName = fileName .. ".lua" end
	local func, err = loadfile(fileName)
	if func then return func(...) end
	error("LoadModule() error loading '" .. fileName .. "': " .. err)
end
function PCall(func, ...)
	local ret = { pcall(func, ...) }
	if ret[1] then table.remove(ret, 1) return nil, unpack(ret) end
	return ret[2]
end
function PLoadModule(fileName, ...)
	fileName = fileName:gsub("\\", "/")
	if not fileName:match("%.lua") then fileName = fileName .. ".lua" end
	local func, err = loadfile(fileName)
	if func then return PCall(func, ...) end
	error("PLoadModule() error loading '" .. fileName .. "': " .. err)
end
function ConPrintf() end
-- stdout is the JSON channel to the Python worker; keep it clean
print = function() end
function ConPrintTable() end
function ConExecute() end
function ConClear() end
function SpawnProcess() end
function OpenURL() end
function SetProfiling() end
function Restart() end
function Exit() end
function TakeScreenshot() end
function GetCloudProvider() return nil end

arg = arg or { }

-- Pure-Lua fallback for lua-utf8 when running headless on Linux/macOS without the C module.
-- PoB2 only calls lua-utf8 for number formatting (Common.lua) and edit-box cursor movement.
local _utf8_fallback = {
	reverse = string.reverse,
	gsub = string.gsub,
	find = string.find,
	sub = string.sub,
	match = string.match,
	len = function(s) return #s end,
	lower = string.lower,
	upper = string.upper,
	byte = string.byte,
	char = string.char,
	next = function(s, i, step)
		step = step or 1
		local pos = (i or 1) + step
		if pos < 1 or pos > #s + 1 then return nil end
		return pos
	end,
}

local l_require = require
function require(name)
	if name == "lcurl.safe" or name == "lcurl" then return nil end
	if name == "lua-utf8" then
		local ok, mod = pcall(l_require, name)
		if ok and mod then return mod end
		return _utf8_fallback
	end
	return l_require(name)
end

-- PoB2's Launch.lua starts with a SimpleGraphic directive (`#@ SimpleGraphic`) on line 1.
-- LuaJIT only skips `#!` shebangs natively, so strip a leading `#@` line while keeping the newline
-- so Lua error line numbers stay unchanged.
local function _dofile_strip_directive(path)
	local f, openErr = io.open(path, "rb")
	if not f then error("cannot open " .. tostring(path) .. ": " .. tostring(openErr)) end
	local src = f:read("*a")
	f:close()
	-- A UTF-8 BOM (Windows editors / some Rusty PoB2 builds) would hide the directive from the pattern.
	src = src:gsub("^\239\187\191", "")
	src = src:gsub("^#@[^\r\n]*", "")
	local chunk, loadErr = loadstring(src, "@" .. path)
	-- Level 0: report the Launch.lua syntax error as-is, not prefixed with a headless.lua location.
	if not chunk then error(loadErr, 0) end
	return chunk()
end

_dofile_strip_directive("Launch.lua")
-- Skip the update check: never touch the install
launch.CheckForUpdate = function() end
mainObject.continuousIntegrationMode = false
runCallback("OnInit")
runCallback("OnFrame")
if mainObject.promptMsg then error("PoB2 failed to start: " .. tostring(mainObject.promptMsg)) end
POA_BOOTED = true
if mainObject and mainObject.main then
	mainObject.main.disableDevAutoSave = true
end

-- ---------------------------------------------------------------------------
-- Path of Assistant API (called from pob_engine/worker.py)
-- ---------------------------------------------------------------------------
local json = l_require("dkjson")

local STAT_KEYS = {
	"FullDPS", "CombinedDPS", "TotalDPS", "AverageDamage",
	"Life", "EnergyShield", "Mana", "Spirit", "Armour", "Evasion",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist",
	"FireResistTotal", "ColdResistTotal", "LightningResistTotal", "ChaosResistTotal",
	"TotalEHP",
}

local function pickStats(output)
	local stats = { }
	if not output then return stats end
	for _, key in ipairs(STAT_KEYS) do
		local v = output[key]
		if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
			stats[key] = v
		end
	end
	-- What minions deal is a separate output: the character's own DPS stays 0 for a minion skill
	local minionDPS = output.Minion and output.Minion.CombinedDPS
	stats.MinionDPS = type(minionDPS) == "number" and minionDPS == minionDPS and minionDPS < math.huge and minionDPS or 0
	return stats
end

-- The stat that describes the build's damage: Full DPS when the build uses it, the minions' when the
-- character itself deals none (like dps_stat in passive_respec.py), else the main skill's
local function dpsStat(stats, useFullDPS)
	if useFullDPS then return "FullDPS" end
	return (stats.CombinedDPS or 0) == 0 and (stats.MinionDPS or 0) > 0 and "MinionDPS" or "CombinedDPS"
end

local function currentBuild()
	return mainObject.main.modes["BUILD"]
end

function poa_load_build(xmlText)
	-- PoB2 keeps the previous build's tabs when it cannot read the new XML: drop them first, so a
	-- failed load is an error and never the last character's items and stats
	local previous = currentBuild()
	if previous then
		previous.unsaved = false
		previous.abortSave = true
		previous.itemsTab, previous.calcsTab = nil, nil
	end
	mainObject.main:SetMode("BUILD", false, "Path of Assistant", xmlText)
	runCallback("OnFrame")
	local build = currentBuild()
	if not build or not build.calcsTab or not build.calcsTab.mainOutput then
		return json.encode({ ok = false, error = "PoB2 could not calculate this build." })
	end
	return json.encode({ ok = true, stats = pickStats(build.calcsTab.mainOutput) })
end

-- True when the item may go in this slot of the active item set / weapon set (shared by compare and equip)
local function slotAccepts(build, item, slotName, slot)
	local itemsTab = build.itemsTab
	local weaponSet = build.calcsTab.mainEnv and build.calcsTab.mainEnv.weaponSet or itemsTab.activeItemSet.weaponSet
	return itemsTab:IsItemValidForSlot(item, slotName) and not slot.inactive
		and (not slot.weaponSet or slot.weaponSet == weaponSet)
		and (slot.weaponSet or slot.shown()) and true or false
end

-- Stats the way poa_compare reports them (FullDPS when the build uses it)
local function buildStats(build)
	local calcFunc, calcBase = build.calcsTab:GetMiscCalculator()
	local useFullDPS = (calcBase and (calcBase.FullDPS or 0) > 0) or false
	local stats = pickStats(useFullDPS and calcFunc({ }, true) or calcBase)
	return stats, dpsStat(stats, useFullDPS)
end

-- PoB2 counts Barrage's repeats on every shot of the main skill (since 0.28) and ignores its cooldown, so the
-- DPS is that of a shot Barrage empowers. Calls read(calcFunc, calcBase) with Barrage switched off, like
-- unticking the gem in PoB2. nil when the build has no active Barrage, or Barrage sits in the main skill's own
-- group (switching it off could select another skill). The build is left as it was.
local function withoutBarrage(build, read)
	local gems = { }
	for index, group in ipairs(build.skillsTab and build.skillsTab.socketGroupList or { }) do
		for _, gem in ipairs(group.enabled and group.gemList or { }) do
			if gem.enabled and gem.skillId == "BarragePlayer" then
				if index == build.mainSocketGroup then return nil end
				gems[#gems + 1] = gem
			end
		end
	end
	if #gems == 0 then return nil end
	for _, gem in ipairs(gems) do gem.enabled = false end
	wipeGlobalCache()
	local ok, result = pcall(function() return read(build.calcsTab.calcs.getMiscCalculator(build)) end)
	for _, gem in ipairs(gems) do gem.enabled = true end
	wipeGlobalCache()
	return ok and result or nil
end

-- The build's DPS with Barrage off; no "dps" when the build does not use it
function poa_without_barrage()
	local build = currentBuild()
	if not build or not build.calcsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local _, stat = buildStats(build)
	local dps = withoutBarrage(build, function(calcFunc, calcBase)
		return pickStats(stat == "FullDPS" and calcFunc({ }, true) or calcBase)[stat]
	end)
	return json.encode({ ok = true, dps_stat = stat, dps = dps })
end

-- Select the skill that deals the most damage when the selected main skill deals none (Wind Dancer, an aura...):
-- every DPS comparison would be 0 to 0. A build that shows damage is left alone, so the player's choice counts.
-- argText is JSON: { prefer = "<skill>" }, the skill used before: it wins over a stronger one when it deals damage.
-- Attacks PoB2 adds itself (Parry, a weapon's basic attack) only count when the player supports them.
-- Returns { changed = false } or the build XML with the new selection. Nothing is written to disk.
function poa_damage_skill(argText)
	local args = json.decode(argText or "") or { }
	local build = currentBuild()
	if not build or not build.skillsTab or not build.calcsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local stats, stat = buildStats(build)
	if (stats[stat] or 0) > 0 then
		return json.encode({ ok = true, changed = false })
	end
	local groups, selected = build.skillsTab.socketGroupList, build.mainSocketGroup
	local function skillName(group)
		local gem = group and group.gemList[1]
		return gem and (gem.gemData and gem.gemData.name or gem.nameSpec) or nil
	end
	local best, bestDPS = nil, 0
	for index, group in ipairs(groups) do
		if group.enabled and index ~= selected and (group.source ~= "Default Attack" or #group.gemList > 1) then
			build.mainSocketGroup = index
			wipeGlobalCache()
			local ok, output = pcall(function() return (select(2, build.calcsTab.calcs.getMiscCalculator(build))) end)
			if ok and type(output) == "table" then
				local picked = pickStats(output)
				local dps = picked[dpsStat(picked, false)] or 0
				local gem = group.gemList[1]
				if dps > 0 and args.prefer and gem and (gem.nameSpec == args.prefer or skillName(group) == args.prefer) then
					best, bestDPS = index, dps
					break
				end
				if dps > bestDPS then best, bestDPS = index, dps end
			end
		end
	end
	build.mainSocketGroup = best or selected
	wipeGlobalCache()
	if not best then
		return json.encode({ ok = true, changed = false })
	end
	build.modFlag, build.buildFlag = true, true
	runCallback("OnFrame")
	local xmlText = build:SaveDB("Path of Assistant")
	if type(xmlText) ~= "string" or xmlText == "" then
		return json.encode({ ok = false, dirty = true, error = "PoB2 could not save the build." })
	end
	local reloaded = json.decode(poa_load_build(xmlText))
	if not reloaded or not reloaded.ok then
		return json.encode({ ok = false, dirty = true, error = "PoB2 could not load the build it just saved." })
	end
	return json.encode({
		ok = true, changed = true, skill = skillName(groups[best]), selected = skillName(groups[selected]),
		dps = bestDPS, xml = xmlText,
	})
end

-- Equip an item in one slot of the loaded build and return the new build XML.
-- argText is JSON: { item = "<item text>", slot = "<PoB2 slot name>" }.
-- Nothing is written to disk: SaveDB only composes the XML text. The build is then loaded again
-- from that XML, so the stats returned (and every later compare) come from exactly what was saved.
function poa_equip(argText)
	local args = json.decode(argText)
	if type(args) ~= "table" or type(args.item) ~= "string" or type(args.slot) ~= "string" then
		return json.encode({ ok = false, error = "Bad equip request." })
	end
	local build = currentBuild()
	if not build or not build.itemsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local itemsTab = build.itemsTab
	local slotName = args.slot
	local slot = itemsTab.slots[slotName]
	if not slot or slot.nodeId then
		return json.encode({ ok = false, error = "PoB2 has no equipment slot named '" .. slotName .. "' in this build." })
	end
	local item = new("Item"):Item((args.item:gsub("\r\n", "\n")))
	if not item.base then
		return json.encode({ ok = false, error = "PoB2 could not read this item." })
	end
	if not slotAccepts(build, item, slotName, slot) then
		return json.encode({ ok = false, error = "PoB2 says this item cannot go in " .. slotName .. " in this build." })
	end

	local replaced = itemsTab.items[slot.selItemId]
	local replacedName = replaced and replaced.name or nil
	-- From here on the loaded build is changed: any failure must make the caller reload it
	itemsTab:AddItem(item, true)
	slot:SetSelItemId(item.id)
	itemsTab:PopulateSlots()
	build.buildFlag = true
	runCallback("OnFrame")
	if not build.calcsTab or not build.calcsTab.mainOutput then
		return json.encode({ ok = false, dirty = true, error = "PoB2 could not calculate the build with this item." })
	end
	if slot.selItemId ~= item.id then
		return json.encode({ ok = false, dirty = true, error = "PoB2 did not keep the item in " .. slotName .. "." })
	end
	local xmlText = build:SaveDB("Path of Assistant")
	if type(xmlText) ~= "string" or xmlText == "" then
		return json.encode({ ok = false, dirty = true, error = "PoB2 could not save the build." })
	end

	local reloaded = json.decode(poa_load_build(xmlText))
	if not reloaded or not reloaded.ok then
		return json.encode({ ok = false, dirty = true, error = "PoB2 could not load the build it just saved." })
	end
	local stats, dpsStat = buildStats(currentBuild())
	return json.encode({
		ok = true,
		item = item.name,
		slot = slotName,
		replaced = replacedName,
		dps_stat = dpsStat,
		stats = stats,
		xml = xmlText,
	})
end

function poa_compare(itemText)
	local build = currentBuild()
	if not build or not build.itemsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local itemsTab = build.itemsTab
	local item = new("Item"):Item((itemText:gsub("\r\n", "\n")))
	if not item.base then
		return json.encode({ ok = false, error = "PoB2 could not read this item." })
	end

	local calcFunc, calcBase = build.calcsTab:GetMiscCalculator()
	local useFullDPS = (calcBase and (calcBase.FullDPS or 0) > 0) or false
	local base = useFullDPS and calcFunc({ }, true) or calcBase

	local slots = { }
	for slotName, slot in pairs(itemsTab.slots) do
		if slotAccepts(build, item, slotName, slot) then
			local selItem = itemsTab.items[slot.selItemId]
			local output = calcFunc({ repSlotName = slotName, repItem = item }, useFullDPS)
			slots[#slots + 1] = {
				slot = slotName,
				equipped = selItem and selItem.name or nil,
				stats = pickStats(output),
			}
		end
	end
	table.sort(slots, function(a, b) return a.slot < b.slot end)
	-- The same swap with Barrage off: { before = DPS, after = { [slot] = DPS } }
	local stat = dpsStat(pickStats(base), useFullDPS)
	local noBarrage = withoutBarrage(build, function(calc, calcedBase)
		local after = { }
		for _, entry in ipairs(slots) do
			after[entry.slot] = pickStats(calc({ repSlotName = entry.slot, repItem = item }, useFullDPS))[stat]
		end
		return { before = pickStats(useFullDPS and calc({ }, true) or calcedBase)[stat], after = after }
	end)
	-- Mod lines PoB2 could not parse (shown red in PoB2): lets callers reject a bad translation
	local unsupported = { }
	for _, list in ipairs({ item.runeModLines, item.enchantModLines, item.implicitModLines, item.explicitModLines }) do
		for _, modLine in ipairs(list or { }) do
			if modLine.extra then
				unsupported[#unsupported + 1] = modLine.line
			end
		end
	end
	return json.encode({
		ok = true,
		item = item.name,
		unsupported = unsupported,
		dps_stat = stat,
		without_barrage = noBarrage,
		base = pickStats(base),
		slots = slots,
	})
end

-- ---------------------------------------------------------------------------
-- Item ratings: what each equipped item gives, and the mods its base can roll
-- ---------------------------------------------------------------------------
local AUDIT_STAT_KEYS = { "ManaRegen", "LifeRegen", "MovementSpeedMod" }

-- Resistances that change nothing about the damage this character takes: chaos with Chaos Inoculation,
-- and lightning with Doryani's Prototype ("Lightning Resistance does not affect Lightning damage taken").
-- `override` is the item swap behind `output`, because the effect can come from the item that is replaced.
local function ignoredResists(build, output, override)
	local ignored = { }
	local ok, env = pcall(build.calcsTab.calcs.initEnv, build, "CALCULATOR", override)
	for _, element in ipairs({ "Fire", "Cold", "Lightning", "Chaos" }) do
		if (ok and env and env.modDB:Flag(nil, "SelfIgnore" .. element .. "Resistance"))
			or (element == "Chaos" and output.ChaosInoculation) then
			ignored[#ignored + 1] = element .. "Resist"
		end
	end
	return ignored
end

local function auditStats(output)
	local stats = pickStats(output)
	stats.IgnoredResists = output and output.IgnoredResists
	for _, key in ipairs(AUDIT_STAT_KEYS) do
		local v = output and output[key]
		if type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge then
			stats[key] = v
		end
	end
	return stats
end

-- Explicit mod lines as shown to the player: rolls resolved, no PoB2 markup
local function explicitLines(item)
	local lines = { }
	for _, modLine in ipairs(item.explicitModLines or { }) do
		if item:CheckModLineVariant(modLine) then
			local line = modLine.range and itemLib.applyRange(modLine.line, modLine.range, modLine.valueScalar) or modLine.line
			for part in line:gmatch("[^\n]+") do
				lines[#lines + 1] = part
			end
		end
	end
	return lines
end

-- Prefixes and suffixes PoB2 says can spawn on this item's base
local function rollableMods(item)
	local mods = { }
	for modId, mod in pairs(item.affixes or { }) do
		if (mod.type == "Prefix" or mod.type == "Suffix") and item:GetModSpawnWeight(mod) > 0 then
			local lines = { }
			for _, line in ipairs(mod) do lines[#lines + 1] = line end
			mods[#mods + 1] = { id = modId, type = mod.type, affix = mod.affix, level = mod.level, group = mod.group, lines = lines }
		end
	end
	return mods
end

-- A copied item with the prefixes/suffixes its base can roll. Needs no loaded build.
function poa_item_mods(itemText)
	local item = new("Item"):Item((itemText:gsub("\r\n", "\n")))
	if not item.base then
		return json.encode({ ok = false, error = "PoB2 could not read this item." })
	end
	local tags = { }
	for tag, on in pairs(item.base.tags or { }) do
		if on then tags[#tags + 1] = tag end
	end
	table.sort(tags)
	return json.encode({
		ok = true,
		name = item.name,
		rarity = item.rarity,
		type = item.type,
		weapon = item.base.weapon and true or false,
		tags = tags,
		explicits = explicitLines(item),
		mods = rollableMods(item),
	})
end

function poa_audit()
	local build = currentBuild()
	if not build or not build.itemsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local itemsTab = build.itemsTab
	local calcFunc, calcBase = build.calcsTab:GetMiscCalculator()
	local useFullDPS = (calcBase and (calcBase.FullDPS or 0) > 0) or false
	local base = useFullDPS and calcFunc({ }, true) or calcBase
	local weaponSet = build.calcsTab.mainEnv and build.calcsTab.mainEnv.weaponSet or itemsTab.activeItemSet.weaponSet

	local slots = { }
	for slotName, slot in pairs(itemsTab.slots) do
		local item = itemsTab.items[slot.selItemId]
		-- Equipment of the active weapon set only: no jewel sockets, no swap weapons
		if item and item.base and not slot.nodeId and not slot.inactive
			and (not slot.weaponSet or slot.weaponSet == weaponSet) then
			local entry = {
				slot = slotName,
				name = item.name,
				rarity = item.rarity,
				type = item.type,
				item_level = item.itemLevel,
				explicits = explicitLines(item),
				mods = rollableMods(item),
			}
			local ok, output = pcall(calcFunc, { repSlotName = slotName, repItem = nil }, useFullDPS)
			if ok and type(output) == "table" then
				entry.without = auditStats(output)
			end
			slots[#slots + 1] = entry
		end
	end
	table.sort(slots, function(a, b) return a.slot < b.slot end)
	base.IgnoredResists = ignoredResists(build, base)
	return json.encode({
		ok = true,
		level = build.characterLevel,
		dps_stat = dpsStat(pickStats(base), useFullDPS),
		base = auditStats(base),
		slots = slots,
	})
end

-- The equipped item as a rare without explicit mods: same base, quality, runes and implicits
local function bareItemText(item)
	local out = { "Rarity: RARE", "Target", item.baseName }
	local keep = { ["Base Type Id"] = true, ["Quality"] = true, ["Sockets"] = true, ["Rune"] = true,
		["Item Level"] = true, ["Catalyst"] = true, ["CatalystQuality"] = true }
	local implicitsLeft
	for line in item:BuildRaw():gmatch("[^\n]+") do
		if implicitsLeft then
			if implicitsLeft <= 0 then break end
			implicitsLeft = implicitsLeft - 1
			out[#out + 1] = line
		else
			local count = line:match("^Implicits: (%d+)$")
			if count then
				implicitsLeft = tonumber(count)
				out[#out + 1] = line
			elseif keep[line:match("^([%a ]+): ") or ""] then
				out[#out + 1] = line
			end
		end
	end
	return table.concat(out, "\n")
end

-- Stats of the build with the item in one slot rebuilt from other explicit mods.
-- argText is JSON: { slot = "<PoB2 slot name>", variants = { { "<mod line>", ... }, ... } }.
-- Mod lines may hold ranges; "{range:0.5}" in front picks the roll. The loaded build is not changed.
function poa_try_mods(argText)
	local args = json.decode(argText)
	local build = currentBuild()
	if not build or not build.itemsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local slot = type(args) == "table" and build.itemsTab.slots[args.slot or ""]
	local item = slot and build.itemsTab.items[slot.selItemId]
	if not item or not item.base or type(args.variants) ~= "table" then
		return json.encode({ ok = false, error = "There is no item to try mods on in this slot." })
	end
	local bare = bareItemText(item)
	local calcFunc, calcBase = build.calcsTab:GetMiscCalculator()
	local useFullDPS = (calcBase and (calcBase.FullDPS or 0) > 0) or false
	local ignored
	local results = { }
	for i, lines in ipairs(args.variants) do
		results[i] = false
		local ok, output = pcall(function()
			local candidate = new("Item"):Item(bare .. (#lines > 0 and "\n" or "") .. table.concat(lines, "\n"))
			if not candidate.base then return nil end
			return calcFunc({ repSlotName = args.slot, repItem = candidate }, useFullDPS)
		end)
		if ok and type(output) == "table" then
			-- No mod a rare can roll has this effect, so one look without the item covers every variant
			ignored = ignored or ignoredResists(build, output, { repSlotName = args.slot, repItem = nil })
			output.IgnoredResists = ignored
			results[i] = auditStats(output)
		end
	end
	return json.encode({ ok = true, results = results })
end

-- ---------------------------------------------------------------------------
-- Gems: what PoB2 knows about every gem, and what each skill of the build does
-- ---------------------------------------------------------------------------
local skillTypeNames = { }
for name, id in pairs(SkillType) do skillTypeNames[id] = name end

local function sortedTypeNames(types)
	local names = { }
	for id, on in pairs(types or { }) do
		if on and skillTypeNames[id] then names[#names + 1] = skillTypeNames[id] end
	end
	table.sort(names)
	return names
end

-- Skill types in PoB2's postfix order ("Attack", "Spell", "OR")
local function typeExpression(types)
	local names = { }
	for _, id in ipairs(types or { }) do names[#names + 1] = skillTypeNames[id] or tostring(id) end
	return names
end

-- The text of a gem's tooltip at one level and quality, from PoB2's own stat descriptions
local function gemEffectLines(gemData, level, quality)
	local lines, seen = { }, { }
	local function add(line)
		line = StripEscapes(tostring(line)):gsub("\n", " ")
		if line ~= "" and not seen[line] then
			seen[line] = true
			lines[#lines + 1] = line
		end
	end
	for index, effect in ipairs(gemData.grantedEffectList or { }) do
		local at = effect.levels[level] or effect.levels[1] or { }
		if index > 1 and effect.name and effect.name ~= gemData.name then add("[" .. effect.name .. "]") end
		if at.manaMultiplier and at.manaMultiplier ~= 0 then add(("Cost Multiplier: %d%%"):format(at.manaMultiplier + 100)) end
		if at.reservationMultiplier and at.reservationMultiplier ~= 0 then add(("Reservation Multiplier: %d%%"):format(at.reservationMultiplier + 100)) end
		if at.spiritReservationFlat then add(("%s: %g Spirit"):format(effect.support and "Additional Reservation" or "Reservation", at.spiritReservationFlat)) end
		if at.spiritReservationPercent then add(("Reservation: %g%% Spirit"):format(at.spiritReservationPercent)) end
		for _, res in ipairs(data.costs) do
			local cost = at.cost and at.cost[res.Resource]
			if cost and cost ~= 0 then add("Cost: " .. res.ResourceString:gsub("{0}", ("%g"):format(round(cost / res.Divisor, 2)))) end
		end
		if at.cooldown then add(("Cooldown Time: %.2f sec"):format(at.cooldown) .. ((at.storedUses or 1) > 1 and (" (%d uses)"):format(at.storedUses) or "")) end
		if at.attackSpeedMultiplier then add(("Attack Speed: %g%% of base"):format(100 + at.attackSpeedMultiplier)) end
		if at.baseMultiplier then add(("Attack Damage: %g%% of base"):format(round(at.baseMultiplier * 100, 1))) end
		if not effect.support and (effect.castTime or 0) > 0 and not (gemData.tags or { }).attack then add(("Cast Time: %.2f sec"):format(effect.castTime)) end
		if at.critChance then add(("Critical Hit Chance: %g%%"):format(at.critChance)) end
		for setIndex, set in ipairs(effect.statSets or { }) do
			-- A second part of the skill (its beam, its explosion...) repeats lines with other values
			if setIndex > 1 and (set.label or "") ~= "" then
				seen = { }
				add("[" .. set.label .. "]")
			end
			local ok, described = pcall(function()
				local stats = calcLib.buildSkillInstanceStats({ level = level, quality = quality or 0 }, effect, set, false)
				return (data.describeStats(stats, set.statDescriptionScope))
			end)
			if ok and type(described) == "table" then
				for _, line in ipairs(described) do add(line) end
			end
		end
	end
	return lines
end

-- The effect lines of a support that PoB2 has no calculation for (it shows them in its "unsupported" colour), and
-- whether that is all of them. The cost multiplier is no effect. Nothing for a support whose only calculated stats
-- have no line of their own (Medved's Felling): its lines may well describe those.
local function notCalculated(gemData)
	local lines, calculated, silent = { }, false, false
	for _, effect in ipairs(gemData.grantedEffectList or { }) do
		for _, set in ipairs(effect.support and effect.statSets or { }) do
			local ok, described, stats = pcall(function()
				local values = calcLib.buildSkillInstanceStats({ level = 1, quality = 0 }, effect, set, false)
				for stat in pairs(values) do
					local map = set.statMap[stat]
					if map and #map > 0 then silent = true end
				end
				return data.describeStats(values, set.statDescriptionScope)
			end)
			for _, line in ipairs(ok and described or { }) do
				if stats[line] and not set.statMap[stats[line]] then
					lines[#lines + 1] = (StripEscapes(tostring(line)):gsub("\n", " "))
				else
					calculated = true
				end
			end
		end
	end
	if #lines == 0 or (silent and not calculated) then return nil end
	return lines, not calculated or nil
end

function poa_gems()
	local gems = { }
	for id, gem in pairs(data.gems) do
		local effect = gem.grantedEffect
		if effect and not gem.uniqueTriggered then
			local support = effect.support and true or false
			local maxLevel = gem.naturalMaxLevel or 1
			local entry = {
				id = id, name = gem.name, support = support, type = gem.gemType, tags = gem.tagString,
				tier = gem.Tier, weapon = gem.weaponRequirements, description = effect.description,
				from_item = effect.fromItem and true or nil, from_tree = effect.fromTree and true or nil,
				lineage = effect.isLineage and true or nil,
				legacy = (gem.legacy or effect.legacy) and true or nil, hidden = effect.hidden and true or nil,
				str = gem.reqStr, dex = gem.reqDex, int = gem.reqInt, max_level = maxLevel,
				effects = gemEffectLines(gem, 1, 0),
			}
			if support then
				entry.require = typeExpression(effect.requireSkillTypes)
				entry.exclude = typeExpression(effect.excludeSkillTypes)
				entry.add_types = typeExpression(effect.addSkillTypes)
				entry.family = effect.gemFamily
				entry.not_calculated, entry.nothing_calculated = notCalculated(gem)
				entry.ignore_minion = effect.ignoreMinionTypes and true or nil
				entry.gems_only = effect.supportGemsOnly and true or nil
			else
				entry.types = sortedTypeNames(effect.skillTypes)
				entry.minion_types = sortedTypeNames(effect.minionSkillTypes)
				entry.unsupportable = effect.cannotBeSupported and true or nil
				if maxLevel > 1 then entry.effects_max = gemEffectLines(gem, maxLevel, 0) end
			end
			gems[#gems + 1] = entry
		end
	end
	table.sort(gems, function(a, b) return a.name == b.name and a.id < b.id or a.name < b.name end)
	return json.encode({ ok = true, gems = gems })
end

local SKILL_STAT_KEYS = {
	"CombinedDPS", "TotalDPS", "TotalDotDPS", "AverageDamage", "Speed", "CritChance", "CritMultiplier", "HitChance",
	"BleedDPS", "IgniteDPS", "PoisonDPS", "ManaCost", "LifeCost", "Cooldown", "Duration", "AreaOfEffectRadiusMetres",
	"ProjectileCount", "PierceCount", "ChainMax", "ForkCountMax",
}

-- Every skill of the loaded build with its gems and what PoB2 calculates when it is the main skill.
-- The main skill is put back afterwards, so later compares see the build as it was loaded.
function poa_skills()
	local build = currentBuild()
	if not build or not build.skillsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local mainGroup = build.mainSocketGroup
	local skills = { }
	for index, group in ipairs(build.skillsTab.socketGroupList) do
		local entry = { index = index, main = index == mainGroup, enabled = group.enabled and true or false, source = group.source, gems = { } }
		for _, gem in ipairs(group.gemList) do
			local gemData = gem.gemData
			entry.gems[#entry.gems + 1] = {
				name = gemData and gemData.name or gem.nameSpec, level = gem.level, quality = gem.quality,
				enabled = gem.enabled and true or false, support = gemData and gemData.grantedEffect.support and true or false,
				description = gemData and gemData.grantedEffect.description or nil,
				effects = gemData and gemEffectLines(gemData, gem.level, gem.quality) or nil,
			}
		end
		if group.enabled then
			build.mainSocketGroup = index
			wipeGlobalCache()
			local ok, output = pcall(function() return (select(2, build.calcsTab.calcs.getMiscCalculator(build))) end)
			if ok and type(output) == "table" then
				entry.stats = { }
				for _, key in ipairs(SKILL_STAT_KEYS) do
					local v = output[key]
					if type(v) == "number" and v == v and v ~= 0 and math.abs(v) ~= math.huge then entry.stats[key] = v end
				end
			end
		end
		skills[#skills + 1] = entry
	end
	build.mainSocketGroup = mainGroup
	wipeGlobalCache()
	return json.encode({ ok = true, skills = skills })
end

-- ---------------------------------------------------------------------------
-- Conditions PoB2 has off in its Config (used by the support gems and the passive respec): what waits for
-- one is worth less in PoB2 than in play.
-- ---------------------------------------------------------------------------

-- What the player can switch on in PoB2's Config: { self = conditions, enemy = conditions, mult = multipliers,
-- option = { self = { [condition] = label }, enemy = ... } }. `option` holds what a tick box sets when it is applied:
-- some conditions (Momentum's Moved2m) are named nowhere else.
local knownSwitches
local function configSwitches()
	if knownSwitches then return knownSwitches end
	local out = { self = { }, enemy = { }, mult = { }, option = { self = { }, enemy = { } } }
	local function note(into, names)
		for _, name in ipairs(type(names) == "table" and names or { names }) do into[name] = true end
	end
	local function recorder(into, label)
		return { AddMod = function() end, NewMod = function(_, name, _, value)
			local var = value == true and type(name) == "string" and name:match("^Condition:(.+)$")
			if var and not into[var] then into[var] = label end
		end }
	end
	for _, option in ipairs(LoadModule("Modules/ConfigOptions")) do
		note(out.self, option.ifCond)
		note(out.enemy, option.ifEnemyCond)
		note(out.mult, option.ifMult)
		local enemy = type(option.var) == "string" and option.var:match("^conditionEnemy(%u%w*)$")
		if enemy then out.enemy[enemy] = true end
		if option.type == "check" and option.apply then
			local label = StripEscapes(tostring(option.label or option.var))
			-- An option that needs more of the build than the two lists sets no plain condition
			pcall(option.apply, true, recorder(out.option.self, label), recorder(out.option.enemy, label))
		end
	end
	knownSwitches = out
	return out
end

-- { now, maximum } when the build can have Rage and its Config holds less than the maximum. PoB2 caps the
-- Config's number at the maximum, so below it more maximum Rage changes nothing.
local function rageBelowMaximum(env)
	local output = env.player.output
	local now, maximum = output.Rage or 0, output.MaximumRage or 0
	return now < maximum and { now = now, maximum = maximum } or nil
end

local function waitsForRage(mod, rage)
	if mod.name == "MaximumRage" or (rage.now == 0 and mod.name == "RageEffect") then return true end
	for _, tag in ipairs(mod) do
		if not tag.neg and not tag.actor then
			for _, var in ipairs(tag.varList or { tag.var }) do
				if tag.type == "Condition" and var == "HaveMaximumRage" then return true end
				if rage.now == 0 and tag.type == "Multiplier" and (var == "Rage" or var == "RageEffect") then return true end
			end
		end
	end
	return false
end

-- Mods that switch on every condition these mods wait for (nil: they wait for none):
-- { self = { mod, ... }, enemy = { mod, ... }, vars = { { side, condition }, ... }, rage = { now, maximum } or nil }.
-- `known` holds the conditions of each side that can be switched on, isOn(side, var) tells which are.
local function missingConditions(env, mods, known, isOn)
	local found, seen, rage = { self = { }, enemy = { }, vars = { } }, { }, rageBelowMaximum(env)
	local function check(side, var)
		if var and known[side][var] and not seen[side .. var] and not isOn(side, var) then
			seen[side .. var] = true
			table.insert(found[side], modLib.createMod("Condition:" .. var, "FLAG", true, "Config"))
			table.insert(found.vars, { side = side, var = var })
		end
	end
	for _, mod in ipairs(mods or { }) do
		if rage and not found.rage and waitsForRage(mod, rage) then
			found.rage = rage
			table.insert(found.self, modLib.createMod("Multiplier:RageStack", "BASE", rage.maximum, "Config"))
		end
		for _, tag in ipairs(mod) do
			local enemy = tag.type == "ActorCondition" and tag.actor == "enemy"
			if (enemy or tag.type == "Condition") and not tag.neg then
				for _, var in ipairs(tag.varList or { tag.var }) do check(enemy and "enemy" or "self", var) end
			elseif tag.type == "Multiplier" and not tag.actor then
				for _, var in ipairs(tag.varList or { tag.var }) do
					if known.mult[var] and not seen["mult" .. var] and env.modDB:GetMultiplier(var) == 0 then
						seen["mult" .. var] = true
						table.insert(found.self, modLib.createMod("Multiplier:" .. var, "BASE", 1, "Config"))
					end
				end
			end
		end
	end
	return (#found.self + #found.enemy > 0) and found or nil
end

-- pcall(read) with the missing conditions on in the Config, which is put back
local function withConditions(build, missing, read)
	local config = build.configTab
	local mods, enemyMods = config.modList, config.enemyModList
	local ok, result = pcall(function()
		config.modList, config.enemyModList = new("ModList"):ModList(), new("ModList"):ModList()
		config.modList:AddList(mods)
		config.enemyModList:AddList(enemyMods)
		for _, mod in ipairs(missing.self) do config.modList:AddMod(mod) end
		for _, mod in ipairs(missing.enemy) do config.enemyModList:AddMod(mod) end
		wipeGlobalCache()
		return read()
	end)
	config.modList, config.enemyModList = mods, enemyMods
	wipeGlobalCache()
	return ok, result
end

-- Stats of one skill of the build with other supports in it, the way PoB2's own gem list sorts by DPS.
-- argText is JSON: { group = <socket group number>, budget_ms, variants = { { { index, gem }, ... }, ... } }.
-- `index` is the place in the group's gem list, one past the end adds a gem; no `gem` takes the support out.
-- One answer per variant: its stats, false when PoB2 cannot calculate it, or "skipped" out of time.
-- The loaded build is put back afterwards.
local SUPPORT_STAT_KEYS = {
	"CombinedDPS", "TotalDPS", "TotalDotDPS", "AverageDamage", "Speed", "CritChance", "HitChance", "ManaCost",
	"ManaPerSecondCost", "LifeCost", "Cooldown", "Duration", "AreaOfEffectRadiusMetres", "ProjectileCount", "PierceCount",
	"ChainMax", "TotalEHP", "SpiritUnreserved", "ManaUnreserved", "Str", "ReqStr", "Dex", "ReqDex", "Int", "ReqInt",
}
local function supportStats(output)
	local stats = { }
	for _, key in ipairs(SUPPORT_STAT_KEYS) do
		local v = output[key]
		if type(v) == "number" and v == v and math.abs(v) ~= math.huge then stats[key] = v end
	end
	if output.Minion and type(output.Minion.CombinedDPS) == "number" then stats.MinionDPS = output.Minion.CombinedDPS end
	return stats
end

function poa_try_supports(argText)
	local args = json.decode(argText)
	local build = currentBuild()
	local group = build and build.skillsTab and build.skillsTab.socketGroupList[tonumber(args.group) or 0]
	if not group or not group.enabled then
		return json.encode({ ok = false, error = "The build has no such active skill." })
	end
	local function instance(id)
		local gemData = assert(data.gems[id], "unknown gem")
		assert(gemData.grantedEffect.support, "not a support gem")
		return {
			level = gemData.naturalMaxLevel or 1, quality = 0, count = 1, enabled = true, enableGlobal1 = true, enableGlobal2 = true,
			gemId = id, gemData = gemData, nameSpec = gemData.name, skillId = gemData.grantedEffectId, statSet = { }, skillMinionSkillStatSetIndexLookup = { },
		}
	end
	local mainGroup, gemList = build.mainSocketGroup, group.gemList
	local results, base = { }, nil
	local deadline = os.clock() + (tonumber(args.budget_ms) or 10000) / 1000
	local ok, err = pcall(function()
		build.mainSocketGroup = tonumber(args.group)
		wipeGlobalCache()
		local calcFunc, calcBase = build.calcsTab.calcs.getMiscCalculator(build)
		base = supportStats(calcBase)
		for i, variant in ipairs(args.variants or { }) do
			if os.clock() > deadline then
				results[i] = "skipped"
			else
				local done, output = pcall(function()
					local gems, last = { }, #gemList
					for index, gem in ipairs(gemList) do gems[index] = gem end
					for _, change in ipairs(variant) do
						local index = assert(tonumber(change.index), "no place given")
						local old = gemList[index]
						assert(not old or (old.gemData and old.gemData.grantedEffect.support), "that place holds the skill itself")
						gems[index] = change.gem and instance(change.gem) or false
						last = math.max(last, index)
					end
					local list = { }
					for index = 1, last do
						if gems[index] then list[#list + 1] = gems[index] end
					end
					group.gemList = list
					return calcFunc(nil, false)
				end)
				group.gemList = gemList
				results[i] = done and type(output) == "table" and supportStats(output) or false
			end
		end
	end)
	group.gemList = gemList
	build.mainSocketGroup = mainGroup
	wipeGlobalCache()
	if not ok then return json.encode({ ok = false, error = tostring(err):sub(1, 300) }) end
	return json.encode({ ok = true, base = base, results = results })
end

-- The supports of one skill that wait for a condition the Config has off, like Momentum's "Moved 2m during Skill use?".
-- argText is JSON: { group = <socket group number> }. One entry per such support: its place in the gem list, the
-- conditions in PoB2's words, and the skill's stats with and without the support while they are on.
-- The loaded build is put back afterwards.
function poa_support_conditions(argText)
	local build = currentBuild()
	local index = tonumber(json.decode(argText).group) or 0
	local group = build and build.skillsTab and build.skillsTab.socketGroupList[index]
	if not group or not group.enabled then
		return json.encode({ ok = false, error = "The build has no such active skill." })
	end
	local calcs, switches = build.calcsTab.calcs, configSwitches()
	local known = { self = { }, enemy = { }, mult = switches.mult }
	for _, side in ipairs({ "self", "enemy" }) do
		for _, names in ipairs({ switches[side], switches.option[side] }) do
			for var in pairs(names) do known[side][var] = true end
		end
	end
	local mainGroup, gemList, supports = build.mainSocketGroup, group.gemList, { }
	local ok, err = pcall(function()
		build.mainSocketGroup = index
		wipeGlobalCache()
		local env = calcs.initEnv(build, "CALCULATOR")
		calcs.perform(env)
		local skill = env.player.mainSkill
		local cfg = skill.skillCfg
		local function isOn(side, var)
			if side == "enemy" then return env.enemyDB:GetCondition(var) end
			return skill.skillModList:GetCondition(var, cfg) or (cfg.skillCond and cfg.skillCond[var])
		end
		for place, gem in ipairs(gemList) do
			local effect = gem.enabled and gem.gemData and gem.gemData.grantedEffect
			if effect and effect.support then
				local mods = { }
				for _, mod in ipairs(skill.baseSkillModList) do
					if mod.source == "Skill:" .. effect.id then mods[#mods + 1] = mod end
				end
				local missing = missingConditions(env, mods, known, isOn)
				local done, stats = false, nil
				if missing then
					done, stats = withConditions(build, missing, function()
						local calcFunc, with = calcs.getMiscCalculator(build)
						local others = { }
						for other, otherGem in ipairs(gemList) do
							if other ~= place then others[#others + 1] = otherGem end
						end
						group.gemList = others
						return { with = supportStats(with), without = supportStats(calcFunc(nil, false)) }
					end)
					group.gemList = gemList
				end
				if done then
					local conditions = { }
					for _, entry in ipairs(missing.vars) do
						conditions[#conditions + 1] = switches.option[entry.side][entry.var] or entry.var
					end
					if missing.rage then
						conditions[#conditions + 1] = ("Rage at its maximum (Config: %d of %d)"):format(missing.rage.now, missing.rage.maximum)
					end
					supports[#supports + 1] = { index = place, conditions = conditions, with = stats.with, without = stats.without }
				end
			end
		end
	end)
	group.gemList = gemList
	build.mainSocketGroup = mainGroup
	wipeGlobalCache()
	if not ok then return json.encode({ ok = false, error = tostring(err):sub(1, 300) }) end
	return json.encode({ ok = true, supports = supports })
end

-- Runes: which fit the equipped items, and the build's stats with others in the sockets.
-- argText is JSON: { variants = { { ["<PoB2 slot name>"] = { "<rune name>" or "None", ... }, ... }, ... }, budget_ms }.
-- Without variants it answers { slots = { { slot, item, runes, options }, ... } }; with them one answer per
-- variant: its stats, false when PoB2 cannot calculate it, or "skipped" out of time. The loaded build is put back.
local RUNE_STAT_KEYS = {
	"FullDPS", "CombinedDPS", "TotalEHP", "Life", "EnergyShield", "Mana", "Armour", "Evasion", "Speed", "CritChance",
	"FireResist", "ColdResist", "LightningResist", "ChaosResist", "FireResistTotal", "ColdResistTotal", "LightningResistTotal",
	"ChaosResistTotal", "MovementSpeedMod", "LifeRegen", "ManaRegen", "SpiritUnreserved", "Str", "ReqStr", "Dex", "ReqDex", "Int", "ReqInt",
}
function poa_runes(argText)
	local args = json.decode(argText)
	local build = currentBuild()
	local itemsTab = build and build.itemsTab
	if not itemsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	local calcFunc, calcBase = build.calcsTab:GetMiscCalculator()
	local useFullDPS = (calcBase and (calcBase.FullDPS or 0) > 0) or false
	local function read(output)
		local stats = { }
		for _, key in ipairs(RUNE_STAT_KEYS) do
			local v = output[key]
			if type(v) == "number" and v == v and math.abs(v) ~= math.huge then stats[key] = v end
		end
		if output.Minion and type(output.Minion.CombinedDPS) == "number" then stats.MinionDPS = output.Minion.CombinedDPS end
		stats.DPS = stats[useFullDPS and "FullDPS" or "CombinedDPS"]
		return stats
	end
	local function socketed(slotName)
		local slot = itemsTab.slots[slotName]
		local item = slot and not slot.nodeId and itemsTab.items[slot.selItemId]
		if item and item.base and (item.itemSocketCount or 0) > 0 then return item, slot end
	end
	local function runesOf(item)
		local runes = { }
		for i = 1, item.itemSocketCount do runes[i] = item.runes[i] or "None" end
		return runes
	end
	local base = read(useFullDPS and calcFunc({ }, true) or calcBase)

	if not args.variants then
		local activeSet = build.calcsTab.mainEnv and build.calcsTab.mainEnv.weaponSet
		local slots = { }
		for slotName in pairs(itemsTab.slots) do
			local item, slot = socketed(slotName)
			if item then
				local locked = item.corrupted or item.sanctified or item.mirrored
				local options = { }
				for _, rune in ipairs(itemsTab:GetValidRunesForItem(item)) do
					if rune.name ~= "None" then
						options[#options + 1] = {
							name = rune.name, type = rune.type, lines = rune.lines, limit = rune.limit, level = rune.req,
							bound = rune.isSocketBound and true or nil,
							blocked = locked and not rune.canSocketInCorruptedSanctified and true or nil,
						}
					end
				end
				slots[#slots + 1] = {
					slot = slotName, item = item.name, runes = runesOf(item), options = options,
					inactive = (slot.inactive or (slot.weaponSet and activeSet and slot.weaponSet ~= activeSet)) and true or nil,
				}
			end
		end
		table.sort(slots, function(a, b) return a.slot < b.slot end)
		return json.encode({ ok = true, level = build.characterLevel, base = base, slots = slots })
	end

	local copies, results = { }, { }
	local function withRunes(slotName, runes)
		local item, slot = socketed(slotName)
		assert(item, "no item with sockets there")
		assert(#runes == item.itemSocketCount, "wrong number of runes")
		local key = slotName .. "|" .. table.concat(runes, "|")
		if not copies[key] then
			local copy = new("Item"):Item(item:BuildRaw())
			assert(copy.base and copy.itemSocketCount == #runes, "the item could not be copied")
			copy.id = item.id
			for i, name in ipairs(runes) do
				assert(name == "None" or data.itemMods.Runes[name], "unknown rune")
				copy.runes[i] = name
			end
			copy:UpdateRunes()
			copy:BuildAndParseRaw()
			copies[key] = copy
		end
		return slot.selItemId, copies[key]
	end
	local deadline = os.clock() + (tonumber(args.budget_ms) or 10000) / 1000
	for i, variant in ipairs(args.variants) do
		if os.clock() > deadline then
			results[i] = "skipped"
		else
			local originals = { }
			local ok, output = pcall(function()
				for slotName, runes in pairs(variant) do
					local id, copy = withRunes(slotName, runes)
					originals[id] = originals[id] or itemsTab.items[id]
					itemsTab.items[id] = copy
				end
				return calcFunc({ }, useFullDPS)
			end)
			for id, item in pairs(originals) do itemsTab.items[id] = item end
			results[i] = ok and type(output) == "table" and read(output) or false
		end
	end
	wipeGlobalCache()
	return json.encode({ ok = true, base = base, results = results })
end

-- ---------------------------------------------------------------------------
-- BEGIN PoB2-weighted trade search (app/weighted_trade.py)
-- PoB2's own TradeQueryGenerator (the desktop Trader's "Find best") without its window
-- ---------------------------------------------------------------------------

-- argText is JSON: { slot, stat_weights = { { stat, weightMult }, ... }, max_level, budget_ms };
-- max_level (of the items) is the character's level when left out.
-- Answers { ok, query, mods = { { id, text, weight, gain }, ... } } with the most helpful mod first, or
-- { ok, unavailable = "<code>", detail } when PoB2 cannot weigh this slot. The loaded build is not
-- changed and nothing is downloaded.
function poa_trade_weights(argText)
	local function unavailable(code, detail)
		return json.encode({ ok = true, unavailable = code, detail = detail and tostring(detail):sub(1, 300) or nil })
	end
	local args = json.decode(argText)
	local build = currentBuild()
	if not build or not build.itemsTab then
		return json.encode({ ok = false, error = "No build loaded." })
	end
	if type(args) ~= "table" or type(args.stat_weights) ~= "table" then
		return json.encode({ ok = false, error = "Bad trade search request." })
	end
	-- Without this file PoB2 downloads the trade stats and writes into the install: never let it get there
	local queryMods = io.open("Data/QueryMods.lua", "r")
	if not queryMods then return unavailable("missing_data") end
	queryMods:close()

	local slot = build.itemsTab.slots[args.slot or ""]
	if not slot or slot.nodeId then return unavailable("unsupported_slot") end
	-- PoB2 gives every mod on the weapon set it does not calculate with a value of zero
	local weaponSet = build.calcsTab.mainEnv and build.calcsTab.mainEnv.weaponSet or build.itemsTab.activeItemSet.weaponSet
	if slot.inactive or (slot.weaponSet and slot.weaponSet ~= weaponSet) then
		return unavailable("inactive_weapon_set")
	end
	-- The equipped item tells which item class to search for (one- or two-handed, shield, quiver...)
	local item = build.itemsTab.items[slot.selItemId]
	if not item or not item.base then return unavailable("empty_slot") end

	local main = mainObject.main
	local openPopup, closePopup = rawget(main, "OpenPopup"), rawget(main, "ClosePopup")
	local query, queryError, generator
	local timedOut, unsupported = false, false
	local ok, err = pcall(function()
		-- The generator shows a progress window; an instance field hides the method until it is put back
		main.OpenPopup = function() end
		main.ClosePopup = function() end
		generator = new("TradeQueryGenerator"):TradeQueryGenerator({ itemsTab = build.itemsTab, build = build })
		generator.tradeTypeIndex = 2 -- "available", like the app's other trade links
		generator.requesterCallback = function(_, q, e) query, queryError = q, e end
		generator:StartQuery(slot, {
			statWeights = args.stat_weights,
			-- Runes can be added to any item, and corruption is a gamble: weigh what the item rolled
			includeRunes = false,
			includeCorrupted = false,
			includeMirrored = false,
			jewelType = "Any",
			maxLevel = args.max_level or build.characterLevel,
		})
		local co = generator.calcContext.co
		if not co then
			unsupported = true
			return
		end
		local deadline = GetTime() + (tonumber(args.budget_ms) or 20000)
		while coroutine.status(co) ~= "dead" do
			-- It hands control back every 50 ms
			local stepOk, stepErr = coroutine.resume(co, generator)
			if not stepOk then error(stepErr, 0) end
			if coroutine.status(co) ~= "dead" and GetTime() > deadline then
				timedOut = true
				return
			end
		end
		generator:FinishQuery()
	end)
	main.OpenPopup, main.ClosePopup = openPopup, closePopup

	if not ok then return unavailable("engine_error", err) end
	if timedOut then return unavailable("timeout") end
	if unsupported then return unavailable("unsupported_slot") end
	if queryError or type(query) ~= "table" then return unavailable("no_weights", queryError) end

	local texts = { }
	for _, source in ipairs({ "Implicit", "Explicit" }) do
		for _, entry in pairs(generator.modData[source] or { }) do
			texts[entry.tradeMod.id] = entry.tradeMod.text
		end
	end
	local gains = { }
	for _, entry in ipairs(generator.modWeights) do gains[entry.tradeModId] = entry.meanStatDiff end
	local mods = { }
	for i, filter in ipairs(query.stats[1].filters) do
		mods[i] = { id = filter.id, text = texts[filter.id], weight = filter.value.weight, gain = gains[filter.id] }
	end
	return json.encode({ ok = true, query = query, mods = mods })
end
-- ---------------------------------------------------------------------------
-- END PoB2-weighted trade search
-- ---------------------------------------------------------------------------

-- >>> BEGIN passive respec (issue #38; used by app/passive_respec.py) ----------------------------
-- The search runs in Python. This block only describes the tree, calculates tree changes without
-- touching the loaded build (PoB2's own addNodes / removeNodes overrides), and re-calculates the
-- final plan from scratch on a changed copy of the build before loading the original one again.
do
	local TREE_STAT_KEYS = {
		"FullDPS", "CombinedDPS", "TotalEHP", "Life", "EnergyShield", "Mana",
		"FireResist", "ColdResist", "LightningResist", "ChaosResist",
		"Spirit", "SpiritUnreserved", "LifeUnreserved", "ManaUnreserved",
		"Str", "ReqStr", "Dex", "ReqDex", "Int", "ReqInt", "MovementSpeedMod",
	}
	local MAX_VARIANTS = 400

	local function finite(v)
		return type(v) == "number" and v == v and v ~= math.huge and v ~= -math.huge
	end

	local function treeStats(output)
		local stats = { }
		for _, key in ipairs(TREE_STAT_KEYS) do
			if finite(output[key]) then stats[key] = output[key] end
		end
		if output.Minion then
			if finite(output.Minion.CombinedDPS) then stats.MinionDPS = output.Minion.CombinedDPS end
			if finite(output.Minion.Life) then stats.MinionLife = output.Minion.Life end
		end
		return stats
	end

	-- A calculator for the loaded build and what it gives without any change
	local function treeCalculator(build, weaponSet)
		local calcFunc, calcBase = build.calcsTab:GetMiscCalculator()
		local useFullDPS = (calcBase and (calcBase.FullDPS or 0) > 0) or false
		local function run(override)
			override.weaponSet = weaponSet
			return calcFunc(override, useFullDPS)
		end
		return run, (useFullDPS or weaponSet) and run({ }) or calcBase, useFullDPS
	end

	-- Stat lines of a passive that PoB2 cannot calculate (shown red or grey in PoB2)
	local function unsupportedLines(node)
		local lines = { }
		for i, line in ipairs(node.sd or { }) do
			local mod = node.mods and node.mods[i]
			if not mod or not mod.list or mod.extra or (#mod.list == 0 and not mod.combined) then
				lines[#lines + 1] = StripEscapes(tostring(line))
			end
		end
		return lines
	end

	local function isGlobalOnly(node)
		return node.type == "Keystone" or node.type == "Socket" or node.containJewelSocket and true or false
	end

	-- Why the helper leaves an allocated passive alone (nil: it may be refunded)
	local function lockReason(build, node, unlockers)
		if node.type == "ClassStart" or node.type == "AscendClassStart" then return "start" end
		if node.ascendancyName then return "ascendancy" end
		if node.type == "Keystone" then return "keystone" end
		if node.isFreeAllocate or node.isGrantedPassive then return "granted" end
		if node.type == "Socket" or node.containJewelSocket then
			local slot = build.itemsTab.sockets and build.itemsTab.sockets[node.id]
			if not slot or (slot.selItemId or 0) ~= 0 then return "jewel" end
		end
		if unlockers[node.id] or node.unlockConstraint or node.variantRequirement or node.type == "Mastery"
			or node.isMultipleChoice or node.isMultipleChoiceOption or node.isMultipleChoiceVariant or node.isOnlyWeaponSet
			or #(node.intuitiveLeapLikesAffecting or { }) > 0 then
			return "special"
		end
		if #unsupportedLines(node) > 0 then return "not_calculated" end
		return nil
	end

	-- Unallocated passives the helper never takes or walks through
	local function canAdd(node)
		return not (node.type == "ClassStart" or node.type == "AscendClassStart" or node.type == "Mastery"
			or node.type == "Keystone" or node.ascendancyName or node.isFreeAllocate or node.isGrantedPassive
			or node.unlockConstraint or node.variantRequirement or node.isMultipleChoice or node.isMultipleChoiceOption
			or node.isMultipleChoiceVariant or node.isOnlyWeaponSet or #(node.intuitiveLeapLikesAffecting or { }) > 0)
	end

	-- True when the passive would do more for this build with its conditions on: PoB2 then shows less than
	-- it gives in play, so refunding it only looks free. The second value is the build's Rage
	-- ({ now, maximum }) when the passive waits for more of it.
	local function waitsForCondition(build, node)
		local env = build.calcsTab.mainEnv
		local missing = env and missingConditions(env, node.modList, configSwitches(), function(side, var)
			local db = side == "enemy" and env.enemyDB or env.modDB
			return db:Flag(nil, "Condition:" .. var) or db.conditions[var]
		end)
		if not missing then return false end
		local function worth()
			local run = treeCalculator(build)
			local with, without = run({ }), run({ removeNodes = { [node] = true } })
			local out = { }
			for _, key in ipairs({ "FullDPS", "CombinedDPS", "TotalEHP", "MovementSpeedMod" }) do
				if finite(with[key]) and finite(without[key]) then out[key] = with[key] - without[key] end
			end
			if with.Minion and without.Minion and finite(with.Minion.CombinedDPS) and finite(without.Minion.CombinedDPS) then
				out.MinionDPS = with.Minion.CombinedDPS - without.Minion.CombinedDPS
			end
			return out
		end
		local off = worth()
		local ok, on = withConditions(build, missing, worth)
		if not ok then return true, missing.rage end
		for key, value in pairs(on) do
			if value > (off[key] or 0) + 1e-6 then return true, missing.rage end
		end
		return false
	end

	-- The attribute choices of a travel passive that are open to every character
	local function attributeOptions(spec, id)
		local treeNode = spec.tree.nodes[id]
		local options = { }
		if treeNode and treeNode.isAttribute then
			for index, option in ipairs(treeNode.options or { }) do
				if not option.unlockedBy then options[#options + 1] = { index = index, name = option.dn } end
			end
		end
		return options
	end

	-- The weapon sets besides the active one that this build has passives or weapons for
	local function otherWeaponSets(build, activeSet)
		local used = { }
		for _, node in pairs(build.spec.allocNodes) do
			if (node.allocMode or 0) > 0 then used[node.allocMode] = true end
		end
		for _, slot in pairs(build.itemsTab.slots) do
			if slot.weaponSet and (slot.selItemId or 0) ~= 0 and not slot.nodeId then used[slot.weaponSet] = true end
		end
		local sets = { }
		for set in pairs(used) do
			if set ~= activeSet and set <= build.itemsTab:GetWeaponSetCount() then sets[#sets + 1] = set end
		end
		table.sort(sets)
		return sets
	end

	-- argText is JSON: { depth = <points> }: unallocated passives further away than that are left out
	function poa_tree_state(argText)
		local build = currentBuild()
		if not build or not build.spec or not build.calcsTab then
			return json.encode({ ok = false, error = "No build loaded." })
		end
		local depth = math.min(tonumber(json.decode(argText).depth) or 1, 40)
		local spec = build.spec
		local run, base, useFullDPS = treeCalculator(build)
		local activeSet = build.calcsTab.mainEnv and build.calcsTab.mainEnv.weaponSet or 1
		local granted = build.calcsTab.mainEnv and build.calcsTab.mainEnv.grantedPassives or { }

		local unlockers = { }
		for _, node in pairs(spec.allocNodes) do
			for _, id in ipairs(node.unlockConstraint and node.unlockConstraint.nodes or { }) do unlockers[id] = true end
			for _, id in ipairs({ node.variantRequirement and node.variantRequirement.nodeId }) do unlockers[id] = true end
		end
		local kept = { }
		for id, node in pairs(spec.nodes) do
			if node.alloc or (canAdd(node) and (node.pathDist or 1000) <= depth) then kept[id] = node end
		end
		local nodes, options = { }, nil
		for id, node in pairs(kept) do
			local lock, rage = node.alloc and lockReason(build, node, unlockers) or nil, nil
			if node.alloc and not lock then
				local waits
				waits, rage = waitsForCondition(build, node)
				if waits then lock = "condition_off" end
			end
			local links = { }
			for _, other in ipairs(node.linked) do
				if kept[other.id] then links[#links + 1] = other.id end
			end
			local lines = { }
			for _, line in ipairs(node.sd or { }) do lines[#lines + 1] = StripEscapes(tostring(line)) end
			local unsupported = unsupportedLines(node)
			nodes[#nodes + 1] = {
				id = id, name = node.dn or node.name or tostring(id), type = node.type,
				alloc = node.alloc and true or false, mode = node.alloc and node.allocMode or 0,
				start = (node.type == "ClassStart" or node.type == "AscendClassStart") or nil,
				lock = lock, rage_below_maximum = rage,
				attribute = node.isAttribute and true or nil,
				global_only = isGlobalOnly(node) or nil,
				granted = granted[id] and true or nil,
				links = links, stats = lines,
				unsupported = #unsupported > 0 and unsupported or nil,
			}
			if node.isAttribute and not options then options = attributeOptions(spec, id) end
		end
		table.sort(nodes, function(a, b) return a.id < b.id end)

		local mainSkill = build.calcsTab.mainEnv and build.calcsTab.mainEnv.player.mainSkill
		local effect = mainSkill and mainSkill.activeEffect
		return json.encode({
			ok = true, nodes = nodes, attribute_options = options or { },
			active_weapon_set = activeSet, other_weapon_sets = otherWeaponSets(build, activeSet),
			full_dps = useFullDPS, main_skill = effect and effect.grantedEffect and effect.grantedEffect.name or nil,
			base = treeStats(base),
		})
	end

	-- A copy of an unallocated passive as it would be when allocated: PoB2 reads the weapon set and the
	-- chosen attribute from the node, so the real node is never changed.
	local function nodeAsAllocated(spec, entry)
		local node = spec.nodes[tonumber(entry.id)]
		if not node or node.alloc or not canAdd(node) then return nil end
		local copy = setmetatable({ }, getmetatable(node))
		for key, value in pairs(node) do copy[key] = value end
		copy.allocMode = isGlobalOnly(node) and 0 or tonumber(entry.mode) or 0
		copy.grantedSkills = nil
		local option = node.isAttribute and entry.attribute and spec.tree.nodes[node.id].options[tonumber(entry.attribute)]
		if option then
			local chosen = copyTableSafe(spec.tree.nodes[node.id], true, true)
			spec:ReplaceNode(chosen, option)
			spec.tree:ProcessStats(chosen)
			copy.dn, copy.sd, copy.mods, copy.modKey, copy.modList = chosen.dn, chosen.sd, chosen.mods, chosen.modKey, chosen.modList
		end
		return copy
	end

	-- argText is JSON: { variants = { { add = { { id, mode, attribute } }, remove = { id, ... } }, ... },
	-- weapon_set = <set, default the active one>, budget_ms = <stop after this long> }.
	-- One answer per variant: its stats, false when PoB2 cannot calculate it, or "skipped" out of time.
	function poa_try_tree(argText)
		local args = json.decode(argText)
		local build = currentBuild()
		if not build or not build.spec or not build.calcsTab then
			return json.encode({ ok = false, error = "No build loaded." })
		end
		local spec = build.spec
		local deadline = os.clock() + (tonumber(args.budget_ms) or 10000) / 1000
		local run, base = treeCalculator(build, tonumber(args.weapon_set))
		local copies, results = { }, { }
		for i, variant in ipairs(args.variants or { }) do
			if i > MAX_VARIANTS or os.clock() > deadline then
				results[i] = "skipped"
			else
				local ok, output = pcall(function()
					local addNodes, removeNodes = { }, { }
					for _, entry in ipairs(variant.add or { }) do
						local key = entry.id .. ":" .. (entry.mode or 0) .. ":" .. (entry.attribute or 0)
						copies[key] = copies[key] or assert(nodeAsAllocated(spec, entry), "passive cannot be added")
						addNodes[copies[key]] = true
					end
					for _, id in ipairs(variant.remove or { }) do
						removeNodes[assert(spec.allocNodes[tonumber(id)], "passive is not allocated")] = true
					end
					return run({ addNodes = addNodes, removeNodes = removeNodes })
				end)
				results[i] = ok and type(output) == "table" and treeStats(output) or false
			end
		end
		return json.encode({ ok = true, base = treeStats(base), results = results })
	end

	-- The stats of PoB2's own side bar, as rows { stat, label, value, better = "higher" | "lower" }. A stat PoB2 leaves
	-- out of the side bar for its value (Effective Crit Chance at 100% hit chance) is a row with hidden = true
	local function sideBarRows(build, output)
		local env = build.calcsTab.mainEnv
		local rows = { }
		local function add(list, actor, from, prefix)
			local flags = actor and actor.mainSkill and actor.mainSkill.activeEffect.statSet.skillFlags or { }
			for _, data in ipairs(list) do
				local value = data.stat and from[data.stat]
				if finite(value) and data.label and not data.childStat and (not data.flag or flags[data.flag])
					and (not data.notFlag or not flags[data.notFlag]) then
					local ok, shown = pcall(function() return not data.condFunc or data.condFunc(value, from) end)
					if ok then
						local scale = (data.pc or data.mod) and 100 or 1
						rows[#rows + 1] = {
							stat = prefix .. data.stat, label = prefix .. data.label, value = value * scale - (data.mod and 100 or 0),
							percent = (data.pc or data.mod or (data.fmt or ""):find("%%%%")) and true or nil,
							better = data.lowerIsBetter and "lower" or "higher", hidden = not shown and true or nil,
						}
					end
				end
			end
		end
		if output.Minion then add(build.minionDisplayStats, env.minion, output.Minion, "Minion ") end
		add(build.displayStats, env.player, output, "")
		-- Ailments and thresholds are not in the side bar, but passives change them often
		for _, extra in ipairs({
			{ "AilmentThreshold", "Ailment Threshold" }, { "StunThreshold", "Stun Threshold" },
			{ "ShockChance", "Shock Chance", true }, { "IgniteChance", "Ignite Chance", true },
			{ "PoisonChance", "Poison Chance", true }, { "BleedChance", "Bleed Chance", true },
			{ "FreezeBuildupAvg", "Freeze Buildup" }, { "ElectrocuteBuildupAvg", "Electrocute Buildup" },
		}) do
			if finite(output[extra[1]]) then
				rows[#rows + 1] = { stat = extra[1], label = extra[2], value = output[extra[1]], percent = extra[3], better = "higher" }
			end
		end
		return rows
	end

	local function allocatedModes(spec)
		local modes = { }
		for id, node in pairs(spec.allocNodes) do modes[tostring(id)] = node.allocMode or 0 end
		return modes
	end

	-- Everything a before / after comparison needs, calculated from the build as it is loaded now
	local function freshResult(build, otherSets)
		local run, output, useFullDPS = treeCalculator(build)
		local result = { stats = treeStats(output), rows = sideBarRows(build, output), allocated = allocatedModes(build.spec), other_sets = { } }
		for _, set in ipairs(otherSets) do
			local _, other = treeCalculator(build, set)
			result.other_sets[tostring(set)] = treeStats(other)
		end
		return result
	end

	-- Refunded passives that change no number at all: often their condition is off in PoB2's Config,
	-- so "nothing is lost" is only true for the build as PoB2 has it set up.
	local function passivesWithoutEffect(build, ids)
		local run, base = treeCalculator(build)
		local out = { }
		for _, id in ipairs(ids) do
			local output, same = run({ removeNodes = { [build.spec.allocNodes[tonumber(id)] or 0] = true } }), true
			for key, value in pairs(base) do
				if finite(value) and math.abs((finite(output[key]) and output[key] or 0) - value) > 1e-6 then same = false break end
			end
			for key, value in pairs(base.Minion or { }) do
				local now = output.Minion and output.Minion[key]
				if finite(value) and math.abs((finite(now) and now or 0) - value) > 1e-6 then same = false break end
			end
			if same then out[#out + 1] = tonumber(id) end
		end
		return out
	end

	-- Change the passives of the loaded build for real, let PoB2 save and load that build, and calculate
	-- it from scratch. argText is JSON: { xml = "<the loaded build>", add = ..., remove = ..., other_sets = { 2 } }.
	-- PoB2 itself prunes passives that lost their connection: "allocated" shows what is left.
	-- The original build is loaded again before this returns ("restored"), also after an error.
	function poa_tree_apply(argText)
		local args = json.decode(argText)
		local ok, result = pcall(function()
			local build = assert(currentBuild(), "No build loaded.")
			local otherSets = args.other_sets or { }
			local before = freshResult(build, otherSets)
			local withoutEffect = passivesWithoutEffect(build, args.remove or { })
			local spec = build.spec
			for _, id in ipairs(args.remove or { }) do
				local node = assert(spec.allocNodes[tonumber(id)], "passive is not allocated")
				spec.hashOverrides[node.id] = nil
				spec:DeallocSingleNode(node)
			end
			for _, entry in ipairs(args.add or { }) do
				local node = spec.nodes[tonumber(entry.id)]
				assert(node and not node.alloc and canAdd(node), "passive cannot be added")
				node.alloc = true
				node.allocMode = isGlobalOnly(node) and 0 or tonumber(entry.mode) or 0
				if node.isAttribute then spec:SwitchAttributeNode(node.id, tonumber(entry.attribute) or 1) end
				spec.allocNodes[node.id] = node
			end
			spec:BuildAllDependsAndPaths()
			build.buildFlag = true
			runCallback("OnFrame")
			local xmlText = build:SaveDB("Path of Assistant")
			assert(type(xmlText) == "string" and xmlText ~= "", "PoB2 could not save the changed tree.")
			local loaded = json.decode(poa_load_build(xmlText))
			assert(loaded and loaded.ok, "PoB2 could not load the changed tree.")
			return { ok = true, before = before, after = freshResult(currentBuild(), otherSets), without_effect = withoutEffect, xml = xmlText }
		end)
		if not ok then result = { ok = false, error = tostring(result) } end
		local restored = json.decode(poa_load_build(args.xml))
		result.restored = restored and restored.ok and true or false
		return json.encode(result)
	end
end
-- <<< END passive respec --------------------------------------------------------------------------
