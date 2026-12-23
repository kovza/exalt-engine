"""Loading lines: what the app shows while a long run works.

They go only in MCP progress notifications (sent only when the app asked for progress), never in a
tool's result, so the AI never reads them. Each names the real stage in plain words; every few, a
light line from LINES rides along. No percentage: the progress value is a plain counter with no total.
"""

from __future__ import annotations

import itertools
import re
import time
from collections.abc import Callable

# Light lines, in the order they're shown: one every JOKE_EVERY updates, carrying on across runs.
LINES = (
    "Good builds take time. Great ones take slightly longer.",
    "Rerolling boots. Again.",
    "Asking the passive tree nicely.",
    "Socketing runes with great care.",
    "Checking if this one actually kills bosses.",
    "Trying gloves. Then other gloves.",
    "Respeccing in our heads so you don't have to.",
    "Counting every last point of damage.",
    "Teaching the weapon some manners.",
    "Making sure your mana keeps up.",
    "One more passive point. Probably.",
    "Almost there. Probably.",
    "Weighing up one more support gem.",
    "Your build is in the oven.",
    "Arguing with the skill tree. Winning, mostly.",
    "Looking for the one passive everyone forgets.",
    "Consulting Doryani's spreadsheets.",
    "Changing boots. Was that the right size? Never mind.",
    "Asking the boss to stand still for testing.",
    "Dodge rolling through the math.",
    "Respeccing again. The gold is fine. Probably.",
    'Putting more points into "go fast".',
    "Checking if this one survives a single sneeze.",
    "Pretending we understood the crafting bench.",
    "This build has more damage than sense. Good.",
    "Calculating. Recalculating. Overthinking.",
    "Loot filter says this build is worth picking up.",
)
MIN_GAP_S = 3.0  # at most one update this often
JOKE_EVERY = 3  # the 3rd, 6th, 9th... update of a run carries a light line

_next_line = itertools.count()
# The progress value: one counter for every update this server sends, so it only goes up for a request
# even when the engine runs the optimizer again in the same call (a retry), as MCP asks.
_progress = itertools.count(1)

# The optimizer's own progress messages, by how they start, as plain-words stages
# ("sustain: refining rares" is the mana check, not gear).
_STAGES = (
    ("sustain", "making sure the mana keeps up"),
    ("fixing mana", "making sure the mana keeps up"),
    ("scoring the input build", "scoring the build as written"),
    ("picking attribute passives", "picking attribute passives"),
    ("validating rares", "checking the gear"),
    ("choosing bases", "checking the gear"),
    ("assembling", "checking the gear"),
    ("filling rares", "choosing rare gear"),
    ("refining rares", "fine-tuning rare gear"),
    ("filling runes", "socketing runes"),
    ("refining runes", "socketing runes"),
    ("tuning supports", "trying support gems"),
    ("scoring variants", "ranking the best versions"),
    ("done", "finishing up"),
)
_GEAR_STAGES = {"choosing rare gear", "fine-tuning rare gear", "socketing runes"}
_SLOT = re.compile(r"\(([A-Za-z][A-Za-z ]{0,30}\d?)\)\s*$")


def stage(message: str) -> str:
    """The optimizer's progress message as a plain-words stage ("filling rares 2/5 (Helmet)" ->
    "choosing rare gear (Helmet)"). An unknown message is just "tuning": raw messages aren't shown."""
    text = (message or "").strip().lower()
    for start, words in _STAGES:
        if text.startswith(start):
            if words in _GEAR_STAGES and (m := _SLOT.search(message or "")):
                return f"{words} ({m.group(1)})"
            return words
    return "tuning"


def who(label: str) -> str:
    """The build a run is working on, from the engine's run label."""
    if label == "optimizing":
        return "Your build"
    if m := re.fullmatch(r"first pass: (.+)", label):
        return m.group(1)
    if m := re.fullmatch(r"round (\d+): (.+)", label):
        return f"{m.group(2)}, round {m.group(1)}"
    if m := re.fullmatch(r"making (.+) survivable", label):
        return f"{m.group(1)}, sturdier version"
    return label


class Pacer:
    """Turns the optimizer's frequent progress calls into an update every MIN_GAP_S at most.

    feed() returns (progress value, line) when an update is due, else None. The first call is always due.
    """

    def __init__(self, label: str, clock: Callable[[], float] = time.monotonic) -> None:
        self.who = who(label)
        self.clock = clock
        self.sent = 0
        self.last: float | None = None

    def feed(self, message: str) -> tuple[int, str] | None:
        now = self.clock()
        if self.last is not None and now - self.last < MIN_GAP_S:
            return None
        self.last = now
        self.sent += 1
        line = f"{self.who}: {stage(message)}."
        if self.sent % JOKE_EVERY == 0:
            line += " " + LINES[next(_next_line) % len(LINES)]
        return next(_progress), line
