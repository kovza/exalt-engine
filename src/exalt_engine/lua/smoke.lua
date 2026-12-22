-- Quick check that headless PoB boots and calculates. Run via scripts/pob-lua.sh.
local boot = require("pob_boot")
newBuild()
local out = build.calcsTab.mainOutput
local uniques = 0
for _ in pairs(main.uniqueDB.list) do
	uniques = uniques + 1
end
boot.emit({
	ok = out.Life ~= nil,
	treeVersion = build.spec.treeVersion,
	life = out.Life,
	uniques = uniques,
})
