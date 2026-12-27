-- Item quality, by one rule for every build: a rare weapon or armour piece has 20%, as uniques do in Path of
-- Building. Currency takes any piece there, so leaving it out made rares look weaker than uniques.
--
-- * Only bases with weapon or armour numbers: quality raises a weapon's physical damage and an armour piece's
--   (shield's, focus's) defences. It does nothing on wands, staves and sceptres, and jewellery, quivers, flasks
--   and charms aren't part of the rule.
-- * More than 20% (exceptional bases, corruption) isn't counted: a build can't give a quality of its own.

local M = {}

M.RARE = 20

-- Give a rare its quality (before its mods are built). Other items are left alone. Returns the item.
function M.apply(item)
	local base = item and item.base
	if base and item.rarity == "RARE" and (base.weapon or base.armour) then
		item.quality = M.RARE
	end
	return item
end

return M
