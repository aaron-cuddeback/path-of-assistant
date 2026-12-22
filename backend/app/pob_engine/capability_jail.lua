-- Post-boot capability jail for the Path of Building 2 LuaJIT host.
-- Runs after Launch.lua initializes PoB2 and before worker.py accepts requests.

local raw_check_path = _G._poa_check_path
_G._poa_check_path = nil

local raw_io_open = io.open
local raw_require = require
local raw_loadstring = loadstring
local raw_load = load

local function _safe_rel_path(path)
	if type(path) ~= "string" or #path == 0 then
		return false
	end
	if path:find("\0", 1, true) then
		return false
	end
	local norm = path:gsub("\\", "/")
	if norm:sub(1, 1) == "/" then
		return false
	end
	if norm:match("^[A-Za-z]:") then
		return false
	end
	-- Plain-text literal substring check for parent traversal ("..").
	if norm:find("..", 1, true) then
		return false
	end
	if type(raw_check_path) == "function" then
		return raw_check_path(norm) and true or false
	end
	return false
end

local function _reject_bytecode(chunk)
	return type(chunk) == "string" and #chunk > 0 and chunk:byte(1) == 27
end

io.open = function(path, mode)
	if mode ~= nil and mode ~= "r" and mode ~= "rb" then
		return nil, "sandbox: write access denied"
	end
	if not _safe_rel_path(path) then
		return nil, "sandbox: path denied"
	end
	return raw_io_open(path, mode or "r")
end

loadfile = function(path)
	if not _safe_rel_path(path) then
		return nil, "sandbox: loadfile path denied"
	end
	local fh, err = raw_io_open(path, "rb")
	if not fh then
		return nil, err
	end
	local text = fh:read("*a")
	fh:close()
	if type(text) ~= "string" then
		return nil, "sandbox: could not read file"
	end
	if _reject_bytecode(text) then
		return nil, "sandbox: bytecode denied"
	end
	if text:sub(1, 1) == "#" then
		text = text:gsub("^[^\n]*", "", 1)
	end
	return raw_loadstring(text, "@" .. path)
end

loadstring = function(chunk, chunkname)
	if _reject_bytecode(chunk) then
		return nil, "sandbox: bytecode denied"
	end
	return raw_loadstring(chunk, chunkname)
end

if type(raw_load) == "function" then
	load = function(chunk, chunkname, mode, env)
		if _reject_bytecode(chunk) then
			return nil, "sandbox: bytecode denied"
		end
		return raw_load(chunk, chunkname, "t", env)
	end
end

local FROZEN_LUA_TEMPLATES = {
	"lua/?.lua",
	"lua/?/init.lua",
	"runtime/lua/?.lua",
	"runtime/lua/?/init.lua",
}

local function _jailed_lua_loader(name)
	if type(name) ~= "string" or #name == 0 or name:find("..", 1, true) or name:find("/", 1, true) or name:find("\\", 1, true) or name:find("\0", 1, true) then
		return "\n\tsandbox: module path denied"
	end
	local rel_mod = name:gsub("%.", "/")
	local errs = {}
	for _, tmpl in ipairs(FROZEN_LUA_TEMPLATES) do
		local candidate = tmpl:gsub("%?", rel_mod)
		if _safe_rel_path(candidate) then
			local fn, err = loadfile(candidate)
			if fn then
				return fn
			end
			errs[#errs + 1] = "\n\tno valid sandboxed module '" .. candidate .. "': " .. tostring(err)
		end
	end
	return table.concat(errs)
end

local BLOCKED_MODULES = {
	["ffi"] = true,
	["debug"] = true,
	["lcurl"] = true,
	["lcurl.safe"] = true,
	["jit.p"] = true,
	["jit.v"] = true,
	["jit.dump"] = true,
}

require = function(name)
	if type(name) ~= "string" or #name == 0 then
		error("sandbox: invalid module name")
	end
	if BLOCKED_MODULES[name] or name:find("..", 1, true) or name:find("/", 1, true) or name:find("\\", 1, true) or name:find("\0", 1, true) then
		error("sandbox: module denied: " .. name)
	end
	return raw_require(name)
end

debug = nil
package.loaded.debug = nil
package.preload.debug = nil

ffi = nil
package.loaded.ffi = nil
package.preload.ffi = nil

package.path = ""
package.cpath = ""
package.searchpath = nil
package.loadlib = nil
if package.loaders then
	package.loaders[2] = _jailed_lua_loader
	package.loaders[3] = nil
	package.loaders[4] = nil
end

os.execute = nil
os.remove = nil
os.rename = nil
os.tmpname = nil
os.exit = nil
os.setlocale = nil
os.getenv = function()
	return nil
end

io.popen = nil
io.tmpfile = nil
io.output = nil
io.input = nil
io.lines = nil
io.stdout = nil
io.stderr = nil
io.stdin = nil
io.write = nil
io.flush = nil
io.read = nil
io.close = nil
dofile = nil

POA_JAILED = true
