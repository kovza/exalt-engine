"""pob_boot.lua takes dangerous functions away before loading Path of Building."""

import json
import subprocess

import pytest

from exalt_engine.pob import PobEngine

engine = PobEngine()
pytestmark = pytest.mark.skipif(
    not (engine.pob_dir / "src" / "HeadlessWrapper.lua").is_file(), reason="run scripts/setup_pob.sh first"
)

PROBE = r"""
local writeOpen, dump = io.open, string.dump
local boot = require("pob_boot")
local probe_file = boot.args[1]
local r = {}
r.execute = os.execute == nil
r.popen = io.popen == nil
r.remove = os.remove == nil and os.rename == nil
r.loadlib = package.loadlib == nil
r.ffi = not pcall(require, "ffi")
r.debug_escape = debug.getupvalue == nil and debug.getregistry == nil and debug.getlocal == nil
r.write_blocked = io.open(probe_file, "w") == nil and io.open(probe_file, "a") == nil
r.output_blocked = not pcall(io.output, probe_file)
r.read_ok = io.open("HeadlessWrapper.lua", "r") ~= nil
r.bytecode_blocked = loadstring(dump(function() end)) == nil
r.source_ok = loadstring("return 1")() == 1
r.private_writer_ok = writeOpen ~= io.open
for k in pairs(boot) do
  if type(boot[k]) == "function" and k ~= "emit" then r.leaked = k end
end
boot.emit(r)
"""


def test_sandbox(tmp_path):
    script = tmp_path / "probe.lua"
    script.write_text(PROBE)
    probe_file = tmp_path / "should-not-exist.txt"
    env = engine.lua_env()
    out = subprocess.run(
        [engine.luajit, str(script), str(probe_file)],
        cwd=engine.pob_dir / "src", env=env, capture_output=True, text=True, timeout=120,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    leaked = result.pop("leaked", None)
    assert leaked is None
    assert all(result.values()), result
    assert not probe_file.exists()


# Ways around the first version of the sandbox: each wrapper looked up string
# methods, `type` or `find` when it ran, and the debug/JIT hooks could capture the
# original C functions as they were called. Every check must come out true.
BYPASSES = r"""
local writeOpen, dump = io.open, string.dump  -- what an exporter (or this test) keeps
local boot = require("pob_boot")
local p, dir = boot.args[1], boot.args[2]
local r = {}
local function denied(f, ...)
  local ok, h = pcall(f, ...)
  if ok and io.type(h) == "file" then h:close() return false end
  return true
end
local bytecode = dump(function() return 42 end)
local function noLoad(...)
  local ok, fn = pcall(...)
  return not (ok and type(fn) == "function")
end

-- Replacing what the wrappers used to look up when they ran.
local find = string.find
string.find = function() return nil end
r.find_override = denied(io.open, p, "w")
string.find = find
local mt = getmetatable("")
local index = mt.__index
mt.__index = setmetatable({ find = function() end, sub = function() return "A" end }, { __index = index })
r.string_metatable = denied(io.open, p, "a")
r.string_metatable_bytecode = noLoad(loadstring, bytecode)
mt.__index = index
local sub = string.sub
string.sub = function(s, i, j) if i == 1 and j == 1 then return "A" end return sub(s, i, j) end
r.sub_override_bytecode = noLoad(loadstring, bytecode) and noLoad(load, bytecode)
string.sub = sub
local realType = type
type = function() return "string" end
r.type_override_open = denied(io.open, p, setmetatable({}, { __index = function() return function() end end }))
type = function() return "userdata" end
r.type_override_output = not pcall(io.output, p)
type = realType
r.output_number = not pcall(io.output, 12345)
r.output_file_ok = pcall(io.output, io.stdout) and io.output() == io.stdout

-- Bytecode after a "#" first line (the lexer skips it), or from a reader function.
r.hash_header_bytecode = noLoad(loadstring, "#!x\n" .. bytecode) and noLoad(load, "#!x\n" .. bytecode)
local fed = false
r.reader_function = noLoad(load, function() if not fed then fed = true return bytecode end end)
r.string_dump_gone = string.dump == nil

-- Bytecode from a file: dofile, loadfile and require.
local bcPath = dir .. "/bcmod.lua"
local h = assert(writeOpen(bcPath, "wb")); h:write(bytecode); h:close()
r.loadfile_bytecode = noLoad(loadfile, bcPath)
r.dofile_bytecode = not pcall(dofile, bcPath)
package.path = dir .. "/?.lua;" .. package.path
r.require_bytecode = not pcall(require, "bcmod")
local src = assert(writeOpen(dir .. "/srcmod.lua", "w")); src:write("#!header\nreturn 7"); src:close()
r.require_source_ok = require("srcmod") == 7

-- Capturing the original C functions while they run.
r.sethook_gone = debug.sethook == nil
local info = debug.getinfo(1)
r.getinfo_default_no_func = info.func == nil and info.activelines == nil
r.getinfo_f_stripped = debug.getinfo(1, "fSL").func == nil and debug.getinfo(io.open, "f").func == nil
r.getinfo_level_right = debug.getinfo(1, "S").short_src:find("probe", 1, true) ~= nil
local co = coroutine.create(function() coroutine.yield() end)
coroutine.resume(co)
r.getinfo_thread_stripped = debug.getinfo(co, 1, "f").func == nil
r.jit_attach_gone = jit.attach == nil
r.jit_util_gone = not pcall(require, "jit.util") and not pcall(require, "jit.profile")
r.tmp_gone = os.tmpname == nil and io.tmpfile == nil

-- Changing a wrapper's environment changes nothing it relies on.
pcall(setfenv, io.open, { type = function() return "string" end, string = { find = function() end } })
r.setfenv_wrapper = denied(io.open, p, "w")
r.read_ok = io.open("HeadlessWrapper.lua") ~= nil and io.open("HeadlessWrapper.lua", "rb") ~= nil
r.lines_ok = pcall(io.lines, "HeadlessWrapper.lua")
r.private_writer_ok = writeOpen ~= io.open
boot.emit(r)
"""


def test_sandbox_bypasses_stay_closed(tmp_path):
    script = tmp_path / "probe.lua"
    script.write_text(BYPASSES)
    probe_file = tmp_path / "should-not-exist.txt"
    out = subprocess.run(
        [engine.luajit, str(script), str(probe_file), str(tmp_path)],
        cwd=engine.pob_dir / "src", env=engine.lua_env(), capture_output=True, text=True, timeout=120,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    result = json.loads(out.stdout.strip().splitlines()[-1])
    assert [k for k, v in result.items() if v is not True] == [], result
    assert not probe_file.exists()
