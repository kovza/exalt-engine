-- Pure-Lua stand-in for the luautf8 rock (require "lua-utf8").
--
-- Headless Path of Building only uses a few UTF-8 helpers: number formatting
-- (reverse, gsub, find, sub) and edit-box caret movement (match, next). Shipping
-- this instead of the native rock means no compiler or LuaRocks is needed.
-- Indices are in characters (code points) like luautf8; patterns are handed to
-- Lua's byte-based string functions, which is correct for the ASCII patterns
-- PoB passes. Malformed bytes are treated as single characters.

local byte, char, floor = string.byte, string.char, math.floor
local sfind, sgsub, smatch, sformat = string.find, string.gsub, string.match, string.format

local M = {}

M.charpattern = "[%z\1-\127\194-\244][\128-\191]*"

-- Byte length of the character that starts at byte i.
local function charlen(s, i)
	local c = byte(s, i)
	if not c then return 0 end
	local n = c < 0x80 and 1 or c >= 0xF0 and 4 or c >= 0xE0 and 3 or c >= 0xC0 and 2 or 1
	-- Only count continuation bytes that are really there.
	for k = 1, n - 1 do
		local d = byte(s, i + k)
		if not d or d < 0x80 or d > 0xBF then return k end
	end
	return n
end

-- Byte offsets where each character starts, plus a sentinel #s + 1.
local function starts(s)
	local t, i, n = {}, 1, #s
	while i <= n do
		t[#t + 1] = i
		i = i + charlen(s, i)
	end
	t[#t + 1] = n + 1
	return t
end

-- Character index -> byte offset of that character (luautf8 rules for
-- negatives). Returns nil past the end + 1, where find and match fail.
local function bytepos(st, i)
	local count = #st - 1
	if i < 0 then i = count + i + 1 end
	if i < 1 then i = 1 end
	if i > count + 1 then return nil end
	return st[i]
end

-- Byte offset -> character index (the character containing that byte).
local function charindex(st, b)
	local lo, hi = 1, #st
	while lo < hi do
		local mid = floor((lo + hi + 1) / 2)
		if st[mid] <= b then lo = mid else hi = mid - 1 end
	end
	return lo
end

function M.len(s)
	return #starts(s) - 1
end

function M.sub(s, i, j)
	local st = starts(s)
	local count = #st - 1
	i = i or 1
	j = j or -1
	if i < 0 then i = count + i + 1 end
	if j < 0 then j = count + j + 1 end
	if i < 1 then i = 1 end
	if j > count then j = count end
	if i > j then return "" end
	return s:sub(st[i], st[j + 1] - 1)
end

function M.reverse(s)
	local st, out = starts(s), {}
	for k = #st - 1, 1, -1 do
		out[#out + 1] = s:sub(st[k], st[k + 1] - 1)
	end
	return table.concat(out)
end

function M.find(s, pattern, init, plain)
	local st = starts(s)
	local b = bytepos(st, init or 1)
	if not b then return nil end
	local res = { sfind(s, pattern, b, plain and true or false) }
	if not res[1] then return nil end
	res[1] = charindex(st, res[1])
	res[2] = charindex(st, res[2] + 1) - 1 -- also right for empty matches
	return unpack(res)
end

function M.match(s, pattern, init)
	local b = bytepos(starts(s), init or 1)
	if not b then return nil end
	return smatch(s, pattern, b)
end

M.gsub = sgsub
M.gmatch = string.gmatch
M.lower = string.lower
M.upper = string.upper
M.rep = string.rep
M.format = sformat
M.byte = byte

-- Decode the character at byte i: returns code point and its byte length.
local function decode(s, i)
	local c, n = byte(s, i), charlen(s, i)
	if n == 1 then return c, 1 end
	local cp = c % (2 ^ (7 - n))
	for k = 1, n - 1 do
		cp = cp * 64 + byte(s, i + k) % 64
	end
	return cp, n
end

function M.char(...)
	local out = {}
	for k, cp in ipairs({ ... }) do
		if cp < 0x80 then
			out[k] = char(cp)
		elseif cp < 0x800 then
			out[k] = char(0xC0 + floor(cp / 64), 0x80 + cp % 64)
		elseif cp < 0x10000 then
			out[k] = char(0xE0 + floor(cp / 4096), 0x80 + floor(cp / 64) % 64, 0x80 + cp % 64)
		else
			out[k] = char(0xF0 + floor(cp / 262144), 0x80 + floor(cp / 4096) % 64,
				0x80 + floor(cp / 64) % 64, 0x80 + cp % 64)
		end
	end
	return table.concat(out)
end

function M.codepoint(s, i, j)
	local st = starts(s)
	i = i or 1
	j = j or i
	local bi, bj = bytepos(st, i) or #s + 1, bytepos(st, j) or #s
	local out, p = {}, bi
	while p <= bj and p <= #s do
		local cp, n = decode(s, p)
		out[#out + 1] = cp
		p = p + n
	end
	return unpack(out)
end

-- luautf8's next(s, idx, offset): byte position and code point of the
-- character `offset` characters after (or, if negative, before) byte idx.
-- Forwards, the character containing idx counts as the current one; with no
-- idx it starts before the first character. Backwards, it steps to character
-- starts below idx. Returns nothing when it runs off either end.
function M.next(s, idx, offset)
	offset = offset or 1
	local st = starts(s)
	local count = #st - 1
	local k
	if offset >= 0 then
		k = (idx == nil or idx < 1) and 0 or charindex(st, idx)
	else
		if idx == nil then return end
		k = 1
		while k <= count and st[k] < idx do k = k + 1 end
	end
	k = k + offset
	if k < 1 or k > count then return end
	return st[k], (decode(s, st[k]))
end

function M.codes(s)
	local p = nil
	return function()
		local q, cp = M.next(s, p, 1)
		if not q then return nil end
		p = q
		return q, cp
	end
end

function M.offset(s, n, i)
	local st = starts(s)
	local count = #st - 1
	if n > 0 then
		local start = i and charindex(st, i) or 1
		local k = start + n - 1
		if k > count + 1 then return nil end
		return st[k]
	elseif n < 0 then
		local start = i and charindex(st, i) or count + 1
		local k = start + n
		if k < 1 then return nil end
		return st[k]
	end
	return st[charindex(st, i or 1)]
end

return M
