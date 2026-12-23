"""Loading lines: plain-words stages and light lines, only in progress notifications, never a percentage."""

from __future__ import annotations

import re
from pathlib import Path

import anyio
import pytest
from mcp import Client
from mcp.server.mcpserver import Context, MCPServer

from exalt_engine import loading, server


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("scoring the input build", "scoring the build as written"),
        ("picking attribute passives", "picking attribute passives"),
        ("validating rares", "checking the gear"),
        ("choosing bases for empty slots", "checking the gear"),
        ("assembling validated build", "checking the gear"),
        ("filling rares 2/5 (Helmet)", "choosing rare gear (Helmet)"),
        ("refining rares 1/8 (Ring 2)", "fine-tuning rare gear (Ring 2)"),
        ("filling runes 3/6 (Body Armour)", "socketing runes (Body Armour)"),
        ("refining runes 1/6 (Weapon 1)", "socketing runes (Weapon 1)"),
        ("tuning supports 2/9 (pass 1)", "trying support gems"),
        # the mana check, whatever it's working on
        ("sustain: supports 1/9 (pass 1)", "making sure the mana keeps up"),
        ("sustain: refining rares 1/8 (Boots)", "making sure the mana keeps up"),
        ("fixing mana sustain (12.5 a second short)", "making sure the mana keeps up"),
        ("scoring variants 2/3", "ranking the best versions"),
        ("done", "finishing up"),
        # a message the list doesn't know isn't shown raw
        ("some new optimizer phase 4/7", "tuning"),
        ("", "tuning"),
    ],
)
def test_stage_names_the_real_stage_in_plain_words(message, expected):
    assert loading.stage(message) == expected


def test_stage_shows_no_counts():
    for message in (
        "filling rares 2/5 (Helmet)",
        "tuning supports 2/9 (pass 1)",
        "scoring variants 2/3",
    ):
        assert "/" not in loading.stage(message) and "%" not in loading.stage(message)


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("optimizing", "Your build"),
        ("first pass: Ice Strike Monk", "Ice Strike Monk"),
        ("round 2: Ice Strike Monk", "Ice Strike Monk, round 2"),
        ("making Ice Strike Monk survivable", "Ice Strike Monk, sturdier version"),
        ("something else", "something else"),
    ],
)
def test_who(label, expected):
    assert loading.who(label) == expected


def test_lines_are_short_and_plain():
    assert len(loading.LINES) == len(set(loading.LINES)) >= 8
    for line in loading.LINES:
        assert len(line) <= 60 and line.endswith(".") and "%" not in line


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


@pytest.fixture(autouse=True)
def _counters(monkeypatch):
    monkeypatch.setattr(loading, "_next_line", iter(range(1000)))
    monkeypatch.setattr(loading, "_progress", iter(range(1, 1000)))


def test_pacer_sends_at_most_one_update_every_few_seconds():
    clock = Clock()
    pacer = loading.Pacer("first pass: Ice Strike Monk", clock)
    assert pacer.feed("scoring the input build") == (
        1,
        "Ice Strike Monk: scoring the build as written.",
    )
    clock.t += loading.MIN_GAP_S - 0.1
    assert pacer.feed("filling rares 1/5 (Helmet)") is None  # too soon
    clock.t += 0.1
    assert pacer.feed("filling rares 2/5 (Boots)") == (
        2,
        "Ice Strike Monk: choosing rare gear (Boots).",
    )


def test_every_third_update_carries_the_next_light_line():
    clock = Clock()
    pacer = loading.Pacer("optimizing", clock)
    sent = []
    for _ in range(7):
        sent.append(pacer.feed("tuning supports 1/9 (pass 1)"))
        clock.t += loading.MIN_GAP_S
    assert [n for n, _ in sent] == list(range(1, 8))  # a counter that only goes up
    lines = [line for _, line in sent]
    assert lines[0] == "Your build: trying support gems."
    assert lines[2] == "Your build: trying support gems. " + loading.LINES[0]
    assert lines[5] == "Your build: trying support gems. " + loading.LINES[1]
    assert [
        i for i, line in enumerate(lines) if line != "Your build: trying support gems."
    ] == [2, 5]


def test_light_lines_carry_on_across_runs_and_wrap(monkeypatch):
    monkeypatch.setattr(
        loading, "_next_line", iter(range(len(loading.LINES) - 1, 1000))
    )
    clock = Clock()
    pacer = loading.Pacer("optimizing", clock)
    out = []
    for _ in range(6):
        out.append(pacer.feed("done"))
        clock.t += loading.MIN_GAP_S
    assert out[2][1].endswith(loading.LINES[-1]) and out[5][1].endswith(
        loading.LINES[0]
    )


def test_progress_keeps_going_up_when_a_call_runs_the_optimizer_again(monkeypatch):
    # a retry (the engine stopped, or Path of Building failed once) makes a second relay in the same call
    monkeypatch.setattr(loading, "MIN_GAP_S", 0.0)
    got = []

    class Ctx:
        async def report_progress(self, progress, total, message):
            got.append(progress)

    async def main():
        for _ in range(2):
            relay = server._progress_relay(Ctx(), "first pass: A")
            await anyio.to_thread.run_sync(
                lambda: [relay(i, 4, m) for i, m in enumerate(RAW)]
            )

    anyio.run(main)
    assert got == sorted(got) and len(set(got)) == len(got) == 2 * len(RAW)


def test_every_optimizer_message_has_a_plain_stage():
    """Every progress message optimizer.lua can send (and every phase name it passes in) maps to a real
    stage, so a renamed phase can't fall back to the plain "tuning" unnoticed."""
    lua = (Path(server.__file__).parent / "lua" / "optimizer.lua").read_text()
    calls = re.findall(
        r"(?:tracker\.progress|fillPass|fillRunes|tuneSupports)\((.*)", lua
    )
    texts = {
        s.split("%")[0].strip()
        for line in calls
        for s in re.findall(r'"([^"]*)"', line)
    }
    texts |= set(re.findall(r'phase or "([^"]+)"', lua))
    texts.discard("")
    assert {
        "filling rares",
        "tuning supports",
        "scoring variants",
        "done",
        "sustain: supports",
    } <= texts
    assert [t for t in sorted(texts) if loading.stage(t) == "tuning"] == []


def test_no_context_no_relay():
    assert server._progress_relay(None, "optimizing") is None


def _app(raw_messages):
    app = MCPServer("loading-test")

    @app.tool()
    async def slow(ctx: Context) -> str:
        relay = server._progress_relay(ctx, "first pass: Ice Strike Monk")

        def work():
            for i, message in enumerate(raw_messages):
                relay(i, len(raw_messages), message)

        await anyio.to_thread.run_sync(work)
        return "result"

    return app


RAW = [
    "scoring the input build",
    "filling rares 1/5 (Helmet)",
    "tuning supports 2/9 (pass 1)",
    "scoring variants 1/3",
]


def test_progress_notifications_carry_the_lines_with_no_total_and_the_result_is_unchanged(
    monkeypatch,
):
    monkeypatch.setattr(loading, "MIN_GAP_S", 0.0)
    got = []

    async def on_progress(progress, total, message):
        got.append((progress, total, message))

    async def main():
        async with Client(_app(RAW)) as client:
            return await client.call_tool("slow", {}, progress_callback=on_progress)

    result = anyio.run(main)
    assert [p for p, _, _ in got] == [1, 2, 3, 4]
    assert all(
        total is None for _, total, _ in got
    )  # no total: an app can't show a percentage
    assert [m for _, _, m in got] == [
        "Ice Strike Monk: scoring the build as written.",
        "Ice Strike Monk: choosing rare gear (Helmet).",
        "Ice Strike Monk: trying support gems. " + loading.LINES[0],
        "Ice Strike Monk: ranking the best versions.",
    ]
    text = " ".join(getattr(c, "text", "") for c in result.content)
    assert text == "result" and not any(line in str(result) for line in loading.LINES)


def test_no_progress_asked_for_the_run_goes_on(monkeypatch):
    # (the SDK sends nothing without a progress token; the relay must still not get in the way)
    monkeypatch.setattr(loading, "MIN_GAP_S", 0.0)

    async def main():
        async with Client(_app(RAW)) as client:
            return await client.call_tool("slow", {})

    assert not anyio.run(main).is_error


def test_a_failing_progress_send_never_breaks_the_run(monkeypatch):
    monkeypatch.setattr(loading, "MIN_GAP_S", 0.0)

    class Broken:
        async def report_progress(self, *args):
            raise RuntimeError("client went away")

    relay = server._progress_relay(Broken(), "optimizing")

    async def main():
        await anyio.to_thread.run_sync(
            lambda: [relay(i, 4, m) for i, m in enumerate(RAW)]
        )

    anyio.run(main)  # no exception

    def bad_feed(message):
        raise ValueError("bad message")

    relay = server._progress_relay(Broken(), "optimizing")
    monkeypatch.setattr(loading.Pacer, "feed", lambda self, m: bad_feed(m))
    anyio.run(lambda: anyio.to_thread.run_sync(lambda: relay(0, 1, "x")))
