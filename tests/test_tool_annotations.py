"""Every tool has a short title and honest hints, so hosts can show and treat it correctly."""

import anyio
from mcp import Client

from exalt_engine import server

# Tools that only read or calculate: nothing on the user's computer changes.
READ_ONLY = {
    "list_classes", "search_skills", "search_supports", "search_passives", "search_uniques",
    "get_patch_notes", "list_patch_notes", "score_build", "export_pob_code", "score_pob_code",
    "import_pob_code", "list_saved_builds", "load_saved_build", "optimize_build", "tuning_report",
    "get_pob_code", "card_build_links", "list_weapon_bases", "start_card_data", "get_version",
}
# These reach the internet (the official patch-notes forum).
OPEN_WORLD = {"get_patch_notes", "list_patch_notes"}
# Deleting a saved build; a new run clears out week-old run files; a new survivable version replaces the last one.
DESTRUCTIVE = {"delete_saved_build", "start_tuning_run", "make_survivable"}
# The Start wizard only keeps a pasted code (by its content: the same code, the same file). (start_card_choose
# keeps a new plan each time.)
IDEMPOTENT = {"delete_saved_build", "start_wizard"}


def _tools():
    async def go():
        async with Client(server.mcp) as client:
            return (await client.list_tools()).tools

    return {t.name: t for t in anyio.run(go)}


def test_every_tool_has_a_title_and_complete_hints():
    tools = _tools()
    assert len(tools) == 30
    for name, tool in tools.items():
        assert tool.title and len(tool.title) <= 40 and not tool.title.endswith("."), name
        a = tool.annotations
        assert a is not None, name
        assert a.read_only_hint is (name in READ_ONLY), name
        assert a.open_world_hint is (name in OPEN_WORLD), name
        if name not in READ_ONLY:  # the other hints only mean something for tools that change things
            assert a.destructive_hint is (name in DESTRUCTIVE), name
            assert a.idempotent_hint is (name in IDEMPOTENT), name
    assert len({t.title for t in tools.values()}) == len(tools)  # no two tools look alike in a host's list
