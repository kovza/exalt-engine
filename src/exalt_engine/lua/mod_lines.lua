-- Mod line templates: "+(5-8) to Strength" and "+7 to Strength" both become "# to strength".

local M = {}

local m_max, m_min = math.max, math.min
local NUMBER = "^(%d+%.?%d*)"
local RANGE = "^%((%-?%d+%.?%d*)%-(%-?%d+%.?%d*)%)"

function M.decimals(s)
	local frac = s:match("%.(%d+)$")
	return frac and #frac or 0
end
local decimals = M.decimals

local function normalise(s)
	return (s:lower():gsub("%+#", "#"):gsub("%s+", " "):gsub("^%s+", ""):gsub("%s+$", ""))
end

-- Template of a mod-pool line plus one {lo, hi, dec} per number, in order.
function M.poolTemplate(line)
	local parts, ranges = {}, {}
	local i, n = 1, #line
	while i <= n do
		local s, e, a, b = line:find(RANGE, i)
		if s then
			local lo, hi = tonumber(a), tonumber(b)
			ranges[#ranges + 1] = { lo = m_min(lo, hi), hi = m_max(lo, hi), dec = m_max(decimals(a), decimals(b)) }
			parts[#parts + 1] = "#"
			i = e + 1
		else
			s, e, a = line:find(NUMBER, i)
			if s and not line:sub(i - 1, i - 1):match("[%a]") then
				local v = tonumber(a)
				ranges[#ranges + 1] = { lo = v, hi = v, dec = decimals(a), fixed = true }
				parts[#parts + 1] = "#"
				i = e + 1
			else
				parts[#parts + 1] = line:sub(i, i)
				i = i + 1
			end
		end
	end
	return normalise(table.concat(parts)), ranges
end

-- Template of a concrete line plus its numbers.
function M.lineTemplate(line)
	local parts, values = {}, {}
	local i, n = 1, #line
	while i <= n do
		local s, e, a = line:find(NUMBER, i)
		if s and not line:sub(i - 1, i - 1):match("[%a]") then
			values[#values + 1] = tonumber(a)
			parts[#parts + 1] = "#"
			i = e + 1
		else
			parts[#parts + 1] = line:sub(i, i)
			i = i + 1
		end
	end
	return normalise(table.concat(parts)), values
end

return M
