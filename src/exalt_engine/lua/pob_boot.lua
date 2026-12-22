-- Shared bootstrap for running Path of Building (PoE2) headless.
-- Must be run with the working directory set to <PoB>/src (scripts/pob-lua.sh does this).
--
-- After require("pob_boot"):
--   * all PoB globals exist (build, main, data, newBuild, loadBuildFromXML, ...)
--   * print/ConPrintf go to stderr, so stdout stays clean for machine output
--   * the unique item database is fully loaded
--   * boot.args holds the script's command-line arguments
local M = {}

-- PoB overwrites the global `arg`; keep the script's own arguments.
M.args = {}
for i, v in ipairs(arg or {}) do
	M.args[i] = v
end

-- Defence in depth. Path of Building is third-party code that Exalt Engine
-- updates automatically, and headless scoring never needs to run programs,
-- load native code or change files. So before loading PoB, take away what it
-- doesn't need: process spawning, native modules (incl. LuaJIT's ffi),
-- precompiled bytecode, file writes/deletes/renames and the debug and JIT
-- functions that could reach the originals. Our own exporters keep a private
-- copy of io.open taken before they require this module (anything on M would
-- be reachable from PoB code through package.loaded).
--
-- The wrappers below only use locals captured here, through plain function
-- calls: never globals, library tables or string methods looked up when they
-- run, which PoB code could replace (string.find, the string metatable, type,
-- ...). They also never hand out a C function: debug.sethook and the "f"/"L"
-- options of debug.getinfo are gone, and so is jit.attach, so the originals
-- can't be captured as they are called.
-- This raises the bar; it is not a complete sandbox.
local loadTextFile
do
	local type, error, select, tostring = type, error, select, tostring
	local gsub = string.gsub
	local realOpen, realLoad, realOutput, ioType = io.open, load, io.output, io.type
	local searchpath = package.searchpath
	local pkg = package
	local readModes = { r = true, rb = true }

	local function denied(what)
		return nil, "Exalt Engine sandbox: " .. what
	end

	io.open = function(path, mode)
		if mode == nil then
			mode = "r"
		end
		if type(path) ~= "string" or not readModes[mode] then
			return denied("PoB may only open files for reading (" .. tostring(path) .. ")")
		end
		return realOpen(path, mode)
	end
	io.output = function(...)
		local f = ...
		if select("#", ...) > 0 and f ~= nil and ioType(f) ~= "file" then
			error("Exalt Engine sandbox: PoB may not open files for writing", 2)
		end
		return realOutput(...)
	end
	-- Mode "t": LuaJIT refuses precompiled bytecode wherever it starts in the chunk
	-- (also after a "#" first line), whatever the string's metatable says.
	local function loadText(chunk, name, env)
		if type(chunk) ~= "string" then
			return denied("only Lua source strings can be loaded")
		end
		if name ~= nil and type(name) ~= "string" then
			return denied("the chunk name must be a string")
		end
		return realLoad(chunk, name, "t", env)
	end
	loadstring = function(chunk, name)
		return loadText(chunk, name)
	end
	load = function(chunk, name, _, env)
		return loadText(chunk, name, env)
	end

	-- PoB's files start with a "#@" header line that some LuaJIT builds refuse to
	-- skip when loaded through dofile/loadfile. Comment it out on the fly.
	loadTextFile = function(path)
		local f, err = realOpen(path, "rb")
		if not f then
			return nil, err
		end
		local src = f:read("*a")
		f:close()
		if type(src) ~= "string" then
			return denied("could not read " .. tostring(path))
		end
		src = gsub(src, "^#", "--#", 1)
		return loadText(src, "@" .. path)
	end
	-- require() of Lua files, also through loadText (the stock loader accepts bytecode).
	pkg.loaders[2] = function(name)
		local path, notFound = searchpath(name, pkg.path)
		if not path then
			return notFound
		end
		local fn, err = loadTextFile(path)
		if not fn then
			error("error loading module '" .. tostring(name) .. "' from file '" .. path .. "':\n\t"
				.. tostring(err), 2)
		end
		return fn
	end
	for i = #pkg.loaders, 3, -1 do -- C and all-in-one loaders
		pkg.loaders[i] = nil
	end

	os.execute, os.remove, os.rename, os.tmpname = nil, nil, nil, nil
	io.popen, io.tmpfile = nil, nil
	string.dump = nil
	pkg.loadlib = nil
	pkg.cpath = ""
	for _, name in ipairs({ "ffi", "jit.util", "jit.profile" }) do
		pkg.preload[name], pkg.loaded[name] = nil, nil
	end
	if jit then
		jit.attach = nil -- VM event callbacks see the functions being called
	end

	local d = debug
	local realGetinfo = d.getinfo
	local function safeWhat(what)
		if what == nil then
			return "Slnu"
		end
		if type(what) ~= "string" then
			error("bad argument to 'getinfo' (string expected)", 3)
		end
		return (gsub(what, "[fL>]", ""))
	end
	local function strip(info)
		if info then
			info.func, info.activelines = nil, nil
		end
		return info
	end
	debug = {
		traceback = d.traceback,
		-- Without "f" and "L": a function's source position, never the function itself.
		getinfo = function(a, b, c)
			if type(a) == "thread" then
				return strip(realGetinfo(a, b, safeWhat(c)))
			end
			if type(a) == "number" then
				a = a + 1 -- this wrapper is one more level on the stack
			end
			return strip(realGetinfo(a, safeWhat(b)))
		end,
	}
	pkg.loaded.debug = debug
end

local shimLoadfile = loadTextFile
loadfile = shimLoadfile
dofile = function(path)
	return assert(shimLoadfile(path))()
end

-- Keep stdout for our own protocol.
local stdout = io.stdout
M.stdout = stdout
print = function(...)
	local parts = {}
	for i = 1, select("#", ...) do
		parts[#parts + 1] = tostring((select(i, ...)))
	end
	io.stderr:write(table.concat(parts, "\t"), "\n")
end

-- PoB's headless wrapper waits on stdin if startup fails; never let it eat our input.
local realRead = io.read
io.read = function(...)
	error("PoB startup failed (see stderr)")
end
dofile("HeadlessWrapper.lua")
io.read = realRead

-- Unique DB loads in a coroutine across frames; make sure it is finished.
local frames = 0
while main.uniqueDB.loading and frames < 1000 do
	runCallback("OnFrame")
	frames = frames + 1
end

M.json = require("dkjson")

--- Write one line of JSON to the real stdout.
function M.emit(obj)
	stdout:write(M.json.encode(obj), "\n")
	stdout:flush()
end

return M
