"""Tuning runs: the server-side rules of the theorycrafting loop.

A run explores one request (class, ascendancy, maybe a skill) like this:

1. First pass: the AI adds up to 5 concepts. Each is optimized and scored once.
   A concept that fails to work (no damage, unknown main skill, engine error) is dropped
   at once, with the reason.
2. Closing the first pass: concepts scoring under half of the best concept are dropped
   (with the numbers). The best 2 are kept for tuning; the rest wait in reserve.
3. Tuning rounds: the AI proposes changes to a kept concept, the optimizer re-tunes it,
   and the server returns a verdict. All rounds come from one budget per run (6), at most
   3 per concept. A concept stops when a round improves its best-so-far by less than 5%
   (a worse round never replaces the best), when it has used 3 rounds, or when the run's
   budget is gone. Two broken rounds in a row collapse a kept concept, and the best
   reserve takes its place (spending from the same budget); so does a kept concept the AI
   drops on purpose.
4. The answer is the best build seen anywhere in the run (first passes included), except
   from concepts that were dropped (the AI dropping one means it shouldn't be the answer).

Setup mistakes are free. A build that can't be played as built or doesn't work (unknown main
skill, no damage) is not recorded: the AI gets the exact error and may fix it and send it again,
without using a concept slot or a round. The third such try in a row for the same slot or round is
final: a new concept is recorded as dropped, a tuning concept stops (no round is charged). If the
run would end while the leading concept was never tuned and rounds are left, it gets one more go
with them (once), so a winner doesn't end untuned.
A first pass with fewer than 3 working concepts is offered a top-up once before it closes; closed
like that, the run is marked thin.

When the user asks for a skill, that skill is the one scored. A concept may still use it only
for clearing, with another boss skill: such an alternative is scored once in the first pass,
never tuned and never the answer. The report offers it when it does at least 1.25x the boss
damage of the answer, so the user can choose it.

A refine-meta run starts from a popular build: its first concept is that build unchanged (the
baseline). The baseline is optimized and scored once like any concept (re-tuned like-for-like),
then never tuned and takes no kept slot; it can still be the answer when no variation beats it,
and the report measures the answer's gain against it.

This module is pure bookkeeping (no PoB): the server scores builds and passes the results
in as attempts. Runs are saved as JSON in the user's data folder and expire after 7 days.
"""

from __future__ import annotations

import json
import math
import os
import re
import secrets
import tempfile
import threading
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import __version__
from .goal import SCORE_VERSION, get_goal

MAX_CONCEPTS = 5
KEEP = 2
ROUND_BUDGET = 6
ROUNDS_PER_CONCEPT = 3
DROP_BELOW = 0.5  # of the best concept's first-pass score
MIN_GAIN = 0.05  # of the concept's best-so-far
COLLAPSE_AFTER = 2  # broken rounds in a row
FLAT_ROUNDS_TO_STOP = 2  # the run's leader stops after this many rounds in a row without a real gain
MAX_TRIES = 3  # a setup mistake is free; the third in a row for the same slot or round is final
MIN_WORKING = 3  # fewer working concepts than this makes a thin run
MAX_ALTERNATIVES = 2  # concepts that use the requested skill only for clearing
OFFER_ABOVE = 1.25  # an alternative is offered when it beats the answer by this factor
RUN_TTL = timedelta(days=7)
MAX_RUN_BYTES = 8_000_000

_RUN_ID = re.compile(r"run-\d{8}t\d{6}z-[0-9a-f]{6}")

# Concept statuses
SCORED, KEPT, RESERVE, DROPPED, STOPPED, COLLAPSED = "scored", "kept", "reserve", "dropped", "stopped", "collapsed"
ALTERNATIVE, BASELINE = "alternative", "baseline"
_STATUSES = (SCORED, KEPT, RESERVE, DROPPED, STOPPED, COLLAPSED, ALTERNATIVE, BASELINE)
# Run phases
FIRST_PASS, TUNING, FINISHED = "first_pass", "tuning", "finished"


class RunError(ValueError):
    """A request the rules don't allow (shown to the AI as a tool error)."""


@dataclass
class Attempt:
    """One optimized and scored build: a concept's first pass (round 0) or a tuning round."""

    round: int
    score: float
    stats: dict[str, Any]
    build: dict[str, Any] | None = None  # CandidateBuild JSON after optimizing
    pob_code: str | None = None
    changes: list[str] = field(default_factory=list)  # what the optimizer changed
    proposal: str = ""  # what the AI said it changed this round
    broken: str | None = None  # why it doesn't work, if it doesn't
    warnings: list[str] = field(default_factory=list)
    conditions: list[dict[str, Any]] = field(default_factory=list)
    runners_up: list[dict[str, Any]] = field(default_factory=list)  # other optimizer variants
    verdict: str = ""
    engine_version: str = ""  # the Exalt Engine that scored it, for the build card; none on one saved before this was kept
    # gem lines Path of Building leaves out of its numbers: other gems, and the main skill's own (its
    # mechanics, e.g. Worldcutter's stages: assumptions behind the number)
    not_modelled: list[dict[str, Any]] = field(default_factory=list)
    main_not_modelled: dict[str, Any] | None = None
    # why its number can't be trusted, if it can't: the main skill needs something Path of Building doesn't
    # count (e.g. a Frenzy Charge per use) and the build has no way to get it. It can't be the answer.
    unverified: str | None = None
    resource_note: str | None = None  # what its number assumes about such a cost, when the build can pay it
    # its main skill costs more mana a second than comes back (regeneration, leech, one mana flask): also why
    # it's unverified
    cannot_sustain: str | None = None
    # the most damaging build found couldn't sustain and the optimizer paid for it: what that cost
    # ({summary, damage_before, damage_after, cost_pct, changes...}, server._sustain_fix), or what it would have
    # cost, when that was too much and this is the most damaging one (over_limit, server._over_limit_fix)
    sustain_fix: dict[str, Any] | None = None
    damage_split: dict[str, Any] | None = None  # what Boss DPS is made of (hit, bleeding... and multipliers)
    # an imported build whose Path of Building Full DPS adds skills of both weapon sets: that estimate
    # ({total, sets, skills}, server._full_dps); never what it's ranked by
    full_dps: dict[str, Any] | None = None
    # choice passives no option was asked for (they have Path of Building's first), and the options set
    choice_passives: list[str] = field(default_factory=list)
    choices: list[str] = field(default_factory=list)  # "<choice passive>: <option>"
    # an imported build's score with its own runes and soul cores, before the optimizer filled its sockets by
    # the rule every build follows (lua/runes.lua); `score` is under that rule
    as_imported: float | None = None
    # improve: the user's own build as they gave it, kept because re-tuning it only made it weaker
    # ({re_tuned: the re-tuned build's score, and its stats, unverified and sustain_fix}); `score` is then its own.
    # Everything that treats a build as the user's own goes by this. With `swaps` ([{from, to, did}]) it is their
    # build with those main skill supports changed and nothing else (server._own_supports)
    kept_own: dict[str, Any] | None = None
    # improve: the user's own build exactly as they gave it, when this original is another version of it
    # ({score, stats, unverified, pob_code, full_dps}): always shown, and what a gain is counted from
    as_given: dict[str, Any] | None = None
    # improve: the user's own build with better supports, when the search found some (server._better_supports, the
    # most damaging first): said beside an answer that isn't their build
    own_supports: list[dict[str, Any]] | None = None
    # a totem uses its main skill ({name, held, keeps, total}, server._totem_summary): `score` is one totem's damage,
    # `totems_total` what all it can keep up deal (never shown as Boss DPS)
    totem: dict[str, Any] | None = None
    # improve: versions of the user's own build that hit harder with one totem, but deal less with all up
    # (server._with_own_build): shown beside it, never first
    totem_behind: list[dict[str, Any]] | None = None
    # a run whose original keeps up several totems: the optimizer makes two versions of a build, one for one totem and
    # one that pays for several (server._all_totems_version). The run says which goes first (put_first): that one is
    # this build, and `other_totems` the other ({field: value} of VERSION_FIELDS). made_for: how many totems this one was
    # made for, None for the version for one
    made_for: int | None = None
    other_totems: dict[str, Any] | None = None


# What the two versions of a build have of their own (Attempt.other_totems); the rest is about the round or the build sent.
VERSION_FIELDS = ("score", "stats", "build", "pob_code", "changes", "warnings", "conditions", "runners_up", "not_modelled",
                  "main_not_modelled", "unverified", "resource_note", "cannot_sustain", "sustain_fix", "damage_split",
                  "full_dps", "choice_passives", "choices", "totem", "made_for")


_JUDGED_AS = " (judged as "


def as_version(a: Attempt) -> dict[str, Any]:
    return {k: getattr(a, k) for k in VERSION_FIELDS}


def versions(a: Any) -> tuple[Any, Any] | None:
    """(the version made for one totem, the one made for several) of a build that has both, else None."""
    if not getattr(a, "other_totems", None):
        return None
    other = replace(a, **a.other_totems, other_totems=None)
    return (other, a) if a.made_for else (a, other)


@dataclass
class Concept:
    id: str
    name: str
    idea: str
    skills: dict[str, str | None]  # {"boss": ..., "clear": ...}; the goal scores the boss skill
    status: str = SCORED
    reason: str = ""
    attempts: list[Attempt] = field(default_factory=list)
    rounds_used: int = 0
    broken_streak: int = 0
    flat_streak: int = 0  # working rounds in a row without a real gain
    alternative: bool = False  # uses the requested skill only for clearing: offered, never the answer
    baseline: bool = False  # refine-meta: the popular build unchanged; scored once, never tuned
    setup_errors: list[dict[str, Any]] = field(default_factory=list)  # free tries that were refused: {round, reason}
    reopened: bool = False  # given the run's unused rounds because it led untuned

    @property
    def best(self) -> Attempt | None:
        good = [a for a in self.attempts if not a.broken]
        # a fully counted build beats an unverified one whatever the numbers; max() keeps the earliest of
        # equal scores, so a tie never displaces the incumbent
        return max(good, key=_rank) if good else None

    @property
    def first_score(self) -> float:
        return self.attempts[0].score if self.attempts and not self.attempts[0].broken else 0.0


@dataclass
class Run:
    id: str
    created_at: str
    updated_at: str
    goal: str
    request: dict[str, Any]
    phase: str = FIRST_PASS
    budget_left: int = ROUND_BUDGET
    calls: int = 0
    concepts: list[Concept] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    survivable: dict[str, Any] | None = None
    original_code: str | None = None  # improve: the code the user pasted, to score their build as it is
    starter_build: dict[str, Any] | None = None  # refine-meta: the popular build the run starts from
    # what the build the user gave deals with all its totems up, when it keeps up several ({name, keeps, totems_total,
    # score, code: whether it was scored as its own code}, server._given_totems). Worked out once, as the run starts
    totems: dict[str, Any] | None = None
    tries: dict[str, int] = field(default_factory=dict)  # refused tries in a row: "add:<name>" or a concept id
    pending_errors: list[str] = field(default_factory=list)  # refused tries of the new concept being added
    top_up_offered: bool = False
    thin: bool = False
    working_concepts: int = 0  # concepts with a working first pass when it closed
    score_version: int = 1  # how its scores were worked out (goal.SCORE_VERSION); runs saved before it are 1

    # -- construction ---------------------------------------------------------

    @classmethod
    def new(cls, request: dict[str, Any], goal: str | None = None, now: datetime | None = None) -> "Run":
        now = now or datetime.now(timezone.utc)
        stamp = now.isoformat(timespec="seconds")
        run_id = f"run-{now.strftime('%Y%m%dt%H%M%Sz')}-{secrets.token_hex(3)}"
        return cls(id=run_id, created_at=stamp, updated_at=stamp, goal=get_goal(goal).key, request=request,
                   score_version=SCORE_VERSION)

    # -- lookups --------------------------------------------------------------

    def concept(self, concept_id: str) -> Concept:
        for c in self.concepts:
            if c.id == concept_id:
                return c
        known = ", ".join(f"{c.id} ({c.name})" for c in self.concepts) or "none yet"
        raise RunError(f"no concept {concept_id!r} in this run; concepts: {known}")

    def active(self) -> list[Concept]:
        return [c for c in self.concepts if c.status == KEPT]

    def best(self) -> tuple[Concept, Attempt] | None:
        """Best build anywhere in the run: the best fully counted one, or, when every build is unverified, the
        best of those. Dropped concepts don't count; the earliest wins a tie."""
        best: tuple[Concept, Attempt] | None = None
        for c in self.concepts:
            if c.status == DROPPED or c.alternative:
                continue
            a = self.best_of(c)
            if a and a.score > 0 and self.may_replace_own(a) and (best is None or self.place(a) > self.place(best[1])):
                best = (c, a)
        if self.short_of_given() and (best is None or counted(best[1]) is None):
            rows = [(c, a) for c in self.concepts if c.status != DROPPED and not c.alternative
                    and (a := self.best_of(c)) and counted(a) is not None]
            best = max(rows, key=lambda r: totems_total(r[1]) or 0, default=best)
        return best

    def best_of(self, c: Concept) -> Attempt | None:
        """A concept's best round in this run. One that may be the answer comes first, so a round too weak to
        replace the user's own build never hides a stronger one of the same concept."""
        if self.short_of_given():
            return max((a for a in c.attempts if not a.broken), default=None,
                       key=lambda a: (counted(a) is not None, totems_total(a) or a.score))
        return self._best_round(c)

    def _best_round(self, c: Concept) -> Attempt | None:
        """The same as rounds are judged: always by Boss DPS."""
        return max((a for a in c.attempts if not a.broken), key=self.place, default=None)

    def short_of_given(self) -> bool:
        """Whether the user's own build isn't in the run (dropped, broken or not added) and nothing here deals enough
        with all its totems up to go before it. The build that deals the most that way is the answer then."""
        base = self.baseline()
        if not self.totems or base is not None and base.status != DROPPED and base.best is not None:
            return False
        lasting = [a for c in self.concepts if c.status != DROPPED and not c.alternative for a in c.attempts
                   if not a.broken and counted(a) is not None]
        return bool(lasting) and all(self.loses_with_totems(a) for a in lasting)

    def totems_to_beat(self) -> dict[str, Any] | None:
        """The most the user's own build deals with all its totems up ({keeps, totems_total...}): as they gave it, or a
        version of it that may go first (better supports, the re-tuned one). None when theirs keeps up one at most."""
        base = self.baseline()
        own = base.best if base is not None and base.status != DROPPED else None
        rows = [self.totems] if self.totems else []
        if own is not None:
            if (ref := (own.kept_own or own.as_given or {}).get("totem_reference")):
                rows.append(ref)
            if rows and not own.kept_own and (total := totems_total(own)):
                rows.append({"keeps": (own.totem or {}).get("keeps", 1), "totems_total": total, "re_tuned": True})
        found = max(rows, key=lambda r: r["totems_total"], default=None)
        return {**found, "meta": True} if found and self.request.get("mode") == "refine-meta" else found

    def _original(self, a: Any) -> bool:
        base = self.baseline()
        return base is not None and any(a is x for x in base.attempts)

    def score_to_beat(self, a: Any) -> dict[str, Any] | None:
        """The Boss DPS a version of `a` must pass beside the damage of all totems (totems_to_beat): {score, margin: whether
        by over WORTH_CHANGING (only when theirs was scored by its own code), which: "given", "supports" (with better
        supports) or "re_tuned"}. For the original itself only the build as they gave it counts: its re-tuned versions
        never have to beat themselves. None when theirs keeps up one totem at most."""
        base, original = self.baseline(), self._original(a)
        own = base.best if base is not None and base.status != DROPPED and not original else None
        if not (self.totems if own is None else self.totems_to_beat()):
            return None
        if own is None:
            given = self.totems or {}
            return {"score": given.get("score") or 0, "margin": bool(given.get("code")), "which": "given"}
        if (lasting := self.own_lasting()) is not None:
            better = bool((own.kept_own or {}).get("swaps")) if own.kept_own else round(lasting, 1) > (own.as_given or {}).get("score", lasting)
            return {"score": lasting, "margin": True, "which": "supports" if better else "given"}
        return {"score": counted(own) or 0, "margin": False, "which": "re_tuned"}

    def beats_given(self, a: Any, score: float | None, total: float | None) -> bool:
        """Whether a version of `a` with this Boss DPS and this damage with all its totems up beats the user's own build on
        both."""
        theirs = self.score_to_beat(a)
        if theirs is None or not score:
            return False
        beat = self.totems if self._original(a) else self.totems_to_beat()
        return (beats(score, theirs["score"]) if theirs["margin"] else score > theirs["score"]) and not loses_with_totems(
            total, (beat or {}).get("totems_total"))

    def settle_totems(self, a: Attempt) -> None:
        """Put the version of a build that goes first in front (put_first), by this run's number to beat."""
        if a.other_totems and not a.broken and not (self._original(a) and (a.kept_own or a.as_given)):  # (server chose theirs)
            judged, score = a.made_for, a.score
            put_first(a, lambda score, total: self.beats_given(a, score, total))
            if a.made_for != judged and a.round and a.verdict:  # (its verdict was about the other version)
                said, mark, _ = a.verdict.partition(_JUDGED_AS)
                which = f"its version for {judged} totems" if judged else "its version for one totem"
                a.verdict = said if mark else f"{said}{_JUDGED_AS}{which}, {_fmt(score)})"

    def _settle_all(self) -> None:
        for c in sorted(self.concepts, key=lambda c: not c.baseline):  # (the original first: the others must beat it)
            for a in c.attempts:
                self.settle_totems(a)

    def order(self, a: Attempt) -> tuple[bool, bool, float]:
        """How this run ranks a build: whether it may be the answer, whether it's ranked by a number with its mana
        paid for, and that number. Beside the user's own build (improve, kept as they gave it) whose mana doesn't
        last, the optimizer's rule for its own versions holds: one that pays for its mana may cost at most
        MANA_LOSS_LIMIT of their damage; otherwise a build counts by its most damaging version, if that's the one it's
        shown as (one shown as the version that lasts counts by that one alone), which must beat theirs, by more than WORTH_CHANGING when it's the user's own and not a re-tuned one (as the lasting one must
        beat the best version of theirs that lasts)."""
        if self.loses_with_totems(a):
            return (False, *_rank(a))
        if self._behind(a):
            return (True, False, a.score)
        base = self.baseline()
        own = base.best if base is not None and base.status != DROPPED else None
        if own is None or own is a or not (own.kept_own or own.as_given) or own.score <= 0 or counted(own) is not None:
            return (True, *_rank(a))
        lasting, strongest = by_mana(a)
        if not a.unverified:
            strongest = lasting
        if not beats(lasting, (own.kept_own or own.as_given).get("lasting")):
            lasting = None
        if lasting and round(1 - lasting / own.score, 3) <= MANA_LOSS_LIMIT:  # (rounded as the optimizer does)
            return (True, True, lasting)
        if beats(strongest, own.score) if own.kept_own else (strongest or 0) > own.score:
            return (True, False, strongest)
        return (False, *_rank(a))

    def theirs(self, yours: str = "your own") -> str:
        """What the build the run started from is called: in refine-meta it's a popular one, not the user's."""
        return "the original" if self.request.get("mode") == "refine-meta" else yours

    def ratio(self, a: Attempt, to: Attempt) -> tuple[float | None, str]:
        """a's score as a share of to's, and what that compares when it isn't the two scores shown: with the mana of
        both paid for when this run ranks both that way."""
        if self.order(a)[1] and self.order(to)[1]:
            return ratio(a, to), ratio_note(a, to)
        return (a.score / to.score if to.score > 0 else None), ""

    def may_replace_own(self, a: Attempt) -> bool:
        """Whether a build may be the answer over the user's own (see order): when a version of theirs lasts, another
        that lasts must be over WORTH_CHANGING stronger. Two builds made here need no such margin."""
        base, floor = self.baseline(), self.own_lasting()
        if self.loses_with_totems(a):
            return False
        if floor and a is not base.best and counted(base.best) is not None and counted(a) is not None:
            return beats(counted(a), floor) or self.over_lasting(a)
        return self.over_lasting(a) or self.order(a)[0]

    def loses_with_totems(self, a: Attempt) -> bool:
        """Whether a build deals too little with all its totems up to go before the user's own, which keeps up several
        (improve, refine-meta). Boss DPS is one totem's, so a build that hits harder but keeps up fewer could be a step down. One
        number to beat (totems_to_beat): builds made here aren't compared with each other this way. (A build that keeps up several
        has mana that lasts, so the rules for mana that may not never meet this one.)"""
        beat = self.totems_to_beat()
        if beat is None or a.broken or self._original(a):
            return False
        return loses_with_totems(totems_total(a), beat["totems_total"])

    def totem_rivals(self, answer: tuple[Concept, Attempt]) -> list[tuple[Concept, Attempt]]:
        """Each concept's strongest build that deals more than the answer with one totem and isn't put before the user's
        own for loses_with_totems: shown beside the answer, with that reason."""
        rows = []
        for c in self.concepts:
            held = [a for a in c.attempts if self.loses_with_totems(a) and rank_score(a) > rank_score(answer[1])]
            if held and not c.alternative and c.status != DROPPED:
                rows.append((c, max(held, key=rank_score)))
        return sorted(rows, key=lambda r: -rank_score(r[1]))

    def _own_short(self) -> tuple[Attempt, float] | None:
        """(this run's original, theirs at its most damaging) when the mana of the build the user pasted doesn't last
        (improve): then one 30% rule holds for the whole run (over_lasting). When theirs lasts, a stronger build whose
        mana may not is only shown beside it."""
        base = self.baseline()
        own = base.best if base is not None and base.status != DROPPED else None
        if own is None or not (own.kept_own or own.as_given) or own.score <= 0:
            return None
        given = own.as_given or {"score": own.score, "unverified": own.unverified}
        if not given.get("unverified") or other_reason(given["unverified"]):
            return None
        return own, given.get("most") or given["score"]

    def best_lasting(self) -> tuple[float, Concept | None, Attempt | None] | None:
        """The run's strongest number with mana that lasts, where over_lasting may apply, and whose it is: (it, None,
        None) for the user's own build with other supports. Another counts from over WORTH_CHANGING above theirs, but for
        a re-tuned one. Every round counts, not each concept's best, which this decides (place)."""
        short, floor = self._own_short(), self.own_lasting()
        if short is None:
            return None
        own, found = short[0], (floor, None, None) if floor else None
        other = (own.sustain_fix or {}).get("other_version") or {}
        paid = [(counted(own), self.baseline(), own)] + ([(other.get("score"), self.baseline(), own)] if (
            own.kept_own and other.get("sustains") and not other.get("unverified")) else [])
        paid += [(counted(a), c, a) for c in self.concepts if not (c.baseline or c.alternative or c.status == DROPPED)
                 for a in c.attempts if not a.broken and beats(counted(a), floor)]
        for x in paid:
            if x[0] and (found is None or round(x[0], 1) > round(found[0], 1)):
                found = x
        return found

    def _passes(self, a: Attempt, lasting: float | None) -> bool:
        """Whether a build whose mana may not last goes before one that lasts and deals this much: that one costs over
        MANA_LOSS_LIMIT of its damage, and it beats the user's own build at its most damaging too."""
        short, most = self._own_short(), by_mana(a)[1]
        if short is None or not lasting or not a.unverified or a.broken or not most:
            return False
        own, theirs = short
        return round(1 - lasting / most, 3) > MANA_LOSS_LIMIT and (
            a is own or beats(most, theirs) and (bool(own.kept_own) or not own.unverified or most > own.score))

    def over_lasting(self, a: Attempt) -> bool:
        """Whether a build whose mana may not last goes before every build of the run whose mana does (improve, when
        the pasted build's own doesn't): the optimizer's rule for its own versions, for the whole run. The strongest of
        those that last is then shown beside it."""
        best = self.best_lasting()
        return best is not None and self._passes(a, max(best[0], counted(a) or 0))

    def _behind(self, a: Attempt) -> bool:
        """over_lasting, when the build that lasts isn't a's own version: a counts by its own number then."""
        best = self.best_lasting()
        return self.over_lasting(a) and best[2] is not a and round(best[0], 1) > round(counted(a) or 0, 1)

    def may_lead(self, a: Attempt) -> bool:
        """Whether no build here whose mana may not last goes before this one, whose mana lasts. One ranked only by a
        version of its own that lasts may not, where over_lasting decides."""
        paid = counted(a)
        if paid is not None and a.unverified and self._own_short() is not None:
            return self.over_lasting(a)
        return paid is None or not any(self._passes(b, paid) for c in self.concepts
                                       if not c.alternative and c.status != DROPPED for b in c.attempts if b is not a)

    def place(self, a: Attempt) -> tuple[int, bool, bool, float]:
        """order, with the builds that may go first ahead of the others: over_lasting, then those whose mana lasts."""
        short = self._own_short()
        if short is None:
            return (0, *self.order(a))
        if self.over_lasting(a):
            return (2, True, False, a.score)
        lasts = counted(a) is not None and (a is short[0] or beats(counted(a), self.own_lasting()))
        return (int(lasts), *self.order(a))

    def own_lasting(self) -> float | None:
        """The best version of the user's own build whose mana lasts (improve), leading or beside the original."""
        base = self.baseline()
        own = base.best if base is not None and base.status != DROPPED else None
        if own is None or not (own.kept_own or own.as_given):
            return None
        given = own.kept_own or own.as_given
        # (runs saved before "lasting" was: re_tuned_fix says the version beside a re-tuned build is theirs, and it's the
        # one that lasts when the re-tuned one may not)
        theirs = own.kept_own or ("lasting" not in given and own.unverified and "re_tuned_fix" in (own.sustain_fix or {}))
        return given.get("lasting") or (counted(own) if theirs else None)

    def leader(self) -> Concept | None:
        """The concept that leads the run among those that can be tuned (a refine-meta original can't be)."""
        best: tuple[Concept, Attempt] | None = None
        for c in self.concepts:
            a = self.best_of(c)
            if c.status == DROPPED or c.alternative or c.baseline or a is None or a.score <= 0:
                continue
            if best is None or self.place(a) > self.place(best[1]):
                best = (c, a)
        return best[0] if best else None

    def unverified_rivals(self, answer: tuple[Concept, Attempt] | None = None) -> list[tuple[Concept, Attempt]]:
        """Unverified builds that score above the answer (default: the best build): shown beside it, never
        instead of it."""
        best = answer or self.best()
        if best is None or not self.order(best[1])[1]:
            return []
        rows = [(c, a) for c in self.concepts
                if c is not best[0] and not c.alternative and c.status != DROPPED
                and (a := self.best_of(c)) is not None and a.unverified and a.score > best[1].score
                and not self.loses_with_totems(a)]  # (those are totem_rivals)
        return sorted(rows, key=lambda r: -r[1].score)

    # -- step 1: first pass ---------------------------------------------------

    def check_current_scores(self) -> None:
        """A run from before per-second scoring would compare new numbers with damage-per-use ones."""
        if self.score_version < SCORE_VERSION:
            raise RunError("this run started before Exalt Engine's current scoring (skills Path of Building shows "
                           "per use made per second, Worldcutter at one stage, a mana cost it may not sustain "
                           "makes a number unverified, what a totem does and costs, runes filled "
                           "by one rule, rare weapons and armour at 20% quality, an imported build's uniques at their own rolls and with their own lines), so its numbers can't be compared with new ones; start a new run")

    def check_can_add(self) -> None:
        self.check_current_scores()
        if self.phase != FIRST_PASS:
            raise RunError("the first pass is closed; tune the kept concepts with tune_concept instead")
        if len(self.concepts) >= MAX_CONCEPTS:
            raise RunError(f"a run has at most {MAX_CONCEPTS} concepts; call close_first_pass next")

    def check_can_add_alternative(self) -> None:
        if sum(c.alternative for c in self.concepts) >= MAX_ALTERNATIVES:
            raise RunError(f"a run has at most {MAX_ALTERNATIVES} concepts that use the requested skill only for "
                           "clearing; make this one score the requested skill")

    def check_can_add_baseline(self) -> None:
        if any(c.baseline for c in self.concepts):
            raise RunError("this run already has its original (baseline) concept; add variations of it")

    def baseline(self) -> Concept | None:
        return next((c for c in self.concepts if c.baseline), None)

    def add_concept(self, name: str, idea: str, skills: dict[str, str | None], attempt: Attempt,
                    alternative: bool = False, baseline: bool = False) -> dict[str, Any]:
        self.check_can_add()
        if alternative and baseline:
            raise RunError("the original build can't be an alternative")
        if alternative:
            self.check_can_add_alternative()
        if baseline:
            self.check_can_add_baseline()
        concept = Concept(id=f"c{len(self.concepts) + 1}", name=name, idea=idea, skills=skills,
                          alternative=alternative, baseline=baseline,
                          setup_errors=[{"round": 0, "reason": r} for r in self.pending_errors]
                          if f"add:{_key(name)}" in self.tries else [])
        self._clear_pending()
        _guard(attempt)
        attempt.round = 0
        concept.attempts.append(attempt)
        attempt.engine_version = __version__
        self.concepts.append(concept)
        self._settle_all()  # (theirs can come after a variation of it, and raise the number to beat)
        self.calls += 1
        if attempt.broken:
            concept.status = DROPPED
            tried = len(concept.setup_errors) + 1
            concept.reason = (f"dropped: setup error ({attempt.broken})" if tried < MAX_TRIES else
                              f"dropped: setup error, still after {tried} tries ({attempt.broken})")
            attempt.verdict = concept.reason
        elif baseline:
            concept.status = SCORED
            attempt.verdict = ("scored as the original (the baseline the variations are measured against); it "
                               "isn't tuned, and stays the answer unless a variation beats it" + (
                                   f" by over {WORTH_CHANGING:.0%}" if attempt.kept_own else ""))
        elif alternative:
            concept.status = SCORED
            attempt.verdict = ("scored as an alternative (the requested skill only clears); it isn't tuned and "
                               f"can't be the answer, but it is offered if it does {OFFER_ABOVE:g}x the answer's damage")
        else:
            concept.status = SCORED
            attempt.verdict = "scored; waiting for the first pass to close"
        self._log(f"{concept.id} {name}: first pass {_fmt(attempt.score)} ({attempt.verdict})")
        left = MAX_CONCEPTS - len(self.concepts)
        nxt = (
            f"Add another concept ({left} more allowed) or call close_first_pass."
            if left
            else "That's the maximum; call close_first_pass."
        )
        return {"concept_id": concept.id, "verdict": attempt.verdict, "score": attempt.score,
                "standings": self.standings(), "next": nxt}

    def refuse_new(self, name: str, reason: str) -> int:
        """A new concept's build was refused (a setup mistake): nothing is recorded. Returns the tries
        left; 0 means this was the last free one, and the caller records the concept as dropped.
        Tries count per concept name: moving on to another concept starts its count afresh."""
        self.check_can_add()
        key = f"add:{_key(name)}"
        if key not in self.tries:
            self._clear_pending()
        n = self.tries.get(key, 0) + 1
        if n >= MAX_TRIES:
            return 0
        self.tries[key] = n
        self.pending_errors.append(reason)
        self._log(f"new concept refused ({n} of {MAX_TRIES} tries): {reason}")
        return MAX_TRIES - n

    def refuse_round(self, concept_id: str, reason: str) -> dict[str, Any]:
        """A tuning round's build was refused (a setup mistake): no round is charged. The third refusal
        in a row stops the concept (its best so far still counts)."""
        c = self.check_can_tune(concept_id)
        n = self.tries.get(c.id, 0) + 1
        c.setup_errors.append({"round": c.rounds_used + 1, "reason": reason})
        self._log(f"{c.id} round {c.rounds_used + 1} refused ({n} of {MAX_TRIES} tries): {reason}")
        if n < MAX_TRIES:
            self.tries[c.id] = n
            return {"concept_id": c.id, "refused": reason, "tries_left": MAX_TRIES - n, "budget_left": self.budget_left}
        self.tries.pop(c.id, None)
        c.status = COLLAPSED
        c.reason = (f"stop: {MAX_TRIES} tries in a row couldn't be used ({reason}); no round was charged and its "
                    "best so far still counts")
        promoted = self._promote_reserve()
        self._maybe_finish()
        out = {"concept_id": c.id, "refused": reason, "tries_left": 0, "verdict": c.reason,
               "budget_left": self.budget_left, "phase": self.phase, "next": self._next_hint()}
        if promoted:
            out["promoted"] = f"{promoted.id} ({promoted.name}) moved from reserve to tuning"
        if c.status == KEPT:  # it leads untuned and was given the unused rounds
            out["verdict"] = c.reason
        return out

    def _clear_pending(self) -> None:
        self.pending_errors = []
        self.tries = {k: v for k, v in self.tries.items() if not k.startswith("add:")}

    def working(self) -> list[Concept]:
        """First-pass concepts still in play with a working build (the original counts; alternatives don't)."""
        return [c for c in self.concepts if c.status == SCORED and c.first_score > 0 and not c.alternative]

    def close_first_pass(self) -> dict[str, Any]:
        self.check_current_scores()
        if self.phase != FIRST_PASS:
            raise RunError("the first pass is already closed")
        if not self.concepts:
            raise RunError("add at least one concept with add_concept first")
        if all(c.alternative or c.baseline for c in self.concepts):
            if any(c.baseline for c in self.concepts):
                raise RunError("add at least one variation of the original build first")
            raise RunError("every concept so far uses the requested skill only for clearing; add at least one "
                           "that scores it (as the main skill) first")
        working = len(self.working())
        if working < MIN_WORKING and not self.top_up_offered and len(self.concepts) < MAX_CONCEPTS:
            self.top_up_offered = True
            self._log(f"top-up offered: {working} working concepts")
            left = MAX_CONCEPTS - len(self.concepts)
            done = ("No concept" if not working else f"Only {working} concept{'s' if working != 1 else ''}")
            return {"phase": self.phase, "closed": False, "working_concepts": working, "standings": self.standings(),
                    "next": (f"{done} produced a playable build. Add up to {left} more (different ideas) with "
                             "add_concept, or call close_first_pass again to go on with these; the run is then "
                             "marked thin.")}
        self._clear_pending()
        self.working_concepts = working
        for c in self.concepts:
            if c.alternative and c.status == SCORED:
                c.status = ALTERNATIVE
                c.reason = "alternative: scored once, offered in the report if it clearly beats the answer"
                c.attempts[0].verdict = c.reason
            elif c.baseline and c.status == SCORED:
                c.status = BASELINE
                how = own_words(c.attempts[0]) or "re-tuned like-for-like"
                c.reason = f"the original: scored once ({how}), not tuned; the yardstick for the variations"
                c.attempts[0].verdict = c.reason
        base = self.baseline()
        scored = [c for c in self.concepts if c.status == SCORED]
        if not scored:
            self.phase = FINISHED
            self._log("first pass closed: no concept works; run finished without a result")
            alts = any(c.status == ALTERNATIVE for c in self.concepts)
            return {"phase": self.phase, "standings": self.standings(),
                    "next": "No concept worked. Start a new run with different ideas"
                            + (" (tuning_report lists the alternatives that did)." if alts else ".")}
        # the bar is the best fully counted first pass: an unverified number (e.g. a skill whose charge cost
        # isn't counted) mustn't push honest concepts under it
        yard = {c.id: c.attempts[0] for c in scored}
        # (variations follow the engine's gear rules, so an original kept with its own gear is measured by its
        # re-tuned copy here: its better gear mustn't end the run before anything is tuned)
        yard_base = _re_tuned(base.attempts[0]) if base and base.status == BASELINE else None
        if yard_base is not None:
            yard[base.id] = yard_base
        bar = [i for i, a in yard.items() if counted(a) is not None]
        # (nor must one that can't go before the user's own with all totems counted, unless there is nothing else)
        held_back = {i for i, a in yard.items() if self.loses_with_totems(a)}
        bar = [i for i in bar if i not in held_back] or bar
        first = {i: rank_score(a) for i, a in yard.items()}
        top = max(first[i] for i in (bar or yard))
        whose = ("your own build's re-tuned" if base and yard_base and yard_base is not base.attempts[0] and top == first[base.id]
                 else "the best concept's")
        leaders = {c.skills.get("boss") for c in self.concepts if first.get(c.id) == top}
        survivors, understated, unpaid = [], [], []
        for c in scored:
            if (first[c.id] < DROP_BELOW * top and understated_lines(c.attempts[0])
                    and c.skills.get("boss") not in leaders):
                # its number leaves out part of its own skill's damage, so half the leader's isn't a fair bar
                understated.append(c)
            elif first[c.id] < DROP_BELOW * top <= c.first_score:
                # strong, but not with its mana paid for: that's Path of Building's word, which leaves some mana out
                unpaid.append(c)
            elif first[c.id] < DROP_BELOW * top:
                c.status = DROPPED
                c.reason = (f"dropped: first pass {_fmt(first[c.id])} is under half of {whose} "
                            f"{_fmt(top)} ({first[c.id] / top:.0%})")
                c.attempts[0].verdict = c.reason
            else:
                survivors.append(c)
        survivors.sort(key=lambda c: (c.id in held_back, -first[c.id], self.concepts.index(c)))
        # the best fully counted concept always gets a kept slot: unverified numbers (a skill whose cost isn't
        # counted) mustn't take every slot and use up the rounds, though they may still be tuned into counted ones
        sure = next((c for c in survivors if counted(c.attempts[0]) is not None), None)
        if sure is not None:
            survivors.remove(sure)
            survivors.insert(0, sure)
        for i, c in enumerate(survivors):
            if i < KEEP:
                c.status, c.reason = KEPT, "kept for tuning"
            else:
                c.status, c.reason = RESERVE, "in reserve (replaces a kept concept that collapses)"
            c.attempts[0].verdict = c.reason
        for c in sorted(understated, key=lambda c: (-first[c.id], self.concepts.index(c))):
            c.status = RESERVE
            c.reason = (f"in reserve, not dropped: first pass {_fmt(first[c.id])} is under half of {whose} "
                        f"{_fmt(top)} ({first[c.id] / top:.0%}), but Path of Building doesn't count part of its main "
                        "skill's own damage, so it's likely understated")
            c.attempts[0].verdict = c.reason
        for c in sorted(unpaid, key=lambda c: (-first[c.id], self.concepts.index(c))):
            c.status = RESERVE
            c.reason = (f"in reserve, not dropped: first pass {_fmt(c.first_score)}, but {_fmt(first[c.id])} with its "
                        f"mana paid for, under half of {whose} {_fmt(top)} ({first[c.id] / top:.0%})")
            c.attempts[0].verdict = c.reason
        self.phase = TUNING
        self.thin = working < MIN_WORKING
        self._log("first pass closed: " + "; ".join(f"{c.id} {c.status}" for c in self.concepts)
                  + ("; thin run" if self.thin else ""))
        self._maybe_finish()
        return {"phase": self.phase, "budget_left": self.budget_left, "standings": self.standings(),
                "next": self._next_hint()}

    # -- step 3: tuning rounds ------------------------------------------------

    def check_can_tune(self, concept_id: str) -> Concept:
        """Raise before any expensive work if this round isn't allowed."""
        self.check_current_scores()
        if self.phase == FIRST_PASS:
            raise RunError("close the first pass (close_first_pass) before tuning")
        if self.phase == FINISHED:
            raise RunError("this run is finished; use tuning_report for the result")
        c = self.concept(concept_id)
        if c.status != KEPT:
            raise RunError(f"{c.id} ({c.name}) is not being tuned: {c.reason or c.status}")
        if self.budget_left <= 0:  # defensive: the run finishes when the budget is gone
            raise RunError("the run's round budget is used up")
        return c

    def record_round(self, concept_id: str, attempt: Attempt) -> dict[str, Any]:
        c = self.check_can_tune(concept_id)
        _guard(attempt)
        self.settle_totems(attempt)
        before = self._best_round(c)
        order, order_before = self.place(attempt)[1:], self.place(before)[1:] if before else None
        over, over_before = self.over_lasting(attempt), bool(before) and self.over_lasting(before)
        best_before = order_before[2] if order_before else 0.0
        self.tries.pop(c.id, None)
        c.rounds_used += 1
        self.budget_left -= 1
        self.calls += 1
        attempt.round = c.rounds_used
        c.attempts.append(attempt)
        attempt.engine_version = __version__
        now_best = self._best_round(c) is attempt
        if now_best and order_before and (order[:2] != order_before[:2] or over != over_before):
            # its first fully counted build, or its first that may replace the user's own (or go before every
            # build whose mana lasts): progress, whatever the number
            best_before = 0.0
        promoted = None
        gain = None

        if attempt.broken:
            c.broken_streak += 1
            c.flat_streak += 1  # a broken round didn't improve it either
            if c.broken_streak >= COLLAPSE_AFTER:
                verdict = (f"dropped: collapsed after {c.broken_streak} broken rounds in a row ({attempt.broken}); "
                           "its earlier best build still counts")
                c.status, c.reason = COLLAPSED, verdict
                promoted = self._promote_reserve()
            elif c.rounds_used >= ROUNDS_PER_CONCEPT:
                verdict = (f"stop: rounds used ({ROUNDS_PER_CONCEPT} of {ROUNDS_PER_CONCEPT}; this round broke the "
                           f"build: {attempt.broken}; best so far unchanged)")
                c.status, c.reason = STOPPED, verdict
            else:
                verdict = f"keep going: this round broke the build ({attempt.broken}); best so far unchanged"
        else:
            c.broken_streak = 0
            gain = (order[2] - best_before) / best_before if best_before > 0 else None
            too_weak = bool(order_before) and order_before[0] and not order[0]
            unverified_now = bool(order_before) and not now_best and not too_weak and not order[1] and (
                order_before[1] or (over_before and not over))
            if unverified_now or too_weak:
                # a bigger number that isn't fully counted is no gain over a fully counted build, nor is one of a
                # build that can't be the answer
                gain = min(gain, 0.0) if gain is not None else None
            flat = gain is not None and gain < MIN_GAIN
            c.flat_streak = c.flat_streak + 1 if flat else 0
            leads = self.leader() is c
            why = (f"this round's build doesn't deal over {WORTH_CHANGING:.0%} more than {self.theirs()} with all the totems each can keep up, so it doesn't "
                   f"count against the best so far {_fmt(best_before)}"
                   if too_weak and self.loses_with_totems(attempt) else
                   "this round's build can't replace your own build (its mana lasts, but for over "
                   f"{MANA_LOSS_LIMIT:.0%} less damage or without beating your version that lasts by over {WORTH_CHANGING:.0%}, or its "
                   "mana may not last and it isn't enough stronger), so it doesn't "
                   f"count against the best so far {_fmt(best_before)}"
                   if too_weak and not other_reason(attempt.unverified) else
                   f"this round's build is unverified ({attempt.unverified}), so it doesn't count against the "
                   f"{'fully counted ' if order_before[1] else ''}best so far {_fmt(best_before)}"
                   if unverified_now or too_weak else
                   f"gain under {MIN_GAIN:.0%} ({_pct(gain)} vs best so far {_fmt(best_before)})")
            unchanged = "; best so far unchanged" if unverified_now or too_weak or (gain is not None and gain <= 0) else ""
            if (flat and leads and c.flat_streak < FLAT_ROUNDS_TO_STOP and c.rounds_used < ROUNDS_PER_CONCEPT
                    and self.budget_left > 0):
                # one direction that didn't pay off shouldn't end the run's best concept untried
                verdict = (f"keep going: {why}{unchanged}. It leads the run, so it gets one more try: change "
                           "direction (other supports, another way to scale, other ascendancy nodes or passives), "
                           "not a small tweak of this round")
            elif flat:
                verdict = f"stop: {why}{unchanged}"
                if leads and c.flat_streak >= FLAT_ROUNDS_TO_STOP:
                    verdict += f" ({c.flat_streak} rounds in a row without a real gain)"
                elif leads and c.rounds_used >= ROUNDS_PER_CONCEPT:
                    verdict += f"; its {ROUNDS_PER_CONCEPT} rounds are used"
                c.status, c.reason = STOPPED, verdict
            elif c.rounds_used >= ROUNDS_PER_CONCEPT:
                verdict = f"stop: rounds used ({ROUNDS_PER_CONCEPT} of {ROUNDS_PER_CONCEPT}, last gain {_pct(gain)})"
                c.status, c.reason = STOPPED, verdict
            else:
                verdict = f"keep going ({_pct(gain)} vs best so far)" if gain is not None else "keep going"
        if c.status == KEPT and self.budget_left <= 0:
            verdict = verdict.replace("keep going", "stop: run budget used", 1)
            c.status, c.reason = STOPPED, verdict
        if self.totems and before and not attempt.broken and before.totem and attempt.totem and (was := totems_total(before)) and (now := totems_total(attempt)):
            verdict += f"; with all the totems each can keep up: {_pct(now / was - 1)}"
        attempt.verdict = verdict
        self._log(f"{c.id} round {attempt.round}: {_fmt(attempt.score)} -> {verdict}")
        self._maybe_finish()
        best = self._best_round(c)
        out = {"concept_id": c.id, "round": attempt.round, "score": attempt.score, "gain": gain,
               "best_so_far": best.score if best else 0.0, "verdict": verdict,
               "budget_left": self.budget_left, "phase": self.phase, "next": self._next_hint()}
        if promoted:
            out["promoted"] = f"{promoted.id} ({promoted.name}) moved from reserve to tuning"
        return out

    def drop_concept(self, concept_id: str, reason: str) -> dict[str, Any]:
        """Drop a concept (any status but dropped, even after the run finished): it can't be the answer."""
        c = self.concept(concept_id)
        if c.status == DROPPED:
            raise RunError(f"{c.id} is already dropped")
        was_kept = c.status == KEPT
        c.status = DROPPED
        c.reason = f"dropped: {reason.strip() or 'dropped by the AI'}"
        self._log(f"{c.id} {c.reason}")
        if c.baseline:
            self._settle_all()
        promoted = self._promote_reserve() if was_kept and self.phase == TUNING else None
        self._maybe_finish()
        out = {"concept_id": c.id, "status": c.status, "phase": self.phase, "next": self._next_hint()}
        if promoted:
            out["promoted"] = f"{promoted.id} ({promoted.name}) moved from reserve to tuning"
        return out

    # -- step 4: results ------------------------------------------------------

    def alternatives(self) -> list[dict[str, Any]]:
        """Alternatives (the requested skill only clears), best first, each saying whether it is offered:
        at least OFFER_ABOVE x the answer's score, or any working one when there is no answer."""
        best = self.best()
        skill = self.request.get("skill") or "the requested skill"
        rows = []
        for c in self.concepts:
            a = c.best
            if not c.alternative or c.status == DROPPED or a is None:
                continue
            times, note = self.ratio(a, best[1]) if best else (None, "")
            # an alternative's clear skill is the requested one: use the run's spelling of it
            pairing = f"{skill} for clearing with {c.skills.get('boss')} for bosses"
            row = {"concept_id": c.id, "concept": c.name, "skills": c.skills, "score": a.score,
                   "vs_result": _times(times) if times is not None else None,
                   # an unverified number is offered only when there's no answer to compare
                   "offered": times is None or (times >= OFFER_ABOVE and self.order(a)[1] and not self.loses_with_totems(a)),
                   **({"unverified": a.unverified} if a.unverified else {})}
            if times is None:
                row["offer"] = f"{pairing}: no build that scores {skill} worked; this one does {_fmt(a.score)}"
            elif row["offered"]:
                row["offer"] = (f"{pairing}: {_times(times)} the boss damage of the best {skill} build"
                                f"{note}")
            elif not self.order(a)[1]:
                row["note"] = f"not offered: its number is unverified ({unverified_reason(a.unverified)})"
            elif times >= OFFER_ABOVE:
                row["note"] = (f"not offered: it doesn't deal over {WORTH_CHANGING:.0%} more than {self.theirs('your own build')} with all "
                               "the totems each can keep up")
            else:
                row["note"] = f"not offered: under {OFFER_ABOVE:g}x the answer"
            rows.append(row)
        return sorted(rows, key=lambda r: -r["score"])

    def standings(self) -> list[dict[str, Any]]:
        rows = []
        for c in self.concepts:
            best = self.best_of(c)
            rows.append({
                "concept_id": c.id, "name": c.name, "status": c.status, "reason": c.reason,
                "skills": c.skills, **({"alternative": True} if c.alternative else {}),
                **({"baseline": True} if c.baseline else {}),
                "first_pass": c.first_score, "best_so_far": best.score if best else 0.0,
                **({"unverified": best.unverified} if best and best.unverified else {}),
                "rounds_used": c.rounds_used,
                "rounds": [{"round": a.round, "score": a.score, "verdict": a.verdict,
                            **({"broken": a.broken} if a.broken else {})} for a in c.attempts],
                **({"setup_errors": c.setup_errors} if c.setup_errors else {}),
            })
        return rows

    def _promote_reserve(self) -> Concept | None:
        if self.budget_left <= 0:
            return None
        reserves = [c for c in self.concepts if c.status == RESERVE]
        if not reserves:
            return None
        pick = max(reserves, key=lambda c: (*self.place(c.attempts[0]), -self.concepts.index(c)))
        pick.status, pick.reason = KEPT, "kept for tuning (promoted from reserve)"
        self._log(f"{pick.id} promoted from reserve")
        return pick

    def _maybe_finish(self) -> None:
        if self.phase == TUNING and self.budget_left <= 0:
            for c in self.active():
                c.status, c.reason = STOPPED, "stop: run budget used"
        if self.phase == TUNING and not self.active():
            self._reopen_untuned_leader()
        if self.phase == TUNING and not self.active():
            self.phase = FINISHED
            self._log("run finished")

    def _reopen_untuned_leader(self) -> None:
        """The run would end with rounds left while its leader was never tuned: the rounds go to it (once)."""
        best = self.best()
        if best is None or self.budget_left <= 0:
            return
        c = best[0]
        # A leader stopped by its refused tries gets this one more go (once): a winner shouldn't end untuned
        # while rounds are left (a counted reserve can lead when the kept ones' numbers are unverified).
        if c.rounds_used or c.reopened or c.baseline or c.alternative or c.status not in (STOPPED, RESERVE, COLLAPSED):
            return
        c.status, c.reopened = KEPT, True
        n = min(self.budget_left, ROUNDS_PER_CONCEPT)
        c.reason = (f"kept for tuning: it leads the run but was never tuned, so it gets {n} of the run's unused "
                    f"round{'s' if n != 1 else ''}")
        self._log(f"{c.id} reopened: leads untuned")

    def _next_hint(self) -> str:
        if self.phase == FINISHED:
            return "The run is finished: call tuning_report and present the result."
        if self.phase == FIRST_PASS:
            return "Add concepts or call close_first_pass."
        names = ", ".join(f"{c.id} ({c.name})" for c in self.active())
        return f"Tune a kept concept with tune_concept: {names}. Rounds left in this run: {self.budget_left}."

    def _log(self, line: str) -> None:
        self.log.append(line)

    # -- persistence ----------------------------------------------------------

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "Run":
        concepts = []
        for c in data.get("concepts") or []:
            attempts = [Attempt(**a) for a in c.get("attempts") or []]
            concepts.append(Concept(**{**c, "attempts": attempts}))
        run = cls(**{**data, "concepts": concepts})
        run.validate()
        return run

    def validate(self) -> None:
        """Refuse a run file whose bookkeeping doesn't add up (edited or damaged on disk)."""
        def bad(why: str) -> RunError:
            return RunError(f"run {self.id} is inconsistent ({why}); start a new run")

        if self.phase not in (FIRST_PASS, TUNING, FINISHED):
            raise bad("unknown phase")
        if not isinstance(self.budget_left, int) or not isinstance(self.calls, int):
            raise bad("counters are not numbers")
        if self.starter_build is not None and not isinstance(self.starter_build, dict):
            raise bad("starter build")
        if (not isinstance(self.tries, dict) or not all(isinstance(k, str) and isinstance(v, int) for k, v in self.tries.items())
                or not isinstance(self.pending_errors, list) or not all(isinstance(r, str) for r in self.pending_errors)
                or not isinstance(self.thin, bool) or not isinstance(self.top_up_offered, bool)
                or not isinstance(self.working_concepts, int) or not isinstance(self.score_version, int)):
            raise bad("try counters")
        if len(self.concepts) > MAX_CONCEPTS:
            raise bad("too many concepts")
        used = 0
        for i, c in enumerate(self.concepts):
            if c.id != f"c{i + 1}" or c.status not in _STATUSES or not isinstance(c.alternative, bool):
                raise bad(f"concept {c.id!r}")
            if (c.status == ALTERNATIVE) != (c.alternative and c.status != SCORED and c.status != DROPPED):
                raise bad(f"{c.id} alternative status")
            if c.alternative and c.rounds_used:
                raise bad(f"{c.id} alternatives are not tuned")
            if not isinstance(c.baseline, bool) or (c.baseline and (c.alternative or c.rounds_used)):
                raise bad(f"{c.id} baseline")
            if (c.status == BASELINE) != (c.baseline and c.status not in (SCORED, DROPPED)):
                raise bad(f"{c.id} baseline status")
            if not isinstance(c.rounds_used, int) or not 0 <= c.rounds_used <= ROUNDS_PER_CONCEPT:
                raise bad(f"{c.id} rounds")
            for streak in (c.broken_streak, c.flat_streak):
                if not isinstance(streak, int) or isinstance(streak, bool) or not 0 <= streak <= c.rounds_used:
                    raise bad(f"{c.id} round counts")
            if not c.attempts or [a.round for a in c.attempts] != list(range(c.rounds_used + 1)):
                raise bad(f"{c.id} attempts")
            for a in c.attempts:
                if (isinstance(a.score, bool) or not isinstance(a.score, (int, float))
                        or not math.isfinite(a.score) or a.score < 0):
                    raise bad(f"{c.id} score")
            if self.phase == FIRST_PASS and c.status not in (SCORED, DROPPED):
                raise bad(f"{c.id} status in the first pass")
            used += c.rounds_used
        if sum(c.alternative for c in self.concepts) > MAX_ALTERNATIVES:
            raise bad("too many alternatives")
        if sum(c.baseline for c in self.concepts) > 1:
            raise bad("more than one baseline")
        kept = sum(c.status == KEPT for c in self.concepts)
        if kept > KEEP or (self.phase == FINISHED and kept):
            raise bad("kept concepts")
        if self.budget_left != ROUND_BUDGET - used:
            raise bad("round budget")
        if self.calls != len(self.concepts) + used:
            raise bad("call count")


def _key(name: str) -> str:
    return " ".join(str(name).split()).lower()


def _guard(attempt: Attempt) -> None:
    """A build that scores nothing doesn't work, whatever else is said about it."""
    if not attempt.broken and not attempt.score > 0:
        attempt.broken = "it scores no damage"
    if attempt.broken:
        attempt.score = 0.0


# The main skill's own lines Path of Building doesn't count that would add damage ("150% more damage per
# stage"): its number is likely understated. A line that lowers damage, or hurts the user, doesn't count.
_MORE_DAMAGE = re.compile(r"\b(more|increased|additional)\b.*\bdamage\b|\bdamage\b.*\bper\b", re.I)
# The most damage paying for a build's mana may cost before the stronger version is the answer: the optimizer's
# own limit (lua/optimizer.lua SUSTAIN_MAX_LOSS; a test keeps the two the same).
MANA_LOSS_LIMIT = 0.3
# How much stronger than the best version of the user's own build another one must be to go before it (improve): less
# isn't worth new gear, passives and supports. The same as for their supports (lua/optimizer.lua SWAP_WORTH; tested).
WORTH_CHANGING = 0.01


def beats(score: float | None, theirs: float | None) -> bool:
    """Whether a number is enough above one of the user's own build to replace it (anything is, when they have none)."""
    return bool(score) and (not theirs or score > theirs * (1 + WORTH_CHANGING))


def totems_total(a: Any) -> float | None:
    """What a build deals with all the totems it can keep up, for the version of it whose mana lasts (counted): its own
    score when no totem uses its skill. None when it has no such version."""
    lasts = counted(a)
    if lasts is None:
        return None
    holder = a.sustain_fix if a.unverified else a.totem
    total = (holder or {}).get("totems_total")
    return lasts if total is None else total


def loses_with_totems(total: float | None, theirs: float | None) -> bool:
    """Whether a build that deals `total` with all its totems up may not go before the user's own, which keeps up several
    and deals `theirs` (None when theirs doesn't, or a number is missing: then this rule says nothing)."""
    return total is not None and theirs is not None and not beats(total, theirs)


def all_totems_first(one: Any, many: Any, passes: Any = None) -> bool:
    """Which of a build's two versions goes first: `many`, made for several totems, or `one`, made for one (compared by
    its version whose mana lasts; without one, `many`). passes(Boss DPS, all totems' damage): whether a version beats the
    build the user gave on both; None without such a build. One that does goes before one that doesn't, and when both
    do the higher Boss DPS decides, as everywhere in a run. Otherwise `many` when it deals over WORTH_CHANGING more with all
    totems up."""
    score, total = counted(one), totems_total(one)
    if not score:
        return True
    more, all_up = counted(many), totems_total(many)
    ok = (passes(score, total), passes(more, all_up)) if passes else (False, False)
    if all(ok):
        return (more or 0) > score
    return ok[1] if any(ok) else beats(all_up, total)


def put_first(a: Attempt, passes: Any = None) -> None:
    """all_totems_first, done: the version that goes first becomes the build, the other its other_totems."""
    both = versions(a)
    if both and all_totems_first(*both, passes) != bool(a.made_for):
        other, mine = a.other_totems, as_version(a)
        for k in VERSION_FIELDS:
            setattr(a, k, other.get(k))
        a.other_totems = mine


def totem_deals(result: dict[str, Any], dps: float) -> tuple[int, float] | None:
    """(how many totems a scored build keeps up, what they deal together): each one's hits, and damage over time once.
    None when no totem uses its main skill."""
    def num(x: Any) -> float:
        return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) else 0.0

    raw, split = result.get("totem"), result.get("damageSplit")
    if not isinstance(raw, dict):
        return None
    split = split if isinstance(split, dict) else {}
    keeps = max(1, int(num(raw.get("keeps"))))
    hits = min(dps, (num(split.get("hit")) + num(split.get("impale"))) * (num(raw.get("times")) or 1))
    return keeps, round(hits * keeps + dps - hits, 1)


_LESS_DAMAGE = re.compile(r"\b(less|reduced|lower|takes?|taken|penetrates?)\b", re.I)


def understated_lines(a: Attempt) -> list[str]:
    """The main skill's uncounted lines that would add damage, for a counted number (an unverified one may be
    far too high, so "understated" would mislead)."""
    if a.unverified:
        return []
    main = a.main_not_modelled or {}
    return [x for x in map(str, main.get("lines") or []) if _MORE_DAMAGE.search(x) and not _LESS_DAMAGE.search(x)]


def other_reason(why: str | None) -> str | None:
    """The parts of an unverified chain that aren't the mana verdict, or None."""
    return "; also, ".join(p.strip() for p in (why or "").split("; also, ") if p.strip() and not is_sustain(p)) or None


def by_mana(a: Any) -> tuple[float | None, float | None]:
    """A build's score (when its mana lasts, at its most damaging): None where there's no such number, or that
    version is unverified for another reason than its mana. The optimizer makes both versions when paying for
    mana costs damage (sustain_fix, whose other_unverified says so for the version that isn't the answer)."""
    why, fix, score = (getattr(a, k, None) for k in ("unverified", "sustain_fix", "score"))
    own = None if other_reason(why) else score
    fix = fix if isinstance(fix, dict) else {}
    if getattr(a, "kept_own", None):  # the user's own build: the fix's other number is another version's
        return (None if why else own), own
    before, after = (x if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) and x > 0
                     and not fix.get("other_unverified") else None
                     for x in (fix.get("damage_before"), fix.get("damage_after")))
    if why and fix.get("over_limit"):
        return after, own
    if why:
        return None, own
    return own, max(before or 0, own or 0) or None  # (paying for its mana can even gain damage)


def own_words(a: Any) -> str | None:
    """How the user's own build is described: as they gave it, or with other supports; None for any other build."""
    kept = getattr(a, "kept_own", None)
    return ("with other supports" if kept.get("swaps") else "as you gave it") if kept else None


def as_given(a: Attempt) -> Attempt:
    """An original as the user gave it: what gains are counted from (the build itself when it has no such number)."""
    given = a.as_given
    if not given:
        return a
    return replace(a, score=given["score"], stats=given.get("stats") or {}, unverified=given.get("unverified"),
                   pob_code=given.get("pob_code"), full_dps=given.get("full_dps"), sustain_fix=None, as_imported=None,
                   kept_own={}, as_given=None)


def _re_tuned(a: Attempt) -> Attempt | None:
    """An original as the engine re-tuned it, when the user's own build was kept instead or stands in for its other
    version (improve); None when that copy couldn't be used. Any other build as it is."""
    if a.kept_own:
        if a.kept_own.get("unplayable"):
            return None
        return replace(a, score=a.kept_own.get("re_tuned") or 0.0, unverified=a.kept_own.get("unverified"),
                       sustain_fix=a.kept_own.get("sustain_fix"), kept_own=None, totem=a.kept_own.get("totem"))
    if isinstance(a.sustain_fix, dict) and "re_tuned_fix" in a.sustain_fix:
        return replace(a, sustain_fix=a.sustain_fix["re_tuned_fix"])
    return a


def counted(a: Attempt) -> float | None:
    """The score a build is ranked by when its number is fully counted: its own, or, when paying for its mana
    cost too much for that version to be shown first (sustain_fix over_limit), the one of the version that pays.
    None for an unverified build with no such version."""
    return by_mana(a)[0]


def rank_score(a: Attempt) -> float:
    lasts = counted(a)
    return a.score if lasts is None else lasts


def ratio(a: Attempt, to: Attempt) -> float | None:
    """a's score as a share of to's: with the mana of both paid for when both have that number."""
    x, y = (rank_score(a), rank_score(to)) if None not in (counted(a), counted(to)) else (a.score, to.score)
    return x / y if y > 0 else None


def ratio_note(a: Attempt, to: Attempt) -> str:
    """What ratio() compares, when it isn't the two scores shown."""
    paid = None not in (counted(a), counted(to)) and (rank_score(a) != a.score or rank_score(to) != to.score)
    return " with the mana of both paid for" if paid else ""


def _rank(a: Attempt) -> tuple[bool, float]:
    """How builds compare across concepts: fully counted before unverified, then by score (see counted)."""
    return (counted(a) is not None, rank_score(a))


# How server.py's sustain verdict starts, in an unverified chain. "May": Path of Building leaves some mana out.
CANT_SUSTAIN = "Mana may not sustain by Path of Building's numbers"


def is_sustain(reason: str) -> bool:
    """Is this part of an unverified chain the mana verdict? (Runs saved before SCORE_VERSION 6 say "Can't sustain".)"""
    return reason.strip().startswith((CANT_SUSTAIN, "Can't sustain"))


def unverified_reason(why: str | None) -> str:
    """Why a number is unverified, in a few words: a mana (or life) cost it may not sustain, something about the
    skill Path of Building doesn't count (a cost, a support's limit, a use rate), or both ("x; also, y" chains,
    server.py _summarise)."""
    parts = [p.strip() for p in (why or "").split("; also, ") if p.strip()]
    sustain = any(is_sustain(p) for p in parts)
    other = any(not is_sustain(p) for p in parts) or not parts
    reasons = (["Path of Building doesn't fully count its skill"] if other else []) + (
        ["its mana may not sustain"] if sustain else [])
    return " and ".join(reasons)


def _fmt(score: float) -> str:
    return f"{score:,.0f}" if score >= 100 else f"{score:,.2f}"


def _times(ratio: float) -> str:
    """2.0 -> "2x", 1.25 -> "1.25x", 1.3333 -> "1.33x" (never rounded across the offer threshold)."""
    return f"{math.floor(ratio * 100) / 100:.2f}".rstrip("0").rstrip(".") + "x"


def _pct(gain: float | None) -> str:
    return "n/a" if gain is None else f"{gain:+.1%}"


class RunStore:
    """Runs as JSON files in <data dir>/runs; old runs are removed after 7 days."""

    def __init__(self, base: Path) -> None:
        self.dir = base / "runs"
        self._lock = threading.Lock()

    def _path(self, run_id: str) -> Path:
        if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
            raise RunError(f"unknown run id {run_id!r}; start one with start_tuning_run")
        return self.dir / f"{run_id}.json"

    def save(self, run: Run, now: datetime | None = None) -> None:
        run.updated_at = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        text = json.dumps(run.to_json(), ensure_ascii=False, allow_nan=False)
        if len(text.encode("utf-8")) > MAX_RUN_BYTES:
            raise RunError("this run has grown too large to save")
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".saving-", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
                    f.write(text)
                os.replace(tmp, self._path(run.id))
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass  # the first error is the one to report
                raise

    def load(self, run_id: str) -> Run:
        path = self._path(run_id)
        try:
            if path.stat().st_size > MAX_RUN_BYTES:
                raise RunError(f"run {run_id} is too large to load")
            data = json.loads(path.read_text(encoding="utf-8"))
            return Run.from_json(data)
        except FileNotFoundError:
            raise RunError(f"no run {run_id!r} (runs are kept for 7 days); start one with start_tuning_run") from None
        except RunError:
            raise
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise RunError(f"run {run_id} can't be read: {exc}") from None

    def cleanup(self, now: datetime | None = None) -> int:
        """Delete runs not touched for RUN_TTL. Returns how many were removed."""
        cutoff = (now or datetime.now(timezone.utc)) - RUN_TTL
        removed = 0
        if not self.dir.is_dir():
            return 0
        for path in self.dir.glob("run-*.json"):
            if not _RUN_ID.fullmatch(path.stem):
                continue
            try:
                if datetime.fromtimestamp(path.stat().st_mtime, timezone.utc) < cutoff:
                    path.unlink()
                    removed += 1
            except OSError:
                continue
        return removed
