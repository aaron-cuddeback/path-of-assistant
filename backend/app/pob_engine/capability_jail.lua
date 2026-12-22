-- Post-boot capability jail for the Path of Building 2 LuaJIT host.
-- Runs after Launch.lua initializes PoB2 and before worker.py accepts requests.

local raw_check_path = _G._poa_check_path
_G._poa_check_path = nil

local raw_io_open = io.open
local raw_require = require
local raw_loadstring = loadstring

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
	if text:sub(1, 1) == "#" then
		text = text:gsub("^[^\n]*", "", 1)
	end
	return raw_loadstring(text, "@" .. path)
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

package.loadlib = nil
package.cpath = ""
if package.loaders then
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
dofile = nil

POA_JAILED = true
