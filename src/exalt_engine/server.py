"""Exalt Engine MCP server.

Connect it to any MCP client (e.g. Claude Desktop) over stdio. The AI does
the theorycrafting; this server supplies game data, official patch notes, and
Path of Building's real calculations. No API keys, no hosted AI.
"""

from __future__ import annotations

import atexit
import functools
import hashlib
import json
import logging
import math
import os
import re
import secrets
import sys
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any, Literal

import anyio
import httpx
from mcp.server.apps import APP_MIME_TYPE, Apps, ResourcePermissions, client_supports_apps
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import Completion, CompletionArgument, CompletionContext, PromptReference, ToolAnnotations
from pydantic import Field, ValidationError

from . import __version__, build_links, icons, loading, metagame, patch_notes, playability, pobcode, portraits, tuning, updates
from .build_format import (CATALYST_SLOTS, CORRUPTED_GEM_QUALITY, GEM_LEVEL_IN_PLAY, GEM_QUALITY_IN_PLAY, PATH_JEWEL_LOST, SHOWN_LINES, TOTEM_GEMS,
                           CandidateBuild, Catalyst, Gem, ItemSpec, MainSkill, rolls_by_item)
from .goal import SCORE_VERSION, get_goal
from .pob import (MAX_EVALUATIONS, SUSTAIN_EVALUATIONS, SUSTAIN_TOLERANCE, PobCrash, PobEngine, PobError, translated_note)
from .saved_builds import SavedBuildError, SavedBuilds
from .tuning import Attempt, Run, RunError, RunStore

log = logging.getLogger("exalt_engine")

INSTRUCTIONS = """\
Exalt Engine lets you theorycraft Path of Exile 2 builds and test them with Path of Building's real game math.
First: if the user asks for a build and names nothing to go on (no class, ascendancy, skill, item, idea or build of
their own: "make me a strong build", "I'm new"), call start_wizard with no answers before anything else: don't pick for
them. Skip it and start the run if they named any of these or a kind of build (off-meta, popular, built on a patch), asked
for a surprise, left the choice to you, or have been through the wizard.
To design a build for the user, use a tuning run (the server keeps score and enforces the rules):
start_tuning_run -> add_concept for 4-5 genuinely different concepts -> close_first_pass ->
tune_concept rounds on the kept concepts until each verdict says stop -> tuning_report -> present the result.
A full run is about 11 calls of 25-35 s each (roughly 5 minutes plus your thinking); one that starts from the user's
own or a popular build, 10 to 15 minutes (1 to 2 minutes a call; up to 3 for the original). Say so before starting.
If the user names a skill, that skill is the one scored (start_tuning_run skill=...); don't ask about it. You may
add one or two alternatives that use it only for clearing (clear_skill) with a stronger boss skill: the report
offers them when they clearly beat the answer, so present an offer as an option, not as the answer. Ask the user
which skill should handle bosses only when the request leaves it unclear (e.g. "Spark for mapping"); if they want
another skill for bosses, pass skill_role="clear". With no skill named, choose clear and boss skills freely.
Pick start_tuning_run's mode from the user's words: open (default: "the strongest build, meta or not"), off-meta
(builds few players run; the server refuses popular combinations and gives you idea lists), refine-meta ("improve
the top Spark build", "check the meta": start from a popular build and report the gain), or improve ("improve my
build": the user's own build, from their PoB code or their description, is the original; show it beside the best
build found). Without poe.ninja data, off-meta and refine-meta runs are open: when start_tuning_run or a result has a mode_note, tell the user that sentence in your reply (before the
run starts and with the result), not only in the data. When presenting a result, pass on its untuned_note,
assumptions (what its Boss DPS assumes or leaves out), totem_rivals (one of their totems hits harder, but the user's own build deals more with all of its totems up: show them
beside the result with their note, never as the winner), unverified and unverified_rivals (higher numbers that
aren't comparable: show them beside the result, never as the winner), damage_split (what Boss DPS is made of;
converted: a skill PoB shows per use made per second, damage per use x uses a second; per_use: the number is still
damage per use; full_channel: the number assumes full Channels back to back: always say so, with its one-stage and
Path of Building numbers), score_note (scored the old way),
each concept's tags and the answer's picked_because, not_modelled (other gems' parts PoB doesn't count), untested_in_play, verify and chosen_for_cost notes,
sustain_fix (what paying for its main skill's mana cost cost in damage: say it with the number), totem_versions_note (it
has a version for one totem and one for several: say it, with totem_version beside the result), other_version (the
same build before or after paying for its mana, when that costs over 10%, or the one version that reaches a sturdier target: show both numbers), kept_own (the
answer is the user's own build: say so, list every support changed with what is given up, and their original number),
own_supports (better supports for the user's own build when another build won: say its summary after the result, with
what each swap gives up from its details; never the answer, and its gain never added to the result's), own_lasting (supports that make the user's own
build's mana last: say its summary too), and say
why other concepts lost in their outcome_text terms (too weak is not a setup error).
Lead with the honest number: the answer's Boss DPS as scored, and one line on why it won (picked_because); an Estimate
tag's "up to" figure goes beside the number, never in its place; then the rest. Every concept follows the same gear rules (rares at item level 82 with
mid rolls and 20% quality, uniques at average rolls), not the same items; a run started from an imported build
also keeps that build's own tree jewels and corrupted gems, as rolled, where a version can use them, the kinds of
catalyst on its amulet and rings, and the rolls and lines of its uniques on any build that uses the same ones.
Tell the user what they can do in plain words ("I can make a sturdier version", "I can save it"), never the names
of tools or fields. When a check came back incomplete (complete: false), say its tell_user line and move on.
The goal is maximum damage against a Pinnacle boss; defenses are always shown, not optimized. If the user wants
a sturdier build, call make_survivable and show the trade (offer it as "a sturdier version"). optimize_build tunes a single build outside a run.
Use list_classes, get_patch_notes and the search_* tools for exact names; score_build is a quick check.
Rare weapons and off-hands name a base: list_weapon_bases lists them. search_uniques says when a type has no uniques.
A build must be playable as built: every passive asked for reachable, the passive tree within the character's points,
the main skill's weapon equipped,
gems at levels the character can use, its mana cost payable, spirit and attribute requirements met. A build that isn't
(or doesn't work) is refused without using a concept slot or a round: fix exactly what the error says and send it again.
The third refusal in a row for the same concept or round is final. Never quote a damage number for a refused build.
If close_first_pass offers a top-up, add more concepts if you have good ideas; if tuning_report says the run is thin,
tell the user and offer a top-up run.
Only switch on PoB config conditions (charges, buffs, enemy ailments) the build itself creates, and say why;
the server flags conditions it can't find a source for.
not_modelled lists gem lines Path of Building leaves out of its numbers. Mention one only when it matters to a
choice: a gem added for what it does that shows about +0% (it may still help), or a "less damage" line on a support.
A choice passive has options to pick from (Master at Arms' Defensive Styles: Restraint, Abundance or Bait and
Switch); search_passives lists them. Ask for an option by name ("Bait and Switch", or "Defensive Styles: Bait and
Switch" in ascendancy_nodes or passives): it takes the choice passive and sets it; the result lists it in choices.
choice_notes says what each option is and does: tell the user that, not only its name.
A passive that needs an option (Lightning Strikes needs Lessons in War set to Brinerot) sets it too. A choice
passive with no option asked for has Path of Building's first one (choice_passives says so): pick one when it
matters. The optimizer doesn't try options itself.
If the user asks which Exalt Engine version they have, or whether it is the newest, call get_version.
If the user wants help getting started, call start_wizard with no answers: it asks what they want in four short
steps (on a card in apps that show one, where only their choices count, else you ask its questions; if the user says
the card isn't showing, ask its questions in the chat and pass no_card=true; to show the card again, call it again).
When they've said what they want, don't use it: start the run. Never fill in an answer the user didn't give.
Builds come back as a build_id, never as a PoB code: don't paste codes (thousands of characters, slow to write).
Where a result has a viewer_url (a short link to the viewer on the user's computer) and a code_file, give the user
the link as a markdown link (copied exactly) and mention the file. Call get_pob_code only when the user asks for the
code itself.
save_build / list_saved_builds / load_saved_build / delete_saved_build keep favourite builds on the user's computer;
only delete one when the user asks.
Some apps show tuning_report, make_survivable and load_saved_build results as a build card with Copy PoB code and
Open in viewer buttons; there the result has no viewer_url (open_from says so): write the summary, tell the user to
open the build from the card's Open in viewer button, and never say there's no link or paste a code.
"""

# The in-chat build card (MCP Apps): AI apps that support it show tuning_report, make_survivable and
# load_saved_build results as an interactive card; other apps get the same results as text.
# Its address names this version of the card (a hash of it): AI apps keep cards they have read by address,
# even across server restarts, and an old card (made for results that carried the PoB code) can't use
# today's results.
# Older addresses (the fixed one before this, and earlier versions') still answer with today's card, which
# also reads older results, so a chat that asks for its card again by its old address still gets one.
_CARD_HTML = (Path(__file__).parent / "build_card.html").read_text(encoding="utf-8")


def _card_uri(html: str) -> str:
    return f"ui://exalt-engine/build-card-{hashlib.sha256(html.encode()).hexdigest()[:12]}.html"


BUILD_CARD_URI = _card_uri(_CARD_HTML)
_OLD_CARD_URI = "ui://exalt-engine/build-card.html"
_CARD_META = {"ui": {"resourceUri": BUILD_CARD_URI}}
# lets "Copy PoB code" use the clipboard where the app allows it; otherwise the card selects the code
_CARD_PERMISSIONS = ResourcePermissions(clipboard_write={})
_apps = Apps()
_apps.add_html_resource(
    BUILD_CARD_URI,
    _CARD_HTML,
    name="build-card",
    title="Build card",
    description="An interactive card for a build: stats, concepts tried, viewer link, PoB code, make survivable, save.",
    prefers_border=True,
    permissions=_CARD_PERMISSIONS,
)
_apps.add_html_resource(
    _OLD_CARD_URI,
    _CARD_HTML,
    name="build-card-old-address",
    title="Build card (older address)",
    description="The build card at the address older versions used.",
    prefers_border=True,
    permissions=_CARD_PERMISSIONS,
)

# The Start wizard's card (start_wizard): four steps as buttons, in apps that show cards. Addressed by a hash of
# it, like the build card.
_START_CARD_HTML = (Path(__file__).parent / "start_card.html").read_text(encoding="utf-8")
START_CARD_URI = f"ui://exalt-engine/start-card-{hashlib.sha256(_START_CARD_HTML.encode()).hexdigest()[:12]}.html"
_apps.add_html_resource(
    START_CARD_URI,
    _START_CARD_HTML,
    name="start-card",
    title="Start a build",
    description="Four steps to start a build: what you want, class or your build, main skill, kind of build.",
    prefers_border=True,
)

mcp = MCPServer("exalt-engine", instructions=INSTRUCTIONS, version=__version__, extensions=[_apps])


@mcp.resource(
    "ui://exalt-engine/build-card-{version}.html", name="build-card-version", title="Build card (earlier version)",
    description="The build card at an earlier version's address: today's card.", mime_type=APP_MIME_TYPE,
    meta={"ui": {"prefersBorder": True,
                 "permissions": _CARD_PERMISSIONS.model_dump(by_alias=True, exclude_none=True)}})
def _card_at_old_address(version: str) -> str:
    return _CARD_HTML


@mcp.resource(
    "ui://exalt-engine/start-card-{version}.html", name="start-card-version", title="Start a build (earlier version)",
    description="The Start wizard's card at an earlier version's address: today's card.", mime_type=APP_MIME_TYPE,
    meta={"ui": {"prefersBorder": True}})
def _start_card_at_old_address(version: str) -> str:
    return _START_CARD_HTML
_engine = PobEngine()
atexit.register(_engine.close)

# Stats surfaced to the AI (PoB output key -> friendly name).
STAT_LABELS = {
    "CombinedDPS": "combined_dps",
    "TotalDPS": "hit_dps",
    "TotalDot": "dot_dps",
    "AverageHit": "average_hit",
    "Speed": "uses_per_second",
    "CritChance": "crit_chance_pct",
    "CritMultiplier": "crit_multiplier",
    "HitChance": "hit_chance_pct",
    "Life": "life",
    "LifeUnreserved": "life_unreserved",
    "EnergyShield": "energy_shield",
    "Mana": "mana",
    "ManaUnreserved": "mana_unreserved",
    "ManaCost": "mana_cost",
    "Spirit": "spirit",
    "SpiritUnreserved": "spirit_unreserved",
    "Armour": "armour",
    "Evasion": "evasion",
    "TotalEHP": "effective_hp",
    "FireResist": "fire_res",
    "ColdResist": "cold_res",
    "LightningResist": "lightning_res",
    "ChaosResist": "chaos_res",
    "BlockChance": "block_pct",
    "SpellBlockChance": "spell_block_pct",
    "LifeRegenRecovery": "life_regen_per_sec",
    "EnergyShieldRegenRecovery": "es_regen_per_sec",
    "ManaRegenRecovery": "mana_regen_per_sec",
    "EffectiveMovementSpeedMod": "movement_speed_mult",
    "Str": "str",
    "Dex": "dex",
    "Int": "int",
}

_SUGGEST_PATTERNS = [
    (re.compile(r"^unknown gem '(.+)'$"), "gem"),
    (re.compile(r"^unknown passive '(.+)'$"), "passive"),
    (re.compile(r"^unknown unique '(.+)'$"), "unique"),
]


def _search():
    """Import lazily so the server still starts if the data index is missing."""
    from . import search

    return search


def _with_suggestions(warnings: list[str]) -> list[str]:
    out = []
    for warning in warnings:
        for pattern, kind in _SUGGEST_PATTERNS:
            m = pattern.match(warning)
            if not m:
                continue
            try:
                search = _search()
                if kind == "gem":
                    names = search.suggest(m.group(1), "skill", 3) + search.suggest(m.group(1), "support", 3)
                else:
                    names = search.suggest(m.group(1), kind, 3)
            except Exception:  # noqa: BLE001 - suggestions are best effort
                names = []
            if names:
                warning += f" (did you mean: {', '.join(dict.fromkeys(names))}?)"
            break
        out.append(warning)
    return out


_NO_PARRY = "nothing in this build applies Parried"
_NO_WEAPON = "can be used only with a "


def _resource_verdict(need: Any) -> tuple[str | None, str | None]:
    """(why the number is unverified, what it assumes) for a main skill that spends something on every use
    that Path of Building doesn't count (it scores the skill as if used nonstop): unverified when the build has
    no way to get it (Glory never comes fast enough), else an assumption."""
    if not isinstance(need, dict) or not need.get("skill"):
        return None, None
    skill = str(need["skill"])
    whose = skill + ("'" if skill.endswith("s") else "'s")
    by = f" (through {need['neededBy']})" if need.get("neededBy") and need.get("neededBy") != skill else ""
    if need.get("glory"):
        return (f"Path of Building doesn't count {whose} Glory cost{by}: it scores it as if used nonstop, but "
                "Glory builds up from other actions between uses"), None
    words = str(need.get("resource") or "charge").split(" or ")
    kind = " or ".join(w.removesuffix(" charge").title() for w in words) + " Charge"
    amount = need.get("amount")
    # (lua/parried.lua: Engage, Disengage or Frenzied Riposte, in a build that can't parry; lua/skill_weapon.lua:
    # a charge skill without its weapon)
    parried = (f": {need['needsParried']} gives them only by consuming Parried, and {_NO_PARRY} (a buckler or targe, a "
               "Parrying Dagger in the off hand, two one-handed swords, a Flourished or Balanced Longsword, or Makoto does)"
               if need.get("needsParried") else "")
    if isinstance(weapon := need.get("needsWeapon"), dict):
        parried += ", and " if parried else ": "
        if weapon.get("support"):  # (Enduring Impact on Boneshatter, without a mace)
            parried += (f"{weapon['support']} supports {weapon.get('gem')}, which {_NO_WEAPON}{weapon.get('weapon')}, and this "
                        "build doesn't have one")
        else:
            parried += f"{weapon.get('gem')} {_NO_WEAPON}{weapon.get('weapon')}, which this build doesn't have"
    if need.get("onlyForKills"):  # (Killing Palm, Rending Dash, Cull the Weak)
        parried += f": {need['onlyForKills']} gives them only for a kill"
    if need.get("fitsNoSkill"):  # (a support, such as Ailith's Chimes on a skill that spends no Combo)
        parried += f": {need['fitsNoSkill']} isn't supporting any skill in its group"
    if need.get("placing"):  # spent to place each totem, not on every use of the skill it holds
        cost = f"the {f'{amount} ' if isinstance(amount, int) and amount > 1 else ''}{kind}s it takes to place each {need.get('neededBy') or 'totem'}"
        found = [str(x) for x in need.get("sources") or [] if x]
        if not found:
            return (f"Path of Building doesn't count {cost}, and this build has no way to gain {kind}s in a boss fight "
                    f"(the Ancestral Bond passive takes that cost away){parried}"), None
        return None, (f"Assumes: you always have {cost} (from {', '.join(found)}); Path of Building doesn't count "
                      "the cost")
    many = f", {amount} per use" if isinstance(amount, int) and amount > 1 else ""
    sources = [str(x) for x in need.get("sources") or [] if x]
    if not sources:
        return (f"Path of Building doesn't count {whose} {kind} cost{by}{many} (it scores it as if used nonstop), "
                f"and this build has no way to gain {kind}s in a boss fight{parried}"), None
    return None, (f"Assumes: {skill} always has a {kind} to spend{by} (from {', '.join(sources)}); Path of Building "
                  "doesn't count the cost")


_SPLIT_PARTS = (("hit", "Hit"), ("impale", "Impale"), ("skillDot", "Damage over time"), ("bleed", "Bleeding"),
                ("ignite", "Ignite"), ("poison", "Poison"), ("otherDot", "Other damage over time"))


def _full_dps(raw: Any) -> dict[str, Any] | None:
    """Path of Building's Full DPS when it adds skills of both weapon sets (an imported build's): every skill
    "included in Full DPS", each with its own set's weapons and passives, as if all were used all the time.
    An estimate beside Boss DPS, never what a build is ranked by. None with one set."""
    if not isinstance(raw, dict):
        return None
    total, sets = raw.get("total"), raw.get("sets")
    if not isinstance(total, (int, float)) or isinstance(total, bool) or not total > 0 or not isinstance(sets, int) \
            or sets < 2:
        return None
    skills = []
    for s in raw.get("skills") if isinstance(raw.get("skills"), list) else []:
        if not isinstance(s, dict) or not isinstance(s.get("name"), str) or not isinstance(s.get("dps"), (int, float)):
            continue
        entry: dict[str, Any] = {"skill": " ".join(s["name"].split())[:60], "dps": round(float(s["dps"]), 1)}
        if s.get("set") in (1, 2):
            entry["weapon_set"] = s["set"]
        skills.append(entry)
    return {"total": round(float(total), 1), "weapon_sets": sets, "skills": skills[:12],
            "note": "Path of Building's estimate: every skill included in Full DPS, each with its own weapon set, as "
                    "if all were used all the time (swapping isn't counted); Boss DPS, the main skill alone, is "
                    "what builds are ranked by"}


def _damage_split(raw: Any) -> dict[str, Any] | None:
    """What Boss DPS is made of: (hit + impale + damage over time) x culling (x reservation), so a gap
    such as a Bleed's share isn't a mystery. A skill Path of Building shows per use is made per second where
    its use rate is known (converted: damage per use x uses per second, lua/per_second.lua); where it isn't,
    Boss DPS stays damage per use, hit plus impale only: PoB leaves its damage over time out (per_use)."""
    if not isinstance(raw, dict):
        return None
    def num(key: str) -> float | None:
        return _finite(raw.get(key))
    per_use = bool(raw.get("hitIsAverage"))
    keys = ("hit", "impale") if per_use else tuple(k for k, _ in _SPLIT_PARTS)
    parts = [{"part": label, "dps": round(v, 1)}
             for key, label in _SPLIT_PARTS if key in keys and (v := num(key)) and v > 0]
    if not parts:
        return None
    out: dict[str, Any] = {"parts": parts}
    conv = raw.get("perUse") if isinstance(raw.get("perUse"), dict) else None
    damage, rate = (_finite(conv.get("damage")), _finite(conv.get("rate"))) if conv else (None, None)
    if damage is not None and rate:
        out["converted"] = {"per_use": round(damage, 1), "uses_per_second": round(rate, 3),
                            "rate_from": str(conv.get("source") or "")}
        own = _finite(conv.get("ownAttackTime"))
        if own:
            out["converted"]["own_attack_time"] = round(own, 3)
        mult = _finite(conv.get("multiplier"))
        if mult and mult > 0:
            out["converted"]["hits_per_use"] = round(mult, 3)
        out["note"] = (f"made per second from {damage:,.0f} damage per use x {rate:.2f} uses a second"
                       + (f" x {mult:.3g} (hits per use Path of Building counts)" if mult and mult > 0 else ""))
        channel = _full_channel(conv.get("fullChannel"))
        if channel:
            out["full_channel"] = channel
            out["note"] += "; " + channel["text"]
    stages = raw.get("stages") if isinstance(raw.get("stages"), dict) else None
    count, more, up_to = ((_finite(stages.get("count")), _finite(stages.get("perStage")), _finite(stages.get("upTo")))
                          if stages else (None, None, None))
    stage_note = ""
    if count and more and up_to is not None:
        # Boss DPS is Path of Building's number, at one stage unless an imported build has more set; all stages
        # every use is an estimate (lua/per_second.lua)
        counted = int(_finite(stages.get("counted")) or 1)
        out["estimate"] = {"stages": int(count), "more_per_stage": more, "up_to": round(up_to, 1)}
        stage_note = (f"at {'one stage' if counted == 1 else f'{counted} stages'}, as Path of Building scores it; up to about {up_to:,.0f} with all {int(count)} "
                      f"stages every use ({more:g}% more damage per additional stage), an estimate: how long the "
                      "stages take isn't in its data")
        out["note"] = f"{out['note']}; {stage_note}" if out.get("note") else stage_note
    if per_use:
        out["per_use"] = True
        per_use_note = ("Path of Building shows this skill's damage per use, not per second, and leaves its damage "
                        "over time out")
        out["note"] = f"{per_use_note}; {stage_note}" if stage_note else per_use_note
    for key, name in (("cullMultiplier", "culling_multiplier"), ("reservationMultiplier", "reservation_multiplier")):
        v = num(key)
        if v and abs(v - 1) > 1e-6:
            out[name] = round(v, 3)
    if raw.get("dotCapped") and not per_use:
        capped = "damage over time is at Path of Building's cap, so the parts add up to more than Boss DPS"
        out["note"] = f"{out['note']}; {capped}" if out.get("note") else capped
    return out


def _full_channel(raw: Any) -> dict[str, Any] | None:
    """What a channelled skill's number assumes (lua/per_second.lua FULL_CHANNEL): full channels back to back, with
    the time its release takes counted by our own rule. The same build at one stage a use, and what Path of
    Building itself shows for it, go beside the number."""
    if not isinstance(raw, dict):
        return None
    stages, release, time = _finite(raw.get("stages")), _finite(raw.get("release")), _finite(raw.get("channelTime"))
    if not stages or release is None or time is None:
        return None
    out: dict[str, Any] = {"stages": int(stages), "channel_seconds": round(time, 2), "release_seconds": release}
    text = (f"assumes full {int(stages)}-stage Channels back to back ({time:.2f} s each), never interrupted, and "
            f"{release:g} s for each release, which is our assumption (Path of Building doesn't count it). We also assume the release costs no mana")
    counted, setting = _finite(raw.get("countedSeconds")), _finite(raw.get("settingSeconds"))
    if counted is not None:
        out["channelling_seconds_counted"] = int(counted)
        text += (f". Bonuses that grow while you Channel count the Channel's time, in whole seconds as Path of "
                 f"Building does ({int(counted)} second{'' if int(counted) == 1 else 's'}"
                 + (f", in place of the {setting:g} set in the build" if setting and setting != counted else "") + ")")
    beside = []
    one, shown, own = _finite(raw.get("oneStage")), _finite(raw.get("pobPerUse")), _finite(raw.get("pobStages"))
    if one is not None:
        out["one_stage"] = round(one, 1)
        beside.append(f"releasing at one stage every time: {one:,.0f} a second")
    early, early_stages = _finite(raw.get("shortest")), _finite(raw.get("shortestStages"))
    if early is not None and early_stages:
        out["shortest_channel"] = {"stages": int(early_stages), "damage_per_second": round(early, 1)}
        beside.append(f"at the {int(early_stages)} stages Path of Building's shortest Channel already reaches: "
                      f"{early:,.0f} a second")
    if shown is not None and own:
        out["path_of_building"] = {"damage_per_use": round(shown, 1), "stages": int(own)}
        beside.append(f"Path of Building's own number: {shown:,.0f} a use at {int(own)} stage{'' if own == 1 else 's'}, "
                      "without its burning (the build's code is saved at full stages)")
    out["text"] = text + (". " + "; ".join(beside)[:1].upper() + "; ".join(beside)[1:] if beside else "")
    return out


def _finite(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) else None


_MISTIMED = "Path of Building's timing for "


def _unverified_text(why: str) -> str:
    """An unverified number's warning (one Path of Building times wrongly can be too low as well as too high)."""
    return f"Unverified: {why}. Its real damage could be {'very different' if _MISTIMED in why else 'much lower'}."


def _per_use_verdict(info: Any) -> str | None:
    """Why the number is unverified when Path of Building shows the main skill per use and its use rate isn't
    known (Boss DPS then stays damage per use, which can't be compared with damage per second)."""
    if not isinstance(info, dict) or info.get("converted") is not None or not info.get("reason"):
        return None
    name = str(info.get("name") or "the main skill")
    stages = _finite(info.get("atStages"))
    at = f" at {stages:.0f} stages" if stages else ""
    if info.get("mistimed"):
        return (f"{_MISTIMED}{name} can't be used ({info['reason']}), so its Boss DPS{at and f' (worked out{at})'} can't "
                "be compared with other builds")
    return (f"Path of Building shows {name}'s damage per use, not per second, and its use rate isn't known "
            f"({info['reason']}), so its Boss DPS is damage per use{at} and can't be compared with damage per second")


def _limited_verdict(raw: Any) -> str | None:
    """Why the number is unverified when the main skill has a support whose bonus Path of Building counts but not
    what it needs or spends (Hit and Run's 10 metres, Ferocity's Frenzy Charge)."""
    parts = [f"{u['gem'][:60]}: {u['reason'][:200]}" for u in (raw if isinstance(raw, list) else [])
             if isinstance(u, dict) and isinstance(u.get("gem"), str) and isinstance(u.get("reason"), str)]
    if not parts:
        return None
    return "Path of Building counts a support's bonus but not its limit (" + "; ".join(parts[:4]) + ")"


_UNCOUNTED = "Path of Building doesn't count all that "


def _uncounted_supports(raw: Any) -> list[str]:
    """A line for each support the main skill has whose bonus or cost isn't counted right (driver.lua
    UNCOUNTED_SUPPORTS): the optimizer never adds one, and a build that has one says so."""
    return [f"{u['reason'][:200].replace(' it ', ' ' + u['gem'][:60] + ' ')}, so the optimizer never adds it" if u.get("legacy") else
            f"{_UNCOUNTED}{u['gem'][:60]} does or needs: {u['reason'][:200]}. The optimizer never adds it"
            for u in (raw if isinstance(raw, list) else [])
            if isinstance(u, dict) and isinstance(u.get("gem"), str) and isinstance(u.get("reason"), str)][:6]


def _flask_text(flask: Any) -> str:
    """What the one mana flask counted gives: "one Ultimate Mana Flask (assumed) 22.3 a second" or why it gives
    nothing a second."""
    if not isinstance(flask, dict) or not isinstance(flask.get("name"), str):
        return ""
    name = flask["name"][:60] + (" (assumed: normal, 20% quality)" if flask.get("default") else
                                  " (counted without its mods, as they aren't checked)" if flask.get("stripped") else "")
    if flask.get("blocked"):
        return f"one {name} 0, as the build's flasks don't work for it"
    if flask.get("in_regen"):
        return f"one {name}, switched on, inside the regeneration (Path of Building counts it as running nonstop)"
    per_second = _finite(flask.get("perSecond")) or 0
    if per_second > 0:
        charges = _finite(flask.get("chargesPerSecond")) or 0
        return f"one {name} {per_second:,.1f} ({charges:.2g} charges a second)"
    return f"one {name} 0, as nothing in the build refills its charges in a boss fight"


def _sustain_verdict(raw: Any) -> str | None:
    """"Mana may not sustain" when the main skill costs more mana a second than comes back: regeneration, leech and
    mana on hit, and one mana flask at the rate its charges allow (lua/mana_sustain.lua). A cost paid in life or
    energy shield instead (Lifetap, Eldritch Battery) is checked against that pool's regeneration and leech.
    Its number is then unverified: by Path of Building's numbers the build can't keep using its skill. "May",
    because Path of Building leaves some mana out (a mark's leech, mana remnants)."""
    if not isinstance(raw, dict):
        return None
    clauses, shares = [], []

    def short(part: dict[str, Any], key: str = "deficit") -> tuple[float, float] | None:
        cost, income = _finite(part.get("costPerSecond")), _finite(part.get("income"))
        if cost is None or income is None or cost <= 0:
            return None
        deficit = _finite(part.get(key))
        if (cost - income if deficit is None else deficit) <= SUSTAIN_TOLERANCE:
            return None
        return cost, income

    def sources(part: dict[str, Any], what: str) -> list[str]:
        return [f"{label} {_finite(part.get(key)):,.1f}" for key, label in
                (("regen", "regeneration"), ("leech", f"leech and {what} on hit")) if (_finite(part.get(key)) or 0) > 0]

    # the mana check's own part ("deficit" is the whole shortfall, life and energy shield included)
    mana = short(raw, "manaDeficit" if "manaDeficit" in raw else "deficit")
    if mana:
        cost, income = mana
        battery = raw.get("battery") if isinstance(raw.get("battery"), dict) else None
        got = sources(raw, "mana")
        if battery:
            got += [f"energy shield {label} {_finite(battery.get(key)):,.1f}" for key, label in
                    (("regen", "regeneration"), ("leech", "leech")) if (_finite(battery.get(key)) or 0) > 0]
        flask = _flask_text(raw.get("flask"))
        if flask:
            got.append(flask)
        if isinstance(raw.get("font"), dict):
            got.append(f"Font of Mana {_finite(raw['font'].get('perSecond')) or 0:,.1f}, while you stand near the totem")
        if battery:
            got.append("energy shield recharge not counted, as being hit stops it")
        per_use, pool = _finite(raw.get("costPerUse")), _finite(raw.get("pool"))
        use = f" ({per_use:,.0f} a use, from {pool:,.0f} mana)" if per_use and pool and not battery else ""
        paid = " (energy shield first, with Eldritch Battery)" if battery else ""
        if _finite(raw.get("placing")):
            paid += f" ({_finite(raw.get('placing')):,.1f} of it for placing the totem again)"
        if _finite(raw.get("channelShare")):
            paid += " (counted by Exalt Engine: more with cast speed, none during the release)"
        clauses.append(f"costs {cost:,.1f} mana a second{use}{paid} and gets back {income:,.1f} "
                       f"({'; '.join(got) or 'nothing'})")
        shares.append(income / cost)
    for key, word in (("life", "life"), ("energyShield", "energy shield")):
        part = raw.get(key) if isinstance(raw.get(key), dict) else None
        found = short(part) if part else None
        if found:
            cost, income = found
            got = sources(part, word)
            if key == "energyShield":
                got.append("recharge not counted, as being hit stops it")
            clauses.append(f"costs {cost:,.1f} {word} a second (paid instead of mana) and gets back {income:,.1f} "
                           f"({'; '.join(got) or 'nothing'})")
            shares.append(income / cost)
    if not clauses:
        return None
    return (f"{tuning.CANT_SUSTAIN}: its main skill {'; it also '.join(clauses)}, so it can keep that up only about "
            f"{min(shares):.0%} of the time")


_BARRAGE_NOTE = "Barrage: "  # starts the note about a build that has Barrage (see _assumptions)


_UNSUPPORTED = "Not supported yet: "  # starts the note about a build whose damage isn't counted


def _minion_damage(raw: Any) -> dict[str, Any] | None:
    """The driver's minionDamage, tidied: the main skill's damage is its companion's or minions', which isn't counted."""
    if not isinstance(raw, dict) or raw.get("kind") not in ("companion", "minion"):
        return None
    return {"kind": raw["kind"], **({"choose": raw["choose"]} if raw.get("choose") in ("beast", "monster") else {})}


def _minion_note(minion: dict[str, Any]) -> str:
    kind = minion["kind"]
    if minion.get("choose"):
        shows = f"its damage with its {minion['choose']} chosen there"
    else:
        shows = "what its companion deals (one of them, for a pack)" if kind == "companion" else "what one of its minions deals"
    return (f"{_UNSUPPORTED}Exalt Engine doesn't count {kind} damage, so this build has no Boss DPS here. That doesn't mean it "
            f"deals none: Path of Building shows {shows}")


def _not_supported(summary: dict[str, Any]) -> str | None:
    """The note of a build whose damage isn't counted, for the card and the viewer."""
    return _minion_note(summary["damage_not_supported"]) if summary.get("damage_not_supported") else None


def _minion_refusal(minion: dict[str, Any], main: str) -> str:
    kind = minion["kind"]
    return (f"{kind.capitalize()} damage isn't supported yet, so Exalt Engine can't score or improve a build whose main skill is "
            f"'{main}'. The build isn't at fault. If the character also uses a damaging skill of its own, such as an attack or a "
            "spell, choose that as the main skill: Exalt Engine can score and improve that part, without the "
            + ("companion's damage" if kind == "companion" else "minions' damage"))


_MASTERY_NOTE = "Weapon Mastery: "  # starts the note about Master at Arms' free passive (see _assumptions)
_MASTERIES = "Bombardment, Consideration, Determination, Malice, Pinpoint or Ruin"
_NOT_AGAINST_A_BOSS = re.compile(r"\bkill|\bsplash|\bchain|\bdarkness", re.IGNORECASE)  # lines that add nothing to a single boss's damage


def _mastery_note(raw: Any) -> str | None:
    """What a Master at Arms build is told of the free passive its scored weapon set can have (lua/weapon_mastery.lua): that
    it has none, or which of its lines Path of Building doesn't count."""
    if not isinstance(raw, dict):
        return None
    if raw.get("missing"):
        return (f"{_MASTERY_NOTE}none is chosen for the weapon set this build is scored in. Manifold Master gives one for free (no "
                f"passive or ascendancy point), and some add damage. Ask for one by name: 'Weapon Mastery: Conviction', or "
                f"{_MASTERIES} in its place")
    lines = [x for x in raw.get("uncounted") or [] if isinstance(x, str) and not _NOT_AGAINST_A_BOSS.search(x)][:3]
    if not lines or not isinstance(raw.get("name"), str):
        return None
    name = raw["name"].removeprefix(_MASTERY_NOTE)[:40]
    return (f"{_MASTERY_NOTE}Path of Building doesn't count these lines of {name}, so any damage they add isn't in Boss DPS: "
            f"{'; '.join(lines)}")


def _barrage_note(raw: Any) -> str | None:
    """What a build with Barrage is told: its repeats aren't in Boss DPS (lua/barrage.lua), and what an attack it
    empowers deals. That figure is never ranked by."""
    if not isinstance(raw, dict) or raw.get("counted"):
        return None
    note = (f"{_BARRAGE_NOTE}its repeats aren't in Boss DPS. It empowers only your next attack (3 with Olroth's Conviction), "
            "then goes on cooldown; Path of Building counts it on every attack")
    more, empowered, n = _finite(raw.get("multiplier")), _finite(raw.get("empowered")), _finite(raw.get("repeats"))
    if more and n:
        note += (f". An empowered attack deals about {more:.2g} times a normal one in all"
                 + (f" (about {empowered:,.0f})" if empowered else "") + f", with {n:.0f} weaker repeats")
    # (the card cuts a note at 400 characters)
    return note + ". Keep the gem for bursts, best with Frenzy Charges. Its mana cost isn't counted"


def _barrage_verdict(raw: Any) -> str | None:
    """Why the number is unverified when Path of Building may still count Barrage on every attack."""
    if not isinstance(raw, dict) or not raw.get("counted"):
        return None
    return "Path of Building may count Barrage's repeats on every attack, though it empowers only the next one or few"


# Why each buff that's left out of Boss DPS is (lua/conditional_buffs.lua); each has its skill id,
# and the name that starts its note (see _assumptions)
_LEFT_OUT_BUFFS = {
    "FreezingMarkPlayer": (
        "Freezing Mark", "the extra Cold damage it gives isn't in Boss DPS. You get it for about 10 seconds each time the marked "
        "enemy is Frozen, which uses up the mark, and Path of Building counts it all the time"),
    "VoltaicMarkPlayer": (
        "Voltaic Mark", "the extra Lightning damage it gives isn't in Boss DPS. You get it for about 10 seconds each time the marked "
        "enemy is Electrocuted, which uses up the mark, and Path of Building counts it all the time"),
    "ManaTempestPlayer": (
        "Mana Tempest", "the extra Lightning damage it gives your spells isn't in Boss DPS. You get it only while you stand in the "
        "storm, which drains your mana faster the more you spend, and Path of Building counts it all the time"),
    "EternalManaTempestPlayer": (
        "Mana Battery", "the extra Lightning damage it gives your spells isn't in Boss DPS. You get it for 8 seconds each time you use "
        "a Mana Flask, while your mana lasts (it drains faster the more you spend), and Path of Building counts it all the time"),
}
_LEFT_OUT_NOTES = tuple(f"{name}: " for name, _ in _LEFT_OUT_BUFFS.values())

_WHILE_UP = ". While it's up, Boss DPS would be "


def _notes_without_damage(warnings: list[str] | None) -> list[str]:
    """A build's warnings when its damage isn't shown (it can't be played as built): the same, without the figures that
    would give the damage away."""
    return [w.split(_WHILE_UP)[0] if w.startswith(_LEFT_OUT_NOTES)
            else re.sub(r" \(about [\d,]+\)", "", w) if w.startswith(_BARRAGE_NOTE) else w for w in warnings or []]


def _left_out_buffs(raw: Any, dps: float | None) -> tuple[list[str], str | None]:
    """(notes on the buffs left out of Boss DPS, each with what it would be with that one up; why the number is unverified
    when Path of Building may still count one). The figures are never ranked by. A buff that adds nothing gets no note."""
    notes, counted = [], []
    for b in raw if isinstance(raw, list) else []:
        if not isinstance(b, dict) or b.get("id") not in _LEFT_OUT_BUFFS:
            continue
        (name, why), up = _LEFT_OUT_BUFFS[b["id"]], _finite(b.get("with"))
        if b.get("counted"):
            counted.append(name)
        elif up is None or not dps or dps <= 0:
            notes.append(f"{name}: {why}")
        elif up / dps - 1 >= 0.0005:
            gain = up / dps - 1
            # (each flask use while Mana Battery's storm is up makes it stronger, which isn't in the figure)
            about = "about" if b["id"] == "EternalManaTempestPlayer" else "up to about"
            notes.append(f"{name}: {why}{_WHILE_UP}{about} {up:,.0f} "
                         f"(+{gain:.{0 if gain >= 0.1 else 1}%})")
    return notes, (f"Path of Building may count the extra damage of {' and '.join(counted)} all the time, though you have it "
                   "only some of the time" if counted else None)


_TOTEM_NOTE = "Totem: "  # starts each note about a build whose main skill a totem uses (see _assumptions)


def _font_note(keeps: Any = 1) -> str:
    """keeps: how many totems its mana pays for (needs_font)."""
    return f"Font of Mana, which works only while you stand within 4 metres of {'your totems' if keeps and keeps > 1 else 'a totem'}"


def _totem_summary(result: dict[str, Any], stats: dict[str, Any]) -> dict[str, Any] | None:
    """The totem that uses the main skill (lua/totem.lua), how many of them the build can keep up, and what those deal
    together: each one's hits, and damage over time once (hits of several totems share one bleed or ignite). That total
    only decides whether a build may go before the user's own (tuning.loses_with_totems); it is never shown as damage."""
    raw = result.get("totem")
    dps = _finite(stats.get("CombinedDPS"))
    if not isinstance(raw, dict) or dps is None:
        return None
    keeps, total = tuning.totem_deals(result, dps)
    font = (result.get("manaSustain") or {}).get("needsFont") or raw.get("needsFont")
    return {"name": str(raw.get("name") or "a totem")[:60], "held": bool(raw.get("held")), "keeps": keeps, "totems_total": total,
            **({"needs_font": keeps} if font else {})}


def _totem_notes(totem: dict[str, Any], raw: dict[str, Any]) -> list[str]:
    """What the number of a build whose main skill a totem uses means, in plain words."""
    name, keeps, bond, held = totem["name"], totem["keeps"], raw.get("bond"), totem["held"]
    one = "Boss DPS is one totem's damage"
    notes = []
    if name == "Mortar Cannon":
        notes.append(f"{one}. More cannons wouldn't add to it, as they share the grenade's cooldown. The wait before a cannon "
                     "can be placed again isn't in Path of Building; one cannon stands longer than that wait, so nothing is "
                     "taken off for it")
    elif raw.get("short"):
        notes.append(one)  # (the mana verdict says the rest)
    elif keeps > 1:
        notes.append(f"{one}. By these numbers the build can keep up to {keeps} totems standing (its limit, mana and Spirit allow "
                     "that many); each adds its hits while it reaches the boss, so damage in play is higher than this number")
    elif bond and raw.get("onlyOne"):
        notes.append(f"{one}. A support on it allows only one totem at a time")
    elif bond:
        notes.append(f"{one}. By these numbers the build pays for one totem at a time")
    elif held:
        charges = "3 Power or Endurance Charges" if name == "Spell Totem" else "3 Endurance Charges"
        notes.append(f"{one}. Each totem takes {charges} to place and charges aren't counted here, so more than one totem isn't "
                     "assumed")
    else:
        notes.append(one)
    if held and name == "Ancestral Warrior Totem":
        notes.append("Path of Building shows a higher number: it leaves out the wait between a totem's attacks and counts the "
                     "per-totem bonuses for every totem allowed")
    if held and name == "Spell Totem" and not bond:
        notes.append("the bonus Spell Totem gets from the charges spent on it (20% more damage for each Power Charge) isn't counted")
    if name.endswith("Ballista"):
        notes.append("its bolts are taken to cost no mana, as in Path of Building's data; only placing it does")
    if totem.get("needs_font"):
        notes.append(f"the mana for this comes from {_font_note(totem['needs_font'])}")
    return [_TOTEM_NOTE + n for n in notes]


def _cannon_gap(raw: Any) -> str | None:
    """Unverified when a Mortar Cannon would be gone before it can be placed again."""
    raw = raw if isinstance(raw, dict) else {}
    ready, lasts = _finite(raw.get("ready")), _finite(raw.get("lasts"))
    if ready is None or lasts is None or ready <= lasts:
        return None
    return (f"its Mortar Cannon stands {lasts:.1f} s but takes {ready:.1f} s to be placed again, which Path of Building "
            "doesn't count")


def _summarise(result: dict[str, Any]) -> dict[str, Any]:
    stats = result.get("stats") or {}
    friendly = {label: stats[key] for key, label in STAT_LABELS.items() if stats.get(key) is not None}
    summary = {
        "class": result.get("class"),
        "ascendancy": result.get("ascendancy"),
        "level": result.get("level"),
        "main_skill": result.get("mainSkill"),
        "stats": friendly,
        "passive_points_used": result.get("passivePointsUsed"),
        "passive_points_available": result.get("passivePointsAvailable"),
        "ascendancy_points_used": result.get("ascendancyPointsUsed"),
        "level_needed_for_passives": result.get("levelNeededForPassives"),
        "warnings": _with_suggestions(list(result.get("warnings") or [])),
        "pob_warnings": result.get("pobWarnings") or [],
    }
    # each weapon set's own passives, against what a character has (read by the playability check)
    sets_used, set_max = result.get("weaponSetPointsUsed"), result.get("weaponSetPointsAvailable")
    if isinstance(sets_used, list) and isinstance(set_max, (int, float)):
        summary["weapon_set_points_used"] = sets_used[:2]
        summary["weapon_set_points_available"] = set_max
    jewels = [j for j in result.get("pathJewels") or [] if isinstance(j, dict)]
    unused = [playability.path_jewel_unused(j) for j in jewels if not j.get("equipped")]
    if unused:
        summary["path_jewels_unused"] = unused
    summary["warnings"] += [playability.path_jewel_note(j) for j in jewels if j.get("equipped")] + unused
    summary["warnings"] += playability.tree_jewel_notes(result.get("treeJewels")) + playability.catalyst_note(result.get("catalysts"))
    summary["warnings"] += playability.unique_rolls_note(result.get("uniqueRolls")) + playability.legacies_note(result.get("legacies"))
    summary["warnings"] += playability.picks_note(result.get("uniquePicks"))
    summary["warnings"] += playability.surrounded_note(result.get("surroundedByOne"))
    found = playability.problems(summary, result.get("playability"))
    summary["playability"] = {"playable": not found, "problems": found}
    if playability.uses_league_point(summary):
        summary["warnings"].append(playability.LEAGUE_POINT_NOTE)
        summary["pob_warnings"] = [w for w in summary["pob_warnings"] if w != playability.POB_TOO_MANY_POINTS]
    if result.get("pathedTargets"):
        summary["pathed_targets"] = [
            {"name": t.get("name"), "type": t.get("type"), "points": t.get("cost")} for t in result["pathedTargets"]
        ]
    if result.get("items"):
        summary["items_equipped"] = result["items"]
    main_lines = _not_modelled([result.get("mainUnmodelled")])
    if main_lines:
        summary["main_skill_not_modelled"] = main_lines[0]
    split = _damage_split(result.get("damageSplit"))
    if split:
        summary["damage_split"] = split
    full = _full_dps(result.get("fullDps"))
    if full:
        summary["full_dps"] = full
    unverified, resource_note = _resource_verdict(result.get("resourceNeed"))
    sustain = _sustain_verdict(result.get("manaSustain"))
    if sustain:
        summary["cannot_sustain"] = sustain  # also a reason the number is unverified (below)
    totem = _totem_summary(result, stats)
    if totem:
        summary["totem"] = totem
        if totem["held"] and totem["name"] in TOTEM_GEMS:
            summary["main_skill"] = f"{result.get('mainSkill')} ({TOTEM_GEMS[totem['name']]} {totem['name']})"
        summary["warnings"].extend(_totem_notes(totem, result["totem"]))
    minion = _minion_damage(result.get("minionDamage"))
    if minion:  # no number rather than 0 (goal.score() gives 0 for both), nor anything said of one
        summary["damage_not_supported"] = minion
        summary["stats"] = playability.without_damage(summary["stats"])
        summary.pop("damage_split", None)
        summary.pop("full_dps", None)
        summary.pop("main_skill_not_modelled", None)  # (not_modelled still lists its lines)
        summary.pop("cannot_sustain", None)
        summary["warnings"].insert(0, _minion_note(minion))
    mastery = _mastery_note(result.get("weaponMastery"))
    if mastery:  # early: a missing one is free damage, and an imported build's warnings can be many
        summary["warnings"].insert(0, mastery)
    limited = _limited_verdict(result.get("limitedSupports"))
    if limited:
        summary["limited_supports"] = [u["gem"] for u in result["limitedSupports"]
                                       if isinstance(u, dict) and isinstance(u.get("gem"), str)][:4]
    summary["warnings"].extend(_uncounted_supports(result.get("uncountedSupports")))
    barrage = _barrage_note(result.get("barrage"))
    if barrage:
        summary["warnings"].append(barrage)
    left_out, still_counted = _left_out_buffs(None if minion else result.get("conditionalBuffs"), _finite(stats.get("CombinedDPS")))
    summary["warnings"] += left_out
    for extra in (_per_use_verdict(result.get("perUse")), limited, _barrage_verdict(result.get("barrage")), still_counted, _cannon_gap(result.get("totem")), sustain):
        if extra:
            unverified = f"{unverified}; also, {extra}" if unverified else extra
    if unverified and not minion:
        summary["unverified"] = unverified
        summary["warnings"].append(f"Unverified: {unverified}")
    elif resource_note:
        summary["resource_note"] = resource_note
    not_modelled = _not_modelled(result.get("unmodelled"))
    if not_modelled:
        summary["not_modelled"] = not_modelled
        summary["warnings"].append(
            f"Path of Building doesn't model part of {', '.join(u['gem'] for u in not_modelled)} (see not_modelled): "
            "those parts aren't in these numbers")
    sockets = _sockets(result.get("sockets"))
    if sockets:
        summary["sockets"] = sockets
        for s in sockets:
            if s.get("note") == "soul cores only" and not s["runes"]:
                summary["warnings"].append(
                    f"{s['item']} takes only soul cores, which the socket rule leaves out: its sockets are empty here, "
                    "so what they'd give isn't counted")
            elif s.get("note") == "outside the rule" and not s["runes"]:
                summary["warnings"].append(
                    f"{s['item']}'s sockets are outside the socket rule (only weapons and armour are filled): they're "
                    "empty here, so what they'd give isn't counted")
    chosen = _chosen(result.get("choices"))
    if chosen:
        summary["choices"] = chosen
        summary["choice_notes"] = _choice_notes(chosen)
    defaults = _choice_passives(result.get("choicesNotPicked"))
    if defaults:
        summary["choice_passives"] = defaults
        # one warning for them all, so they don't crowd out the others
        summary["warnings"] = [w for w in summary["warnings"] if not _CHOICE_WARNING.search(w)]
        summary["warnings"].append(f"{len(defaults)} choice passive(s) have Path of Building's first option, as no "
                                   "option was asked for (see choice_passives): ask for the one wanted")
    return summary


_CHOICE_WARNING = re.compile(r"^'.+' is a choice passive and no option was asked for")


def _choice_passives(raw: Any) -> list[str]:
    """Plain notes for choice passives no option was asked for: they have Path of Building's first one."""
    out = []
    for c in raw if isinstance(raw, list) else []:
        if isinstance(c, dict) and isinstance(c.get("choice"), str) and isinstance(c.get("option"), str):
            choice = c["choice"][:80]
            out.append(f"{choice} has Path of Building's first option, {c['option'][:80]}, as no option was asked "
                       f"for (ask for one as '{choice}: <option>')")
    return out[:12]


def _chosen(raw: Any) -> list[str]:
    """The options the build's choice passives were set to, as "<passive>: <option>"."""
    return [f"{c['choice'][:80]}: {c['option'][:80]}" for c in (raw if isinstance(raw, list) else [])
            if isinstance(c, dict) and isinstance(c.get("choice"), str) and isinstance(c.get("option"), str)][:12]


def _choice_notes(choices: Any) -> list[str]:
    """What each chosen option is and does, in plain words (its name alone says little)."""
    chosen = [c for c in (choices if isinstance(choices, list) else []) if isinstance(c, str)]
    try:
        return [_search().explain_choice(c) for c in chosen]
    except (ImportError, OSError, ValueError):  # no data index: the names alone
        return chosen


def _not_modelled(raw: Any) -> list[dict[str, Any]]:
    """Gems whose stat lines Path of Building doesn't model (the driver's `unmodelled`), tidied."""
    out = []
    for u in raw if isinstance(raw, list) else []:
        if isinstance(u, dict) and isinstance(u.get("gem"), str):
            lines: dict[str, str] = {}  # one of each line, whatever its capitals
            for line in u.get("lines") or []:
                tidy = " ".join(str(line).split())
                if tidy and "one active totem" not in tidy.casefold():  # (counted: lua/totem.lua, limit)
                    lines.setdefault(tidy.casefold(), tidy)
            if lines:
                out.append({"gem": u["gem"], "lines": list(lines.values())[:6]})
    return out


_COLOR_TO_ATTRIBUTE = {"str": "strength", "dex": "dexterity", "int": "intelligence"}


def driver_payload(build: CandidateBuild) -> dict:
    """Driver payload; if no attribute preference is given, follow the main skill gem's colour."""
    payload = build.to_driver()
    if not payload.get("attribute_preference"):
        try:
            hits = _search().search_skills(build.main_skill.name, None, 5)
            gem = next((g for g in hits if g["name"].lower() == build.main_skill.name.lower()), None)
            payload["attribute_preference"] = _COLOR_TO_ATTRIBUTE.get((gem or {}).get("color", ""))
        except Exception:  # noqa: BLE001 - best effort
            pass
    return payload


DATA_DIR = Path(__file__).resolve().parent / "data"
_viewers: dict[Path, build_links.LocalViewer] = {}


def _builds() -> build_links.BuildStore:
    return build_links.BuildStore(_saved().dir.parent)


def _viewer_setting() -> str | None:
    """EXALT_VIEWER_URL: unset for the viewer this server runs on 127.0.0.1; "off" (or empty) for no links;
    a viewer's address (e.g. a hosted copy) for the card's Open in viewer button, with the code in the link."""
    value = os.environ.get("EXALT_VIEWER_URL")
    if value is None or value.strip() in _OLD_DEFAULT_VIEWERS:
        return None
    return value.strip()


# The local Claude Desktop extension used to set this (a viewer the user served by hand); the server
# serves the viewer itself now, so an extension built before that still gets working links.
_OLD_DEFAULT_VIEWERS = {"http://localhost:8000/viewer/"}


def _close_viewers() -> None:
    """Stop the viewers this process serves (tests; the daemon threads end with the process anyway)."""
    while _viewers:
        _viewers.popitem()[1].close()


def _local_link(bid: str) -> str | None:
    """A short link to the build on the viewer served on this computer (none when links are off)."""
    setting = _viewer_setting()
    if setting is not None and (not setting or setting.lower() == "off"):
        return None
    try:
        return _viewer().link(bid)
    except Exception as exc:  # noqa: BLE001 - a link is a convenience: never fail the tool over it
        logging.getLogger(__name__).warning("no viewer link: %s", exc)
        return None


def _viewer() -> build_links.LocalViewer:
    store = _builds()
    viewer = _viewers.get(store.dir)
    if viewer is None:
        viewer = _viewers[store.dir] = build_links.LocalViewer(store)
    return viewer


def _start_page_link() -> str | None:
    """The local viewer's Start a build page, for the Start wizard's card: always the copy on this computer (it
    has the skill icons), even where a hosted viewer is set for build links; none when links are off."""
    setting = _viewer_setting()
    if setting is not None and (not setting or setting.lower() == "off"):
        return None
    try:
        return _viewer().start_link()
    except Exception as exc:  # noqa: BLE001 - a link is a convenience: never fail the tool over it
        logging.getLogger(__name__).warning("no Start page link: %s", exc)
        return None


def _start_viewer() -> None:
    """Serve the viewer from the start (in the background), so links in earlier chats work again as soon
    as the app is open, not only after the next build."""
    setting = _viewer_setting()
    if setting is not None and (not setting or setting.lower() == "off"):
        return

    def start() -> None:
        try:
            _viewer().base()
        except Exception as exc:  # noqa: BLE001
            logging.getLogger(__name__).warning("could not start the viewer: %s", exc)

    threading.Thread(target=start, name="exalt-viewer-start", daemon=True).start()


MAX_LINK = 20_000  # a hosted viewer link carries the code; the card opens links up to this long


def _full_link(bid: str, code: str) -> str | None:
    """The link the card's Open in viewer button uses: a configured viewer with the code in the fragment
    (which browsers never send to the server), else the short local link."""
    setting = _viewer_setting()
    if setting and setting.lower() != "off":
        base = setting.split("#", 1)[0]
        if base.startswith(("https://", "http://")):
            if "?" not in base and not base.endswith("/"):
                base += "/"
            link = f"{base}#build={code}"
            if len(link) <= MAX_LINK:
                return link
    return _local_link(bid)


def _compare_link(first: str, first_code: str, second: str, second_code: str) -> str | None:
    """The viewer's compare view with two builds (an improved build, then its original): a configured viewer
    with both codes in the fragment, else the short local link."""
    setting = _viewer_setting()
    if setting and setting.lower() != "off":
        base = setting.split("#", 1)[0]
        if base.startswith(("https://", "http://")):
            if "?" not in base and not base.endswith("/"):
                base += "/"
            link = f"{base}#compare={first_code},{second_code}"
            if len(link) <= MAX_LINK:
                return link
    if setting is not None and (not setting or setting.lower() == "off"):
        return None
    try:
        return _viewer().compare_link(first, second)
    except Exception as exc:  # noqa: BLE001 - a link is a convenience: never fail the tool over it
        logging.getLogger(__name__).warning("no compare link: %s", exc)
        return None


def _share(out: dict[str, Any], code: str | None, ctx: Context | None = None, card: bool = False,
           notes: dict[str, Any] | None = None, replace_notes: bool = True,
           build: dict[str, Any] | None = None) -> None:
    """Hand a build to the AI by id instead of its PoB code (codes are thousands of characters).

    Every result gets build_id (get_pob_code returns the code when the user asks for it). Where the
    build card shows the result (a card tool in an app with MCP Apps), the card fetches the code and
    link itself, so the AI gets neither; otherwise the AI gets a short viewer link and the path of a
    file holding the code.

    notes (tags, the damage split, assumptions) are kept with the build, so the local viewer shows them
    when it opens the build by id; a pasted code carries none. A plain scoring (replace_notes=False) doesn't
    replace what a run noted about the same build. build: the run's build the code was made from, kept
    beside it so a new run can start from exactly that build (start_tuning_run's build_id)."""
    if not code:
        return
    try:
        bid = _builds().put(code)
    except OSError as exc:  # can't keep it by id: hand over the code itself rather than lose the build
        logging.getLogger(__name__).warning("could not store the build: %s", exc)
        out["pob_code"] = code
        out["pob_code_note"] = f"the build couldn't be stored on this computer ({exc}), so its code is here"
        return
    out["build_id"] = bid
    if notes is not None:
        _keep_notes(bid, notes, replace_notes)
    if build is not None:
        _keep_build(bid, build)
    if card and ctx is not None and _card_shown(ctx):
        out["open_from"] = "the build card's Open in viewer button"  # the card has the link: say to use it
        return
    link = _local_link(bid)
    if link:
        out["viewer_url"] = link
    out["code_file"] = _display_path(_builds().path(bid))


def _keep_notes(bid: str | None, notes: dict[str, Any], replace: bool = True) -> None:
    if not bid:
        return
    try:
        if not replace and notes.get("not_supported"):  # notes from before this was said would hide it
            kept = _builds().get_notes(bid) or {}
            of_the_number = ("tags", "unverified", "damage_split", "full_dps", "cannot_sustain", "assumptions")
            notes, replace = {**{k: v for k, v in kept.items() if k not in of_the_number}, **notes}, True
        _builds().put_notes(bid, notes, replace=replace)
    except OSError as exc:  # the viewer just shows the build without them
        logging.getLogger(__name__).warning("could not store the build's notes: %s", exc)


def _keep_build(bid: str | None, build: dict[str, Any] | None) -> None:
    if not bid or not isinstance(build, dict):
        return
    try:
        _builds().put_build(bid, build)
    except OSError as exc:  # a run started from it imports its code instead
        logging.getLogger(__name__).warning("could not store the build: %s", exc)


def _client_name(ctx: Context | None) -> str | None:
    """The name the AI app gave when it connected (MCP clientInfo.name), if any."""
    try:
        params = ctx.session.client_params if ctx is not None else None
        info = getattr(params, "client_info", None) or getattr(params, "clientInfo", None)
        name = getattr(info, "name", None)
        return name if isinstance(name, str) else None
    except Exception:  # noqa: BLE001 - no session details
        return None


_update_told = False  # the AI is told about a newer version once per start
_app_name: str | None = None  # the app's name, once a tool with a Context has seen it (one app per server)


def _add_update(out: dict[str, Any], ctx: Context | None) -> None:
    """A newer Exalt Engine is out: the build card shows a banner (update), and the first result after the
    server starts asks the AI for one short line about it (update_note). Reads only the kept answer."""
    global _update_told, _app_name
    _app_name = _client_name(ctx) or _app_name
    try:
        found = updates.notice(_app_name)
    except Exception:  # noqa: BLE001 - never let it spoil a result
        return
    if not found:
        return
    out["update"] = found
    if not _update_told:
        _update_told = True
        out["update_note"] = ("A newer Exalt Engine is out. Tell the user once, in one short line at the end of your "
                              "reply: " + found["text"])


def _version_status(ctx: Context | None) -> dict[str, str]:
    """Which Exalt Engine this is, and whether it's the newest (updates.status)."""
    global _app_name
    _app_name = _client_name(ctx) or _app_name
    try:
        return updates.status(_app_name)
    except Exception:  # noqa: BLE001 - the version itself is always known
        return {"version": __version__, "state": "unknown", "line": f"Exalt Engine {__version__}"}


def _tells_update(fn: Any) -> Any:
    """For a tool whose dict result the build card (or the AI) shows: add the update notice to it (the card
    tools, and the tools a conversation usually starts with)."""
    @functools.wraps(fn)
    async def tool(*args: Any, **kwargs: Any) -> Any:
        out = await fn(*args, **kwargs)
        if isinstance(out, dict):
            _add_update(out, kwargs.get("ctx"))
        return out

    return tool


def _card_shown(ctx: Context) -> bool:
    try:
        return client_supports_apps(ctx)
    except Exception:  # noqa: BLE001 - no session details: treat it as a text-only app
        return False


def _display_path(path: Path) -> str:
    """Show paths under the home folder as ~/..., so the user's account name isn't sent to the AI."""
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


class EngineFailure(ToolError):
    """Path of Building itself failed (crash, timeout): not the build's fault, so nothing is recorded."""


async def _run(fn, *args):
    """Run blocking work in a thread; turn expected failures into errors the AI can read."""
    try:
        return await anyio.to_thread.run_sync(fn, *args)
    except PobCrash as exc:
        raise EngineFailure(f"Path of Building stopped working ({exc}); nothing was recorded, try again") from exc
    except (PobError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    except httpx.HTTPError as exc:
        raise ToolError(f"could not reach pathofexile.com: {exc}") from exc


# ---------------------------------------------------------------------------
# Data tools
# ---------------------------------------------------------------------------


@mcp.tool(title="Exalt Engine version", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def get_version(ctx: Context) -> dict:
    """Which version of Exalt Engine is running, and whether a newer one is out ("what version of Exalt Engine do I
    have?", "is Exalt Engine up to date?"). Scores nothing. Tell the user `line`, and `how` when there is one. With
    state "unknown" (the daily update check is off, offline or not done yet), say that you can't tell whether
    it is the newest."""
    return _version_status(ctx)


@mcp.tool(title="List classes and ascendancies", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def list_classes() -> dict:
    """List PoE2 classes and their ascendancies, exactly as Path of Building names them."""
    return await _run(_engine.request, "classes")


@mcp.tool(title="Search skill gems", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def search_skills(
    query: Annotated[str, Field(description="Words to match in name/tags/description, e.g. 'lightning projectile'.")] = "",
    tags: Annotated[list[str] | None, Field(description="Require all of these gem tags, e.g. ['spell','cold'].")] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> list[dict]:
    """Search active skill gems in Path of Building's PoE2 data."""
    return await _run(_search().search_skills, query, tags, limit)


@mcp.tool(title="Search support gems", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def search_supports(
    query: Annotated[str, Field(description="Words to match, e.g. 'chain' or 'more damage'.")] = "",
    tags: Annotated[list[str] | None, Field(description="Require all of these tags.")] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> list[dict]:
    """Search support gems in Path of Building's PoE2 data."""
    return await _run(_search().search_supports, query, tags, limit)


@mcp.tool(title="Search passive tree", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def search_passives(
    query: Annotated[str, Field(description="Words to match in node name or stats, e.g. 'chill' or 'energy shield'.")] = "",
    node_type: Annotated[str | None, Field(description="Notable, Keystone or Ascendancy.")] = None,
    ascendancy: Annotated[str | None, Field(description="Only nodes of this ascendancy, e.g. 'Stormweaver'.")] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> list[dict]:
    """Search passive tree keystones, notables and ascendancy nodes."""
    return await _run(_search().search_passives, query, node_type, ascendancy, limit)


@mcp.tool(title="Search unique items", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def search_uniques(
    query: Annotated[str, Field(description="Words to match in name or mods, e.g. 'power charge'.")] = "",
    item_type: Annotated[str | None, Field(description="Item type filter, e.g. 'Wand', 'Body Armour', 'Ring', "
                                                       "'sword' (one- and two-handed), 'quarterstaff'.")] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 20,
) -> list[dict]:
    """Search unique items (names, bases and mods). A type with no uniques at all in Path of Building's
    data (e.g. swords) is an error that says so: use a rare on a base from list_weapon_bases instead."""
    return await _run(_uniques, query, item_type, limit)


def _uniques(query: str, item_type: str | None, limit: int) -> list[dict]:
    found = _search().search_uniques(query, item_type, limit)
    if not found and item_type:
        note = _search().no_uniques_note(item_type)
        if note:
            raise ValueError(note)
    return found


@mcp.tool(title="List weapon bases", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def list_weapon_bases(
    item_type: Annotated[str | None, Field(description="e.g. 'Two Hand Sword', 'sword', 'quarterstaff', 'Bow', "
                                                       "'shield' (every kind), 'Buckler', 'Focus'.")] = None,
    query: Annotated[str, Field(description="Words to match in the name or implicit, e.g. 'parry'.")] = "",
    max_level: Annotated[int | None, Field(ge=1, le=100, description="Only bases a character of this level "
                                                                    "can wear.")] = None,
    limit: Annotated[int, Field(ge=1, le=100)] = 30,
) -> list[dict]:
    """Weapon and off-hand bases (damage, crit, attack speed, requirements, implicit); without a query,
    by type and lowest level first. Spell staves, wands and sceptres have no attack damage. A rare item names one of these as its base, e.g. {"base": "Bastard Sword", "slot": "Weapon 1"};
    the optimizer gives it realistic mods."""
    return await _run(_search().search_bases, query, item_type, max_level, limit)


@mcp.tool(title="Read patch notes", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
async def get_patch_notes(
    version: Annotated[str | None, Field(description="Part of the thread title, e.g. '1.0.0' or '0.5.5h'. Default: newest.")] = None,
    query: Annotated[str | None, Field(description="Only return lines mentioning all these words, e.g. 'Spark' or 'Stormweaver'.")] = None,
    max_chars: Annotated[int, Field(ge=1000, le=100000)] = 20000,
) -> dict:
    """Read official PoE2 patch notes from pathofexile.com (for recent buffs and nerfs)."""
    return await _run(patch_notes.get_patch_notes, version, query, max_chars)


@mcp.tool(title="List patch notes", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=True))
async def list_patch_notes(limit: Annotated[int, Field(ge=1, le=50)] = 10) -> list[dict]:
    """List the most recent official PoE2 patch-notes threads (title and URL)."""
    return await _run(patch_notes.list_patch_notes, limit)


# ---------------------------------------------------------------------------
# Build tools
# ---------------------------------------------------------------------------


@mcp.tool(title="Score a build", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
@_tells_update
async def score_build(build: CandidateBuild) -> dict:
    """Assemble a candidate build in headless Path of Building and return its key stats.

    Passives: list the keystones/notables you want; the shortest paths to them are
    allocated automatically (greedy, cheapest first). Warnings list anything PoB
    could not find or model. Use export_pob_code when you are happy with the build:
    it returns the build_id and the viewer link to show the user.
    """
    result, _code = await _build(build)
    summary = _no_damage_if_unplayable(_summarise(result))
    summary["name"] = build.name
    summary["why"] = build.why
    return summary


_STOPS_PLAY = "these would stop the build being played as built"


def _no_damage_if_unplayable(summary: dict[str, Any]) -> dict[str, Any]:
    """A build that breaks the game's rules gets no damage number (it would describe a character
    nobody can make); the problems say what to fix. A build whose sockets don't follow the rule every tuned
    build follows is said not to compare with them."""
    unruled = _socket_problems(summary)
    if unruled and not summary.get("damage_not_supported"):
        summary["warnings"].append(
            "its sockets aren't filled by the rule every tuned build follows (" + "; ".join(unruled[:4])
            + "), so this number doesn't compare with tuned builds'; optimize_build fills them by the rule")
    if _problems(summary):
        summary["stats"] = playability.without_damage(summary.get("stats") or {})
        summary.pop("damage_split", None)  # its parts would give the damage away
        summary["warnings"] = _notes_without_damage(summary.get("warnings"))
        summary.pop("full_dps", None)
        summary["playability"]["note"] = (_STOPS_PLAY if summary.get("damage_not_supported") else
                                          "no damage is shown until these are fixed")
    return summary


@mcp.tool(title="Export Path of Building code", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def export_pob_code(build: CandidateBuild) -> dict:
    """Build the candidate in Path of Building and store it: returns its build_id, a viewer link, the
    file holding its PoB code (plus headline stats). get_pob_code returns the code text if the user asks."""
    result, code = await _build(build)
    out = {"name": build.name, "summary": _no_damage_if_unplayable(_summarise(result))}
    _share(out, code, notes=_summary_notes(out["summary"], enabled=_enabled(result.get("conditions"))),
           replace_notes=False)
    return out


async def _build(build: CandidateBuild) -> tuple[dict[str, Any], str]:
    """Score a candidate in PoB; return the raw result and its PoB code (name and 'why' in the Notes tab)."""
    result = await _run(_engine.score, driver_payload(build))
    xml = result.pop("xml", None)
    if not xml:
        raise ToolError("Path of Building returned no build")
    return result, pobcode.encode(_inject_notes(xml, build))


@mcp.tool(title="Score a Path of Building code", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
@_tells_update
async def score_pob_code(
    code: Annotated[str, Field(description="A Path of Building PoE2 export code.", max_length=2_000_000)],
) -> dict:
    """Recalculate an existing PoB code (e.g. a community build) and return its key stats and a viewer link."""
    try:
        xml = pobcode.decode(code)
    except pobcode.PobCodeError as exc:
        raise ToolError(f"invalid PoB code: {exc}") from exc
    if "<PathOfBuilding2" not in xml[:2000]:
        raise ToolError("this is not a Path of Building PoE2 build")
    result = await _run(_engine.score_xml, xml)
    result.pop("xml", None)
    xml = result.pop("mendedXml", None) or xml  # (with its Time-Lost jewels' words back, the code shared is the one scored)
    summary = _summarise(result)
    if _problems(summary):
        summary["playability"]["note"] = _STOPS_PLAY + (
            "" if summary.get("damage_not_supported") else
            "; its damage is shown because it is an existing build, not one of yours")
    _share(summary, pobcode.encode(xml), notes=_summary_notes(summary, enabled=_enabled(result.get("conditions"))),
           replace_notes=False)
    return summary


def _known_nodes() -> frozenset[int] | None:
    """The passive node ids the engine's Path of Building has, for the importer to leave out the ones it doesn't
    (a code from a newer Path of Building). The importer calls it, in its thread, only once a code has passives.
    None when Path of Building can't say: every node is kept, as before."""
    try:
        return _engine.tree_node_ids() or None
    except Exception:  # noqa: BLE001 - the check is a help; the import goes on without it
        logging.getLogger(__name__).warning("couldn't list the passive tree's nodes", exc_info=True)
        return None


@mcp.tool(title="Import a Path of Building code", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
@_tells_update
async def import_pob_code(
    code: Annotated[str, Field(description="A Path of Building PoE2 export code (not a link).", max_length=2_000_000)],
) -> dict:
    """Turn a PoB code (e.g. a community build the user pastes) into a candidate build that
    score_build, optimize_build and add_concept accept. Lists what could not be carried over."""
    from . import pob_import

    try:
        result = await anyio.to_thread.run_sync(pob_import.import_pob_code, code, _known_nodes)
    except pob_import.PobImportError as exc:
        raise ToolError(f"could not import this PoB code: {exc}") from exc
    result = await _with_working_totem(result)
    out = {"build": _compact(result.build), "summary": result.summary, "warnings": result.warnings}
    out["note"] = ("Uniques keep their rolls and own lines and rares their mods, but not what corruption or enchantments gave a unique, and rare weapons and armour count at 20% "
                   "quality (wands, staves and sceptres have none here). Its tree jewels, corrupted gems and catalysts are kept as they are, "
                   "but not everything can be, so the imported build often scores below the original; the warnings list what changed.")
    if minion := await _uncounted_minion(result.build):
        out["damage_not_supported"] = _minion_note(minion)
    return out


@mcp.tool(title="Get a build's PoB code", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
async def get_pob_code(
    build_id: Annotated[str, Field(max_length=120, description="A build_id from another tool's result, or a saved build's id.")],
) -> dict:
    """The Path of Building code of a build, only for when the user asks for the code itself (it is
    thousands of characters: don't paste it otherwise; the viewer link or the build card is enough)."""
    code = await _code_for(build_id)
    out: dict[str, Any] = {"pob_code": code}
    _share(out, code)
    return out


async def _code_for(build_id: str) -> str:
    if build_links.valid_id(build_id):
        code = await anyio.to_thread.run_sync(_builds().get, build_id)
        if code:
            return code
        raise ToolError(f"build {build_id} isn't on this computer any more (builds are kept for 30 days)")
    record = await _saved_call(_saved().get, build_id)  # a saved build's id
    code = record.get("pob_code")
    if not isinstance(code, str) or not code:
        raise ToolError(f"saved build {build_id} has no PoB code")
    return code


@mcp.tool(
    name="card_build_links", title="Build card: code and link",
    description="Used by the build card only: a build's PoB code and viewer link, for its Copy and Open buttons, "
                "its class or ascendancy portrait and its main skill's icon.",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    meta={"ui": {"resourceUri": BUILD_CARD_URI, "visibility": ["app"]}},
)
async def card_build_links(
    build_id: Annotated[str, Field(max_length=20)],
    class_name: Annotated[str | None, Field(max_length=40)] = None,
    ascendancy: Annotated[str | None, Field(max_length=40)] = None,
    skill: Annotated[str | None, Field(max_length=80, description="The main skill, for its icon.")] = None,
    compare_with: Annotated[str | None, Field(max_length=20, description="Another build's id (the original an improved build is measured against, or the run's answer beside a runner-up): adds compare_url, the two side by side in the viewer.")] = None,
) -> dict:
    if not build_links.valid_id(build_id) or (compare_with is not None and not build_links.valid_id(compare_with)):
        raise ToolError("not a build id")
    code = await anyio.to_thread.run_sync(_builds().get, build_id)
    if not code:
        raise ToolError("this build isn't on this computer any more")
    if compare_with is not None:
        other = await anyio.to_thread.run_sync(_builds().get, compare_with)
        if not other:
            raise ToolError("the build to compare with isn't on this computer any more")
        url = await anyio.to_thread.run_sync(_compare_link, build_id, code, compare_with, other)
        return {"build_id": build_id, "compare_with": compare_with, "compare_url": url}
    # a small picture kept on this computer (portraits.py), as a data: URL: the card loads nothing from
    # the internet. None (no download yet, offline, switched off): the card keeps its initials
    portrait = await anyio.to_thread.run_sync(lambda: portraits.data_uri(class_name, ascendancy))
    # the main skill's icon the same way (icons.py); None: the card shows the skill's name alone
    skill_icon = await anyio.to_thread.run_sync(lambda: icons.data_uri(skill))
    return {"build_id": build_id, "pob_code": code, "viewer_url": _full_link(build_id, code), "portrait": portrait,
            "skill_icon": skill_icon}


def _inject_notes(xml: str, build: CandidateBuild) -> str:
    """Put the build name and the 'why' into PoB's Notes tab."""
    from xml.sax.saxutils import escape

    why = (build.why or "").strip()  # no heading without a reason under it
    text = (f"{build.name}\n\n" + (f"Why this breaks the game:\n{why}\n\n" if why else "")
            + "Generated with Exalt Engine (unofficial; not affiliated with Grinding Gear Games).")
    notes = f"<Notes>{escape(text)}</Notes>"
    if re.search(r"<Notes\s*/>", xml):
        return re.sub(r"<Notes\s*/>", lambda _m: notes, xml, count=1)
    if re.search(r"<Notes>.*?</Notes>", xml, re.S):
        return re.sub(r"<Notes>.*?</Notes>", lambda _m: notes, xml, count=1, flags=re.S)
    return xml.replace("</PathOfBuilding2>", f"\t{notes}\n</PathOfBuilding2>", 1)


# ---------------------------------------------------------------------------
# Saved builds (favourites on the user's own computer)
# ---------------------------------------------------------------------------


def _saved() -> SavedBuilds:
    return SavedBuilds()


async def _saved_call(fn, *args):
    try:
        return await anyio.to_thread.run_sync(fn, *args)
    except SavedBuildError as exc:
        raise ToolError(str(exc)) from exc
    except OSError as exc:
        raise ToolError(
            f"could not use the saved-builds folder ({_display_path(_saved().dir)}): {exc.strerror or exc}"
        ) from exc


@mcp.tool(title="Save a build", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False))
@_tells_update
async def save_build(
    build: CandidateBuild,
    note: Annotated[str, Field(max_length=500, description="Optional note, e.g. 'league starter' or 'try with Headhunter later'.")] = "",
) -> dict:
    """Save a build to the user's favourites (a folder on their computer). Scores it first so the saved copy has stats and a PoB code."""
    result, code = await _build(build)
    summary = _no_damage_if_unplayable(_summarise(result))
    record = {
        "build": build.model_dump(by_alias=True, mode="json"),
        "summary": summary,
        "pob_code": code,
        "note": note.strip(),
        "exalt_engine_version": __version__,
        "score_version": SCORE_VERSION,
    }
    entry = await _saved_call(_saved().save, record)
    out = {"saved": entry, "folder": _display_path(_saved().dir)}
    _share(out, code, notes=_saved_notes(summary), replace_notes=False)
    return out


@mcp.tool(title="List saved builds", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
@_tells_update
async def list_saved_builds(
    query: Annotated[str, Field(max_length=200, description="Only builds whose name, class, ascendancy, skill or note contain all these words.")] = "",
    limit: Annotated[int, Field(ge=1, le=100)] = 30,
) -> dict:
    """List the user's saved builds, newest first (id, name, class, skill, headline stats, note)."""
    builds, unreadable = await _saved_call(_saved().list, query)
    out: dict[str, Any] = {"total": len(builds), "builds": builds[:limit], "folder": _display_path(_saved().dir)}
    if len(builds) > limit:
        out["more"] = f"{len(builds) - limit} older builds not shown; raise limit or narrow the query"
    if any(b.get("old_score") for b in builds[:limit]):
        out["score_note"] = ("Builds marked old_score were saved before Exalt Engine scored skills Path of Building "
                             "shows per use per second, so their Boss DPS may be damage per use and can't be "
                             "compared with the others; open and score one again to compare")
    if unreadable:
        out["unreadable_files"] = unreadable
    return out


@mcp.tool(title="Open a saved build", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False), meta=_CARD_META)
@_tells_update
async def load_saved_build(
    build_id: Annotated[str, Field(max_length=120, description="The saved build's id ('id' from save_build or list_saved_builds), not the b... build_id.")],
    ctx: Context,
) -> dict:
    """Load a saved build: the candidate build (ready for score_build), its stats when saved, and its
    build_id for get_pob_code (and a viewer link, in apps without the build card).

    Stats are from when it was saved; call score_build on `build` to recalculate with the current game data.
    """
    record = await _saved_call(_saved().get, build_id)
    code = record.pop("pob_code", None)
    record["saved_id"] = build_id
    if not isinstance(record.get("score_version"), int) or record["score_version"] < SCORE_VERSION:
        record["score_note"] = _OLD_SCORE
    summary = record.get("summary")
    if isinstance(summary, dict) and summary.get("choices"):
        summary["choice_notes"] = _choice_notes(summary["choices"])  # one saved before 0.1.5 has only the names
    _share(record, code if isinstance(code, str) else None, ctx, card=True, notes=_saved_notes(record.get("summary")),
           replace_notes=False)
    return record


def _saved_notes(summary: Any) -> dict[str, Any] | None:
    """What the viewer says beside a saved build: only that its damage isn't counted, where the code itself says 0."""
    minion = _minion_damage(summary.get("damage_not_supported")) if isinstance(summary, dict) else None
    return {"not_supported": _minion_note(minion)} if minion else None


@mcp.tool(title="Delete a saved build", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False))
async def delete_saved_build(
    build_id: Annotated[str, Field(max_length=120, description="The saved build's id ('id' from save_build or list_saved_builds), not the b... build_id.")],
) -> dict:
    """Delete one saved build. Only do this when the user asks."""
    await _saved_call(_saved().delete, build_id)
    return {"deleted": build_id}


# ---------------------------------------------------------------------------
# Optimizer and tuning runs
# ---------------------------------------------------------------------------

RUN_GUIDE = (
    "A full run is about 11 tool calls (up to 5 first passes, then up to 6 tuning rounds), "
    "each taking about 25-35 seconds, so roughly 5 minutes plus your thinking time. A run that starts from the "
    "user's own or a popular build takes 10 to 15 minutes: 1 to 2 minutes a call, and up to 3 for the original. "
    "Tell the user this before you start."
)
_HEADLINE = ("combined_dps", "hit_dps", "dot_dps", "life", "energy_shield", "effective_hp",
             "fire_res", "cold_res", "lightning_res", "chaos_res", "armour", "evasion")
_SURVIVABLE_DEFAULT_LIFE = 3000
_SURVIVABLE_DEFAULT_ES = 4000
_MAX_GEM_LEVEL = GEM_LEVEL_IN_PLAY  # the highest level a gem reaches in play (beyond that only "+levels" mods)
_MAX_GEM_QUALITY = GEM_QUALITY_IN_PLAY
_MAX_CHANGES_SHOWN = 30
_run_locks: dict[str, anyio.Lock] = {}
_stores: dict[Path, RunStore] = {}


def _runs() -> RunStore:
    base = _saved().dir.parent
    if base not in _stores:
        _stores[base] = RunStore(base)
    return _stores[base]


def _check_realistic(build: CandidateBuild, goal_key: str | None = None) -> None:
    """Refuse, before any optimizing, builds the optimizer can't make honest: gems above their real
    level or quality (an imported build's corrupted gem reaches more quality), or config that changes the enemy the
    goal is measured against."""
    gems = [("main skill", build.main_skill), *([("totem", build.main_skill.totem)] if build.main_skill.totem else []),
            *(("support", ref) for ref in build.main_skill.supports if not isinstance(ref, str)),
            *(("gem", ref) for group in build.other_skills for ref in group.gems if not isinstance(ref, str))]
    problems = [f"{what} {gem.name} is level {gem.level} (at most {_MAX_GEM_LEVEL})" for what, gem in gems
                if gem.level > _MAX_GEM_LEVEL]
    if problems:
        problems.append("for higher skill levels use '+# to Level of all ... Skills' item mods instead")
    most = [_MAX_GEM_QUALITY if gem.corrupted is None else CORRUPTED_GEM_QUALITY for _what, gem in gems]
    problems += [f"{what} {gem.name} has {gem.quality}% quality (at most {limit}%)"
                 for (what, gem), limit in zip(gems, most) if gem.quality > limit]
    enemy = get_goal(goal_key).enemy_overrides(build.config)
    if enemy:
        problems.append("config changes the enemy the goal is measured against (remove " + ", ".join(enemy) + ")")
    if problems:
        raise ToolError("not a realistic build: " + "; ".join(problems))


def _short(changes: list[str]) -> list[str]:
    if len(changes) <= _MAX_CHANGES_SHOWN:
        return changes
    return changes[:_MAX_CHANGES_SHOWN] + [f"... and {len(changes) - _MAX_CHANGES_SHOWN} more"]


def _headline(stats: dict[str, Any]) -> dict[str, Any]:
    return {k: stats[k] for k in _HEADLINE if k in stats}


def _problems(summary: dict[str, Any]) -> list[dict[str, str]]:
    return list((summary.get("playability") or {}).get("problems") or [])


def _broken_reason(summary: dict[str, Any], build: CandidateBuild, score: float) -> str | None:
    main = build.main_skill.name
    for w in summary.get("warnings") or []:
        if w.startswith(f"unknown gem '{main}'"):
            return f"the main skill '{main}' is not a known gem"
    if minion := summary.get("damage_not_supported"):  # before any shortage: fixing that wouldn't give it a number
        return _minion_refusal(minion, main)
    found = _problems(summary)
    if found:
        return playability.sentence(found)
    if not score > 0:
        return f"the main skill '{main}' deals no damage in Path of Building"
    return None


async def _plain_summary(build: CandidateBuild, goal_key: str | None = None) -> dict[str, Any]:
    """The build scored as written (no optimizing, about a second)."""
    result = await _run(_engine.score, get_goal(goal_key).apply(driver_payload(build)))
    result.pop("xml", None)
    return _summarise(result)


async def _precheck(build: CandidateBuild, goal_key: str | None = None, fair_test: bool = False) -> None:
    """Refuse, before the time spent optimizing, a build the optimizer can't make playable: too many
    passive or ascendancy points, the main skill without its weapon, gems above the character's
    level. Nothing is scored or recorded, and no damage number is shown for the illegal version.
    With fair_test (a tuning run's concepts), also one that wouldn't test what it was designed as: an
    item it asks for isn't equipped (Perforate's second sword), or its tree leaves many points unspent."""
    summary = await _engine_retry(_plain_summary, build, goal_key)
    if minion := summary.get("damage_not_supported"):
        raise DamageNotCounted(_minion_refusal(minion, build.main_skill.name))
    unreachable = [w for w in summary.get("warnings") or [] if _PASSIVE_PROBLEM.search(w)]
    found = playability.structural(_problems(summary))
    unfair = _unfair_test(summary) if fair_test else []
    if unreachable or found or unfair:
        parts = ([f"passives it asks for can't be allocated: {'; '.join(unreachable)}"] if unreachable else []) + (
            [playability.sentence(found)] if found else []) + unfair
        raise SetupRefused("; ".join(parts))


# Points a concept's tree may leave unspent and still be a fair test against the others.
UNSPENT_POINTS = 8
_UNEQUIPPED = re.compile(r"^item '(.+)' (is not equipped|cannot go in slot)")


def _unfair_test(summary: dict[str, Any]) -> list[str]:
    """Why a concept wouldn't be a fair test (all concepts are compared as equals): items it asks for that
    aren't equipped, and a tree that leaves points unspent (a thinner tree loses for that alone)."""
    out = []
    unequipped = sorted({m.group(1)[:80] for w in summary.get("warnings") or [] if (m := _UNEQUIPPED.search(w))})
    if unequipped:
        out.append(f"invalid test: {', '.join(unequipped)} isn't equipped, so the build it describes isn't the one "
                   "tested (check its slot; a second two-handed weapon needs Giant's Blood)")
    used, available = summary.get("passive_points_used"), summary.get("passive_points_available")
    if isinstance(used, int) and isinstance(available, int) and available - used > UNSPENT_POINTS:
        out.append(f"invalid test: its tree uses {used} of {available} passive points; add passives for the other "
                   f"{available - used} (every concept gets about the same tree, so a thin one loses for that alone)")
    return out


# Warnings about passives the build asks for but can't have: it wouldn't be the build that was designed.
# That includes an option of a choice passive (Bait and Switch) that's unknown, ambiguous or clashes with
# another. A choice passive no option was asked for isn't refused: its result says it has PoB's first option.
_PASSIVE_PROBLEM = re.compile(r"^unknown passive|^passive '.+' (cannot be reached|belongs to a different ascendancy|"
                              r"needs '.+' set to|needs an option)|^'.+' and '.+' are both options of|"
                              r"^'.+' is an option of several choice passives")


class DamageNotCounted(ToolError):
    """The main skill's damage is its companion's or minions', which isn't counted: not a mistake sending the build again can
    fix, so nothing is recorded and no try is used."""


class SetupRefused(ToolError):
    """The build can't be used as written (a setup mistake): nothing is scored or recorded."""


async def _engine_retry(fn, *args, **kwargs):
    """Path of Building stopping (crash, timeout) is the engine's fault, not the build's: try once more."""
    try:
        return await fn(*args, **kwargs)
    except EngineFailure:
        logging.getLogger(__name__).warning("Path of Building stopped; trying once more")
        return await fn(*args, **kwargs)


def _flagged_conditions(conditions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Settings the build switches on without anything in it creating them, or that do nothing."""
    out = []
    for c in conditions or []:
        if c.get("value") in (None, False, 0, ""):
            continue
        if c.get("source_check") == "none":
            out.append({**c, "flag": "nothing in the build seems to create this; the DPS may be inflated"})
        elif c.get("used") is False:
            out.append({**c, "flag": "has no effect on this build"})
    return out


def _progress_relay(ctx: Context | None, label: str):
    """A callback for the PoB worker thread that shows the app a loading line (loading.py): the real stage in
    plain words, now and then with a light line, at most one every few seconds. Only in progress
    notifications (none unless the app asked for them), never in the result; a counter, no total, so no
    percentage."""
    if ctx is None:
        return None
    pacer = loading.Pacer(label)

    def relay(done: float, total: float, message: str) -> None:
        try:
            due = pacer.feed(message)
            if due:
                anyio.from_thread.run(ctx.report_progress, float(due[0]), None, due[1])
        except Exception:  # noqa: BLE001 - progress is best effort
            pass

    return relay


async def _optimized(
    build: CandidateBuild,
    ctx: Context | None,
    label: str,
    constraints: dict[str, Any] | None = None,
    goal_key: str | None = None,
    locked_mods: dict[str, list[str]] | None = None,
    own_runes: bool = True,
    own_code: str | None = None,
    totems: int | str | None = None,
) -> dict[str, Any]:
    """Optimize a build (realistic rares, supports), then score the winner through the normal path.

    Returns the winning CandidateBuild and its summary, PoB code, score and the runners-up.
    Re-scoring the winner the normal way means every number the loop compares is one that
    score_build would reproduce. own_code (the code an improve run was given): that build, scored as its own code has it (the build format
    can't hold its uniques' enchantments, its items' own quality and more), is one of the versions to choose from (see _with_own_build).
    totems: also make the version of it that pays for this many totems ("own": as many as it keeps up as it comes); it comes back as
    `other_totems`, for the caller (or, with own_code, _with_own_versions) to say which goes first.
    """
    from .optimize import optimize_build as run_optimizer

    goal = get_goal(goal_key)
    options = {**goal.optimizer_options(), "top_n": 3, "max_evaluations": MAX_EVALUATIONS,
               "sustain_evaluations": SUSTAIN_EVALUATIONS}
    if constraints:
        options["constraints"] = constraints
    if locked_mods is not None:
        options["locked_mods"] = locked_mods
    if totems:
        options["totems"] = totems
    payload = goal.apply(driver_payload(build))
    relay = _progress_relay(ctx, label)
    opt = await _run(lambda: run_optimizer(_engine, build, options, relay, driver_build=payload))
    variants = opt.get("variants") or []
    if not variants:
        raise ToolError("the optimizer returned no build")
    try:
        best_build = CandidateBuild.model_validate(variants[0]["build"])
        # Carry the goal's settings in the build, so score_build on it reproduces this score.
        best_build = best_build.model_copy(update={"config": {**best_build.config, **goal.config}})
    except ValueError as exc:
        raise ToolError(f"the optimizer produced a build that doesn't validate: {exc}") from exc
    final = await _run(_engine.score, goal.apply(driver_payload(best_build)))
    xml = final.pop("xml", None)
    if not xml:
        raise ToolError("Path of Building returned no build")
    summary = _with_target(_summarise(final), variants[0])
    score = goal.score(summary)
    as_imported, imported_sustains = None, None
    if own_runes and build.runes:
        # its own runes and soul cores (an imported build's): the build as it came, beside the one under the
        # rule. A build whose sockets already follow the rule (one the engine made, sent back) had nothing
        # replaced, so it has no number as imported.
        own = await _run(_engine.score, goal.apply(driver_payload(build)))
        own.pop("xml", None)
        own_summary = _summarise(own)
        if _socket_problems(own_summary):
            as_imported = goal.score(own_summary)
            imported_sustains = "cannot_sustain" not in own_summary
    runners_up = []
    best_changes = set(variants[0].get("changes") or [])
    top, top_summary = _paid_for_mana(variants, summary)
    paid = top_summary is not None
    sustain = opt.get("sustain") if isinstance(opt.get("sustain"), dict) else None
    # paying for its mana costs more than the limit: the most damaging build is the answer (variants[0]), and the
    # one that sustains comes right after it
    over_limit = bool(sustain and sustain.get("over_limit") and summary.get("cannot_sustain") and len(variants) > 1
                      and not _problems(_summarise(variants[1].get("result") or {})))
    for v in variants[1:]:
        variant = _summarise(v.get("result") or {})
        if _problems(variant):
            continue  # an unplayable variant is no runner-up
        stats = variant.get("stats") or {}
        row = {"score": goal.score({"stats": stats}),
               "differs_from_best": [c for c in v.get("changes") or [] if c not in best_changes],
               "stats": _headline(stats)}
        if variant.get("unverified"):
            row["unverified"] = variant["unverified"]  # its number counts something Path of Building can't
        if variant.get("cannot_sustain"):
            row["cannot_sustain"] = variant["cannot_sustain"]  # also why it's unverified
        if v is top and paid:
            row["note"] = "the most damaging build found, before paying for its mana, which may not sustain"
        if v is variants[1] and over_limit:
            row["note"] = "the version that pays for its mana, at the damage it costs"
        runners_up.append(row)
    changes = list(variants[0].get("changes") or [])  # includes invalid mods it removed
    fix = None
    if over_limit:
        other = variants[1]
        paid_summary = _with_target(_summarise(other.get("result") or {}), other)
        fix = _over_limit_fix(score, goal.score(paid_summary), sustain,
                              [c for c in other.get("changes") or [] if c not in best_changes])
        fix["other_version"] = _other_version(other, goal.score(paid_summary), score, sustains=True,
                                              unverified=tuning.other_reason(paid_summary.get("unverified")))
        if paid_summary.get("totem"):  # (the version it's ranked by, for tuning.totems_total)
            fix["totems_total"] = paid_summary["totem"]["totems_total"]
            fix["other_version"]["totem"] = paid_summary["totem"]
        if why := tuning.other_reason(paid_summary.get("unverified")):
            fix["other_unverified"] = why  # so it isn't the number this build is ranked by
    elif paid:
        before = top_summary
        # (only a second roll's version reaches every target asked for, and its mana may not last: optimizer.lua, M.choose)
        reaches = top.get("constraints_met") is True and variants[0].get("constraints_met") is False and not _problems(top_summary)
        fix = _sustain_fix(goal.score({"stats": before.get("stats") or {}}), score, before.get("stats") or {},
                           summary.get("stats") or {}, [c for c in changes if c not in set(top.get("changes") or [])],
                           sustain, reaches)
        # the optimizer's sustain fix, or (when that found nothing better) another of the search's support sets
        fix["found_by"] = "sustain fix" if variants[0].get("role") == "sustain fix" else "another support set"
        if (reaches or fix["cost_pct"] > SHOW_BOTH_ABOVE) and not _problems(top_summary):
            fix["other_version"] = _other_version(top, fix["damage_before"], score, sustains=False,
                                                  unverified=tuning.other_reason(top_summary.get("unverified")))
            if reaches:
                fix["other_version"]["what"] = ("the version that reaches every target asked for: its mana may not sustain by "
                                                "Path of Building's numbers")
                fix["other_version"]["reaches_targets"] = True
        if why := tuning.other_reason(top_summary.get("unverified")):
            fix["other_unverified"] = why
    elif sustain and sustain.get("timed_out"):
        pass  # said below
    elif sustain and sustain.get("needed") and not sustain.get("fixed") and summary.get("cannot_sustain"):
        summary["warnings"].append(
            "The optimizer found no change that pays for its mana (cheaper supports, mana regeneration, leech, "
            "maximum mana or flask charges on its rares): at best it stayed "
            f"{_finite(sustain.get('deficit_after')) or 0:,.1f} a second short")
    if sustain and sustain.get("timed_out") and (fix or summary.get("cannot_sustain")):
        summary["warnings"].append(
            "The optimizer ran out of time while it was paying for its mana: this computer ran slower than the search "
            "allows for, so " + ("a faster one may find a version that pays for less damage" if fix else
                                 "a faster one may find a version that can"))
    if fix and imported_sustains is not None:
        fix["imported_sustains"] = imported_sustains  # the build as it came: which version it's compared with
    if opt.get("main_skill_changed"):
        summary["warnings"].append("Some versions the optimizer made were left out: their gear or supports changed "
                                   "the main skill Path of Building scores")
    many = opt.get("all_totems") if isinstance(opt.get("all_totems"), dict) else {}
    if many.get("timed_out"):
        summary["warnings"].append(
            f"The optimizer ran out of time before it finished its version that pays for several totems ({many.get('target')} asked "
            "for): a faster computer may find a better one")
    out = {
        "build": best_build,
        "summary": summary,
        "score": score,
        "pob_code": pobcode.encode(_inject_notes(xml, best_build)),
        "changes": changes,
        "runners_up": runners_up,
        "conditions": final.get("conditions") or opt.get("conditions") or [],
        "constraint_report": variants[0].get("constraint_report"),
        "constraints_met": variants[0].get("constraints_met"),
        "sustain_fix": fix,
        "as_imported": as_imported,
        "socket_problems": _socket_problems(summary),
        "search": {"evaluations": opt.get("evaluations"), "seconds": opt.get("elapsed_s"),
                   "stopped_early": opt.get("stopped_early"), "timed_out": opt.get("timed_out"),
                   **({"sustain": sustain} if sustain and sustain.get("needed") else {}),
                   **({"all_totems": {k: v for k, v in many.items() if k != "variant"}} if many else {})},
    }
    if many.get("variant") and (version := await _all_totems_version(many, goal, out)):
        # (what is said of the search itself holds for both)
        version["summary"]["warnings"] += [w for w in summary["warnings"] if w.startswith(_OF_THE_SEARCH)]
        out["other_totems"] = version
    if not own_code:
        return out
    own = await _as_given(own_code, build, goal)
    return _with_own_versions(out, own, await _own_supports(own, goal, ctx))


def _with_target(summary: dict[str, Any], variant: dict[str, Any]) -> dict[str, Any]:
    """The summary with what the version lacks for the number of totems it was to pay for: `target`, `target_short` (each
    kind in its own unit) and `totems_paid`."""
    all_up = variant.get("totems")
    if isinstance(all_up, dict) and summary.get("totem"):
        summary["totem"] = {**summary["totem"], "target": all_up.get("target"), "target_short": dict(all_up.get("short") or {}),
                            "totems_paid": all_up.get("paid") is True}
    return summary


_OF_THE_SEARCH = ("Some versions the optimizer made", "The optimizer ran out of time before")


async def _all_totems_version(made: dict[str, Any], goal: Any, one: dict[str, Any]) -> dict[str, Any] | None:
    """The version of a build that pays for several totems (lua/optimizer.lua, all_totems), scored the usual way like the
    one made for one totem (`one`), in the same form. None when it isn't a build to choose: one that can't be played, or
    that scored again doesn't keep up several."""
    variant = made["variant"]
    try:
        build = CandidateBuild.model_validate(variant["build"])
        build = build.model_copy(update={"config": {**build.config, **goal.config}})
        final = await _run(_engine.score, goal.apply(driver_payload(build)))
        xml = final.pop("xml")
        summary = _with_target(_summarise(final), variant)
        code = pobcode.encode(_inject_notes(xml, build))
    except EngineFailure:
        raise
    except (ToolError, KeyError, TypeError, ValueError):
        logging.getLogger(__name__).warning("the version for several totems couldn't be scored", exc_info=True)
        return None
    score = goal.score(summary)
    if _broken_reason(summary, build, score) or summary.get("unverified") or _socket_problems(summary) or (
            summary.get("totem") or {}).get("keeps", 1) < 2 or (one["constraints_met"] and variant.get("constraints_met") is False):
        return None
    return {**one, "build": build, "summary": summary, "score": score, "pob_code": code, "changes": list(variant.get("changes") or []),
            "runners_up": [], "conditions": final.get("conditions") or one["conditions"],
            "constraint_report": variant.get("constraint_report"), "constraints_met": variant.get("constraints_met"),
            "sustain_fix": None, "socket_problems": [], "made_for": int(made.get("reached") or 0)}


async def _as_given(code: str, build: CandidateBuild, goal: Any) -> dict[str, Any] | str:
    """The user's own code scored as it is, against the goal's enemy and by the same rules as every other build
    (or why it can't be: the re-tuned build then stands alone)."""
    from .benchmark import reset_keys

    try:
        source = code if code.lstrip().startswith("<") else pobcode.decode(code)
        result = await _run(lambda: _engine.score_xml(source, goal.config, reset_keys(goal), conditions=True))
    except (ToolError, pobcode.PobCodeError):
        logging.getLogger(__name__).warning("the user's own code couldn't be scored as it is", exc_info=True)
        return "Path of Building couldn't score it"
    xml = result.pop("xml", None)
    totem, scored = build.main_skill.totem, result.get("totem")
    scored = scored.get("name") if isinstance(scored, dict) and scored.get("held") else None
    if xml and _skill_key(result.get("mainSkill")) == _skill_key(build.main_skill.name) and scored != (totem and totem.name):
        return (f"its code scores {build.main_skill.name} " + (f"used by {scored}" if scored else "without its totem")
                + ", which this one doesn't")
    if not xml or _skill_key(result.get("mainSkill")) != _skill_key(build.main_skill.name):
        return f"its code is set to score {result.get('mainSkill') or 'no skill'}, not {build.main_skill.name}"
    summary = _summarise(result)
    problems = _problems(summary)
    if problems and all(p.get("kind") == "spirit" for p in summary["playability"]["problems"]):
        # Path of Building can count Spirit short: they play it, so that alone is said, not a reason to refuse it
        summary.setdefault("warnings", []).append(f"Path of Building's check of your own build: "
                                                  f"{playability.sentence(problems)}")
        summary["playability"] = {**summary["playability"], "problems": []}
    return {"build": build, "summary": summary, "score": goal.score(summary), "xml": xml, "source": source, "mana": result.get("manaSustain"),
            "conditions": result.get("conditions") or []}


def _own_skipped(own: dict[str, Any] | str) -> str | None:
    """Why the user's own build can't be compared with the re-tuned one, if it can't."""
    if isinstance(own, str):
        return own
    return _broken_reason(own["summary"], own["build"], own["score"]) or tuning.other_reason(
        own["summary"].get("unverified"))


async def _own_supports(own: dict[str, Any] | str, goal: Any, ctx: Context | None) -> list[dict[str, Any]]:
    """The user's own build with other supports on its main skill and nothing else changed (lua/optimizer.lua
    ownSupports): the most damaging version that is short of no more mana than theirs, and, when theirs doesn't last,
    the best one whose mana does. When theirs keeps up several totems, a set still pays for them all. Each is its own code scored again, like _as_given's, with `swaps`. Empty when there's
    nothing better, or theirs can't be compared; a search that fails leaves the answer as it was without it."""
    from .benchmark import reset_keys

    if _own_skipped(own):
        return []
    relay = _progress_relay(ctx, "trying other supports on your own build")
    try:
        options = {**goal.optimizer_options(), "max_evaluations": MAX_EVALUATIONS, "totems": "own",
                   "stays_when_idle": _conditional_supports()}
        found = await _run(lambda: _engine.own_supports(own["source"], options, relay, goal.config, reset_keys(goal)))
    except (ToolError, OSError, ValueError):
        logging.getLogger(__name__).warning("other supports couldn't be tried on the user's own build", exc_info=True)
        own.setdefault("notes", []).append(
            "Other supports couldn't be tried on your own build: Path of Building stopped or failed")
        return []
    if found.get("timed_out"):
        own.setdefault("notes", []).append(
            "Trying other supports on your own build ran out of time on this computer, so a better set may exist")
    lasts = "cannot_sustain" not in own["summary"]
    out = []
    for found_set in found.get("sets") or []:
        swaps = [{**x, "did": _support_line(x["from"]), "gives": _support_line(x["to"])} for x in found_set["swaps"]]
        built = _with_swaps(own["build"], swaps)
        version = await _as_given(found_set["xml"], built, goal)
        if _own_skipped(version):
            continue
        sustains = "cannot_sustain" not in version["summary"]
        if (found_set["role"] == "lasts" or lasts) and not sustains or (
                found_set["role"] != "lasts" and version["score"] <= own["score"]):
            continue  # (scored again the usual way it isn't what the search said: never offered)
        out.append({**version, "swaps": swaps})
    return out


def _support_line(name: str) -> str | None:
    """What a support does, in its gem's own words (all of them: a drawback can come first or last)."""
    row = next((x for x in _search().search_supports(name, limit=50) if x.get("name") == name), {})
    text = str(row.get("description") or "")
    if row.get("stats"):  # (one stat can be over two lines: "... Supported Skills deal", "30% less Damage after Forking")
        text = re.sub(r"\b(deal|have|for each|of|with|to), ", r"\1 ", ", ".join(map(str, row["stats"])))
    return (text if len(text) <= 300 else text[:300].rsplit(" ", 1)[0] + "...") or None


# A bonus that needs something: "25% more Damage with Hits against Isolated targets", "30% more Damage while...".
_BONUS = re.compile(r"\d+% (?:more|increased) [^,]*(?:Damage|Magnitude|Critical|Speed)|\d+% of Damage", re.I)
_NEEDS = re.compile(r"\b(?:against|while|if you|when|after|for each|per|consum\w+|on (?:shocking|critically)|until)\b", re.I)
# ...or damage of its own beside the skill's, which Path of Building doesn't add to the main skill's number.
_OWN_DAMAGE = re.compile(r"\btrigger|\bexplo[ds]|\brepeat|\becho", re.I)


def _conditional_supports() -> list[str]:
    """Supports whose damage Path of Building may count as missing: a bonus that needs something, or damage of the
    support's own (the optimizer's stays_when_idle)."""
    rows = _search().support_rows()
    return sorted(x["name"] for x in rows if _OWN_DAMAGE.search(text := " ".join(x.get("stats") or []))
                  or (_BONUS.search(text) and _NEEDS.search(text)))


def _with_swaps(build: CandidateBuild, swaps: list[dict[str, Any]]) -> CandidateBuild:
    """The engine's copy of the user's build with the same supports changed, for the variations to start from."""
    names = list(build.main_skill.supports)
    for x in swaps:
        at = next((i for i, n in enumerate(names) if _skill_key(getattr(n, "name", n)) == _skill_key(x["from"])), None)
        if at is not None:
            names[at] = x["to"]
    data = build.model_dump(by_alias=True, mode="json")
    data["main_skill"]["supports"] = [n if isinstance(n, str) else n.model_dump(by_alias=True, mode="json") for n in names]
    return CandidateBuild.model_validate(data)


def _mana_costs(own: dict[str, Any], theirs: dict[str, Any]) -> list[float] | None:
    """What the main skill costs a second as they gave it and with the other supports, when both cost mana."""
    costs = [_finite(x.get("costPerSecond")) if isinstance(x := v.get("mana"), dict)
             else None for v in (own, theirs)]
    return None if None in costs else [round(c, 1) for c in costs]


def _swaps_text(swaps: list[dict[str, Any]]) -> str:
    def one(x: dict[str, Any]) -> str:
        said = [f"{x['from']}: {x['did']}" if x.get("did") else None,
                f"Path of Building's number isn't lower without {x['from']}, so this gives it no credit for what it does for you"
                if x.get("no_damage") else None,
                f"{x['to']}: {x['gives']}" if x.get("gives") else None]
        said = [s for s in said if s]
        return f"{x['from']} -> {x['to']}" + (f" ({'. '.join(said)})" if said else "")

    return "; ".join(map(one, swaps))


def _better_supports(own: dict[str, Any], tried: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The versions of the user's own build with other supports that are better than the build as they gave it: more
    damage, or mana that lasts where theirs may not, for at most MANA_LOSS_LIMIT less damage. Kept for an answer that
    isn't their own build (_show_own_supports)."""
    was, was_lasting = own["score"], "cannot_sustain" not in own["summary"]
    out = []
    for v in tried:
        lasts = "cannot_sustain" not in v["summary"]
        if (v["score"] > was and (lasts or not was_lasting)) or (lasts and not was_lasting and was > 0
                                and round(1 - v["score"] / was, 3) <= MANA_LOSS_LIMIT):
            out.append({"score": round(v["score"], 1), "lasts": lasts, "was": round(was, 1), "was_lasting": was_lasting,
                        "skill": own["build"].main_skill.name, "swaps": v["swaps"], "mana_cost": _mana_costs(own, v),
                        "pob_code": pobcode.encode(_inject_notes(v["xml"], v["build"])),
                        **({"totems": totems} if (totems := _totems_compared(v["summary"], own["summary"])) else {}),
                        **({"all_up": all_up} if (all_up := _all_up_gain(
                            v["summary"].get("totem"), v["score"], own["summary"].get("totem"), was)) else {}),
                        **({"needs_font": font} if (font := (v["summary"].get("totem") or {}).get("needs_font")) else {})})
    return sorted(out, key=lambda x: -x["score"])


def _totems_reference(own: dict[str, Any]) -> float | None:
    """What the user's own build deals with all the totems it keeps up, when that's more than one."""
    totem = own["summary"].get("totem") or {}
    return totem.get("totems_total") if totem.get("keeps", 1) > 1 else None


def _totems_compared(summary: dict[str, Any], theirs: dict[str, Any]) -> dict[str, Any] | None:
    """How a version compares with the user's own build when that keeps up several totems: how many each keeps up, and
    whether it deals too little with all of them to go before theirs. None when theirs doesn't keep up several."""
    if _totems_reference({"summary": theirs}) is None:
        return None
    return _totem_step(summary.get("totem"), (summary.get("stats") or {}).get("combined_dps"), theirs["totem"])


def _all_up_gain(totem: dict[str, Any] | None, score: float, given: dict[str, Any] | None, was: float, whose: str = "as you gave it") -> str:
    """Beside a gain in Boss DPS, which is one totem's: what it is with all the totems each build keeps up, when the build
    it's compared with (`given`, `was` its Boss DPS) keeps up several. "" when it doesn't, or the two gains are the same."""
    if not given or given.get("keeps", 1) < 2 or not was or not score:
        return ""
    one, total = score / was - 1, (totem["totems_total"] if totem else score) / given["totems_total"] - 1
    if abs(one - total) < 0.005:
        return ""
    keeps, theirs = totem["keeps"] if totem else 0, given["keeps"]
    much = f"{abs(total):.1%} {'more' if total > 0 else 'less'} than" if abs(total) >= 0.0005 else "as much as"
    if not totem:
        owner = "The original's" if whose.startswith("the original") else "Your build's"
        return f"{owner} number is one totem's damage. With all {theirs} of its totems up, this build deals {much} {whose}."
    up = f"all {keeps} totems up" if keeps == theirs else f"all the totems each can keep up ({keeps} against {theirs})"
    over_time = total < one and keeps >= theirs and totem["totems_total"] < score * keeps * 0.9
    return (f"Boss DPS is one totem's damage. With {up} it deals {much} {whose}"
            + (", as much of its damage is over time (bleeding, poison or ignite), which more totems don't add to" if over_time else "") + ".")


def _totem_step(totem: dict[str, Any] | None, score: Any, theirs: dict[str, Any] | None) -> dict[str, Any] | None:
    """theirs: the version of the user's own to beat (totem_reference); None when this rule doesn't apply."""
    if not theirs:
        return None
    total = totem["totems_total"] if totem else _finite(score)
    mine = totem["keeps"] if totem else 0
    whose = ("your build with better supports" if theirs.get("supports") else "the original" if theirs.get("meta") else
             "your build as re-tuned here" if theirs.get("re_tuned") else "yours")
    return {"keeps": mine, "theirs": theirs["keeps"], "whose": whose, "meta": bool(theirs.get("meta")), "loses": tuning.loses_with_totems(total, theirs["totems_total"]),
            # (it deals more than theirs, but by too little)
            "close": total is not None and total >= theirs["totems_total"],
            # (it loses for damage over time, not for its number of totems alone)
            "dot": bool(mine and not tuning.loses_with_totems((_finite(score) or 0) * mine, theirs["totems_total"]))}


def _totems_why(step: dict[str, Any]) -> str:
    """What makes a build deal less than the user's own with all the totems each can keep up."""
    mine, theirs = step["keeps"], step["theirs"]
    # (runs saved before `whose` was have `supports`)
    yours = step.get("whose") or ("your build with better supports" if step.get("supports") else "yours")
    if step["close"]:
        return f"with all the totems each can keep up it deals under {tuning.WORTH_CHANGING:.0%} more than {yours}"
    if not mine:
        return f"no totem uses its skill, while {yours} keeps up {theirs} totem{'' if theirs == 1 else 's'}"
    if step["dot"]:
        return ("much of its damage is over time (bleeding, poison or ignite), which more totems don't add to; it can keep up "
                f"{mine} totem{'' if mine == 1 else 's'}, {yours} {theirs}")
    return f"it can keep up {mine} totem{'' if mine == 1 else 's'} where {yours} keeps up {theirs}"


def _totems_text(step: dict[str, Any]) -> str:
    """Why a build that hits harder isn't put before the user's own."""
    whose = "the original's" if step.get("meta") else "your"
    harder = "one of its totems hits harder" if step["keeps"] else f"it hits harder than one of {whose} totems"
    return f"{harder}, but {_totems_why(step)}, " + (
        "too little to be worth changing gear, passives and supports for" if step["close"] else
        f"so {'the original' if step['meta'] else 'yours'} deals more in a fight")


def _lasting_beside(run: Run, a: Any) -> dict[str, Any] | None:
    """For a build whose mana may not last that goes before every one whose mana does (tuning over_lasting): the
    strongest of those beside it, in a sustain_fix like _with_own_build's. None for any other build, and for one that
    has that version of its own beside it already."""
    best = run.best_lasting() if run.over_lasting(a) else None
    base = run.baseline()
    if best is None or best[2] is a or round(tuning.counted(a) or 0, 1) >= round(best[0], 1) or (best[1] is None and a is base.best):
        return None
    after, holder, build = best
    own = base.best
    other = (own.sustain_fix or {}).get("other_version") or {}
    if holder is None:
        whose = "your own build with other supports"
        if own.kept_own and not own.unverified:
            other = {"what": f"{whose} ({_swaps_text(own.kept_own.get('swaps') or [])}), which pays for its mana",
                     "pob_code": own.pob_code, "build": None}
    else:
        whose = ("your build as re-tuned here" if build is own else "another round of this build"
                 if any(x is a for x in holder.attempts) else f"{holder.name} (another build here)")
        version = (build.sustain_fix or {}).get("other_version") or {} if build.unverified else {
            "pob_code": build.pob_code, "build": build.build}
        other = {"what": f"{whose}, which pays for its mana", "pob_code": version.get("pob_code"), "build": version.get("build")}
    cost = round((a.score - after) / a.score * 100, 1)
    return {"damage_before": round(a.score, 1), "damage_after": round(after, 1), "cost_pct": cost, "changes": [],
            "over_limit": True, "limit_pct": MANA_LOSS_LIMIT * 100, "whose": whose, "theirs": holder is None,
            "summary": (f"This build deals more ({a.score:,.0f}), but its mana may not sustain by Path of Building's numbers; "
                        f"{whose} pays for its mana, for {cost:g}% less Boss DPS ({after:,.0f}), more "
                        f"than the {MANA_LOSS_LIMIT:.0%} limit, so the stronger one is shown first"),
            "other_version": {**other, "sustains": True, "score": round(after, 1), "vs_this": f"{after / a.score - 1:+.1%}"}}


def _show_own_supports(run: Run, a: Any) -> dict[str, Any] | None:
    """The user's own build with better supports, beside an answer that is a re-tuned build or a variation: a small
    step that needs no new gear. The version whose mana lasts when the answer's does too, or when it costs at most
    MANA_LOSS_LIMIT; otherwise the most damaging one. None when the answer is their own build, or has that very
    version beside it."""
    base = run.baseline()
    first = base.attempts[0] if base is not None and base.attempts else None
    sets = first.own_supports if first is not None else None
    if not sets or a.kept_own:
        return None
    sustains = not a.cannot_sustain
    found, lasting = sets[0], next((x for x in sets if x["lasts"]), None)
    if lasting and (sustains or round(1 - lasting["score"] / found["score"], 3) <= MANA_LOSS_LIMIT):
        found = lasting
    beside = _lasting_beside(run, a) or (a.sustain_fix if a is first else None) or {}
    if (beside.get("other_version") or {}).get("pob_code") == found["pob_code"]:
        return None
    swaps, costs = found["swaps"], found.get("mana_cost")
    mana = (("and its mana still lasts" if found["was_lasting"] else "and its mana lasts, which it may not as you gave it")
            if found["lasts"] else "but its mana may not last, as with the build you gave"
            + (", while the mana of the build shown here does" if sustains else ""))
    if (found.get("totems") or {}).get("loses"):
        mana += ". That number is one totem's. " + (
            f"With all the totems each can keep up this change adds under {tuning.WORTH_CHANGING:.0%}" if found["totems"]["close"] else
            f"With all of them up your build deals more as you gave it: with this change {_totems_why(found['totems'])}")
    if found.get("needs_font"):
        mana += f" (with {_font_note(found['needs_font'])})"
    if found.get("all_up") and not (found.get("totems") or {}).get("loses"):  # (one that loses says so above)
        mana += f". {found['all_up'][:-1]}"
    row = {
        # (the card's line, so without what each gem does)
        "summary": ("A smaller step, with your own gear and tree: on your build as you gave it, change "
                    + "; ".join(f"{x['from']} -> {x['to']}" for x in swaps)
                    + f" on its main skill, {found['skill']}. It then deals {found['score']:,.0f} Boss DPS instead of {found['was']:,.0f}, {mana}. "
                    f"{_swap_caution(swaps)} This is for your own build, not the one shown here, and the two don't add up."),
        "details": (_swaps_text(swaps) + ". "
                    + (f"Its main skill costs {costs[1]:,.0f} mana a second instead of {costs[0]:,.0f}, used nonstop. "
                       if costs and costs[1] > costs[0] * 1.1 else "") + _SWAP_CAUTION),
        "score": found["score"], "original_score": found["was"]}
    _share(row, found.get("pob_code"), replace_notes=False, notes={"standing": "Your own build with other supports"})
    return row


def _swap_caution(swaps: list[dict[str, Any]]) -> str:
    """What to know before taking supports out, in a line."""
    idle = [x["from"] for x in swaps if x.get("no_damage")]
    names = idle[0] if len(idle) == 1 else f"{', '.join(idle[:-1])} or {idle[-1]}" if idle else ""
    return (f"Path of Building's number isn't lower without {names}, so this gives no credit for what "
            + ("it does for you: keep it if you need it." if len(idle) == 1 else "they do for you: keep any you need.")
            if idle else "This counts damage to one boss only, so keep a support you need for clearing, speed or safety.")


def _show_own_lasting(run: Run, a: Any, shown: Any) -> dict[str, Any] | None:
    """The user's own build with the supports that make its mana last, when the answer's mana may not and that version is
    neither beside it nor the one _show_own_supports tells about (shown): the smallest step to mana that lasts."""
    base = run.baseline()
    own = base.best if base is not None else None
    found = (own.kept_own or own.as_given or {}).get("lasting_set") if own is not None else None
    if not found or not a.unverified or a.pob_code == found["pob_code"]:
        return None
    beside = (_lasting_beside(run, a) or a.sustain_fix or {}).get("other_version") or {}
    if found["pob_code"] == beside.get("pob_code"):
        return None
    row = {"summary": ("Your own build can also pay for its mana, with your own gear and tree: on your build as you gave it, "
                       "change "
                       + "; ".join(f"{x['from']} -> {x['to']}" for x in found["swaps"])
                       + f" on its main skill, {found['skill']}. It then deals {found['score']:,.0f} Boss DPS, and its mana lasts"
                       + (f" (with {_font_note(found['needs_font'])}). " if found.get("needs_font") else ". ")
                       + _swap_caution(found["swaps"])),
           "details": f"{_swaps_text(found['swaps'])}. {_SWAP_CAUTION}", "score": found["score"]}
    _share(row, found["pob_code"], replace_notes=False, notes={"standing": "Your own build with supports that make its mana last"})
    return None if shown and row.get("build_id") and row["build_id"] == shown.get("build_id") else row


_SWAP_CAUTION = ("This counts damage to one boss only: a support taken out may be there for clearing, speed or safety, "
                 "so keep it if you need that. You may have to get the new supports.")


def _behind_row(v: dict[str, Any], reference: dict[str, Any], o: dict[str, Any], other: dict[str, Any] | None) -> dict[str, Any]:
    """A version that hits harder than the user's own build with one totem but deals less with all of them up, kept
    beside theirs with its code (see _with_own_build)."""
    if "own" in v:
        x = v["own"]
        what = "your own build with other supports (" + "; ".join(f"{s['from']} -> {s['to']}" for s in x["swaps"]) + ")"
        code, built = pobcode.encode(_inject_notes(x["xml"], x["build"])), None
    elif "answer" in v:
        what, code, built = "the re-tuned build", o["pob_code"], o["build"].model_dump(by_alias=True, mode="json", exclude_defaults=True)
    else:
        what, code, built = "another re-tuned version", (other or {}).get("pob_code"), (other or {}).get("build")
    step = _totem_step(v["totem"], v["score"], reference)
    return {"what": what, "score": round(v["score"], 1), "why": _totems_text(step), "pob_code": code, "build": built,
            **({"details": f"{_swaps_text(v['own']['swaps'])}. {_SWAP_CAUTION}"} if "own" in v else {}),
            **({"needs_font": font} if (font := (v["totem"] or {}).get("needs_font")) else {})}


def _with_own_build(o: dict[str, Any], own: dict[str, Any] | str,
                    tried: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The re-tuned build beside the user's own, as it came: never answer with a weaker build than the one they
    gave. Both follow the rule the optimizer ranks its own versions by (lua/optimizer.lua): the strongest version
    whose mana lasts, unless that costs more than MANA_LOSS_LIMIT of the strongest one's damage; then the strongest,
    with the other beside it. tried: their build with other supports (_own_supports), ranked beside it as theirs
    too. When the mana of the build they gave lasts, a version of theirs whose mana lasts comes before any stronger
    one whose mana doesn't, whatever that costs, unless that one also has a version that lasts and beats theirs.
    A re-tuned version goes before theirs only when it's over tuning.WORTH_CHANGING stronger than the best of theirs,
    lasting against lasting or else at their most damaging; one whose mana lasts needs no margin over one whose mana
    doesn't. When theirs keeps up several totems, a version whose mana lasts must also deal more with all of its own up
    (tuning.loses_with_totems); one that doesn't goes with the answer as totem_behind. When the answer isn't the build
    exactly as they gave it, that one goes with it as as_given."""
    skipped = _own_skipped(own)
    if skipped:
        o["summary"].setdefault("warnings", []).append(
            f"Your own build as its code has it isn't compared with this one: {skipped}")
        return o
    if better_sets := _better_supports(own, tried or []):
        o = {**o, "own_supports": better_sets}
    fix = o.get("sustain_fix") or {}
    other = fix.get("other_version") if isinstance(fix.get("other_version"), dict) else None
    all_up, reference = _totems_reference(own), own["summary"].get("totem")
    yours_all = [{"own": x, "score": x["score"], "lasts": "cannot_sustain" not in x["summary"], "totem": x["summary"].get("totem")}
                 for x in (own, *(tried or []))]
    versions = [{"answer": True, "score": o["score"], "lasts": "cannot_sustain" not in o["summary"], "totem": o["summary"].get("totem")}]
    unplayable = _broken_reason(o["summary"], o["build"], o["score"])
    if unplayable or tuning.other_reason(o["summary"].get("unverified")):
        versions = []  # (its number isn't comparable)
    # (the optimizer put a version that lasts first though the one beside it deals over the limit more, kept_lasting: that
    # one isn't what would be shown, so it doesn't stand for this build, as in tuning.Run.order. When theirs lasts, theirs
    # goes before both anyway and the stronger one is shown beside it)
    kept = other and not yours_all[0]["lasts"] and not other.get("sustains") and "cannot_sustain" not in o["summary"] and other["score"] > 0 and round(
        1 - o["score"] / other["score"], 3) > MANA_LOSS_LIMIT
    if not unplayable and other and not other.get("unverified") and not kept:
        versions.append({"other": True, "score": other["score"], "lasts": bool(other.get("sustains")), "totem": other.get("totem")})
    behind: list[dict[str, Any]] = []
    if all_up is not None:  # (theirs lasts then: one whose mana may not is never put before it)
        def loses(v: dict[str, Any]) -> bool:
            step = _totem_step(v["totem"], v["score"], reference)
            return v["lasts"] and v.get("own") is not own and bool(step and step["loses"])
        behind = [v for v in yours_all if loses(v)]
        yours_all = [v for v in yours_all if not loses(v)]
        # (a version made here must beat the most any of theirs that may go first deals with all totems up)
        best = max((v for v in yours_all if v["lasts"] and v["totem"]), key=lambda v: v["totem"]["totems_total"])
        yard, reference, all_up = reference, best["totem"], best["totem"]["totems_total"]
        if best.get("own") is not own:
            reference = {**reference, "supports": True}
        if reference["keeps"] < 2:  # (then its total is its score: the ordinary 1% rule says the same)
            reference, all_up = yard, None
        else:
            behind += [v for v in versions if loses(v)]
            versions = [v for v in versions if not loses(v)]
    most, last = max(v["score"] for v in yours_all), max((v["score"] for v in yours_all if v["lasts"]), default=None)
    better = [v for v in versions if tuning.beats(v["score"], last if v["lasts"] else most)]

    def ranking(rows: list[dict[str, Any]]) -> tuple[Any, ...]:
        rows = sorted(rows, key=lambda v: (-v["score"], "own" not in v))
        top, sound = rows[0], next((v for v in rows if v["lasts"]), None)
        within = sound is not None and (top["score"] <= 0 or round(1 - sound["score"] / top["score"], 3)
                                        <= MANA_LOSS_LIMIT)
        return rows, top, sound, within, *((sound, top) if within else (top, sound))

    ranked, strongest, lasting, paid, pick, beside = ranking([*yours_all, *better])
    if "other" in pick and not pick["lasts"] and not yours_all[0]["lasts"] and any(
            "answer" in v and v not in better for v in versions):
        # (it would be led by the version whose mana lasts, which isn't enough better than theirs)
        better = []
        ranked, strongest, lasting, paid, pick, beside = ranking(yours_all)
    versions = better
    first, third = yours_all[0], None
    if first["lasts"] and ("other" in pick or not pick["lasts"]):
        # theirs lasts, so it isn't put behind a build whose mana may not, unless that one has a version that lasts and
        # is stronger than theirs: then it's the answer as the optimizer made it, like a variation (tuning.by_mana)
        paid, lasting = True, next(v for v in ranked if "own" in v and v["lasts"])
        third = next((v for v in ranked if v["lasts"] and v["score"] > lasting["score"]), None)
        re_tuned = next((v for v in versions if "answer" in v), None)
        pick, beside = (re_tuned, third) if third and re_tuned else (lasting, third or strongest)
    if beside is pick:
        beside = None
    paid_set = next((v["own"] for v in sorted(yours_all, key=lambda v: -v["score"]) if v["lasts"] and v["own"].get("swaps")), None)
    paid_set = {"score": round(paid_set["score"], 1), "swaps": paid_set["swaps"], "skill": own["build"].main_skill.name,
                **({"needs_font": font} if (font := (paid_set["summary"].get("totem") or {}).get("needs_font")) else {}),
                "pob_code": pobcode.encode(_inject_notes(paid_set["xml"], paid_set["build"]))} if (
        paid_set and not yours_all[0]["lasts"]) else None
    given = {"score": round(own["score"], 1), "stats": own["summary"].get("stats") or {},
             "unverified": own["summary"].get("unverified"), "totem": own["summary"].get("totem"), "full_dps": own["summary"].get("full_dps"),
             "pob_code": pobcode.encode(_inject_notes(own["xml"], own["build"])),
             # (the best of theirs whose mana lasts, and at its most damaging: what a variation must beat)
             "lasting": last, "most": most, "lasting_set": paid_set, "totems_total": all_up,
             "totem_reference": reference if all_up is not None else None}
    out = dict(o) if pick is first else {**o, "as_given": given}
    if own.get("notes"):
        out["summary"] = {**o["summary"], "warnings": [*(o["summary"].get("warnings") or []), *own["notes"]]}
    if ("own" not in pick and "own" not in (beside or {})) or "other" in pick:
        return out
    if "own" in pick:
        theirs = pick["own"]
        swaps = theirs.get("swaps") or []
        out.update(build=theirs["build"], summary={**theirs["summary"], "warnings": [
                       *(theirs["summary"].get("warnings") or []), *own.get("notes", [])]}, score=theirs["score"],
                   pob_code=pobcode.encode(_inject_notes(theirs["xml"], theirs["build"])),
                   changes=[f"Main skill support: {x['from']} -> {x['to']}" for x in swaps],
                   conditions=theirs["conditions"], runners_up=[], sustain_fix=None, socket_problems=[],
                   as_imported=None, constraint_report=None, constraints_met=None)
        fix = {k: v for k, v in (o.get("sustain_fix") or {}).items() if k != "other_version"}
        out["kept_own"] = {"re_tuned": None, "stats": {}, "unplayable": unplayable} if unplayable else {
                           "re_tuned": round(o["score"], 1), "stats": o["summary"].get("stats") or {},
                           "unverified": o["summary"].get("unverified"), "sustain_fix": fix or None}
        out["kept_own"].update(lasting=last, lasting_set=paid_set, totems_total=all_up, totem=o["summary"].get("totem"),
                               totem_reference=reference if all_up is not None else None)
        if rows := [_behind_row(v, reference, o, other) for v in sorted(behind, key=lambda v: -v["score"]) if v["score"] > theirs["score"]]:
            out["totem_behind"] = rows
        if swaps:
            out["kept_own"]["swaps"] = swaps
            out["kept_own"]["mana_cost"] = _mana_costs(own, theirs)
    if beside is None:
        return out
    out["as_imported"] = None  # (the engine's copy of their build before re-tuning: theirs has its own number here)
    if "own" in beside:
        # (the engine's format can't hold all of it, so only its code is kept: no build beside it)
        theirs = beside["own"]
        code, built = pobcode.encode(_inject_notes(theirs["xml"], theirs["build"])), None
    elif "answer" in beside:
        code, built = o["pob_code"], o["build"].model_dump(by_alias=True, mode="json", exclude_defaults=True)
    else:
        code, built = other.get("pob_code"), other.get("build")
    before, after = (strongest["score"], lasting["score"])
    cost = round((before - after) / before * 100, 1) if before > 0 else 0.0
    def called(v: dict[str, Any]) -> str:
        if "own" in v:
            return "your own build" + (" with other supports" if v["own"].get("swaps") else "")
        return "another re-tuned version" if "other" in v else "the re-tuned build"

    yours, lasts = called(strongest), called(lasting)
    if yours == lasts:  # (two sets of supports on their build)
        lasts = "your build with a different set of supports"
    # (third is beside theirs only when the re-tuned build's own number can't be compared)
    better = "" if third is None else (f"The re-tuned build has a version that deals {third['score']:,.0f} with mana that "
                                       "lasts. It's shown beside yours, which comes first as the re-tuned build's own number "
                                       "is unverified")
    out["sustain_fix"] = {
        "damage_before": round(before, 1), "damage_after": round(after, 1), "cost_pct": cost, "changes": [],
        **({} if paid else {"over_limit": True, "limit_pct": MANA_LOSS_LIMIT * 100}),
        # what the re-tuned build's own two versions were: the bar for the variations (tuning._re_tuned)
        **({"re_tuned_fix": {k: v for k, v in fix.items() if k != "other_version"} or None}
           if "own" in beside and "own" not in pick else {}),
        "summary": better or (f"{yours[:1].upper()}{yours[1:]} deals " + (
                        f"as much ({before:,.0f})" if cost == 0 else f"more ({before:,.0f})")
                    + f", but its mana may not sustain by Path of Building's numbers; {lasts} pays for its mana"
                    + ("" if cost == 0 else f", for {cost:g}% less Boss DPS ({after:,.0f})")
                    + (", but yours comes first as its mana lasts" if paid and cost > MANA_LOSS_LIMIT * 100 else "")
                    + ("" if paid else f", more than the {MANA_LOSS_LIMIT:.0%} limit, so the stronger one is shown first")),
        "other_version": {
            "what": (called(beside) + (", as it came" if beside is first else "")
                     + (f" ({_swaps_text(beside['own']['swaps'])})" if beside.get("own", {}).get("swaps") else "")) + (
                ", which pays for its mana" if beside["lasts"] else
                ": its mana may not sustain by Path of Building's numbers"),
            "sustains": beside["lasts"], "score": round(beside["score"], 1), "totem": beside["totem"],
            "vs_this": f"{beside['score'] / pick['score'] - 1:+.1%}" if pick["score"] > 0 else None,
            "pob_code": code, "build": built}}
    return out


def _ranked(o: dict[str, Any]) -> SimpleNamespace:
    """An optimized build as tuning ranks it (tuning.counted, totems_total)."""
    return SimpleNamespace(score=o["score"], unverified=o["summary"].get("unverified"), sustain_fix=o.get("sustain_fix"),
                           totem=o["summary"].get("totem"))


def _with_other(front: dict[str, Any], other: dict[str, Any]) -> dict[str, Any]:
    return {**front, "other_totems": {k: v for k, v in other.items() if k != "other_totems"}}


def _put_first(o: dict[str, Any], passes: Any = None) -> dict[str, Any]:
    """An optimized build with the version that goes first in front (tuning.all_totems_first)."""
    many = o.get("other_totems")
    if many and bool(o.get("constraints_met")) != bool(many.get("constraints_met")):  # (one misses the targets asked for)
        return _with_other(many, o) if many.get("constraints_met") else o
    return _with_other(many, o) if many and tuning.all_totems_first(_ranked(o), _ranked(many), passes) else o


def _with_own_versions(o: dict[str, Any], own: dict[str, Any] | str, tried: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """_with_own_build for each of the re-tuned build's two versions, the one made for one totem and the one that pays for
    several. A version that goes before the user's own comes before one that doesn't; when both do, the higher Boss DPS."""
    many = o.get("other_totems")
    if not many or _own_skipped(own):
        return _with_own_build(o, own, tried)
    one_out, many_out = (_with_own_build({k: v for k, v in x.items() if k != "other_totems"}, own, tried) for x in (o, many))
    wins = [not x.get("kept_own") for x in (one_out, many_out)]
    if any(wins):
        first = tuning.all_totems_first(_ranked(o), _ranked(many), lambda *_: True) if all(wins) else wins[1]
        return _with_other(many_out, o) if first else _with_other(one_out, many)
    out = many_out if tuning.all_totems_first(_ranked(o), _ranked(many)) else one_out
    out = {**out, "sustain_fix": one_out.get("sustain_fix")}  # (a stronger version whose mana may not last is beside theirs as ever)
    rows = {}
    for made, x in ((None, one_out), (many["made_for"], many_out)):
        for row in x.get("totem_behind") or []:
            if made and row["what"] == "the re-tuned build":
                row = {**row, "what": f"the re-tuned build made for {made} totems"}
            rows.setdefault(row["pob_code"], row)
    totem, ref = many["summary"]["totem"], out["kept_own"].get("totem_reference")
    if ref and tuning.beats(totem["totems_total"], ref["totems_total"]):  # (one totem of it isn't enough better)
        out["kept_own"]["all_totems"] = {"score": round(many["score"], 1), "keeps": totem["keeps"], "made_for": many["made_for"]}
    return {**out, "totem_behind": sorted(rows.values(), key=lambda r: -r["score"])} if rows else out


MANA_LOSS_LIMIT = tuning.MANA_LOSS_LIMIT

# When paying for its mana costs a build more than this share of its damage (percent), both versions are shown.
SHOW_BOTH_ABOVE = 10.0


def _other_version(variant: dict[str, Any], score: float, shown: float, sustains: bool,
                   unverified: str | None = None) -> dict[str, Any]:
    """The version the answer was chosen over because of its mana, to show beside it (see _show_other_version)."""
    out: dict[str, Any] = {
        "what": ("the version that pays for its mana" if sustains else
                 "the most damaging version: its mana may not sustain by Path of Building's numbers"),
        "sustains": sustains, "score": round(score, 1),
        "vs_this": f"{score / shown - 1:+.1%}" if shown > 0 else None}
    if unverified:  # for another reason than its mana
        out["unverified"] = _unverified_text(unverified)
    try:
        built = CandidateBuild.model_validate(variant["build"])
        out["pob_code"] = pobcode.encode(_inject_notes(variant["xml"], built))
        out["build"] = built.model_dump(by_alias=True, mode="json", exclude_defaults=True)
    except (KeyError, TypeError, ValueError):
        logging.getLogger(__name__).warning("the other version of a build has no usable code", exc_info=True)
    return out


def _show_other_version(fix: dict[str, Any] | None) -> dict[str, Any] | None:
    """The other version as a tool returns it: a build id and its own link instead of its code (the build card's
    button opens the answer, so the link is always given)."""
    other = (fix or {}).get("other_version")
    if not isinstance(other, dict):
        return None
    row = {k: v for k, v in other.items() if k not in ("pob_code", "build", "totem")}
    if (other.get("totem") or {}).get("needs_font"):
        row["what"] = f"{row['what']} (with {_font_note(other['totem']['needs_font'])})"
    _share(row, other.get("pob_code"), replace_notes=False, build=other.get("build"),
           notes={"standing": f"{other['what'][:1].upper()}{other['what'][1:]}",
                  **({"unverified": other["unverified"]} if other.get("unverified") else {})})
    return row


def _differs(a: float | None, b: float | None) -> bool:
    return bool(a and b) and abs(b / a - 1) * 100 > SHOW_BOTH_ABOVE


def _totem_versions(a: Any, run: Run | None = None) -> dict[str, Any] | None:
    """A build's two versions, one made for one totem and one that pays for several, said beside the one that goes first:
    {note, other: the version beside it (as other_version's), unpaid: the stronger one whose mana may not last, when
    `a` pays for several}. None when it has one version, or neither number differs by over SHOW_BOTH_ABOVE percent."""
    both = tuning.versions(a)
    if both is None:
        return None
    one, many = both
    fix = (one.sustain_fix or {}).get("other_version") or {}
    if one.unverified:  # (compared by its version whose mana lasts; itself the stronger one that may not)
        lasting = fix if fix.get("sustains") else None
        unpaid = {"what": "the most damaging version: its mana may not sustain by Path of Building's numbers", "sustains": False,
                  "score": round(one.score, 1), "pob_code": one.pob_code, "build": one.build}
    else:
        lasting = {"pob_code": one.pob_code, "build": one.build, "totem": one.totem}
        unpaid = fix if fix and not fix.get("sustains") else None
    score, total = tuning.counted(one), tuning.totems_total(one)
    n, k, all_up = many.made_for, many.totem["keeps"], tuning.totems_total(many)
    mine = ((lasting or {}).get("totem") or {}).get("keeps", 1)
    if unpaid is not None:
        unpaid = {**unpaid, "vs_this": f"{unpaid['score'] / a.score - 1:+.1%}"} if a.made_for and unpaid["score"] > a.score else None
    if a.made_for:
        given = run.totems["keeps"] if run is not None and run.totems else (many.totem.get("target") or n)
        theirs = ("your build" if run is not None and run.totems and run.request.get("mode") == "improve"
                  else "the build you started from")
        note = (f"Made for {n} totems: one totem deals {many.score:,.0f} and it can keep up {k}, " + (
            f"as {theirs} does" if k == given else f"where {theirs} keeps up {given}"))
        if lasting is None or not (_differs(many.score, score) or _differs(all_up, total)):
            return {"note": f"{note}.", "other": None, "unpaid": unpaid}
        few = mine < k
        note += (f". A version for one totem deals {score:,.0f} {'but' if few and score > many.score else 'and'} can keep up "
                 f"{'only ' if few else ''}{mine}" + (", so with all its totems up this one deals more" if all_up > total else "") + ".")
        return {"note": note, "other": {**lasting, "what": "the version made for one totem", "score": round(score, 1),
                                        "sustains": True, "vs_this": f"{score / many.score - 1:+.1%}"}, "unpaid": unpaid}
    if not (_differs(score, many.score) or _differs(total, all_up)):
        return None
    note = f"A version made for {n} totems is beside it: one totem deals {many.score:,.0f} and it can keep up {k}"
    more = tuning.beats(all_up, total)
    passes = [run is not None and run.beats_given(a, *x) for x in ((score, total), (many.score, all_up))]
    meta = run is not None and run.request.get("mode") == "refine-meta"
    yours = "the original" if meta else "yours"
    if more and all(passes):
        note += (f", where this one keeps up {mine}. This one deals {'more' if round(score) > round(many.score) else 'as much'} with one totem; "
                 "that one deals more with all its totems up. "
                 f"Both deal more than {yours} with all their totems up.")
    elif more and passes[0]:
        bar = run.score_to_beat(a) or {}
        note += ("; with all its totems up it deals more than this one, but one totem doesn't deal "
                 + (f"over {tuning.WORTH_CHANGING:.0%} " if bar.get("margin") else "") + "more than "
                 + ("the original's" if meta else "your build's")
                 + {"supports": " with better supports", "re_tuned": " as re-tuned here"}.get(bar.get("which"), "") + ".")
    else:
        note += (f", but with all its totems up it doesn't deal over {tuning.WORTH_CHANGING:.0%} more than this one."
                 + (f" Both deal more than {yours} with all their totems up." if all(passes) else ""))
    return {"note": note, "unpaid": None, "other": {
        "what": f"the version made for {n} totems", "sustains": True, "score": round(many.score, 1), "pob_code": many.pob_code,
        "build": many.build, "totem": many.totem, "vs_this": f"{many.score / a.score - 1:+.1%}" if a.score > 0 else None}}


def _show_totem_versions(result: dict[str, Any], a: Any, run: Run | None = None, shown: set[str | None] = frozenset()) -> None:
    """_totem_versions in a tool's answer: totem_versions_note, totem_version and, with a version for several totems in front, the
    stronger unpaid one as other_version. shown: codes already in the answer, never given twice."""
    found = _totem_versions(a, run)
    if not found:
        return
    result["totem_versions_note"] = found["note"]
    shown = {a.pob_code, *shown}
    for key, version in (("totem_version", found["other"]), ("other_version", found["unpaid"])):
        if version and version.get("pob_code") not in shown and key not in result:
            shown.add(version.get("pob_code"))
            result[key] = _show_other_version({"other_version": version})


def _over_limit_fix(strongest: float, sustaining: float, info: dict[str, Any], changes: list[str]) -> dict[str, Any]:
    """Paying for the main skill's mana would cost more than the optimizer's limit, so the most damaging build is
    the answer. Said the same way as _sustain_fix: damage_before is the most damaging build's, damage_after the
    one's that sustains."""
    cost_pct = round((strongest - sustaining) / strongest * 100, 1) if strongest > 0 else 0.0
    limit = _finite(info.get("max_loss")) or 0
    short = _finite(info.get("deficit_before"))
    out: dict[str, Any] = {
        "damage_before": round(strongest, 1), "damage_after": round(sustaining, 1), "cost_pct": cost_pct,
        "over_limit": True, "limit_pct": round(limit * 100, 1),
        "changes": sorted(changes, key=lambda c: not c.startswith("Main skill support"))[:20],
        "summary": (f"Paying for its mana would cost {cost_pct:g}% of Boss DPS ({strongest:,.0f} -> "
                    f"{sustaining:,.0f}), more than the {limit:.0%} limit, so this is the stronger version: its mana "
                    "may not sustain by Path of Building's numbers")}
    if short:
        out["shortfall_before"] = round(short, 1)
    return out


def _paid_for_mana(variants: list[dict[str, Any]], summary: dict[str, Any],
                   summarise: Any = None) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The most damaging build found (the damage search's answer, role "max damage") and its summary, when it
    can't pay its mana and a build that can won: the sustain fix, or another of the search's support sets.
    What paying for it cost is then shown. (None, None) otherwise."""
    top = next((v for v in variants if v.get("role") == "max damage"), None)
    if top is None or not variants or top is variants[0] or summary.get("cannot_sustain"):
        return top, None
    top_summary = (summarise or _summarise)(top.get("result") or {})
    return top, top_summary if top_summary.get("cannot_sustain") else None


def _sustain_fix(before: float, after: float, old: dict[str, Any], new: dict[str, Any], changes: list[str],
                 info: dict[str, Any] | None, reaches: bool = False) -> dict[str, Any]:
    """What paying for the main skill's mana cost cost: the most damaging build found couldn't sustain, and the
    optimizer bought sustain back at the lowest damage cost it could find (lua/optimizer.lua fixSustain). reaches: that
    build is beside this one because it alone reaches the targets asked for, whatever its damage."""
    cost_pct = round((before - after) / before * 100, 1) if before > 0 else 0.0
    short = _finite((info or {}).get("deficit_before"))
    text = (f"the most damaging build found got back {short:,.1f} a second less than its main skill costs; "
            if short else "the most damaging build found couldn't pay its main skill's cost; ")
    if reaches:
        text = ("another version reaches every target asked for, but its mana may not last"
                + (f": it got back {short:,.1f} a second less than its main skill costs" if short else "")
                + f". This one comes first as its mana lasts: {after:,.0f} Boss DPS, against {before:,.0f} for that one")
    elif cost_pct > 0:
        text += f"paying for it cost {cost_pct:g}% of Boss DPS ({before:,.0f} -> {after:,.0f})"
    elif cost_pct < 0:  # re-tuning around the fix found more damage than the first search
        text += f"paying for it cost no Boss DPS: it even gained {-cost_pct:g}% ({before:,.0f} -> {after:,.0f})"
    else:
        text += f"paying for it cost no Boss DPS ({after:,.0f})"
    kept = (info or {}).get("kept_lasting")
    if kept:
        limit = _finite((info or {}).get("max_loss")) or 0
        text += (f", over the {limit:.0%} limit; the stronger one was only found when the gear was rolled a second time, after "
                 "a version whose mana lasts was already the answer, so a version that lasts stays the answer")
    out: dict[str, Any] = {"damage_before": round(before, 1), "damage_after": round(after, 1), "cost_pct": cost_pct}
    for key, label in (("life", "life"), ("energy_shield", "energy shield")):
        a, b = _finite(old.get(key)), _finite(new.get(key))
        if a and b is not None and abs(b - a) >= 0.05 * a:
            out[f"{key}_before"], out[f"{key}_after"] = round(a), round(b)
            text += f"; {label} {b:,.0f}, against {a:,.0f}" if reaches else f"{';' if kept else ','} {label} {a:,.0f} -> {b:,.0f}"
    if short:
        out["shortfall_before"] = round(short, 1)
    # support swaps first: they're few, and say most about how the build plays
    out["changes"] = sorted(changes, key=lambda c: not c.startswith("Main skill support"))[:20]
    out["summary"] = text[0].upper() + text[1:]
    return out


# Said with every build whose sockets the optimizer filled (lua/runes.lua's rule).
RUNES_NOTE = ("Runes: common runes at the best tier, filled by the same rule for every concept. Not counted: soul "
              "cores, named runes, talismans, idols, corrupted extra sockets. Adding yours in game can push damage "
              "higher.")
RUNES_REPLACED = "Your runes and soul cores were replaced for a fair comparison."


def _sockets(raw: Any) -> list[dict[str, Any]]:
    """Each socketing item's sockets (lua/driver.lua collectSockets): {slot, item, sockets, runes, rule, note}."""
    out = []
    for s in raw if isinstance(raw, list) else []:
        if not isinstance(s, dict) or not isinstance(s.get("slot"), str):
            continue
        names = [str(n)[:80] for n in s.get("runes") or [] if isinstance(n, str)][:8]
        out.append({"slot": s["slot"][:40], "item": str(s.get("item") or "")[:120],
                    "sockets": int(s.get("sockets") or 0), "runes": names, "rule": s.get("rule") is True,
                    **({"note": str(s["note"])[:40]} if s.get("note") else {})})
    return out


def _socket_problems(summary: dict[str, Any]) -> list[str]:
    """Items whose sockets aren't filled by the rule every build follows (the fair-test check)."""
    return [f"{s['slot']} ({s['item']}): {len(s['runes'])} rune(s) in {s['sockets']} socket(s)"
            + (f" ({', '.join(s['runes'])})" if s["runes"] else "")
            for s in summary.get("sockets") or [] if not s.get("rule")]


def _as_imported_text(before: float, after: float, fix: dict[str, Any] | None = None) -> str:
    """The build as it came (its own runes and soul cores) beside the tuned one under the rule, which is the
    number it's compared by. Like with like: a build that came unable to sustain its mana is set against the
    re-tune that can't either (and the other way round), when the optimizer made both versions (fix)."""
    text = f"As imported: {before:,.0f} Boss DPS. Under engine rules: "
    tail = f"(tuned, with every socket filled by the rule). {RUNES_REPLACED}"
    came = (fix or {}).get("imported_sustains")
    strongest, sustaining = _finite((fix or {}).get("damage_before")), _finite((fix or {}).get("damage_after"))
    if came is None or strongest is None or sustaining is None or came == (not (fix or {}).get("over_limit")):
        return f"{text}{after:,.0f} {tail}"
    if came:
        return (f"{text}{sustaining:,.0f} for the version that pays for its mana, as the imported build does, and "
                f"{after:,.0f} for this one, whose mana may not sustain {tail}")
    return (f"{text}{strongest:,.0f} for the version whose mana may not sustain, like the imported build's, and "
            f"{after:,.0f} for this one, which pays for its mana {tail}")


def _kept_own_text(a: Any) -> str:
    """Said with an improve run's original that is the user's own build: the re-tuned one didn't beat it."""
    re_tuned = _finite((a.kept_own or {}).get("re_tuned")) or 0
    doubt = (a.kept_own or {}).get("unverified")
    why = ("" if re_tuned <= a.score else
           (f", under {tuning.WORTH_CHANGING:.0%} more than {'with this change' if (a.kept_own or {}).get('swaps') else 'yours'}: "
            "too little to be worth changing its gear, passives and supports") if _re_tuned_too_close(a) else
           f"{' with one totem' if step['keeps'] else ''}, but {_totems_why(step)}" if not doubt and (step := _totem_step((a.kept_own or {}).get("totem"), re_tuned, (a.kept_own or {}).get("totem_reference")))
           and step["loses"] else "" if not doubt else
           ", but that number is unverified" if tuning.other_reason(doubt) else ", but its mana may not last")
    unplayable = (a.kept_own or {}).get("unplayable")
    result = f"wasn't playable ({unplayable})" if unplayable else f"scored {re_tuned:,.0f}{why}"
    if (many := (a.kept_own or {}).get("all_totems")) and many["score"] != re_tuned:
        result += (f" (a version made for {many['made_for']} totems deals more than yours with all its totems up, but one totem of it, "
                   f"{many['score']:,.0f}, isn't over {tuning.WORTH_CHANGING:.0%} better than yours)")
    swaps = (a.kept_own or {}).get("swaps")
    if swaps:
        given = a.as_given or {}
        was, doubtful = _finite(given.get("score")) or 0, given.get("unverified")
        n = len(swaps)
        return (f"This is your own build with {n} support{'' if n == 1 else 's'} of its main skill changed: "
                f"{_swaps_text(swaps)}. Its gear, tree and everything else are as you gave them. As you gave it: {was:,.0f} Boss DPS"
                + (" (its mana may not last)" if doubtful else "") + f"; with the change: {a.score:,.0f}"
                + (" (its mana may not last)" if a.unverified else "")
                + (f". Its main skill costs {costs[1]:,.0f} mana a second instead of {costs[0]:,.0f}, used nonstop"
                   if (costs := (a.kept_own or {}).get("mana_cost")) and costs[1] > costs[0] * 1.1 else "")
                + (f". {all_up[:-1]}" if (all_up := _all_up_gain(a.totem, a.score, given.get("totem"), was)) else "")
                + f". {_SWAP_CAUTION} Re-tuned as a whole under the engine's gear rules your build {result}, so this one was kept.")
    return (f"This is your own build, its gear, gems and tree unchanged, scored against this run's boss: {a.score:,.0f} Boss DPS. Re-tuned as a "
            f"whole under the engine's gear rules it {result}, so yours was kept. That doesn't mean "
            "it can't be improved: of single changes to it only other supports on its main skill are tried, and versions made here "
            "leave out what corruption and enchantments gave its uniques, quality above 20% and other things the engine's build format can't hold, and can't "
            "roll desecrated, fractured or crafted mods. The build listed beside its code leaves those out too.")


def _attempt(o: dict[str, Any], proposal: str = "") -> Attempt:
    build: CandidateBuild = o["build"]
    broken = _broken_reason(o["summary"], build, o["score"])
    stats = o["summary"].get("stats") or {}
    return Attempt(
        round=0,
        score=0.0 if broken else o["score"],
        stats=playability.without_damage(stats) if broken else stats,
        build=build.model_dump(by_alias=True, mode="json"),
        pob_code=o["pob_code"],
        changes=o["changes"],
        proposal=proposal,
        broken=broken,
        warnings=(_notes_without_damage if broken else list)(o["summary"].get("warnings") or []) + list(o["summary"].get("pob_warnings") or []),
        conditions=o["conditions"],
        runners_up=o["runners_up"],
        not_modelled=list(o["summary"].get("not_modelled") or []),
        main_not_modelled=o["summary"].get("main_skill_not_modelled"),
        unverified=None if broken else o["summary"].get("unverified"),
        resource_note=o["summary"].get("resource_note"),
        cannot_sustain=None if broken else o["summary"].get("cannot_sustain"),
        sustain_fix=None if broken else o.get("sustain_fix"),
        damage_split=None if broken else o["summary"].get("damage_split"),
        full_dps=None if broken else o["summary"].get("full_dps"),
        choice_passives=list(o["summary"].get("choice_passives") or []),
        choices=list(o["summary"].get("choices") or []),
        as_imported=o.get("as_imported"),
        kept_own=None if broken else o.get("kept_own"),
        as_given=None if broken else o.get("as_given"),
        own_supports=None if broken else o.get("own_supports"),
        totem=None if broken else o["summary"].get("totem"),
        totem_behind=None if broken else o.get("totem_behind"),
        made_for=None if broken else o.get("made_for"),
        other_totems=(None if broken or not o.get("other_totems") or _broken_reason(
            o["other_totems"]["summary"], o["other_totems"]["build"], o["other_totems"]["score"]) else
            tuning.as_version(_attempt(o["other_totems"]))),
    )


def _round_locks(previous: dict[str, Any] | None, proposed: CandidateBuild) -> dict[str, list[str]] | None:
    """Mods the AI added this round, per slot; every other rare mod may be re-tuned.

    Returns None (keep every mod the AI wrote) when a rare has no slot to key it by.
    """
    if not previous:
        return None
    before: dict[str, set[str]] = {}
    for item in previous.get("items") or []:
        if item.get("base") and item.get("slot"):
            before[item["slot"]] = set(item.get("mods") or [])
    locks: dict[str, list[str]] = {}
    slot_of_base: dict[str, list[str]] = {}
    for item in previous.get("items") or []:
        if item.get("base") and item.get("slot"):
            slot_of_base.setdefault(item["base"], []).append(item["slot"])
    for item in proposed.items:
        if not item.base:
            continue
        slot = item.slot
        if not slot:
            # The same base in exactly one slot of the previous best: it's that item.
            candidates = slot_of_base.get(item.base, [])
            if len(candidates) != 1:
                return None
            slot = candidates[0]
        added = [m for m in item.mods if m not in before.get(slot, set())]
        if added:
            locks[slot] = added
    return locks


async def _broken_attempt(
    build: CandidateBuild, label: str, ctx: Context | None, proposal: str = "",
    locked_mods: dict[str, list[str]] | None = None, goal_key: str | None = None, fair_test: bool = True,
    own_runes: bool = True, own_code: str | None = None, totems: int | None = None,
) -> Attempt:
    """Check, optimize and score. A build that can't be used becomes a broken attempt with the reason
    (the run refuses it for free, up to the try limit). Path of Building stopping (crash, timeout) is
    tried once more and then raised: the engine's fault records nothing and costs nothing; any other
    Path of Building error is also tried once more before it counts against the build."""
    def broken(reason: str) -> Attempt:
        return Attempt(round=0, score=0.0, stats={}, build=build.model_dump(by_alias=True, mode="json"),
                       proposal=proposal, broken=reason)

    try:
        await _precheck(build, goal_key, fair_test=fair_test)
    except SetupRefused as exc:
        return broken(str(exc))
    except (EngineFailure, DamageNotCounted):
        raise
    except ToolError as exc:
        return broken(f"Path of Building failed: {exc}")
    unfilled: list[str] = []
    for last in (False, True):  # at most two optimizer runs in all
        try:
            o = await _optimized(build, ctx, label, locked_mods=locked_mods, own_runes=own_runes,
                                 **({"own_code": own_code} if own_code else {}), **({"totems": totems} if totems else {}))
            if not o.get("socket_problems"):
                return _attempt(o, proposal)
            unfilled = o["socket_problems"]
            break
        except EngineFailure:
            if last:
                raise
            logging.getLogger(__name__).warning("Path of Building stopped; trying once more")
        except ToolError as exc:
            if last:
                return broken(f"Path of Building failed: {exc}")
            logging.getLogger(__name__).warning("Path of Building failed (%s); trying once more", exc)
    # Every concept, the original too, has its sockets filled by the same rule. The optimizer fills them
    # whatever runes the build brings, so a build it left short is the engine's fault: nothing is recorded,
    # and it costs no try (sending the build again can't fix it).
    raise EngineFailure("invalid test: sockets not filled the same way as every other build's: "
                        + "; ".join(unfilled[:4]) + ". This is Exalt Engine's fault, not the build's: nothing was "
                        "recorded and no try was used. Sending the same build again gives the same result: tell the "
                        "user, and go on with another concept")


def _run_lock(run_id: str) -> anyio.Lock:
    return _run_locks.setdefault(run_id, anyio.Lock())


async def _runs_call(fn, *args):
    try:
        return await anyio.to_thread.run_sync(fn, *args)
    except RunError as exc:
        raise ToolError(str(exc)) from exc
    except OSError as exc:
        raise ToolError(f"could not use the runs folder ({_display_path(_runs().dir)}): {exc.strerror or exc}") from exc


def _meta_availability() -> metagame.Availability:
    """The poe.ninja snapshot if it can be used, or why not (tests replace this)."""
    return metagame.availability()


def _benchmark() -> dict[str, Any] | None:
    """The scored test set (meta builds, as played and re-tuned) from the data folder, if any."""
    from . import benchmark

    base = _saved().dir.parent
    try:
        testset = benchmark.load_testset(benchmark.testset_dir(base))
    except (OSError, ValueError):
        testset = None  # no test set (or a broken one): compare without the test-set check
    return benchmark.load_benchmark(base, get_goal(), testset)


def _uniques_in(build: dict[str, Any] | None) -> list[str]:
    return [str(i["unique"]) for i in (build or {}).get("items") or [] if isinstance(i, dict) and i.get("unique")]


_UNTESTED = ("Few players run this combination, so how it plays (clear speed, real boss mechanics, comfort) "
             "is untested; Path of Building only measures the numbers.")


def _meta_label(build: dict[str, Any] | None, avail: metagame.Availability) -> dict[str, Any] | None:
    if not build or not avail.usable:
        return None
    main = (build.get("main_skill") or {}).get("name") or ""
    # a unique flask or charm doesn't change how a build works, so it can't make a meta pair unusual
    core = {**build, "items": [i for i in build.get("items") or [] if isinstance(i, dict)
                               and not str(i.get("slot") or "").startswith(("Flask", "Charm"))]}
    return metagame.label(main, build.get("ascendancy") or "", _uniques_in(core), avail.snapshot)


def _answer(run: Run, avail: metagame.Availability) -> tuple[Any, Any, str | None] | None:
    """The run's answer: the best build, or a cheaper one scoring within 5% of it (uniques' prices)."""
    best = run.best()
    if best is None or not avail.usable:
        return (*best, None) if best else None
    top_c, top_a = best
    if run.loses_with_totems(top_a):
        return (*best, None)  # (picked for all its totems' damage: a cheaper one within 5% by Boss DPS isn't a match)
    pick, note = best, None
    improve = run.request.get("mode") == "improve"
    if improve and top_c.baseline:
        return (*best, None)  # the user's own build leads: they have its items, so a cheaper, weaker one never wins
    # improve: nothing that scores at or below the user's own build replaces it, however cheap
    base = run.baseline() if improve else None
    top_order = run.place(top_a)[1:]
    base_order = run.place(base.best)[1:] if base and base.best else None
    # (an unverified number is no floor for fully counted ones)
    floor = base_order[2] if base_order and base_order[:2] == top_order[:2] else None
    top_score = top_order[2]
    for c in run.concepts:
        a = run.best_of(c)
        if c is top_c or c.alternative or c.status == tuning.DROPPED or a is None or (improve and c.baseline):
            continue
        order = run.place(a)[1:]
        if floor is not None and (order[2] <= floor or not run.may_replace_own(a)):
            continue
        # never trade a fully counted answer for an unverified one, or for one that can't replace the user's own
        # (nor one that lasts for one a stronger build here would go before)
        if run.place(a)[:3] != run.place(top_a)[:3] or not (run.over_lasting(a) or run.may_lead(a)):
            continue
        if order[2] < top_score * (1 - metagame.TIE_WITHIN):
            continue
        # a tree jewel only one of the two needs is part of its price (one both need changes nothing); in
        # improve it is the user's own, so it costs nothing
        mine, its = (set() if improve else set(playability.needed_jewels(x.warnings)) for x in (pick[1], a))
        tb = metagame.cost_tiebreak(
            {"score": run.place(pick[1])[3], "uniques": _uniques_in(pick[1].build) + sorted(mine - its)},
            {"score": order[2], "uniques": _uniques_in(a.build) + sorted(its - mine)}, avail.snapshot)
        if tb and tb["cheaper"] == "b":
            pick = (c, a)
            note = (f"chosen over {top_c.name} ({top_score:,.0f}): within {metagame.TIE_WITHIN:.0%} of its damage "
                    f"with cheaper uniques ({tb['note']})")
    return (*pick, note)


def _skill_key(name: str | None) -> str:
    return " ".join((name or "").split()).lower()


def _skill_name(name: str) -> str:
    """The game's spelling of a skill the user typed, when the data knows it."""
    key = _skill_key(name)
    try:
        found = _search().search_skills(key, limit=5)
    except Exception:  # noqa: BLE001 - a nicer spelling is optional
        found = []
    return next((e["name"] for e in found if _skill_key(e.get("name")) == key), " ".join(name.split()))


def _check_matches_request(run: Run, build: CandidateBuild, clear_skill: str | None) -> bool:
    """Refuse a build that doesn't fit the request. Returns True for an alternative: the requested
    skill (scored by default) is only the clear skill, with another boss skill."""
    req = run.request
    if req.get("class") and build.class_name.lower() != req["class"].lower():
        raise ToolError(f"this run is for a {req['class']}, but the build is a {build.class_name}")
    if req.get("ascendancy") and (build.ascendancy or "").lower() != req["ascendancy"].lower():
        raise ToolError(f"this run is for {req['ascendancy']}, but the build uses {build.ascendancy or 'no ascendancy'}")
    skill = _skill_key(req.get("skill"))
    if not skill:
        return False
    main, clear = _skill_key(build.main_skill.name), _skill_key(clear_skill)
    if req.get("skill_role") == "clear":
        if skill not in (main, clear):
            raise ToolError(f"the user wants {req['skill']} for clearing: pass clear_skill='{req['skill']}' "
                            "(or make it the main skill, if it should do everything)")
        return False
    if main == skill:
        return False
    if clear == skill:
        return True
    raise ToolError(f"this run is built around {req['skill']}: make it the main (scored) skill, or, as an "
                    "alternative, the clear skill next to another boss skill")


def _fingerprint(build: dict[str, Any]) -> set[str]:
    """What makes a concept itself: passives, ascendancy nodes, gems and uniques (not rare mods, which
    the optimizer rewrites)."""
    def name(ref: Any) -> str:
        return " ".join(str(ref.get("name") if isinstance(ref, dict) else ref).lower().split())

    def node(ref: Any) -> str:
        # the same node may be written as a name or a node id; use the name when the data knows it
        if isinstance(ref, int) and not isinstance(ref, bool):
            return name(_search().passive_names().get(ref, f"#{ref}"))
        return name(ref)

    out = {f"p:{node(x)}" for x in build.get("passives") or []}
    out |= {f"a:{node(x)}" for x in build.get("ascendancy_nodes") or []}
    out |= {f"s:{name(x)}" for x in (build.get("main_skill") or {}).get("supports") or []}
    out |= {f"g:{name(g)}" for grp in build.get("other_skills") or [] for g in grp.get("gems") or []}
    out |= {f"u:{name(i.get('unique'))}" for i in build.get("items") or [] if i.get("unique")}
    return out


def _similarity(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a | b else 1.0


def _check_same_concept(run: Run, concept: Any, build: CandidateBuild) -> None:
    """A round must change its own concept, not swap in a different one (from this run or elsewhere)."""
    first = concept.attempts[0].build or {}
    if build.main_skill.name.lower() != (concept.skills.get("boss") or "").lower():
        raise ToolError(f"{concept.id} is a {concept.skills.get('boss')} concept; keep it as the main skill "
                        "(a new idea belongs in a new run)")
    mine = build.model_dump(by_alias=True)
    for field_name, label in (("class", "class"), ("ascendancy", "ascendancy"), ("level", "level")):
        want, got = first.get(field_name), mine.get(field_name)
        if str(got or "").strip().lower() != str(want or "").strip().lower():
            raise ToolError(f"{concept.id} was first scored with {label} {want or 'none'}; this build has {got or 'none'}")
    _clear_skill_present(build, concept.skills.get("clear"))
    proposed = _fingerprint(build.model_dump(by_alias=True, mode="json"))
    if run.request.get("mode") in ("refine-meta", "improve"):
        # every concept is a variation of one starter: combining two variations is the point, but a round
        # must not just copy another concept's build (or the original)
        if any(_fingerprint(a.build) == proposed for a in concept.attempts if a.build):
            return  # still this concept's own build (e.g. only rares or config changed)
        for other in run.concepts:
            if other is not concept and any(_fingerprint(a.build) == proposed for a in other.attempts if a.build):
                raise ToolError(f"this build is the same as one of {other.id} ({other.name})'s; change something")
        return
    own_prints = [_fingerprint(a.build) for a in concept.attempts if a.build]
    own = max(_similarity(proposed, fp) for fp in own_prints)
    boss = (concept.skills.get("boss") or "").lower()
    for other in run.concepts:
        # only a concept with the same boss skill could be swapped in (the skill check above stops the rest)
        if other is concept or (other.skills.get("boss") or "").lower() != boss:
            continue
        prints = [_fingerprint(a.build) for a in other.attempts if a.build]
        closest = max((_similarity(proposed, fp) for fp in prints), default=0.0)
        # a build holding all of another concept's distinct choices merges the two, even with its own added
        merged = any(fp - set().union(*own_prints) and fp <= proposed for fp in prints)
        if closest > own or merged:
            raise ToolError(f"this build is closer to {other.id} ({other.name}) than to {concept.id} ({concept.name}); "
                            "a round must build on its own concept")


def _clear_skill_present(build: CandidateBuild, clear_skill: str | None) -> str | None:
    if not clear_skill:
        return None
    names = {build.main_skill.name.lower()}
    for group in build.other_skills:
        first = group.gems[0]
        names.add((first if isinstance(first, str) else first.name).lower())
    if clear_skill.strip().lower() not in names:
        raise ToolError(f"clear_skill '{clear_skill}' must be the main skill or the first gem of one of other_skills")
    return clear_skill.strip()


@mcp.tool(title="Optimize a build", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False))
@_tells_update
async def optimize_build(build: CandidateBuild, ctx: Context) -> dict:
    """Optimize one build for maximum boss damage: realistic rares and support gems (about 25-35 s;
    a build with a full imported tree, 1 to 2 minutes).

    Rare mods are checked against Path of Building's mod pools (at most 3 prefixes and 3
    suffixes, item level 82, mid rolls); invalid ones are removed and listed. Free affixes and
    empty armour/jewellery slots are filled, and support gems are swapped where that helps.
    Returns the best build (to keep editing), its stats and viewer link, what changed, and up
    to two runners-up. For a full exploration with several concepts, use start_tuning_run.
    """
    _check_realistic(build)
    try:
        await _precheck(build)
    except SetupRefused as exc:
        raise ToolError(f"{exc}. Nothing was optimized; fix it and send it again.") from exc
    except DamageNotCounted as exc:
        raise ToolError(f"{exc}. Nothing was optimized.") from exc
    o = _put_first(await _engine_retry(_optimized, build, ctx, "optimizing", totems="own"))
    broken = _broken_reason(o["summary"], o["build"], o["score"])
    for problem in o.get("socket_problems") or []:
        o["summary"].setdefault("warnings", []).append(f"sockets not filled by the rule: {problem}")
    stats = o["summary"].get("stats") or {}
    out = {
        "goal": get_goal().info(),
        "score": 0.0 if broken else o["score"],
        "broken": broken,
        "stats": playability.without_damage(stats) if broken else stats,
        "warnings": _notes_without_damage(o["summary"].get("warnings")) if broken else o["summary"].get("warnings"),
        "changes": _short(o["changes"]),
        **({"sustain_fix": {k: v for k, v in o["sustain_fix"].items() if k != "other_version"}}
           if o.get("sustain_fix") and not broken else {}),
        **({"runes_note": RUNES_NOTE} if o["summary"].get("sockets") else {}),
        **({"as_imported": {"score": o["as_imported"],
                            "text": _as_imported_text(o["as_imported"], o["score"], o.get("sustain_fix"))}}
           if o.get("as_imported") is not None and not broken else {}),
        "runners_up": o["runners_up"],
        "conditions_flagged": _flagged_conditions(o["conditions"]),
        "search": o["search"],
        "build": o["build"].model_dump(by_alias=True, mode="json", exclude_defaults=True),
    }
    if broken:
        out["runners_up"] = []  # nothing playable to compare with
    else:
        _show_totem_versions(out, _attempt(o))
        _share(out, o["pob_code"], notes=_summary_notes(
            o["summary"], enabled=_enabled(o["conditions"]),
            sustain_fix=(o.get("sustain_fix") or {}).get("summary"), runes_note=out.get("runes_note"),
            as_imported=(out.get("as_imported") or {}).get("text"), totem_versions_note=out.get("totem_versions_note")), replace_notes=False)
        other = _show_other_version(o.get("sustain_fix"))
        if other:
            out["other_version"] = other
    return out


@mcp.tool(title="Start a tuning run", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False))
@_tells_update
async def start_tuning_run(
    class_name: Annotated[str, Field(max_length=40, description="Base class, e.g. Sorceress. With mode='improve' the user's build gives it (leave empty).")] = "",
    ascendancy: Annotated[str | None, Field(max_length=40, description="Optional ascendancy every concept must use.")] = None,
    skill: Annotated[str | None, Field(max_length=80, description="Optional skill the user asked for. By default it is the scored (main) skill of every concept, except up to 2 alternatives that use it only for clearing.")] = None,
    skill_role: Annotated[Literal["boss", "clear"], Field(description="'boss' (default): the requested skill is the one scored. 'clear': only when the user said they want it for clearing and another skill for bosses; every concept then uses it as its clear skill.")] = "boss",
    notes: Annotated[str, Field(max_length=500, description="The user's request in a sentence, for the record.")] = "",
    mode: Annotated[Literal["off-meta", "open", "refine-meta", "improve"], Field(description="From the user's words: 'open' (default) allows anything, popular or not ('the strongest build, meta or not'); 'off-meta' finds builds few players run; 'refine-meta' improves a popular build ('improve the top Spark build', 'check the meta'); 'improve' improves the user's own build ('improve my build', with their PoB code or a description).")] = "open",
    pob_code: Annotated[str | None, Field(max_length=2_000_000, description="mode='improve' only: the user's Path of Building code, as they pasted it.")] = None,
    original_build: Annotated[CandidateBuild | None, Field(description="mode='improve' only, when the user described their build instead of pasting a code: their build as you wrote it from the description (class, ascendancy, main skill, passives, gear they named).")] = None,
    keep_skill: Annotated[bool, Field(description="mode='improve' only: true (default, 'Keep my main skill') makes the build's main skill the one every concept scores; false ('Change anything') lets concepts change it too.")] = True,
    build_id: Annotated[str | None, Field(max_length=20, description="mode='improve' only: a build a run made, by its build_id (a concept row's in tuning_report, or the build card's 'Tune this one'), to tune further from exactly that build.")] = None,
) -> dict:
    """Start a tuning run: the server keeps score and enforces the rules while you explore concepts.
    When the user gave nothing to go on ("make me a strong build": no class, skill, item, idea, kind of build or
    build of their own), call start_wizard first; not when they asked for a surprise, left the choice to you or have
    been through the wizard.

    Flow: add_concept for 4-5 different concepts (each is optimized and scored) -> close_first_pass
    (concepts under half of the best are dropped, the best 2 are kept) -> tune_concept rounds on the
    kept concepts until the server says stop -> tuning_report for the answer. Goal: maximum damage
    against a Pinnacle boss; defenses are reported, not optimized. Afterwards, make_survivable
    shows the trade for a sturdier version.
    """
    classes = _classes()
    own = None
    if mode == "improve":
        # the user's own build: its class and ascendancy are the run's, and with keep_skill its main skill too
        own = await _own_build(pob_code, original_build, build_id)
        class_name, ascendancy = own.build["class"], own.build.get("ascendancy")
        if keep_skill:
            skill, skill_role = own.build["main_skill"]["name"], "boss"
    elif pob_code is not None or original_build is not None or build_id is not None:
        raise ToolError("pob_code, original_build and build_id are only for mode='improve' (improving a build)")
    if not _arg(class_name, 40):
        raise ToolError("class_name is required (a base class, e.g. Sorceress). If the user gave you nothing to go on "
                        "(\"make me a strong build\"), don't pick for them: call start_wizard with no answers. If they named "
                        "a skill, item, idea or kind of build, asked for a surprise, left the choice to you or have been "
                        "through the wizard, pass the class that fits")
    cls = _canonical(_arg(class_name, 40), list(classes))
    if classes and cls not in classes:
        raise ToolError(f"unknown class '{class_name}'; classes: {', '.join(sorted(classes))}")
    asc = _canonical(_arg(ascendancy or "", 40), classes.get(cls, [])) or None
    if asc and classes and asc not in classes.get(cls, []):
        raise ToolError(f"{asc} is not a {cls} ascendancy; choose from {', '.join(classes[cls])}")
    wanted = _skill_name(_arg(skill or "", 80)) or None
    request = {"class": cls, "ascendancy": asc, "skill": wanted, "notes": notes.strip()}
    if wanted:
        request["skill_role"] = skill_role
    avail = _meta_availability()
    run_mode, mode_note = metagame.resolve_mode(mode, avail)
    fallback_reason = None
    starter = imported = None
    if run_mode == "refine-meta":
        passed: dict[str, str] = {}  # popular builds whose damage isn't counted: each code's skill
        while True:
            starter = metagame.starter_for(wanted or "", asc or "", avail.snapshot, classes.get(cls) if classes else None,
                                           skip=passed)
            imported = await _import_starter(starter["pob_code"]) if starter is not None else None
            if imported is None or not _starter_fits(imported.build, cls, asc, wanted):
                break  # (its code's main skill can be another than the one asked for: nothing to say of that one)
            minion = await _uncounted_minion(imported.build)
            if not minion:
                break
            if wanted and skill_role == "boss":
                raise ToolError(f"{_minion_refusal(minion, wanted)}. No run was started: ask the user for another skill to score.")
            passed[starter["pob_code"]] = f"{imported.build['main_skill']['name']} ({starter['ascendancy']})"
        found = starter is not None
        if starter is not None:
            if imported is None or not _starter_fits(imported.build, cls, asc, wanted):
                starter = None
        if starter is None:
            run_mode = "open"
            if imported is None and found:
                why, fallback_reason = "the popular build's Path of Building code couldn't be loaded", "starter_unreadable"
            else:
                given = ["class"] + (["ascendancy"] if asc else []) + (["skill"] if wanted else [])
                asked = given[0] if len(given) == 1 else ", ".join(given[:-1]) + " and " + given[-1]
                why, fallback_reason = (f"no popular build matches this {asked}" if not passed else
                                        f"the popular builds that match this {asked} deal their damage with minions or a "
                                        "companion, which isn't supported yet"), "no_starter"
            mode_note = metagame.fallback_note("refine-meta", why)
    request["mode"] = run_mode
    minion = await _uncounted_minion(own.build) if own is not None else None
    if minion:
        why = _minion_refusal(minion, own.build["main_skill"]["name"])
        if keep_skill:
            raise ToolError(f"{why}. No run was started. To go on, ask the user to choose 'Change anything' (keep_skill=false), "
                            "or to make the skill their character deals damage with itself the main one in Path of Building and copy the code again.")
    if own is not None:
        main = own.build["main_skill"]["name"]
        request["original"] = {"source": own.source, "skill": main, "ascendancy": own.build.get("ascendancy"),
                               "keep_skill": keep_skill}
        if minion:
            request["original"]["not_counted"] = f"{minion['kind']} damage isn't supported yet"
    if mode_note:
        request["mode_note"] = mode_note
        request["requested_mode"] = metagame.normal_mode(mode)
        request["fallback_reason"] = fallback_reason or avail.status
    if starter:
        # the run is built around the starter: concepts are variations of it
        # what the PoB code really has (poe.ninja's "main skill" can differ from its active socket group)
        request["skill"] = imported.build["main_skill"]["name"]
        request["ascendancy"] = imported.build["ascendancy"]
        request.setdefault("skill_role", "boss")
        request["starter"] = {k: starter[k] for k in ("skill", "ascendancy", "match")}
    source = imported or own
    lost = next((w for w in source.warnings if w.startswith(PATH_JEWEL_LOST)), None) if source else None
    if lost:
        request["path_jewel_lost"] = lost
    run = Run.new(request)
    if imported is not None:
        # a popular build is scored on one weapon set, as every build the engine writes: weapon-set data is the
        # user's own imported build's only (improve). Its tree still needs its path jewels, and its totem, its other
        # tree jewels, its catalysts, its corrupted gems and its uniques' rolls and lines stay.
        run.starter_build = _compact(CandidateBuild.model_validate(imported.build).without_import_only(
            only_sets=True).model_dump(by_alias=True, mode="json"))
    elif own is not None:
        run.starter_build = _compact(own.build)
        if own.source == "code":  # (a code by its id too: the Start wizard and a kept original give one)
            run.original_code = (pob_code or "").strip() or (
                await anyio.to_thread.run_sync(_builds().get, build_id) if build_id else None)
    if run.starter_build:
        run.totems = await _given_totems(run)
    store = _runs()
    await _runs_call(store.cleanup)
    await _runs_call(store.save, run)
    out = {
        "run_id": run.id,
        "goal": get_goal(run.goal).info(),
        "request": run.request,
        "rules": {
            "concepts": f"up to {tuning.MAX_CONCEPTS}; each first pass optimizes and scores one",
            "drop": f"after the first pass, concepts under {tuning.DROP_BELOW:.0%} of the best are dropped; "
                    f"the best {tuning.KEEP} are tuned, the rest wait in reserve",
            "rounds": f"{tuning.ROUND_BUDGET} tuning rounds for the whole run, at most {tuning.ROUNDS_PER_CONCEPT} per "
                      f"concept; a concept stops when a round improves its best by less than {tuning.MIN_GAIN:.0%}, "
                      f"except the run's leader, which stops after {tuning.FLAT_ROUNDS_TO_STOP} such rounds in a row",
            "answer": "the best build seen anywhere in the run (or, with price data, a cheaper one within 5% of it)",
            **({"alternatives": f"up to {tuning.MAX_ALTERNATIVES} concepts may use {wanted} only as the clear skill "
                                f"(pass clear_skill); they are scored once, never tuned or the answer, and offered "
                                f"when they do {tuning.OFFER_ABOVE:g}x the answer's damage"}
               if wanted and skill_role == "boss" else {}),
        },
        "time": RUN_GUIDE,
        "next": "Design 4-5 genuinely different concepts and add each with add_concept.",
    }
    out["mode"] = {"mode": run_mode, **({"note": mode_note} if mode_note else {})}
    if mode_note:
        out["mode"]["tell_user"] = f"Before you start, tell the user in plain words: {mode_note}"
    if run_mode == "off-meta":
        out["mode"]["rule"] = ("Every concept must be off-meta: the server refuses a main skill + ascendancy pair that "
                               "many players already run. Look for interactions most players have missed.")
        out["ideas"] = {**metagame.idea_lists(avail.snapshot),
                        "note": "Under-used skills and cheap, rarely used uniques, in no particular order. Ideas only."}
    elif run_mode == "refine-meta":
        out["starter"] = {**request["starter"], "build": run.starter_build, "import_warnings": imported.warnings}
        out["next"] = ("Add starter.build unchanged with add_concept(original=true): the original, re-tuned "
                       "like-for-like, is the yardstick and is not tuned. Then add 3-4 variations of it and tune "
                       "them; the report shows the answer's gain over the original.")
        if passed:
            out["next"] = (f"Tell the user: this starts from the most popular build Exalt Engine can score. {', '.join(passed.values())} "
                           f"{'is' if len(passed) == 1 else 'are'} more popular, but minion and companion damage isn't supported yet. "
                           + out["next"])
    elif run_mode == "improve":
        out["starter"] = {"build": run.starter_build, "import_warnings": _shown_warnings(own.warnings),
                          "keep_skill": keep_skill}
        change = ("keep its main skill and change what helps it: supports, passives, gear, ascendancy nodes"
                  if keep_skill else "change whatever helps, the main skill too")
        out["next"] = ("Add starter.build unchanged with add_concept(original=true): the user's build is the "
                       "yardstick and is not tuned (re-tuned like-for-like, or, from a pasted code, as they gave it "
                       "when that is the better one). Then add 3-4 variations of it that "
                       f"{change}, and tune them. The report shows the user's build beside the best one; if no "
                       f"variation beats it by over {tuning.WORTH_CHANGING:.0%}, their build stays the answer.")
        if minion:
            out["next"] = (f"Tell the user: {why}. So don't add the original: it has no number to compare with. Add 3-4 "
                           "variations of starter.build with another main skill, one that deals damage itself, and tune them. Tell "
                           f"the user these use another main skill in the {'companion' if minion['kind'] == 'companion' else 'minions'}"
                           f"{chr(39)}{'s' if minion['kind'] == 'companion' else ''} place and can't be compared with their build.")
    return out


async def _uncounted_minion(build: dict[str, Any]) -> dict[str, Any] | None:
    """What the summary's damage_not_supported says of a build as imported or described. None too when it can't be worked
    out: this is only a help, and scoring the build says it."""
    try:
        return (await _engine_retry(_plain_summary, CandidateBuild.model_validate(build))).get("damage_not_supported")
    except (ToolError, OSError, ValueError):
        logging.getLogger(__name__).warning("couldn't check whose damage a build's main skill is", exc_info=True)
        return None


@dataclass
class _OwnBuild:
    build: dict[str, Any]
    warnings: list[str]
    source: str  # "code" (a pasted PoB code), "description" (written from what the user said) or "run" (a
    # build a run made, by its build_id: "Tune this one")


async def _own_build(code: str | None, build: CandidateBuild | None, build_id: str | None = None) -> _OwnBuild:
    """The build an improve run starts from: the user's PoB code imported (its own runes and soul cores
    kept, for its number as imported), the build the AI wrote from their description, or a build a run made
    (by its build_id: exactly as that run had it, or, when only its code is kept, its code imported)."""
    given = [code is not None and bool(code.strip()), build is not None, build_id is not None]
    if sum(given) != 1:
        raise ToolError("mode='improve' needs one build to start from: pob_code (the code the user pasted), "
                        "original_build (their build as you wrote it from their description) or build_id (a build "
                        "a run made, e.g. from the card's Tune this one), one of the three")
    if build_id is not None:
        return await _run_build(build_id)
    if build is not None:
        # the original can't be changed once the run starts, so a build add_concept would refuse is refused now
        try:
            _check_realistic(build)
        except ToolError as exc:
            raise ToolError(f"original_build: {exc}; fix it before starting the run") from exc
        dropped = [_totem_dropped(build)] if build.main_skill.totem else []
        sent = build
        build = build.without_import_only()  # weapon-set data, tree jewels, catalysts, corrupted gems, uniques' rolls and lines and a totem come only from a code
        return _OwnBuild(build.model_dump(by_alias=True, mode="json"), dropped + _import_only_dropped(sent, build), "description")
    from . import pob_import

    try:
        imported = await anyio.to_thread.run_sync(pob_import.import_pob_code, code.strip(), _known_nodes)
        parsed = CandidateBuild.model_validate(imported.build)
    except (pob_import.PobImportError, ValueError) as exc:
        raise ToolError(f"the user's Path of Building code couldn't be read: {exc}. Ask them to copy it again "
                        "(Path of Building: Import/Export Build, Generate), or describe the build instead") from exc
    try:
        _check_realistic(parsed)
    except ToolError as exc:
        raise ToolError(f"the user's build, as imported: {exc}. Tell the user what to change in Path of Building, "
                        "or describe the build instead") from exc
    imported = await _with_working_totem(imported)
    return _OwnBuild(imported.build, list(imported.warnings), "code")


def _totem_dropped(build: CandidateBuild) -> str:
    return (f"its {build.main_skill.totem.name} is left out, so {build.main_skill.name} is scored as used by the player: a skill "
            "used by a totem is only kept from an imported Path of Building code")


async def _with_working_totem(imported: Any) -> Any:
    """An imported build whose totem can really use its main skill, by Path of Building: when its own supports stop that
    (one that gives the skill a cooldown), the code scores the skill as used by the player, so the import does too."""
    build = CandidateBuild.model_validate(imported.build)
    totem = build.main_skill.totem
    if totem is None:
        return imported
    try:
        problems = _problems(await _engine_retry(_plain_summary, build))
    except (ToolError, OSError):
        logging.getLogger(__name__).warning("couldn't check an imported totem", exc_info=True)
        return imported  # the check is a help: scoring the build says it if the totem can't use the skill
    if not any(p.get("kind") == "totem" for p in problems):
        return imported
    data = {**imported.build, "main_skill": {k: v for k, v in imported.build["main_skill"].items() if k != "totem"}}
    note = (f"its {totem.name} can't use {build.main_skill.name} as it is in this build, so the skill is scored as used by the "
            "player, as in its code")
    return replace(imported, build=data, warnings=[*imported.warnings, note])


async def _run_build(bid: str) -> _OwnBuild:
    """A build by id, to tune further: the build the run kept beside its code (exactly what it scored, weapon
    sets included when it had them), else its code imported."""
    if not build_links.valid_id(bid):
        raise ToolError(f"build_id {bid!r} isn't a build id (b and 12 hex digits, as the tools return them)")
    kept = await anyio.to_thread.run_sync(_builds().get_build, bid)
    parsed = None
    if kept is not None:
        try:
            parsed = CandidateBuild.model_validate(kept)
        except ValueError:
            parsed = None  # from an older version: its code is imported instead
    warnings: list[str] = []
    kept_ok = kept is not None
    if parsed is None:
        code = await anyio.to_thread.run_sync(_builds().get, bid)
        if not code:
            raise ToolError(f"build {bid} isn't on this computer any more (builds are kept for 30 days after they "
                            "were last used): ask the user for its Path of Building code and use pob_code")
        from . import pob_import

        try:
            imported = await anyio.to_thread.run_sync(pob_import.import_pob_code, code, _known_nodes)
            parsed = CandidateBuild.model_validate(imported.build)
        except (pob_import.PobImportError, ValueError) as exc:
            raise ToolError(f"build {bid} couldn't be read: {exc}") from exc
        imported = await _with_working_totem(imported)
        parsed, warnings = CandidateBuild.model_validate(imported.build), list(imported.warnings)
    try:
        _check_realistic(parsed)
    except ToolError as exc:
        raise ToolError(f"build {bid}: {exc}") from exc
    # a build a run made has its build kept beside the code (even one from an older version, imported again);
    # one kept only as its code (a code the user pasted into the Start wizard) is the user's own
    return _OwnBuild(parsed.model_dump(by_alias=True, mode="json"), warnings, "run" if kept_ok else "code")


@mcp.tool(title="Add a build concept", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False))
async def add_concept(
    run_id: Annotated[str, Field(max_length=40)],
    name: Annotated[str, Field(min_length=1, max_length=100, description="Short concept name.")],
    idea: Annotated[str, Field(max_length=600, description="One or two sentences: the interaction it exploits.")],
    build: CandidateBuild,
    ctx: Context,
    clear_skill: Annotated[str | None, Field(max_length=80, description="Optional clear skill (main skill or first gem of an other_skills group). The main skill is the boss skill that is scored. If the run's requested skill is only the clear skill here, the concept is an alternative: scored once, offered, never the answer.")] = None,
    original: Annotated[bool, Field(description="refine-meta and improve only: this is the starter build (the popular one, or the user's own), unchanged (the yardstick; scored once, not tuned).")] = False,
) -> dict:
    """First pass for one concept: optimize it (rares, supports) and score it (about 25-35 s; a build with a
    full imported tree 1 to 2 minutes, the user's own build up to 3 minutes)."""
    sent = build
    async with _run_lock(run_id):
        store = _runs()
        run = await _runs_call(store.load, run_id)
        try:
            run.check_can_add()
        except RunError as exc:
            raise ToolError(str(exc)) from exc
        # improve's original is the user's build itself (checked below), whatever skill they asked the variations for
        own = original and run.request.get("mode") == "improve"
        alternative = False if own else _check_matches_request(run, build, clear_skill)
        try:
            if alternative:
                run.check_can_add_alternative()
            if original:
                if alternative:
                    raise RunError("the original build can't be an alternative")
                run.check_can_add_baseline()
        except RunError as exc:
            raise ToolError(str(exc)) from exc
        if original:
            build = _check_original(run, build)
        else:
            build = _with_starter_data(run, build)
        clear = _clear_skill_present(build, clear_skill)
        _check_realistic(build, run.goal)
        _check_off_meta(run, build)
        # the original is the starter as its player built it: what it tests is theirs to decide
        try:
            attempt = await _broken_attempt(build, f"first pass: {name}", ctx, goal_key=run.goal, fair_test=not original,
                                            own_code=run.original_code if own else None, totems=_totems_for(run, build))
        except DamageNotCounted as exc:
            asked = run.request.get("skill")
            if asked and run.request.get("skill_role", "boss") == "boss" and _skill_key(asked) == _skill_key(build.main_skill.name):
                then = (f"This run scores {asked}, so it can't go on: start a new one with another boss skill ({asked} can be its "
                        "clear skill)")
            else:
                then = "Leave the original out" if original else "Give this concept another main skill"
            raise ToolError(f"{exc}. Nothing was recorded and no try was used. {then}.") from exc
        if _with_lost_jewel(run, attempt, sent).broken:
            tries_left = run.refuse_new(name, attempt.broken)
            if tries_left:
                await _runs_call(store.save, run)
                raise ToolError(f"{attempt.broken}. Nothing was recorded and no concept slot was used: fix it and send "
                                f"it again ({tries_left} {'try' if tries_left == 1 else 'tries'} left; then it is "
                                "recorded as dropped).")
        attempt.warnings[:0] = _starter_notes(run, build, attempt.warnings)
        verdict = run.add_concept(_arg(name, 100), idea.strip(), {"boss": build.main_skill.name, "clear": clear}, attempt,
                                  alternative=alternative, baseline=original)
        await _runs_call(store.save, run)
    verdict["stats"] = _headline(attempt.stats)
    verdict["changes"] = _short(attempt.changes)
    verdict["warnings"] = _shown_warnings(attempt.warnings) + _import_only_dropped(sent, build)
    if sent.main_skill.totem and not build.main_skill.totem:
        verdict["warnings"].append(_totem_dropped(sent))
    verdict["conditions_flagged"] = _flagged_conditions(attempt.conditions)
    if behind := _totem_verdict(run, attempt):
        verdict["totem_note"] = behind
    if attempt.unverified:
        verdict["unverified"] = _run_hint(run, attempt)
    if attempt.build and not attempt.broken:
        verdict["build"] = _compact(attempt.build)
    return verdict


def _run_hint(run: Run, a: Any) -> str:
    """_unverified_hint, with how this run ranks the build."""
    base = run.baseline()
    own = base.best if base is not None and base.status != tuning.DROPPED else None
    paid = tuning.counted(a)
    if own is not None and own is not a and (best := run.best_lasting()) and not tuning.other_reason(a.unverified) and (
            run.over_lasting(a) or best[2] is not a and round(best[0], 1) > round(paid or 0, 1)):
        whose = ("The user's own build with other supports" if best[1] is None else "The strongest build here whose mana lasts"
                 if best[2] is not a else "This build's own version whose mana lasts")
        return _unverified_hint(a.unverified, how=(
            f"{whose} deals {best[0]:,.0f}{' with mana that lasts' if best[1] is None else ''}. A build whose mana may not last "
            f"goes before it only if that's the strongest build here and the one that lasts deals over {MANA_LOSS_LIMIT:.0%} less. "))
    if own is None or not (own.kept_own or own.as_given) or tuning.counted(own) is not None or all(run.order(a)[:2]) or (
            tuning.other_reason(a.unverified)):
        return _unverified_hint(a.unverified, paid)
    whose = ("re-tuned here" if not own.kept_own else "with other supports" if own.kept_own.get("swaps") else "as they gave it")
    stronger = f"over {tuning.WORTH_CHANGING:.0%} stronger" if own.kept_own else "stronger"
    limit = f"its mana lasts and it deals at most {MANA_LOSS_LIMIT:.0%} less"
    return _unverified_hint(a.unverified, how=(
        f"It's the user's own build, {whose}: another replaces it only if it's {stronger}, or if {limit}. "
        if own is a else f"It replaces the user's own build only if it's {stronger}, or if {limit}. "))


def _unverified_hint(why: str, paid: float | None = None, how: str | None = None) -> str:
    """paid: the Boss DPS of its version that pays for its mana, which it's ranked by, when there is one. how: what
    to say about its ranking instead."""
    head = f"{why}. " + (how or (
        f"It's compared by its version that pays for its mana ({paid:,.0f} Boss DPS). " if paid else
        "Its number isn't comparable, so it can't be the answer while a fully counted build exists. "))
    parts = [p for p in why.split("; also, ") if p.strip()]
    sustain = any(tuning.is_sustain(p) for p in parts)
    other = any(not tuning.is_sustain(p) for p in parts)
    pay = ("To pay its skill's cost (mana, or life with Lifetap), the optimizer looks at cheaper supports and at "
           "regeneration, leech, maximum mana and flask charges on its rares; beyond those, try passives or an "
           "item that give them, a skill that costs less, or fewer uses a second.")
    if "Glory" in why:
        return head + "Glory can't be gained fast enough to use it nonstop: choose another main skill." + (
            " " + pay if sustain else "")
    fixes = []
    if other:
        lacks = ["something that applies Parried"] if _NO_PARRY in why else []
        if _NO_WEAPON in why:
            weapon = why.split(_NO_WEAPON)[1].split(",")[0]
            lacks.append(f"a {weapon} (in either weapon set)")
        fixes.append((f"To fix it, give the build {' and '.join(lacks)}, or another way to gain what the skill "
                      "spends without kills (a boss gives none): " if lacks else
                      "To fix it, give the build a way to gain what the skill spends without kills (a boss gives none): ")
                     + "a skill in its own group, an item or a passive that grants it; "
                     + ("or take the Ancestral Bond passive, which lets totems be placed without charges (each then reserves 75 Spirit); "
                        if "Ancestral Bond" in why else "") + "or choose another main skill.")
    if sustain:
        fixes.append(pay + ("" if other else " Or choose another main skill."))
    return head + " ".join(fixes)


async def _import_starter(code: str) -> Any:
    from . import pob_import

    try:
        return await _with_working_totem(await anyio.to_thread.run_sync(pob_import.import_pob_code, code, _known_nodes))
    except pob_import.PobImportError:
        logging.getLogger(__name__).warning("the meta snapshot's starter build could not be imported")
        return None


def _starter_fits(build: dict[str, Any], cls: str, asc: str | None, skill: str | None) -> bool:
    """The imported starter is a build this run accepts: the class, and the skill and ascendancy asked for."""
    same = lambda a, b: _skill_key(a) == _skill_key(b)  # noqa: E731
    return (same(build.get("class"), cls) and bool(build.get("ascendancy"))
            and (not asc or same(build.get("ascendancy"), asc))
            and (not skill or same((build.get("main_skill") or {}).get("name"), skill)))


def _check_original(run: Run, build: CandidateBuild) -> CandidateBuild:
    """The original (refine-meta's popular build, improve's user build) must be the starter build itself,
    unchanged (all but its name and why). Its jewels' lines, its catalysts and its
    uniques' rolls are easy to copy wrong, so those are the starter's own."""
    if run.request.get("mode") not in ("refine-meta", "improve") or not run.starter_build:
        raise ToolError("original=true is only for the starter build of a refine-meta or improve run")
    def core(b: dict[str, Any]) -> dict[str, Any]:
        return {k: v for k, v in _compact(b).items() if k not in ("name", "why", "tree_jewels", "catalysts", "unique_rolls")}
    if core(build.model_dump(by_alias=True, mode="json")) != core(run.starter_build):
        raise ToolError("the original must be the starter build unchanged (starter.build from start_tuning_run); "
                        "add your changes as variations")
    starter = CandidateBuild.model_validate(run.starter_build)
    return build.model_copy(update={"tree_jewels": starter.tree_jewels, "catalysts": starter.catalysts,
                                    "unique_rolls": starter.unique_rolls})


def _same_totem_skill(a: CandidateBuild, b: CandidateBuild) -> bool:
    """Whether two builds have the same main skill, used by the same totem (or by none, or a totem of its own)."""
    names = [x.main_skill.totem.name if x.main_skill.totem else None for x in (a, b)]
    return _skill_key(a.main_skill.name) == _skill_key(b.main_skill.name) and names[0] == names[1]


async def _given_totems(run: Run) -> dict[str, Any] | None:
    """What the build the run starts from deals with all its totems up (tuning Run.totems), scored as the user gave it: by its
    own code when there is one. None when it keeps up one at most, or that can't be worked out: the run goes on as any
    other."""
    goal = get_goal(run.goal)
    try:
        build = CandidateBuild.model_validate(run.starter_build)
        if not build.main_skill.totem and not any(
                "totem" in (x.get("tags") or []) and _skill_key(x.get("name")) == _skill_key(build.main_skill.name)
                for x in _search().search_skills(build.main_skill.name, limit=50)):
            return None
        if run.original_code:
            own = await _engine_retry(_as_given, run.original_code, build, goal)
            if _own_skipped(own):
                return None
            summary, score = own["summary"], own["score"]
        else:
            result = await _engine_retry(_run, _engine.score, goal.apply(driver_payload(build)))
            result.pop("xml", None)
            summary = _summarise(result)
            score = goal.score(summary)
            if _broken_reason(summary, build, score) or tuning.other_reason(summary.get("unverified")):
                return None
    except (ToolError, OSError, ValueError):
        logging.getLogger(__name__).warning("the totems of the build a run starts from couldn't be counted", exc_info=True)
        return None
    totem = summary.get("totem") or {}
    if totem.get("keeps", 1) < 2 or summary.get("cannot_sustain"):
        return None
    return {"name": totem["name"], "keeps": totem["keeps"], "totems_total": totem["totems_total"], "score": score,
            "code": bool(run.original_code)}


def _totems_for(run: Run, build: CandidateBuild) -> int | None:
    """How many totems a build of this run must pay for: as many as the one the user gave keeps up, when it has the same
    skill used by the same totem."""
    if not run.totems or not run.starter_build:
        return None
    return run.totems["keeps"] if _same_totem_skill(CandidateBuild.model_validate(run.starter_build), build) else None


_SWAP_SLOTS = ("Weapon 1 Swap", "Weapon 2 Swap")


def _with_starter_data(run: Run, build: CandidateBuild) -> CandidateBuild:
    """A variation with what only the run's imported starter can give it: its weapon-set data (improve), and its path
    jewels, other tree jewels, catalysts, corrupted gems and the totem that uses its main skill, when the variation has the same one
    (improve and refine-meta), as the variation is that same character. A unique the starter has rolled there as it did for it,
    whatever the build: it is the same item. Any other build has none of them, whatever was written in it."""
    build = _with_starter_sets(run, build)
    starter = run.starter_build if run.request.get("mode") in ("improve", "refine-meta") else None
    if not isinstance(starter, dict):
        return build
    try:
        given = CandidateBuild.model_validate(starter)
    except ValueError:
        return build
    if given.main_skill.totem and _skill_key(given.main_skill.name) == _skill_key(build.main_skill.name):
        build = build.model_copy(update={"main_skill": build.main_skill.model_copy(update={"totem": given.main_skill.totem})})
    if given.weapon_set:
        build = build.model_copy(update={"weapon_set": given.weapon_set})
    # (all of them: an empty slot can still get the best build's item; one it doesn't wear does nothing)
    build = build.model_copy(update={"unique_rolls": given.unique_rolls})
    if _skill_key(given.class_name) == _skill_key(build.class_name):
        build = _with_corrupted_gems(given, build).model_copy(update={
            "tree_jewels": given.tree_jewels, "catalysts": _version_catalysts(given, build)})
    return build.model_copy(update={"path_jewels": given.path_jewels}) if given.path_jewels else build


def _version_catalysts(given: CandidateBuild, build: CandidateBuild) -> list[Catalyst]:
    """The catalysts of `given` for a version of it, each used once. A ring or amulet the version still has keeps its own, in
    whichever ring slot it is now. Another piece gets the kind its slot had, or else the other ring's when that is free, with no
    more quality than it can have by itself (lua/catalyst.lua); lines still on it that show the raised value aren't raised again."""
    from . import pob_import

    def same(a: ItemSpec, b: ItemSpec) -> bool:
        return (a.unique, a.base, a.implicits, a.mods) == (b.unique, b.base, b.implicits, b.mods)

    worn = {x.slot: x for x in given.items if x.slot in CATALYST_SLOTS}
    now = {x.slot: x for x in build.items if x.slot in CATALYST_SLOTS}
    for x in (x for x in build.items if x.slot is None):  # (the driver puts it in the first free slot)
        kind = pob_import.item_type(x.base, x.unique) or next((s.split()[0] for s, piece in worn.items() if same(x, piece)), None)
        if kind in ("Amulet", "Ring"):
            now.setdefault("Amulet" if kind == "Amulet" else "Ring 1" if "Ring 1" not in now else "Ring 2", x)
    left, out = {c.slot: c for c in given.catalysts}, {}
    raised = {x for c in given.catalysts for x in c.shown or []}
    kept = set()  # the slots of `given` whose piece the version has
    for slot, piece in now.items():
        near = [slot] if slot == "Amulet" else [slot, "Ring 1", "Ring 2"]
        own = next((s for s in near if s not in kept and s in worn and same(worn[s], piece)), None)
        if own:
            kept.add(own)
            out[slot] = left.pop(own, None)
    for near in (lambda s: [s], lambda s: [] if s == "Amulet" else ["Ring 1", "Ring 2"]):
        for slot in CATALYST_SLOTS:
            source = next((s for s in near(slot) if s in left), None)
            if slot not in out and source:
                c, piece = left.pop(source), now.get(slot)
                lines = [*piece.implicits, *piece.mods] if piece else []
                out[slot] = c.model_copy(update={"infused": None, "shown": [x for x in lines if x in raised][:SHOWN_LINES] or None})
    return [c.model_copy(update={"slot": slot}) for slot in CATALYST_SLOTS if (c := out.get(slot))]


def _with_corrupted_gems(given: CandidateBuild, build: CandidateBuild) -> CandidateBuild:
    """`build` with the corrupted gems of `given` where it uses the same gem in the same skill group: the main skill's, and
    each other group with the same gems or the same first one. Each is one gem: it goes in one place."""
    def take(mine: list[Any], theirs: list[Any]) -> list[Any]:
        ready = [g for g in theirs if not isinstance(g, str) and g.corrupted is not None]
        out = []
        for gem in mine:
            name = _skill_key(gem if isinstance(gem, str) else gem.name)
            found = next((g for g in ready if _skill_key(g.name) == name), None)
            if found is not None:
                ready.remove(found)
                kept = {k: getattr(found, k) for k in ("level", "quality", "corrupted")}
                gem = Gem(name=gem, **kept) if isinstance(gem, str) else gem.model_copy(update=kept)
            out.append(gem)
        return out

    main = take([build.main_skill, *build.main_skill.supports], [given.main_skill, *given.main_skill.supports])
    skill: MainSkill = main[0].model_copy(update={"supports": main[1:]})
    names = lambda g: [_skill_key(x if isinstance(x, str) else x.name) for x in g.gems]  # noqa: E731
    unused, groups = list(given.other_skills), []
    for group in build.other_skills:
        mine = names(group)
        source = next((g for g in unused if names(g) == mine), None) or next((g for g in unused if names(g)[0] == mine[0]), None)
        if source is not None:
            unused.remove(source)
            group = group.model_copy(update={"gems": take(group.gems, source.gems)})
        groups.append(group)
    return build.model_copy(update={"main_skill": skill, "other_skills": groups})


def _corrupted_gems(build: CandidateBuild) -> list[tuple[str, int]]:
    gems = [build.main_skill, build.main_skill.totem, *build.main_skill.supports, *(g for x in build.other_skills for g in x.gems)]
    return [(g.name, g.corrupted) for g in gems if g is not None and not isinstance(g, str) and g.corrupted is not None]


_GEM_GONE = "It leaves out the original's corrupted "  # starts the note about corrupted gems a version drops
_JEWELS_NOT_PICKED = ("Assumes: the original's tree jewels as they rolled for that build; jewels picked for this idea could add "
                      "more")
_CATALYSTS_NOT_PICKED = "Assumes: the original's kinds of catalyst; one picked for this idea could add more"


def _starter_notes(run: Run, build: CandidateBuild, warnings: list[str]) -> list[str]:
    """What a version of the build a run started from says of that build's corrupted gems and jewels (`warnings`: its own,
    which say whether any jewel counts)."""
    if run.request.get("mode") not in ("improve", "refine-meta") or not run.starter_build:
        return []
    given = CandidateBuild.model_validate(run.starter_build)
    left = _corrupted_gems(build)
    gone = []
    for gem in _corrupted_gems(given):
        if gem in left:
            left.remove(gem)
        elif gem[1] > 0:  # (what only quality or a level less was corrupted for is worth little)
            gone.append(f"{gem[0]} (+{gem[1]} level)")
    notes = [_GEM_GONE + ", ".join(gone)] if gone else []
    other = (_skill_key(given.main_skill.name), _skill_key(given.ascendancy)) != (_skill_key(build.main_skill.name), _skill_key(build.ascendancy))
    if other and any(map(playability.TREE_JEWELS_USED.match, warnings)):
        notes.append(_JEWELS_NOT_PICKED)
    if other and any(w.startswith(playability.CATALYSTS_USED) for w in warnings):
        notes.append(_CATALYSTS_NOT_PICKED)
    return notes


def _shown_warnings(warnings: list[str]) -> list[str]:
    """The warnings a reply has room for: what a build loses of its tree jewels first, as a version can take it back."""
    def order(w: str) -> int:
        if w.startswith(PATH_JEWEL_LOST):
            return 0
        if w.startswith((_GEM_GONE, _JEWELS_NOT_PICKED, _CATALYSTS_NOT_PICKED, playability.CATALYSTS_USED, playability.UNIQUE_ROLLS_USED,
                         playability.LEGACIES_OWN, playability.LEGACIES_DEFAULT, playability.PICKS_OWN, playability.PICKS_DEFAULT, playability.SURROUNDED_BY_ONE)) or playability.says_tree_jewels(w):
            return 1
        return 2 if w.startswith((_MASTERY_NOTE, _BARRAGE_NOTE, *_LEFT_OUT_NOTES)) else 3 if w.startswith("tree jewel") else 4  # (3: one jewel's lines)

    return sorted(warnings, key=order)[:15]


def _import_only_dropped(sent: CandidateBuild, build: CandidateBuild) -> list[str]:
    """What a build was sent with that this run can't give it: only a run started from an imported build has them."""
    lost = ([what for what, was, now in (("tree jewels", sent.tree_jewels, build.tree_jewels),
                                         ("catalysts", sent.catalysts, build.catalysts),
                                         ("uniques' rolls" + (" (and Legacies)" if any(r.legacies for r in sent.unique_rolls) else "") + (" and own lines" if any(r.picks for r in sent.unique_rolls) else ""),
                                          any(rolls_by_item(sent.items, sent.unique_rolls)), build.unique_rolls),
                                         ("gem corruption", _corrupted_gems(sent), _corrupted_gems(build))) if was and not now])
    return [f"its {' and '.join(lost)} left out: a run keeps them only when it starts from the Path of Building code of "
            "the build that has them"] if lost else []


def _with_lost_jewel(run: Run, attempt: Attempt, sent: CandidateBuild) -> Attempt:
    """A tree refused for its points because a jewel its passives need isn't in it: one the importer can't keep,
    or one the build was sent with in a run that didn't start from it. Say that's why."""
    lost = run.request.get("path_jewel_lost")
    if sent.path_jewels and not (attempt.build or {}).get("path_jewels"):
        lost = (f"it was sent with a {sent.path_jewels[0].jewel} jewel, which is left out here: a run keeps one only "
                "when it starts from the build that has it (improving that build)")
    if lost and attempt.broken and "the passive tree uses" in attempt.broken:
        attempt.broken = f"{attempt.broken}; {lost}"
    return attempt


def _with_starter_sets(run: Run, build: CandidateBuild) -> CandidateBuild:
    """Weapon-set data (which skills each set uses, Full DPS flags, each set's own passives) comes only from
    an imported Path of Building code. In an improve run whose imported build scores skills of both sets, a
    variation keeps the user's set data: the flags of the groups it kept (matched by their first gem), the
    set-2-only groups, set 2's passives and weapons, and which of its passives are set 1's. Any other build
    is taken without it, so a build written by hand is scored as before."""
    base = build.without_import_only()
    starter = run.starter_build if run.request.get("mode") == "improve" else None
    if not isinstance(starter, dict):
        return base
    try:
        imported = CandidateBuild.model_validate(starter)
    except ValueError:
        return base
    if not imported.two_sets():
        return base
    data = base.model_dump(by_alias=True, mode="json", exclude_none=True)
    if imported.main_skill.full_dps is not None:
        data["main_skill"]["full_dps"] = imported.main_skill.full_dps
    names = lambda g: [_skill_key(x if isinstance(x, str) else x.name) for x in g.gems]  # noqa: E731
    unused = list(range(len(imported.other_skills)))
    for group, model in zip(data.get("other_skills", []), base.other_skills):
        # the user's group with the same gems, else the first with the same skill (one each: a skill used in
        # both sets is two groups)
        mine = names(model)
        match = next((i for i in unused if names(imported.other_skills[i]) == mine), None)
        if match is None:
            match = next((i for i in unused if names(imported.other_skills[i])[0] == mine[0]), None)
        if match is None:
            continue
        unused.remove(match)
        source = imported.other_skills[match]
        if source.full_dps is not None:
            group["full_dps"] = source.full_dps
        if source.weapon_sets:
            group["weapon_sets"] = list(source.weapon_sets)
    groups = data.setdefault("other_skills", [])
    for i in unused:
        g = imported.other_skills[i]
        if g.weapon_sets == [2] and len(groups) < 8:
            groups.append(g.model_dump(by_alias=True, mode="json", exclude_none=True))
    data["set2_passives"] = list(imported.set2_passives)
    ours = {str(p) for p in base.passives}
    data["set1_passives"] = [p for p in imported.set1_passives if str(p) in ours]
    slots = {i.slot for i in base.items}
    items = data.setdefault("items", [])
    for item in imported.items:
        if item.slot in _SWAP_SLOTS and item.slot not in slots and len(items) < 16:
            items.append(item.model_dump(by_alias=True, mode="json", exclude_none=True))
    try:
        return CandidateBuild.model_validate(data)
    except ValueError:
        return base


def _check_off_meta(run: Run, build: CandidateBuild) -> None:
    """In an off-meta run the server, not the AI, decides what counts as meta, and refuses it."""
    if run.request.get("mode") != "off-meta":
        return
    lab = _meta_label(build.model_dump(by_alias=True, mode="json"), _meta_availability())
    if lab and lab["label"] == "meta":
        raise ToolError(f"this is an off-meta run, and {build.main_skill.name} with {build.ascendancy or 'no ascendancy'} "
                        "is a combination many players already run; choose a less common skill or ascendancy, or an "
                        "unusual unique that changes how it works")


def _annotate_result(result: dict[str, Any], run: Run, c: Any, a: Any, avail: metagame.Availability) -> None:
    """Meta label, warnings and prices for a reported build."""
    mode = run.request.get("mode") or "open"
    result["mode"] = mode
    if run.request.get("mode_note"):
        result["mode_note"] = run.request["mode_note"]
        if run.request.get("requested_mode"):  # runs saved before this was recorded only have the note
            result["mode_fallback"] = {"requested": run.request["requested_mode"], "ran_as": mode,
                                       "reason": run.request.get("fallback_reason")}
    lab = _meta_label(a.build, avail)
    if lab:
        result["meta"] = lab
        if lab["label"] == "off-meta":
            result["untested_in_play"] = _UNTESTED
    elif not avail.usable:
        result["meta"] = {"label": "unknown", "reason": avail.reason}
    verify = []
    bench = _benchmark()
    if bench and bench.get("builds"):
        from . import benchmark

        build = a.build or {}
        summary = benchmark.meta_summary(a.score, build.get("class"), build.get("ascendancy"), bench,
                                         paid=tuning.counted(a))
        if summary["text"]:
            result["vs_meta"] = summary["text"]
        if summary["verify"]:
            verify.append(summary["verify"])
        if bench.get("stale"):
            result["vs_meta_note"] = ("the benchmark was scored with another Path of Building version or settings; "
                                      "re-score it with `exalt-engine-cli benchmark`")
    else:
        result["vs_meta"] = None
        result["vs_meta_note"] = "no benchmark of meta builds yet (see 'Test set' in docs/META.md)"
    if result.get("conditions_flagged"):
        verify.append("it relies on a configuration condition the server flagged; check that the build really creates it")
    if verify:
        result["verify"] = verify
    if avail.usable:
        prices = [{"unique": u, "price": metagame.price_band(next(
            (x.get("price") for x in avail.snapshot["uniques"] if metagame.norm(x["name"]) == metagame.norm(u)), None))
            or "no reliable price"} for u in dict.fromkeys(
                _uniques_in(a.build) + playability.needed_jewels(a.warnings))]
        if prices:
            result["unique_prices"] = {"bands": prices,
                                       "note": "rough weekly price bands from poe.ninja; uniques only, rares not priced"}
    start = run.request.get("starter")
    own = run.request.get("original") if mode == "improve" else None
    base = run.baseline()
    if (mode == "refine-meta" and start) or own:
        if base is None or base.first_score <= 0 or base.status == tuning.DROPPED:
            result["vs_original"] = None
            result["vs_original_note"] = (
                f"no comparison: {own['not_counted']}, so your build has no number here" if own and own.get("not_counted") else
                "the original build was dropped, so there is no yardstick" if base and base.status == tuning.DROPPED
                else "the original build wasn't scored (add it with add_concept(original=true))")
        elif (pair := _like_for_like(a, tuning.as_given(base.attempts[0]))) is None:
            result["vs_original"] = None
            result["vs_original_note"] = ("no comparison: " + ("this build's" if (blocks := tuning.by_mana(a)[1] is None)
                                                              else "the original's")
                                          + " number is unverified (" + tuning.unverified_reason(
                                              (a if blocks else base.attempts[0]).unverified) + ")")
        else:
            first = tuning.as_given(base.attempts[0])  # (their build exactly as they gave it, whatever was made of it)
            original = first.score  # (what its stats and its own build show; the gain is like for like)
            made = bool(base.attempts[0].as_given)  # (the original here is another version of their build)
            this, that, compared = pair if a is not base.attempts[0] or (made and a.unverified and not first.unverified) else (
                a.score, first.score, "Its mana lasts by Path of Building's numbers, and yours as you gave it may not."
                if first.unverified and not a.unverified else None) if made else (1, 1, None)
            original_note = " ".join(x for x in (
                compared, _as_imported_text(first.as_imported, first.score, first.sustain_fix)
                if first.as_imported is not None else None,
                "As you gave it, its mana may not last by Path of Building's numbers."
                if made and first.unverified and not (compared or "").startswith("Its mana") else
                f"Your build as you gave it deals {original:,.0f}, and its mana lasts."
                if made and not first.unverified and a.unverified else None,
                # (their own build with other supports says it itself: _kept_own_text)
                None if a.kept_own or a.unverified or first.unverified or (c is base and not made) else
                _all_up_gain(a.totem, a.score, run.totems, first.score, "your build as you gave it")
                if made or base.attempts[0].kept_own else
                # (without their code, the original is their build as re-tuned here: what the gain is counted from)
                _all_up_gain(a.totem, a.score, first.totem, first.score, "the original as re-tuned here"
                             if mode == "refine-meta" else "your build as re-tuned here")) if x)
            if own:
                what = " ".join(x for x in (own.get("skill"), own.get("ascendancy")) if x)
                label = (f"the {what} build you chose to tune (re-tuned like-for-like)" if own.get("source") == "run"
                         else f"your {what} build (as you gave it)" if first.kept_own is not None
                         else f"your {what} build (re-tuned like-for-like)")
            else:
                label = f"{start['skill']} {start['ascendancy']} (popular build, re-tuned like-for-like)"
            result["vs_original"] = {
                "original": label,
                "original_score": original, "gain": f"{this / that - 1:+.0%}",
                **({"note": "no variation beat " + (
                    "the original" if not made else "your own build with other supports" if a.kept_own
                    else "your build as re-tuned here")
                    + (f" by over {tuning.WORTH_CHANGING:.0%}" if a.kept_own else "")}
                   if c is base and (best := run.best()) is not None and best[0] is base else {}),
                # the two side by side (the card's original-vs-improved rows), and the original by id for the
                # viewer's compare view
                "original_stats": _headline(first.stats or {}),
                **({"original_full_dps": first.full_dps["total"]}
                   if isinstance(getattr(first, "full_dps", None), dict) else {}),
                **({"original_build_id": oid} if (oid := _stored_id(first.pob_code)) and (c is not base or made) else {}),
                # the original with its own runes and soul cores; the gain is against it under engine rules
                **({"original_as_imported": first.as_imported} if first.as_imported is not None else {}),
                **({"original_note": original_note} if original_note else {})}


def _like_for_like(a: Any, original: Any) -> tuple[float, float, str | None] | None:
    """(this build's, the original's) Boss DPS to compare, and what they are when it isn't simply the two scores:
    both with mana that lasts, or else both at their most damaging. None when neither pair exists."""
    (lasts, most), (o_lasts, o_most) = tuning.by_mana(a), tuning.by_mana(original)
    if lasts and o_lasts:
        this, that, what = lasts, o_lasts, "the versions of both that pay for their mana"
    elif most and o_most:
        this, that, what = most, o_most, ("the most damaging version of each, as the mana of at least one may not "
                                          "sustain by Path of Building's numbers")
    else:
        return None
    if this == a.score and that == original.score and not (a.unverified or original.unverified):
        return this, that, None
    return this, that, f"Compared like for like: {what} ({that:,.0f} -> {this:,.0f})."


def _stored_id(code: str | None) -> str | None:
    """A build's id, kept on this computer so a viewer link can find it (None when it can't be kept)."""
    if not code:
        return None
    try:
        return _builds().put(code)
    except OSError as exc:
        logging.getLogger(__name__).warning("could not store the build: %s", exc)
        return None


def _compact(build: dict[str, Any]) -> dict[str, Any]:
    """The build without default-valued fields (shorter tool output; validates the same)."""
    return CandidateBuild.model_validate(build).model_dump(by_alias=True, mode="json", exclude_defaults=True)


def _compact_or_saved(build: dict[str, Any]) -> dict[str, Any]:
    """The same for a report, which also shows old runs: a build today's rules refuse comes as it was saved."""
    try:
        return _compact(build)
    except ValidationError:
        return build


@mcp.tool(title="Close the first pass", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False))
async def close_first_pass(run_id: Annotated[str, Field(max_length=40)]) -> dict:
    """Close the first pass: drop concepts under half of the best, keep the best 2 for tuning."""
    async with _run_lock(run_id):
        store = _runs()
        run = await _runs_call(store.load, run_id)
        try:
            out = run.close_first_pass()
        except RunError as exc:
            raise ToolError(str(exc)) from exc
        await _runs_call(store.save, run)
    return out


@mcp.tool(title="Tune a concept", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False))
async def tune_concept(
    run_id: Annotated[str, Field(max_length=40)],
    concept_id: Annotated[str, Field(max_length=10, description="e.g. 'c1'.")],
    build: CandidateBuild,
    what_changed: Annotated[str, Field(min_length=1, max_length=600, description="What you changed and why, in a sentence.")],
    ctx: Context,
    no_weapon: Annotated[bool, Field(description="true only when leaving out a weapon or off-hand the best build has is the change itself (an unarmed build).")] = False,
) -> dict:
    """One tuning round: your changed build is re-optimized and scored, and the server gives a verdict.

    Start from the concept's latest best build (returned by add_concept / tune_concept) and change
    something meaningful: passives, supports, a unique, the ascendancy nodes. An armour or jewellery slot the
    build leaves empty gets the best build's item (filled_from_best); weapons and passives aren't filled in: send
    them (a try that drops the best build's weapon is refused). Verdicts: "keep going",
    "stop: gain under 5%", "stop: rounds used", "stop: run budget used". The run's leader gets one more try
    after a round without a real gain ("keep going: ... one more try"): change direction, not a small tweak. A build that can't be used is refused
    with the exact error, without using the round: fix it and send it again (the third refusal in a row stops it).
    """
    sent = build
    async with _run_lock(run_id):
        store = _runs()
        run = await _runs_call(store.load, run_id)
        try:
            concept = run.check_can_tune(concept_id)
        except RunError as exc:
            raise ToolError(str(exc)) from exc
        _check_matches_request(run, build, concept.skills.get("clear"))
        _check_same_concept(run, concept, build)
        build = _with_starter_data(run, build)
        _check_realistic(build, run.goal)
        _check_off_meta(run, build)
        so_far = run.best_of(concept)
        previous = so_far.build if so_far else None
        build, filled = _with_best_gear(previous, build)
        if filled and build.catalysts:  # (a piece filled in may be the player's own)
            build = _with_starter_data(run, build)
        lost = None if no_weapon else _lost_weapon(previous, build)
        if lost:  # a weapon left out by mistake scores as a weak build, not as the idea: refused before scoring
            refused = run.refuse_round(concept_id, lost)
            await _runs_call(store.save, run)
            if refused["tries_left"]:
                n = refused["tries_left"]
                raise ToolError(f"{lost}. Nothing was scored and no round was used: send it again with the weapon "
                                f"({n} {'try' if n == 1 else 'tries'} left for this round; no_weapon=true only if "
                                "leaving it out is the change).")
            return refused
        attempt = await _broken_attempt(build, f"round {concept.rounds_used + 1}: {concept.name}", ctx,
                                        what_changed.strip(), locked_mods=_round_locks(previous, build),
                                        goal_key=run.goal, own_runes=False,  # a round's build is the engine's
                                        totems=_totems_for(run, build))
        if _with_lost_jewel(run, attempt, sent).broken:
            refused = run.refuse_round(concept_id, attempt.broken)
            await _runs_call(store.save, run)
            if refused["tries_left"]:
                n = refused["tries_left"]
                raise ToolError(f"{attempt.broken}. Nothing was recorded and no round was used: fix it and send it "
                                f"again ({n} {'try' if n == 1 else 'tries'} left for this round).")
            return refused
        attempt.warnings[:0] = _starter_notes(run, build, attempt.warnings)
        out = run.record_round(concept_id, attempt)
        await _runs_call(store.save, run)
    if filled:
        out["filled_from_best"] = filled  # slots the round left empty: the best build's items went in
    out["stats"] = _headline(attempt.stats)
    out["changes"] = _short(attempt.changes)
    out["warnings"] = _shown_warnings(attempt.warnings) + _import_only_dropped(sent, build)
    if sent.main_skill.totem and not build.main_skill.totem:
        out["warnings"].append(_totem_dropped(sent))
    out["conditions_flagged"] = _flagged_conditions(attempt.conditions)
    if behind := _totem_verdict(run, attempt):
        out["totem_note"] = behind
    if attempt.unverified:
        out["unverified"] = _run_hint(run, attempt)
    best = run.best_of(run.concept(concept_id))
    if best and best.build and run.concept(concept_id).status == tuning.KEPT:
        out["best_build"] = _compact(best.build)  # continue from this, not necessarily from this round
    return out


_FILLED_SLOTS = ("Helmet", "Body Armour", "Gloves", "Boots", "Amulet", "Ring 1", "Ring 2", "Belt")


def _lost_weapon(best: dict[str, Any] | None, build: CandidateBuild) -> str | None:
    """Why a round's build seems to have left out the best build's weapon (or, with the same weapon, its
    off-hand), or None. A round copies armour and jewellery from the best build, never weapons."""
    if not isinstance(best, dict) or any(not i.slot for i in build.items):
        return None  # items without a slot: which slot they take isn't known here

    def key(item: Any) -> tuple[str, str]:
        get = item.get if isinstance(item, dict) else lambda k: getattr(item, k, None)
        return (str(get("unique") or "").casefold(), str(get("base") or "").casefold())

    def name(item: dict[str, Any]) -> str:
        return str(item.get("unique") or item.get("base") or "a weapon")[:80]

    had = {i.get("slot"): i for i in best.get("items") or [] if isinstance(i, dict) and i.get("slot")}
    sent = {i.slot: i for i in build.items}
    weapon, off_hand = had.get("Weapon 1"), had.get("Weapon 2")
    if weapon and "Weapon 1" not in sent:
        return f"the try has no weapon, but the build it tunes has {name(weapon)} in Weapon 1: send the weapon too"
    if off_hand and "Weapon 2" not in sent and weapon and key(weapon) == key(sent["Weapon 1"]):
        return (f"the try has no off-hand, but the build it tunes has {name(off_hand)} in Weapon 2 with the same "
                "weapon: send the off-hand too")
    return None


def _with_best_gear(best: dict[str, Any] | None, build: CandidateBuild) -> tuple[CandidateBuild, list[str]]:
    """A round starts from the concept's best build: a slot the round's build leaves empty gets the best
    build's item (a round sent with the first pass's bare gear lost to the tuned gear, not to its idea).
    Returns the build and the slots filled."""
    if not isinstance(best, dict):
        return build, []
    sent = {i.slot for i in build.items if i.slot}
    if any(not i.slot for i in build.items):
        return build, []  # items without a slot: which slot they take isn't known here
    extra, filled = [], []
    uniques = {i.unique.casefold() for i in build.items if i.unique}
    for item in best.get("items") or []:
        slot = item.get("slot") if isinstance(item, dict) else None
        unique = str(item.get("unique") or "").casefold() if isinstance(item, dict) else ""
        # armour and jewellery only: a weapon, off-hand, flask or charm depends on what the round changed (a
        # two-hander has no off-hand, a belt its own charm slots), and a unique isn't worn twice
        if slot in _FILLED_SLOTS and slot not in sent and slot not in filled and not (unique and unique in uniques):
            extra.append(item)
            filled.append(slot)
            if unique:
                uniques.add(unique)
    if not extra:
        return build, []
    data = build.model_dump(by_alias=True, mode="json")
    data["items"] = data["items"] + extra
    try:
        return CandidateBuild.model_validate(data), filled
    except ValueError:
        return build, []


@mcp.tool(title="Drop a concept", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False))
async def drop_concept(
    run_id: Annotated[str, Field(max_length=40)],
    concept_id: Annotated[str, Field(max_length=10)],
    reason: Annotated[str, Field(min_length=1, max_length=300, description="One line: why it should go.")],
) -> dict:
    """Drop a concept (e.g. it relies on something PoB can't model). A dropped kept concept is
    replaced by the best reserve; a dropped concept can't be the final answer."""
    async with _run_lock(run_id):
        store = _runs()
        run = await _runs_call(store.load, run_id)
        try:
            out = run.drop_concept(concept_id, reason)
        except RunError as exc:
            raise ToolError(str(exc)) from exc
        await _runs_call(store.save, run)
    return out


@mcp.tool(title="Tuning run report", annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False), meta=_CARD_META)
@_tells_update
async def tuning_report(
    run_id: Annotated[str, Field(max_length=40)],
    ctx: Context,
    concept_id: Annotated[str | None, Field(max_length=10, description="Optional: report this concept's best build instead of the overall best.")] = None,
) -> dict:
    """The run's result: the best build (build_id, damage and defenses; a viewer link in apps without the
    build card), every round's
    numbers, why concepts were dropped, the runners-up, and any condition flags. A concept row with a
    build_id has a working build of its own (not dropped): concept_id shows it, and
    start_tuning_run(mode='improve', build_id=...) tunes it further (not the original's row, outcome
    'baseline': that is the build the run started from)."""
    run = await _runs_call(_runs().load, run_id)
    avail = _meta_availability()
    answer = _answer(run, avail)
    best, choice_note = (answer[:2], answer[2]) if answer else (None, None)
    if concept_id:
        choice_note = None
        c = run.concept(concept_id) if any(x.id == concept_id for x in run.concepts) else None
        if c is None or run.best_of(c) is None:
            raise ToolError(f"concept {concept_id!r} has no working build in this run")
        best = (c, run.best_of(c))
    out: dict[str, Any] = {
        "run_id": run.id, "phase": run.phase, "goal": get_goal(run.goal).info(), "request": run.request,
        **({"score_note": _OLD_RUN} if run.score_version < SCORE_VERSION else {}),
        **({"exalt_engine_version": best[1].engine_version} if best and best[1].engine_version else {}),
        "calls_used": run.calls, "rounds_left": run.budget_left,
    }
    if run.phase != tuning.FINISHED:
        out["note"] = "The run isn't finished; this is the best so far."
    if run.thin:
        n = run.working_concepts
        out["thin"] = {"working_concepts": n, "note": (
            f"Only {n} concept{'s' if n != 1 else ''} produced a playable build, so this result compares fewer ideas "
            "than usual."), "next": "Tell the user, and offer a top-up: a new run with more ideas."}
    if best is None:
        out["result"] = None
        out["note"] = "No concept produced a working build."
    else:
        c, a = best
        result = {
            "concept_id": c.id, "concept": c.name, "idea": c.idea, "skills": c.skills, "round": a.round,
            **({"alternative": True} if c.alternative else {}),
            "score": a.score, "stats": a.stats, "build": _compact_or_saved(a.build) if a.build else None,
            "conditions_flagged": _flagged_conditions(a.conditions),
            "conditions_enabled": [x for x in a.conditions if x.get("value") not in (None, False, 0, "")],
            "warnings": a.warnings,
        }
        untuned = _untuned_note(run, c, a)
        picked = _picked_because(run, answer) if answer and a is answer[1] else None  # the run's answer, however asked
        _share(result, a.pob_code, ctx, card=True, build=None if a.kept_own else a.build)
        if c.baseline:
            result["baseline"] = True  # the run's starting build: shown, but not offered to tune again
        if untuned:
            result["untuned_note"] = untuned
        if not (c.baseline or c.alternative) and not untuned.startswith(("Not tuned yet", "Still tuning")):
            result["tuned"] = a.round > 0  # baselines and alternatives are never tuned, by design
        assumptions = _assumptions(result["conditions_enabled"], a.main_not_modelled, a.resource_note, a.warnings)
        if assumptions:
            result["assumptions"] = assumptions
        if a.not_modelled:
            result["not_modelled"] = a.not_modelled
        if a.choice_passives:
            result["choice_passives"] = a.choice_passives
        if a.choices:
            result["choices"] = a.choices
            result["choice_notes"] = _choice_notes(a.choices)
        if a.damage_split:
            result["damage_split"] = a.damage_split
        if getattr(a, "full_dps", None):
            result["full_dps"] = a.full_dps  # both weapon sets' skills, an estimate beside Boss DPS
        # (a variation before their version whose mana lasts has that one beside it)
        fix = (_lasting_beside(run, a) if answer and a is answer[1] else None) or a.sustain_fix
        if isinstance(fix, dict) and fix.get("summary"):
            result["sustain_fix"] = fix["summary"]  # what paying for its mana cost cost
            other = _show_other_version(fix)
            if other:
                result["other_version"] = other
        if a.build and a.build.get("runes") and not a.kept_own:
            result["runes_note"] = RUNES_NOTE
        if a.kept_own:
            result["kept_own"] = _kept_own_text(a)
        if answer and a is answer[1] and (better := _show_own_supports(run, a)):
            result["own_supports"] = better
        if answer and a is answer[1] and (paid := _show_own_lasting(run, a, result.get("own_supports"))):
            result["own_lasting"] = paid
        if not a.kept_own:
            # (each code once: the user's own build with better supports, or whose mana lasts, may be said already)
            first = run.baseline().attempts[0] if run.baseline() and run.baseline().attempts else None
            _show_totem_versions(result, a, run, {x.get("pob_code") for x in (first.own_supports if first else None) or []})
        if a.as_imported is not None:
            result["as_imported"] = _as_imported_text(a.as_imported, a.score, a.sustain_fix)
        if a.unverified:
            result["unverified"] = _unverified_text(a.unverified) + (
                "" if concept_id else _why_unverified_won(a, run))
        if choice_note:
            result["chosen_for_cost"] = choice_note
        _annotate_result(result, run, c, a, avail)
        out["result"] = result
        standing = _standing(run, c, a, answer) if concept_id else None
        if standing:
            result["standing"] = standing
        # the local viewer shows what the card says about this build (stored after the notes above are made)
        _keep_notes(result.get("build_id"), _attempt_notes(
            replace(a, sustain_fix=fix), picked_because=picked and picked[0].upper() + picked[1:], untuned_note=untuned or None,
            standing=standing, totem_versions_note=result.get("totem_versions_note"),
            verify=result.get("verify"), chosen_for_cost=result.get("chosen_for_cost"),
            unverified=a.unverified and picked and (
                _unverified_text(a.unverified) + _why_unverified_won(a, run))))
        out["runners_up"] = sorted(
            ({"concept_id": x.id, "concept": x.name, "status": x.status, "score": b.score,
              "vs_best": "{:.0%}{}".format((r := run.ratio(b, a))[0] or 0, r[1]),
              **_paid_score(b), "stats": _headline(b.stats),
              **({"unverified": b.unverified} if b.unverified else {}),
              **({"cannot_sustain": b.cannot_sustain} if b.cannot_sustain else {})}
             for x in run.concepts if x is not c and x.status != tuning.DROPPED and not x.alternative and (b := run.best_of(x))),
            key=lambda r: -r["score"],
        )
    rivals = run.unverified_rivals(answer[:2]) if answer and not concept_id else []
    if rivals:
        out["unverified_rivals"] = []
        for rc, ra in rivals:
            row = {"concept_id": rc.id, "concept": rc.name, "score": ra.score,
                   "vs_result": f"{ra.score / best[1].score:.0%}" if best and best[1].score else None,
                   "unverified": ra.unverified,
                   **_paid_score(ra)}
            _share(row, ra.pob_code, ctx, card=True, notes=_attempt_notes(ra))
            out["unverified_rivals"].append(row)
        out["unverified_note"] = (
            "Show these beside the result, not instead of it: they score higher, but their numbers aren't "
            "comparable (each one's 'unverified' says why: something about its skill Path of Building doesn't "
            "count, or a mana cost it may not sustain). " + (
                (f"The result is the user's own build: nothing fully counted beat it by over {tuning.WORTH_CHANGING:.0%}."
                 if answer[1].kept_own else f"No build whose mana lasts is over {tuning.WORTH_CHANGING:.0%} stronger than the version of the user's own "
                 "build shown beside the result.")
                if _any_too_close(run, answer) else
                "The result is the best one with its mana paid for." if answer[1].unverified else
                "The result is the best fully counted build."))
    if answer and not concept_id and (rows := _show_totem_rivals(run, answer, ctx)):
        out["totem_rivals"] = rows
        out["totem_note"] = ("Show these beside the result, not instead of it: Boss DPS is one totem's damage, and none of "
                             f"these deals over {tuning.WORTH_CHANGING:.0%} more than {_run_theirs(run)} with all the totems each can keep up.")
    alternatives = run.alternatives()
    for row in alternatives:
        alt = run.concept(row["concept_id"]).best
        if row["offered"] and alt and alt.pob_code:
            _share(row, alt.pob_code, ctx, card=True, notes=_attempt_notes(alt))
    if alternatives:
        out["alternatives"] = alternatives
        if any(r["offered"] for r in alternatives):
            out["offer_note"] = ("Show each offered alternative to the user as an option next to the result "
                                 "(the result stays the build that scores the requested skill).")
    real = answer[0] if answer else None
    out["concepts"] = _with_outcomes(
        run.standings(), real.id if real else None,
        None if real is None or real.baseline or real.alternative else answer[1].round > 0,
        named_skill=bool(_skill_key(run.request.get("skill"))), finished=run.phase == tuning.FINISHED,
        shown_id=best[0].id if best and concept_id else None)
    for row in out["concepts"]:
        c = run.concept(row["concept_id"])
        # the card's rows say what each concept is: its boss skill first ("Worldcutter: Slicing Winds crit")
        row["name"] = _lead_with_skill(str(row.get("name") or ""), str(c.skills.get("boss") or ""))
        own = run.best_of(c)
        tags = _tags(own) if own else []
        if tags:
            row["tags"] = tags
        if real is not None and row["concept_id"] == real.id:
            row["picked_because"] = _picked_because(run, answer)
        if _openable(c):
            # its own build by id, with what the card and viewer say about it (the shown build has its notes)
            bid = _stored_id(own.pob_code)
            if bid:
                row["build_id"] = bid
                if not own.kept_own:  # (its code has more than the engine's format holds)
                    _keep_build(bid, own.build)
                # (the shown build and the run's answer have their own, fuller notes: never overwrite them)
                if not (best and c is best[0]) and not (answer and c is answer[0]):
                    _keep_notes(bid, _attempt_notes(own, untuned_note=_untuned_note(run, c, own) or None,
                                                    standing=_standing(run, c, own, answer)))
    if run.survivable:
        out["survivable"] = {k: v for k, v in run.survivable.items() if k not in ("build", "pob_code")}
    return out




def _openable(c: Any) -> bool:
    """A concept whose best build the card can open on its own and offer to tune: a working build (not broken,
    some damage) of a concept that wasn't dropped. Too weak, dropped and never-working concepts stay plain
    rows."""
    a = c.best
    return (a is not None and not a.broken and a.score > 0 and bool(a.pob_code)
            and c.status != tuning.DROPPED)


def _standing(run: Run, c: Any, a: Any, answer: Any) -> str | None:
    """Where a concept's build stands beside the run's answer, in a line ("Runner-up: 90% of the answer's
    Boss DPS"); None for the answer itself."""
    if not answer or c is answer[0]:
        return None
    part, compared = run.ratio(a, answer[1])
    share = f": {part:.0%} of the answer's Boss DPS{compared}" if part is not None else ""
    if c.baseline:
        return f"The original (the yardstick){share}"
    if c.alternative:
        return f"An alternative (it scores another skill against bosses){share}"
    if part is not None and part > 1:
        if run.loses_with_totems(a):
            return f"Not picked{share}: {_run_totems_text(run, a)}"
        if getattr(c, "status", None) != tuning.DROPPED and _too_close(run, a):
            return (f"Not picked{share}: under {tuning.WORTH_CHANGING:.0%} more than your own build isn't worth changing its "
                    "gear, passives and supports")
        # an unverified number, or a build passed over for its cost: higher, but not the answer
        return f"Not picked, though it scores higher{share} (its labels say why)"
    return f"Runner-up{share}"


def _run_theirs(run: Run) -> str:
    """Whose all-totems damage a build of this run must beat (Run.totems_to_beat)."""
    beat = run.totems_to_beat() or {}
    return run.theirs("the user's own build") + (" as re-tuned here" if beat.get("re_tuned") else "")


def _run_totems_text(run: Run, a: Any) -> str:
    """_totems_text for a build of a run beside the one the run started from."""
    totem = a.totem
    if a.unverified and a.sustain_fix:  # (it's compared by its version that pays for its mana)
        totem = (a.sustain_fix.get("other_version") or {}).get("totem")
    step = _totem_step(totem, tuning.rank_score(a), run.totems_to_beat())
    return _totems_text(step) if step else "yours deals more with all its totems up"


def _totem_verdict(run: Run, a: Any) -> str | None:
    """Said with a concept or a round that can't be the answer for its totems, so the next one can change that."""
    base = run.baseline()
    own = base.best if base is not None and base.status != tuning.DROPPED else None
    theirs = tuning.counted(own) if own is not None else (run.totems or {}).get("score")
    if not run.loses_with_totems(a) or not tuning.beats(tuning.rank_score(a), theirs) or any(
            c.alternative and a in c.attempts for c in run.concepts):
        return None  # (one that is weaker with one totem too has its ordinary verdict; an alternative is never the answer)
    given = run.theirs("the user's own")
    return (f"This build can't be the answer as it is: {_run_totems_text(run, a)}. To go before {given} it must also deal over "
            f"{tuning.WORTH_CHANGING:.0%} more with all the totems it can keep up: more damage from hits, or the Spirit and mana "
            "for more totems (such as Font of Mana).")


def _show_totem_rivals(run: Run, answer: Any, ctx: Context) -> list[dict[str, Any]]:
    """Builds that hit harder than the answer with one totem, but deal less than the user's own build with all the totems
    each can keep up (tuning.loses_with_totems): shown beside it, each with the reason and its own code."""
    rows = []
    for c, a in run.totem_rivals(answer[:2]):
        version = (a.sustain_fix or {}).get("other_version") or {} if a.unverified else {"pob_code": a.pob_code}
        why = _run_totems_text(run, a)
        row = {"concept_id": c.id, "concept": c.name, "score": tuning.rank_score(a), "note": f"Shown beside, not first: {why}."}
        _share(row, version.get("pob_code"), ctx, card=True, notes={"standing": f"Not picked: {why}"}, replace_notes=False)
        rows.append(row)
    base = run.baseline()
    if base is not None and answer[1] is base.best:
        for x in answer[1].totem_behind or []:
            row = {"concept": x["what"][:1].upper() + x["what"][1:], "score": x["score"],
                   "note": f"Shown beside, not first: {x['why']}." + (f" Its mana comes from {_font_note(x['needs_font'])}." if x.get("needs_font") else ""),
                   **({"details": x["details"]} if x.get("details") else {})}
            _share(row, x["pob_code"], ctx, card=True, notes={"standing": f"Not picked: {x['why']}"}, replace_notes=False,
                   build=x.get("build"))
            rows.append(row)
    return rows


def _tags(a: Any) -> list[dict[str, str]]:
    """Short labels for a build's number, each with a one-line reason (the card opens it on a tap): unverified,
    likely understated (the skill's own extra damage that PoB doesn't count), or an assumption about charges.
    Other lines PoB doesn't count (a wall's length, a limit) get no tag: the assumptions list them."""
    tags = []
    sustain = getattr(a, "cannot_sustain", None)
    if a.unverified and a.unverified != sustain:  # (when it's only that, the Mana may not sustain tag says it)
        tags.append({"label": "Unverified", "kind": "warn", "text": f"Unverified: {a.unverified}."})
    more = tuning.understated_lines(a)
    if more:
        gem = (a.main_not_modelled or {}).get("gem") or "its main skill"
        tags.append({"label": "Likely understated", "kind": "info",
                     "text": f"Path of Building doesn't count {gem}'s {'; '.join(more)}, so its real damage is "
                             "likely higher."})
    if sustain:
        # (a build scored before this step has the warning without being unverified for it)
        paid = getattr(a, "paid", None) or _paid_score(a).get("score_with_mana_paid")
        why = (f" Its version that pays for its mana deals {paid:,.0f} Boss DPS, and runs normally rank it by that." if paid else
               " So its number is unverified, and a build whose mana lasts normally goes before it." if sustain in (a.unverified or "") else "")
        tags.append({"label": "Mana may not sustain", "kind": "warn", "text": f"{sustain}.{why}"})
    fix = getattr(a, "sustain_fix", None)
    if isinstance(fix, dict) and fix.get("summary"):
        tags.append({"label": "Mana fix", "kind": "info", "text": f"{fix['summary']}."})
    if a.resource_note:
        tags.append({"label": "Assumes charges", "kind": "info", "text": a.resource_note})
    estimate = (getattr(a, "damage_split", None) or {}).get("estimate")
    if isinstance(estimate, dict) and estimate.get("stages") and isinstance(estimate.get("up_to"), (int, float)):
        tags.append({"label": "Estimate", "kind": "info",
                     "text": f"Up to about {estimate['up_to']:,.0f} with all {estimate['stages']} of its stages every "
                             "use. How long the stages take isn't in Path of Building's data, so the number shown "
                             "(and ranked) is one stage."})
    conv = (getattr(a, "damage_split", None) or {}).get("converted")
    if isinstance(conv, dict) and conv.get("per_use") is not None and conv.get("uses_per_second"):
        own = conv.get("own_attack_time")
        why = {"attack time": "from its attack time", "cast time": "from its cast time",
               "full channel": "a full Channel and its release",
               "own attack time": (f"from its own {own:g} s attack time" if isinstance(own, (int, float)) else
                                   "from its own attack time") + ", sped up by attack speed"}
        source = why.get(str(conv.get("rate_from")), "from its use rate")
        hits = conv.get("hits_per_use")
        hits = f" x {hits:.3g} (hits per use Path of Building counts)" if isinstance(hits, (int, float)) else ""
        tags.append({"label": "Converted", "kind": "info", "text": (
            f"Path of Building shows this skill per use. Boss DPS here is per second: {conv['per_use']:,.0f} "
            f"damage per use x {conv['uses_per_second']:.2f} uses a second ({source}){hits}, plus damage over "
            "time.")})
    channel = (getattr(a, "damage_split", None) or {}).get("full_channel")
    if isinstance(channel, dict) and channel.get("text"):
        text = str(channel["text"])
        tags.append({"label": "Full channels", "kind": "info", "text": f"{text[:1].upper()}{text[1:]}."})
    return tags


def _assumptions(enabled: list[dict[str, Any]], main: dict[str, Any] | None, resource: str | None = None,
                 warnings: list[str] | None = None) -> list[str]:
    """What the Boss DPS number assumes: the league's bonus passive point and a tree jewel it needs (when the
    build's `warnings` say it uses them), a support whose bonus or cost isn't counted right, Barrage's repeats and buffs that aren't always up left out, a free Weapon Mastery missing or partly counted, configuration conditions switched on, and the main skill's own lines Path of Building doesn't
    count (e.g. a channel's timing: the number is without it)."""
    out = [playability.LEAGUE_POINT_NOTE] if playability.LEAGUE_POINT_NOTE in (warnings or []) else []
    out += [w for w in warnings or [] if playability.needed_jewels([w]) or playability.says_tree_jewels(w)
            or w.startswith((_GEM_GONE, _JEWELS_NOT_PICKED, _CATALYSTS_NOT_PICKED, playability.CATALYSTS_USED, playability.UNIQUE_ROLLS_USED,
                         playability.LEGACIES_OWN, playability.LEGACIES_DEFAULT, playability.PICKS_OWN, playability.PICKS_DEFAULT, playability.SURROUNDED_BY_ONE, _UNCOUNTED, _TOTEM_NOTE, _BARRAGE_NOTE, _MASTERY_NOTE, *_LEFT_OUT_NOTES))]
    for x in enabled or []:
        label = str(x.get("label") or x.get("key") or "a condition")
        value = x.get("value")
        out.append(f"Assumes: {label} {'yes' if value is True else value}")
    if resource:
        out.append(resource)
    if main and main.get("lines"):
        out.append(f"Path of Building doesn't count part of {main.get('gem')}, so Boss DPS leaves it out: "
                   + "; ".join(main["lines"]))
    return out


def _viewer_notes(*, unverified: str | None, main: dict[str, Any] | None, resource_note: str | None,
                  damage_split: dict[str, Any] | None, enabled: list[dict[str, Any]] | None = None,
                  problems: list[str] | None = None, cannot_sustain: str | None = None,
                  warnings: list[str] | None = None, paid: float | None = None, **extra: Any) -> dict[str, Any]:
    """What the local viewer shows beside a build opened by id: what the card says about it (its tags,
    warnings and verify notes, what Boss DPS is made of, what the number assumes). A build that can't be
    played as built gets its problems instead of damage notes. Empty values are left out."""
    a = SimpleNamespace(unverified=unverified, main_not_modelled=main, resource_note=resource_note,
                        damage_split=damage_split, cannot_sustain=cannot_sustain, paid=paid)
    notes = {"tags": _tags(a), "damage_split": damage_split, **extra,
             "assumptions": _assumptions(enabled or [], main, resource_note, warnings)}
    if unverified and not notes.get("unverified"):
        notes["unverified"] = _unverified_text(unverified)
    if problems:
        notes = {"problems": problems, "assumptions": notes["assumptions"], "not_supported": notes.get("not_supported")}
    return {k: v for k, v in notes.items() if v not in (None, "", [], {})}


def _attempt_notes(a: Any, unverified: str | None = None, **extra: Any) -> dict[str, Any]:
    """unverified: the warning's full text, when it says more than the reason alone."""
    notes = _viewer_notes(unverified=a.unverified, main=a.main_not_modelled, resource_note=a.resource_note,
                          damage_split=a.damage_split, enabled=_enabled(a.conditions),
                          paid=tuning.counted(a) if a.unverified else None,
                          not_modelled=a.not_modelled, choice_passives=getattr(a, "choice_passives", None),
                          choices=getattr(a, "choices", None),
                          choice_notes=_choice_notes(getattr(a, "choices", None)),
                          cannot_sustain=getattr(a, "cannot_sustain", None), warnings=getattr(a, "warnings", None),
                          sustain_fix=(getattr(a, "sustain_fix", None) or {}).get("summary"),
                          runes_note=RUNES_NOTE if (getattr(a, "build", None) or {}).get("runes") else None,
                          as_imported=(_as_imported_text(a.as_imported, a.score, a.sustain_fix)
                                       if getattr(a, "as_imported", None) is not None else None),
                          full_dps=getattr(a, "full_dps", None), **extra)
    if unverified:
        notes["unverified"] = unverified
    return notes


def _summary_notes(summary: dict[str, Any], **extra: Any) -> dict[str, Any]:
    problems = [str(p.get("text")) for p in _problems(summary) if isinstance(p, dict) and p.get("text")]
    return _viewer_notes(unverified=summary.get("unverified"), main=summary.get("main_skill_not_modelled"),
                         resource_note=summary.get("resource_note"), damage_split=summary.get("damage_split"),
                         not_modelled=summary.get("not_modelled"), choice_passives=summary.get("choice_passives"),
                         choices=summary.get("choices"), choice_notes=_choice_notes(summary.get("choices")),
                         cannot_sustain=summary.get("cannot_sustain"),
                         full_dps=summary.get("full_dps"), problems=problems, warnings=summary.get("warnings"),
                         not_supported=_not_supported(summary), **extra)


def _enabled(conditions: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    return [x for x in conditions or [] if x.get("value") not in (None, False, 0, "")]


def _paid_score(a: Any) -> dict[str, Any]:
    """For an unverified build: the damage it does with its mana paid for (what it's ranked by), when it has
    such a version."""
    paid = tuning.counted(a) if a.unverified else None
    return {"score_with_mana_paid": paid} if paid else {}


_NONE_COUNTED = "none was fully counted"


def _none_counted(run: Run) -> str:
    """Why no fully counted build is the answer: there was none, or the user's own build ruled them out."""
    ruled_out = any(not a.broken and a.score > 0 and tuning.counted(a) is not None and not all(run.order(a)[:2])
                    # (or the user's own build is kept beside its re-tuned version whose mana lasts)
                    or bool(a.kept_own and a.unverified and a.sustain_fix)
                    for c in run.concepts if not c.alternative and c.status != tuning.DROPPED for a in c.attempts)
    if not ruled_out:
        return _NONE_COUNTED
    base = run.baseline()
    copy = base is not None and base.best is not None and not base.best.kept_own
    return (f"every version whose mana lasts deals over {MANA_LOSS_LIMIT:.0%} less than your own build"
            + (" as re-tuned here" if copy else "") + _or_no_better(run))


def _or_no_better(run: Run) -> str:
    """Added to "over 30% less" when a version was within that but no better than theirs whose mana lasts."""
    base = run.baseline()
    own = base.best if base is not None else None
    re_tuned = tuning._re_tuned(own) if own is not None and own.kept_own else None
    copy = tuning.counted(re_tuned) if re_tuned is not None else None  # (its version whose mana lasts)
    if own is None or not run.own_lasting() or not (
            copy and round(1 - copy / own.score, 3) <= MANA_LOSS_LIMIT) and not any(
            (paid := tuning.counted(a)) and not a.broken and a is not own and not run.may_replace_own(a)
            and round(1 - paid / own.score, 3) <= MANA_LOSS_LIMIT
            for c in run.concepts if not c.alternative and c.status != tuning.DROPPED for a in c.attempts):
        return ""
    return f", or isn't over {tuning.WORTH_CHANGING:.0%} stronger than your version whose mana lasts"


def _why_unverified_won(a: Any, run: Run) -> str:
    if getattr(a, "kept_own", None):
        if _none_counted(run) == _NONE_COUNTED:
            return f" It is your own build, {tuning.own_words(a)}: no version here beat it by over {tuning.WORTH_CHANGING:.0%}, and none has mana that lasts."
        return (f" It is your own build, {tuning.own_words(a)}: any version here whose mana lasts deals over "
                f"{MANA_LOSS_LIMIT:.0%} less{_or_no_better(run)}.")
    paid = tuning.counted(a) if run.order(a)[1] else None
    if (beside := _lasting_beside(run, a)) and not beside["theirs"]:
        return (f" The build beside it, {beside['whose']}, has mana that lasts ({beside['damage_after']:,.0f} Boss DPS), "
                f"for over {MANA_LOSS_LIMIT:.0%} less.")
    own_paid = tuning.counted(a)
    if own_paid and not beside and not _own_beside(a) and run.over_lasting(a):
        return f" The version beside it, its own, has mana that lasts ({own_paid:,.0f} Boss DPS), for over {MANA_LOSS_LIMIT:.0%} less."
    if beside or _own_beside(a):
        paid = run.own_lasting()
        return f" The version beside it whose mana lasts is your own build with other supports ({paid:,.0f} Boss DPS), for over {MANA_LOSS_LIMIT:.0%} less."
    return (f" It was picked by its version that pays for its mana ({paid:,.0f} Boss DPS)." if paid else
            " No fully counted build was found, so this is the best of the unverified ones."
            if (why := _none_counted(run)) == _NONE_COUNTED else f" It is the best of the unverified builds: {why}.")


def _own_beside(a: Any) -> bool:
    """Whether the version whose mana lasts, beside a re-tuned build whose mana may not, is one of the user's own."""
    lasting, paid = (getattr(a, "as_given", None) or {}).get("lasting"), tuning.counted(a) if a.unverified else None
    return bool(lasting and paid and round(lasting, 1) == round(paid, 1))


def _too_close(run: Run, a: Any) -> bool:
    """Stronger than the user's own build, but not by enough to replace it (tuning.WORTH_CHANGING)."""
    base = run.baseline()
    own = base.best if base is not None else None
    if a is None or own is None or a is own or run.may_replace_own(a):
        return False
    (lasting, most), theirs = tuning.by_mana(a), run.own_lasting()
    return _just_over(lasting, theirs) or bool(own.kept_own and _just_over(most, tuning.by_mana(own)[1]))


def _just_over(this: float | None, theirs: float | None) -> bool:
    return bool(this and theirs and this > theirs and not tuning.beats(this, theirs))


def _re_tuned_too_close(a: Any) -> bool:
    """The same of the re-tuned build, beside the user's own that was kept."""
    kept = a.kept_own or {}
    doubt = kept.get("unverified")
    return (_just_over(_finite(kept.get("re_tuned")), a.score) and not tuning.other_reason(doubt)
            and bool(a.unverified or not doubt))


def _any_too_close(run: Run, answer: Any) -> bool:
    """Whether a build made here is stronger than the user's own that is the answer, or beside it, by too little."""
    a, base = answer[1], run.baseline()
    if base is None or a is not base.best or not (a.kept_own or _own_beside(a)):
        return False
    kept = a.kept_own or {}
    return (not tuning.other_reason(kept.get("unverified")) and _just_over(_finite(kept.get("re_tuned")), a.score)) or any(
        _too_close(run, run.best_of(c)) for c in run.concepts if not c.alternative and c.status != tuning.DROPPED)


def _picked_because(run: Run, answer: Any) -> str:
    """Why the run's answer was picked, in a few words (shown on its row)."""
    base = run.baseline()
    if run.short_of_given() and run.loses_with_totems(answer[1]):  # (theirs isn't in the run)
        theirs, total = run.totems["totems_total"], tuning.totems_total(answer[1])
        build = "the popular build this run started from" if run.request.get("mode") == "refine-meta" else "the build you gave"
        return (f"the one that deals the most with all its totems up of the builds here, but {build} " + (
            f"deals more that way: {theirs:,.0f} against {total:,.0f}, every totem each can keep up counted" if theirs > total else
            f"deals nearly as much that way ({theirs:,.0f} against {total:,.0f}, every totem each can keep up counted), too little to be worth changing it for"))
    rivals = run.totem_rivals(answer[:2])
    ahead = base is not None and answer[1] is base.best and (answer[1].totem_behind or rivals)
    return (f"cheaper uniques, within {metagame.TIE_WITHIN:.0%} of the best" if answer[2] else
            f"your own build, {tuning.own_words(answer[1])}: another version hits harder with one totem, but it doesn't deal over "
            f"{tuning.WORTH_CHANGING:.0%} more than {run.theirs('yours')} with all the totems each can keep up"
            if ahead and getattr(answer[1], "kept_own", None) else
            f"the strongest build that also deals more than {run.theirs('yours')} with all the totems each can keep up"
            + (", with its mana paid for" if answer[1].unverified else "") if rivals else
            f"your own build, {tuning.own_words(answer[1])}: it comes first as its mana lasts, and a stronger one is shown beside it"
            if getattr(answer[1], "kept_own", None) and not answer[1].unverified and answer[1].sustain_fix
            and (_finite(answer[1].sustain_fix.get("damage_before")) or 0) > answer[1].score else
            f"your own build, {tuning.own_words(answer[1])}: no version here beat it by the rule for mana that may not last"
            if getattr(answer[1], "kept_own", None) and answer[1].unverified else
            f"your own version whose mana lasts, shown beside this one, deals over {MANA_LOSS_LIMIT:.0%} less"
            if (beside := _lasting_beside(run, answer[1])) and beside["theirs"] else
            f"the strongest build here whose mana lasts, shown beside this one, deals over {MANA_LOSS_LIMIT:.0%} less"
            if beside else
            f"best of the unverified builds ({_none_counted(run)})"
            if answer[1].unverified and not run.order(answer[1])[1] else
            f"your own build, {tuning.own_words(answer[1])}: a build made here is stronger, but by under "
            f"{tuning.WORTH_CHANGING:.0%} by the numbers compared, too little to be worth changing it for"
            if getattr(answer[1], "kept_own", None) and _any_too_close(run, answer) else
            f"no build whose mana lasts is over {tuning.WORTH_CHANGING:.0%} stronger than your own version that lasts, shown "
            "beside this one"
            if answer[1].unverified and _any_too_close(run, answer) else
            f"your own version whose mana lasts, shown beside this one, deals over {MANA_LOSS_LIMIT:.0%} less"
            if _own_beside(answer[1]) else
            f"its own version whose mana lasts, shown beside this one, deals over {MANA_LOSS_LIMIT:.0%} less"
            if answer[1].unverified and run.over_lasting(answer[1]) else
            "highest Boss DPS with its mana paid for" if answer[1].unverified else
            "best fully counted build" if run.unverified_rivals(answer[:2]) else
            "highest Boss DPS")


_OLD_SCORE = ("Saved before Exalt Engine's current scoring (skills Path of Building shows per use, such as Leap Slam, "
              "made per second; Worldcutter ranked at one stage; a mana cost the build may not sustain makes it "
              "unverified; a skill used by a totem scored as one totem's, with its mana; every socket filled with common "
              "runes by one rule; rare weapons and armour at 20% quality; the buffs of Freezing Mark, Voltaic Mark, "
              "Mana Tempest and Mana Battery left out; an imported build's uniques at their own rolls and with their own lines, a Mageblood's Legacies included), so its Boss DPS may be damage per use, "
              "count all of Worldcutter's stages, need mana it doesn't have, leave sockets empty, leave out quality, count "
              "those buffs or have an imported build's uniques at average rolls or with default lines, and can't be "
              "compared with new builds; score it again to compare")
_OLD_RUN = ("This run started before Exalt Engine's current scoring (skills Path of Building shows per use, such as "
            "Leap Slam, made per second; Worldcutter ranked at one stage; a mana cost the build may not sustain "
            "makes it unverified; a skill used by a totem scored as one totem's, with its mana; every socket filled with "
            "common runes by one rule; rare weapons and armour at 20% quality; the buffs of Freezing Mark, "
            "Voltaic Mark, Mana Tempest and Mana Battery left out; an imported build's uniques at their own rolls and with their own lines, a Mageblood's Legacies included), so some of its Boss DPS numbers "
            "may be damage per use, count all of Worldcutter's stages, need mana the build doesn't have, leave "
            "sockets empty, leave out quality, count those buffs or have an imported build's uniques at average "
            "rolls or with default lines; start a new run to compare them with new builds")


def _untuned_note(run: Run, c: Any, a: Any) -> str:
    """Why the shown build is its concept's first pass, in plain words ("" when it was tuned, or when a
    baseline or an alternative isn't tuned by design)."""
    if a.round > 0 or c.baseline or c.alternative:
        return ""
    if run.phase != tuning.FINISHED and c.status == tuning.KEPT:
        if c.rounds_used:
            n = c.rounds_used
            return (f"Still tuning: none of its {n} round{'s' if n != 1 else ''} so far beat its first-pass build, "
                    "which is shown.")
        return "Not tuned yet: this is its first-pass build; the run hasn't tuned it so far."
    if c.rounds_used:
        n = c.rounds_used
        return (f"Untuned: none of its {n} tuning round{'s' if n != 1 else ''} gave a better playable build, so this "
                "is its first-pass build.")
    if any(e.get("round", 0) > 0 for e in c.setup_errors):
        return ("Untuned: every change tried on it was refused as a setup error (no round was charged), so this is "
                "its first-pass build.")
    return "Untuned: this is its first-pass build; it got no tuning rounds."


_NAME_NOISE = {"a", "an", "the", "of", "with", "and", "build", "retry", "fixed", "fix", "again", "v2", "v3", "new"}


def _name_words(name: Any, skill: str) -> set[str]:
    skill_words = set(re.findall(r"[a-z0-9]+", skill.lower()))
    return {w for w in re.findall(r"[a-z0-9]+", str(name or "").lower()) if w not in _NAME_NOISE | skill_words}


def _looks_like_retry(failed: dict[str, Any], later: dict[str, Any], named_skill: bool) -> bool:
    """A working concept that retries a failed one: the same boss skill and, in a run built around one skill
    (where every concept shares it), a name that says it's the same idea."""
    boss = (failed.get("skills") or {}).get("boss")
    if not boss or (later.get("skills") or {}).get("boss") != boss or later.get("alternative") or later.get("baseline"):
        return False
    if not named_skill:
        return True
    a, b = _name_words(failed.get("name"), str(boss)), _name_words(later.get("name"), str(boss))
    if not a or not b:
        return a == b and bool(failed.get("name"))
    return len(a & b) / min(len(a), len(b)) >= 0.5


def _with_outcomes(rows: list[dict[str, Any]], answer_id: str | None, answer_tuned: bool | None, *,
                   named_skill: bool = False, finished: bool = True, shown_id: str | None = None,
                   ) -> list[dict[str, Any]]:
    """Each concept's outcome in plain words, for the build card and the AI: the answer, a setup error
    (it never worked: no damage bar), too weak, its rounds broke, tuned... A concept that never worked and
    was retried by a later working one (see _looks_like_retry) is folded into it (merged_into).
    answer_tuned is None for an answer that isn't tuned by design (a baseline or an alternative)."""
    for row in rows:
        status, reason = row.get("status"), str(row.get("reason") or "")
        tuned = bool(row.get("rounds_used"))
        if row["concept_id"] == answer_id:
            outcome = "answer"
            text = "the answer" if finished else "leading so far"
            if answer_tuned is False:
                if not finished and status == tuning.KEPT:
                    text += ", no round has beaten its first pass yet" if tuned else ", not tuned yet"
                else:
                    text += ", no round beat its first pass" if tuned else ", untuned"
        elif not row.get("best_so_far"):
            outcome, text = "setup_error", "setup error: it never produced a working build"
        elif status == tuning.DROPPED and "under half" in reason:
            pct = re.search(r"\((\d+%)\)\s*$", reason)
            outcome, text = "too_weak", f"too weak ({pct.group(1)} of the best)" if pct else "too weak"
        elif row.get("unverified") and status != tuning.DROPPED:
            outcome, text = "unverified", "unverified: " + tuning.unverified_reason(row.get("unverified")) + (
                {tuning.KEPT: " (being tuned)", tuning.RESERVE: " (in reserve)"}.get(status, "") if not finished else "")
        elif status == tuning.COLLAPSED and reason.startswith("stop:"):
            # its tries were refused as setup errors (free): the rounds it did use still count
            outcome = "tries_refused"
            text = ("tuned, then stopped: its next changes couldn't be set up" if tuned else
                    "not tuned: the changes tried on it couldn't be set up")
        elif status == tuning.COLLAPSED:
            outcome, text = "rounds_broke", "stopped: its tuning rounds broke the build"
        elif status == tuning.DROPPED:
            why = reason.removeprefix("dropped:").strip()
            outcome, text = "dropped", f"dropped: {why}" if why else "dropped"
        elif status == tuning.STOPPED:
            outcome, text = ("tuned", "tuned") if tuned else ("untuned", "not tuned")
        elif status == tuning.RESERVE:
            outcome, text = "reserve", "in reserve, not tuned" + ("" if finished else " yet")
            if "likely understated" in reason:
                text += ": under half the leader's score, but likely understated, so not dropped"
        elif status == tuning.KEPT:
            outcome, text = "kept", "being tuned" if tuned else "kept for tuning"
        elif status == tuning.SCORED:
            outcome, text = "scored", "scored, waiting for the first-pass cut"
        elif status == tuning.BASELINE:
            outcome, text = "baseline", "the original (the yardstick)"
        else:
            outcome, text = str(status), str(status)
        if row["concept_id"] == shown_id and outcome != "answer":
            text += " (shown)"
        row["outcome"], row["outcome_text"] = outcome, text
    for i, row in enumerate(rows):
        if row["outcome"] != "setup_error":
            continue
        retry = next((r for r in rows[i + 1:] if r["outcome"] != "setup_error"
                      and _looks_like_retry(row, r, named_skill)), None)
        if retry is not None:
            row["merged_into"] = retry["concept_id"]
            retry["earlier_failed_attempts"] = retry.get("earlier_failed_attempts", 0) + 1
    return rows


@mcp.tool(title="Make a build survivable", annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=False), meta=_CARD_META)
@_tells_update
async def make_survivable(
    run_id: Annotated[str, Field(max_length=40)],
    ctx: Context,
    min_life: Annotated[int | None, Field(ge=1, le=100_000, description="Minimum life. Default 3,000 for life builds.")] = None,
    min_energy_shield: Annotated[int | None, Field(ge=1, le=200_000, description="Minimum energy shield. Default 4,000 for energy-shield builds.")] = None,
    concept_id: Annotated[str | None, Field(max_length=10, description="Optional: start from this concept's best build (e.g. an alternative the user picked) instead of the run's answer.")] = None,
) -> dict:
    """Re-optimize the run's best build to be sturdier and show the trade.

    Caps fire, cold and lightning resistance, sets a life or energy-shield floor, reports chaos
    resistance, then maximizes damage within that. Returns the new build and the trade, e.g.
    "-18% DPS, +2,400 life".
    """
    async with _run_lock(run_id):
        store = _runs()
        run = await _runs_call(store.load, run_id)
        try:
            run.check_current_scores()  # its trade ("-18% DPS") would compare per second with per use
        except RunError as exc:
            raise ToolError(str(exc)) from exc
        answer = _answer(run, _meta_availability())
        best = answer[:2] if answer else None
        if concept_id:
            pick = next((x for x in run.concepts if x.id == concept_id), None)
            if pick is None or run.best_of(pick) is None:
                raise ToolError(f"concept {concept_id!r} has no working build in this run")
            best = (pick, run.best_of(pick))
        if best is None:
            raise ToolError("this run has no working build yet")
        c, a = best
        base_build = CandidateBuild.model_validate(a.build)
        own_note = None
        theirs = "the user's own build " + ("with other supports" if (a.kept_own or {}).get("swaps") else "as they gave it")
        if a.kept_own and a.kept_own.get("unplayable"):  # no re-tuned copy to compare with
            own_note = (f"{theirs}, with its rares' own rolls, its items' own quality and other things the "
                        "sturdier version leaves out")
        elif a.kept_own:
            own_note = ("the re-tuned version of the user's own build, which is what was made sturdier; "
                        f"{theirs} scores {a.score:,.0f}, with its rares' own rolls, its items' own quality and other things this "
                        "version leaves out")
            # the user's own build, kept as they gave it: a sturdier version starts from the engine's copy of it,
            # so it's compared with that copy re-tuned, not with what the copy can't hold
            a = replace(a, score=a.kept_own.get("re_tuned") or 0.0, stats=a.kept_own.get("stats") or {},
                        unverified=a.kept_own.get("unverified"), sustain_fix=a.kept_own.get("sustain_fix"), kept_own=None)
        stats = a.stats
        es_build = (stats.get("energy_shield") or 0) > (stats.get("life") or 0)
        if min_life is None and min_energy_shield is None:
            if es_build:
                min_energy_shield = _SURVIVABLE_DEFAULT_ES
            else:
                min_life = _SURVIVABLE_DEFAULT_LIFE
        constraints = {"cap_elemental_res": True, "min_life": min_life, "min_es": min_energy_shield}
        o = await _engine_retry(_optimized, base_build, ctx, f"making {c.name} survivable", constraints=constraints,
                                goal_key=run.goal, locked_mods={}, own_runes=False,
                                **({"totems": totems} if (totems := _totems_for(run, base_build)) else {}))
        o = _put_first(o, lambda score, total: run.beats_given(None, score, total))
        if o.get("socket_problems"):
            raise EngineFailure("the survivable version's sockets aren't filled by the rule every build follows: "
                                + "; ".join(o["socket_problems"][:4]) + ". This is Exalt Engine's fault: nothing "
                                "was saved")
        unplayable = _broken_reason(o["summary"], o["build"], o["score"])
        if unplayable:
            raise ToolError(f"the survivable version isn't usable: {unplayable}. Nothing was saved; try a lower "
                            "life or energy-shield target, or keep the glass-cannon build.")
        new = o["summary"].get("stats") or {}
        # like for like: with the mana of both paid for, or else both at their most damaging
        sturdy = SimpleNamespace(score=o["score"], unverified=o["summary"].get("unverified"),
                                 sustain_fix=o.get("sustain_fix"))
        pair = _like_for_like(sturdy, a)
        trade = _trade(stats, new, *(((pair[1], pair[0]), "with the mana of both paid for"
                                      if None not in (tuning.counted(sturdy), tuning.counted(a))
                                      else "both at their most damaging") if pair and pair[2] else ()))
        if pair and pair[2]:
            trade["compared"] = pair[2]
        survivable = {
            "from_concept": c.id, "from_round": a.round, "constraints": constraints,
            "constraints_met": o["constraints_met"], "constraint_report": o["constraint_report"],
            "score": o["score"], "stats": _headline(new), "trade": trade, "pob_code": o["pob_code"],
            "build": o["build"].model_dump(by_alias=True, mode="json", exclude_defaults=True),
            "chaos_res": new.get("chaos_res"),
            **({"unverified": _unverified_text(o['summary']['unverified'])}
               if o["summary"].get("unverified") else {}),
            **({"compared_with": own_note} if own_note else {}),
            **({"sustain_fix": o["sustain_fix"]["summary"]} if (o.get("sustain_fix") or {}).get("summary") else {}),
        }
        both = _attempt(o)
        if found := _totem_versions(both, run):
            survivable["totem_versions_note"] = found["note"]
        run.survivable = survivable
        await _runs_call(store.save, run)
    out = {k: v for k, v in survivable.items() if k != "pob_code"}
    out["changes"] = _short(o["changes"])
    out["exalt_engine_version"] = __version__
    out["glass_cannon"] = {"score": a.score, "stats": _headline(stats)}
    unmet = [f"{k.replace('_', ' ')} {v.get('value'):,} of {v.get('target'):,}"
             for k, v in (o["constraint_report"] or {}).items()
             if isinstance(v, dict) and v.get("met") is False and isinstance(v.get("value"), (int, float))
             and isinstance(v.get("target"), (int, float))]
    if unmet and ((o.get("sustain_fix") or {}).get("other_version") or {}).get("reaches_targets"):
        out["not_reached"] = ("This version misses a target (" + "; ".join(unmet) + "). It comes first because its mana "
                              "lasts: the version beside it reaches every target, but its mana may not last.")
    elif unmet:
        out["not_reached"] = ("Not every target could be reached with realistic gear (" + "; ".join(unmet)
                              + "). This is the closest the optimizer got; say so, or try a lower target.")
    if (new.get("chaos_res") or 0) < 0 and (new.get("life") or 0) > 1:  # life 1 = Chaos Inoculation
        out["chaos_note"] = f"chaos resistance is {new.get('chaos_res')}%, which hurts against chaos damage"
    assumptions = _assumptions([x for x in a.conditions if x.get("value") not in (None, False, 0, "")],
                               o["summary"].get("main_skill_not_modelled"), o["summary"].get("resource_note"),
                               o["summary"].get("warnings"))
    if assumptions:
        out["assumptions"] = assumptions
    other = _show_other_version(o.get("sustain_fix"))
    if other:
        out["other_version"] = other
    _show_totem_versions(out, both, run)
    if o["summary"].get("sockets"):
        out["runes_note"] = RUNES_NOTE
    if o["summary"].get("damage_split"):
        out["damage_split"] = o["summary"]["damage_split"]
    if o["summary"].get("full_dps"):
        out["full_dps"] = o["summary"]["full_dps"]
    _share(out, o["pob_code"], ctx, card=True, notes=_summary_notes(
        o["summary"], enabled=_enabled(a.conditions), sustain_fix=out.get("sustain_fix"),
        runes_note=out.get("runes_note"), totem_versions_note=out.get("totem_versions_note")))
    return out


def _trade(old: dict[str, Any], new: dict[str, Any], dps: tuple[float, float] | None = None,
           how: str | None = None) -> dict[str, Any]:
    """What going from `old` to `new` costs and gives. dps: the (old, new) Boss DPS to compare, when it isn't
    simply theirs, and how says which they are."""
    def num(d, k):
        v = d.get(k)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0

    parts, out = [], {}
    dps_old, dps_new = dps or (num(old, "combined_dps"), num(new, "combined_dps"))
    if dps_old > 0:
        out["dps_change_pct"] = round((dps_new - dps_old) / dps_old * 100, 1)
        parts.append(f"{out['dps_change_pct']:+.0f}% DPS" + (f" ({how})" if how else ""))
    for key, label in (("life", "life"), ("energy_shield", "energy shield"), ("effective_hp", "effective HP")):
        diff = num(new, key) - num(old, key)
        out[f"{key}_change"] = round(diff)
        if abs(diff) >= 1:
            parts.append(f"{diff:+,.0f} {label}")
    for key in ("fire_res", "cold_res", "lightning_res", "chaos_res"):
        if key in new:
            out[key] = f"{num(old, key):.0f}% -> {num(new, key):.0f}%"
    out["summary"] = ", ".join(parts)
    return out


# ---------------------------------------------------------------------------
# Starter prompts (shown as quick actions in MCP clients that support prompts)
# ---------------------------------------------------------------------------

_LOOP = (
    "Work like this:\n"
    "1. Use list_classes, get_patch_notes and the search_* tools to get exact names (skills, supports, "
    "passives, ascendancy nodes, uniques).\n"
    "2. Call start_tuning_run, tell me it takes about 11 steps (a few minutes), then add 4-5 genuinely different "
    "concepts with add_concept, close_first_pass, and tune the kept concepts with tune_concept until every "
    "verdict says stop.\n"
    "3. Call tuning_report. Lead with the winner's Boss DPS and one line on why it won. Give me the viewer link if "
    "it has one, or tell me to open it from the build card (don't paste the PoB code: the card or the code file "
    "has it), the damage and defenses, each round's numbers, "
    "the runners-up and why the others were dropped, then explain in a few sentences why the winner is strong "
    "and what the Path of Building numbers do and do not account for. Offer a sturdier version and to save it, "
    "in plain words (not tool names)."
)


def _lead_with_skill(name: str, skill: str) -> str:
    """A concept's name starts with its main skill, so the card's rows say what each one is ("Worldcutter: Slicing
    Winds crit", not "Slicing Winds crit"). A name that already has the skill in it is kept."""
    name, skill = _arg(name, 100), _arg(skill, 60)
    if not skill or skill.casefold() in name.casefold():
        return name
    return _arg(f"{skill}: {name}", 100)


def _arg(text: str, limit: int = 120) -> str:
    """Prompt arguments come from the user's client: keep them to one short line."""
    return " ".join(str(text or "").split())[:limit]


@functools.lru_cache(maxsize=None)
def _data(name: str) -> list[dict]:
    try:
        with open(DATA_DIR / f"{name}.json", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return []


def _a(phrase: str) -> str:
    return phrase if phrase.startswith("a ") else f"a {phrase}"


def _classes() -> dict[str, list[str]]:
    return {c["class"]: list(c.get("ascendancies") or []) for c in _data("classes") if c.get("class")}


def _canonical(value: str, options: list[str]) -> str:
    """Match a user-typed name to the exact game name when it is a case-insensitive match."""
    return next((o for o in options if o.lower() == value.lower()), value)


@mcp.prompt(title="Theorycraft a build")
def theorycraft(idea: str = "a strong build") -> str:
    """Kick off a theorycrafting session from a free-form idea."""
    return (
        f"Let's theorycraft a strong Path of Exile 2 build, popular or not. Seed idea: {_arg(idea, 300)}.\n"
        "Start with get_patch_notes (optionally with a query) to see recent buffs and nerfs.\n" + _LOOP
    )


# One line per run mode, so the AI passes the mode the user chose. The viewer's "Start a build" page
# has the same lines (MODE_* in viewer/js/start.js); keep them in step.
_MODE_LINES = {
    "off-meta": 'Mode: off-meta. Call start_tuning_run with mode="off-meta": look for builds few players run, '
                "not the popular ones. If it runs in open mode instead, tell me why.",
    "open": 'Mode: open. Call start_tuning_run with mode="open": the strongest build, popular or not.',
    "refine-meta": 'Mode: refine-meta. Call start_tuning_run with mode="refine-meta": start from what top players '
                   "run and make it better. If it returns a starter build, add it unchanged with "
                   "add_concept(original=true), then variations of it; if it runs in open mode instead, tell me why.",
    "improve": 'Mode: improve. Call start_tuning_run with mode="improve": my own build (below) is the original. Pass '
               "my code as pob_code, or if I described it, write it as a build and pass it as original_build. Add it "
               "unchanged with add_concept(original=true), then variations of it, and show my build beside the best "
               "one.",
}
# The modes the "New build: pick a class" prompt offers (improve starts from the user's build: improve_my_build).
_NEW_BUILD_MODES = ("open", "off-meta", "refine-meta")

# What an improve run may change, one line each (the Start page has the same lines: KEEP_SKILL_* in start.js).
_KEEP_SKILL_LINES = {
    True: "Keep my main skill (keep_skill=true): change what helps it, not the skill.",
    False: "Change anything (keep_skill=false): the main skill may change too.",
}
_MAX_OWN_DESCRIPTION = 1000
_OWN_CODE = "My build's Path of Building code:\n"  # (OWN_CODE and OWN_DESCRIBED in start.js)
_OWN_DESCRIBED = "My build, as I describe it: "
_OWN_NOTES = "\nWhat I said about it: "
_XML_STARTS = ("<?xml", "<PathOfBuilding")
_CODE_PIECE = 20  # a pasted code's lines are at least this long, but its last; words rarely are


def _own_build_text(text: str) -> str:
    """The user's build for an improve prompt: a pasted Path of Building code as one unbroken line (anything
    they wrote around it follows as their notes), PoB's XML as pasted, or their description as one paragraph."""
    raw = str(text or "").strip()
    if raw.startswith(_XML_STARTS):  # Path of Building's XML export: the import tool reads it as it is
        return _OWN_CODE + raw[:metagame.MAX_POB_CODE_LEN]
    # a code is one unbroken word, which pasting can break into long lines; a description is short words
    parts = re.split(r"(\s+)", raw)
    words, breaks = parts[::2], [""] + ["\n" in gap or "\r" in gap for gap in parts[1::2]]
    best, best_len, start, run_len = (0, 0), 0, None, 0
    for i, word in enumerate(words):
        if not re.fullmatch(r"[A-Za-z0-9_\-+/=]+", word):
            start = None
            continue
        # a code goes on across a line break, after a long piece; a short one or a space ends it
        if start is None or not breaks[i] or len(words[i - 1]) < _CODE_PIECE:
            start, run_len = i, 0
        run_len += len(word)
        if run_len > best_len:
            best, best_len = (start, i + 1), run_len
    code = "".join(words[best[0]:best[1]])
    if len(code) < 100:
        return _OWN_DESCRIBED + _arg(text, _MAX_OWN_DESCRIPTION)
    rest = _arg(" ".join(words[:best[0]] + words[best[1]:]), _MAX_OWN_DESCRIPTION)
    return _OWN_CODE + code[:metagame.MAX_POB_CODE_LEN] + (_OWN_NOTES + rest if rest else "")


@mcp.prompt(title="New build: pick a class")
def new_build(
    class_name: Annotated[str, Field(description="Base class, e.g. Sorceress, Warrior, Ranger.")],
    ascendancy: Annotated[str, Field(description="Optional ascendancy, e.g. Stormweaver. Leave empty to let the AI choose.")] = "",
    skill: Annotated[str, Field(description="Optional main skill, e.g. Spark. Leave empty to let the AI choose.")] = "",
    mode: Annotated[str, Field(description="open (default: strongest, meta or not), off-meta (something few people play) or refine-meta (improve a popular build).")] = "open",
) -> str:
    """Start a build for a chosen class and ascendancy (and optionally a skill), in one of the run modes."""
    classes = _classes()
    cls = _canonical(_arg(class_name, 40), list(classes))
    asc = _arg(ascendancy, 40)
    owner = {a.lower(): (c, a) for c, ascs in classes.items() for a in ascs}
    if cls not in classes and cls.lower() in owner and not asc:
        cls, asc = owner[cls.lower()]  # an ascendancy typed into the class field
    asc = _canonical(asc, classes.get(cls, []))
    skl = _arg(skill, 80)
    if not cls:
        who = "a class and ascendancy of your choice"
    elif asc:
        who = f"{cls} ({asc})"
    else:
        who = f"{cls} (pick the ascendancy that suits the idea best)"
    if cls in classes and asc and asc not in classes[cls]:
        who += f". Note: {asc} is not a {cls} ascendancy ({', '.join(classes[cls])}); check with the user"
    run_mode = _arg(mode, 20).lower()
    run_mode = run_mode if run_mode in _NEW_BUILD_MODES else "open"
    if skl:
        what = f"built around {skl}"
    elif run_mode == "refine-meta":
        what = "starting from a popular build that fits, if there is one"
    else:
        what = "using whichever main skill gives the most damage"
    return (
        f"Design a high-damage Path of Exile 2 build for {_a(who)}, {what}.\n" + _MODE_LINES[run_mode] + "\n"
        "Check get_patch_notes for recent changes that help or hurt this choice first.\n" + _LOOP
    )


@mcp.prompt(title="Improve my build")
def improve_my_build(
    build: Annotated[str, Field(description="Your Path of Building code, or a few sentences describing your build.")],
    keep_skill: Annotated[str, Field(description="yes (default): keep your main skill. no: change anything, the main skill too.")] = "yes",
) -> str:
    """Improve your own build: it's the original, variations of it are tuned, and it stays the answer if none beats it by over 1%."""
    keep = _arg(keep_skill, 10).lower() not in ("no", "n", "false", "0")
    return (
        "Use the Exalt Engine tools to improve my Path of Exile 2 build.\n" + _MODE_LINES["improve"] + "\n"
        + _KEEP_SKILL_LINES[keep] + "\n"
        "Check get_patch_notes for recent changes that help or hurt this build first.\n" + _LOOP + "\n"
        + _own_build_text(build)
    )


_SURPRISE = ("Choose the class, ascendancy and main skill yourself, around an interaction most players have "
             "missed (a unique, a support combination, a keystone or an ascendancy node).")


@mcp.prompt(title="Surprise me")
def surprise_me() -> str:
    """The AI picks the class, ascendancy and skill: an unusual but strong build."""
    return "Surprise me: design an unusual but genuinely strong Path of Exile 2 build. " + _SURPRISE + "\n" + _LOOP


@mcp.prompt(title="Build around a unique")
def build_around_unique(
    unique: Annotated[str, Field(description="A unique item's name, e.g. Ab Aeterno.")],
) -> str:
    """Build around one unique item."""
    name = _canonical(_arg(unique, 80), [u.get("name", "") for u in _data("uniques")])
    return (
        f"Design a strong Path of Exile 2 build around the unique item {name}. "
        "Look it up with search_uniques first, work out what its mods enable, then pick the class, "
        "ascendancy, skill and passives that exploit it best.\n" + _LOOP
    )


@mcp.prompt(title="Break the new patch")
def break_the_patch(
    version: Annotated[str, Field(description="Optional patch, e.g. 0.4.0. Leave empty for the newest notes.")] = "",
) -> str:
    """Find the strongest build the latest patch notes make possible."""
    which = f"the {_arg(version, 20)} patch notes" if _arg(version) else "the newest patch notes"
    return (
        f"Read {which} with get_patch_notes (use list_patch_notes to find the right thread). "
        "List the biggest buffs and new mechanics, then design the build that abuses them hardest. "
        "Say which change it exploits.\n" + _LOOP
    )


# ---------------------------------------------------------------------------
# The Start wizard: four short steps for a player who doesn't know where to start. Apps that show cards show
# them as buttons (start_card.html); in other apps the AI asks the same questions. Either way the answers come
# back through start_wizard, which returns the same plan the prompts above give.
# ---------------------------------------------------------------------------

_WIZARD_WHAT = {
    "new": ("Make a new build", "Pick a class, and a skill if you have one in mind."),
    "improve": ("Improve my build", "Paste your Path of Building code, or describe your build."),
    "surprise": ("Surprise me", "The AI picks the class, ascendancy and main skill: an unusual but strong build."),
}
_WIZARD_MODES = {
    "open": ("Strongest build, meta or not", "The default."),
    "off-meta": ("Something few people play", "Leaves out the popular combinations."),
    "refine-meta": ("Improve a popular build", "Starts from what top players run and makes it better."),
}
_WIZARD_KEEP = {True: ("Keep my main skill", "Change what helps it, not the skill."),
                False: ("Change anything", "The main skill may change too.")}
_WIZARD_NO_DATA = "Needs poe.ninja data; without it, this runs as the strongest build, and the AI says so."
_WIZARD_MESSAGE = "Start my build with the Exalt Engine wizard: "  # (the card's message starts so)
_WIZARD_QUESTIONS = ("these questions one message at a time, in plain words, each with its options: start with the "
                     "first, then ask only the steps its answer needs (a step marked 'for' is only for that answer; "
                     "Surprise me goes straight to the last step). With the first question, say once that they can "
                     "also answer everything in one line (for example \"New build, Monk, you pick the ascendancy and "
                     "skill, strongest\"). When a reply answers several questions, don't ask those again: ask only "
                     "what's still missing.")
_WIZARD_NO_FILL = "Never fill in an answer the user didn't give."
_WIZARD_ASK = ("Ask " + _WIZARD_QUESTIONS + " Then call start_wizard with the answers and follow the plan it returns. "
               + _WIZARD_NO_FILL)


def _wizard_steps(avail: metagame.Availability) -> list[dict[str, Any]]:
    def options(table: dict, notes: dict | None = None) -> list[dict[str, Any]]:
        return [{"value": k, "label": label, "detail": detail, **({"needs": notes[k]} if notes and k in notes else {})}
                for k, (label, detail) in table.items()]

    no_data = {} if avail.usable else {"off-meta": _WIZARD_NO_DATA, "refine-meta": _WIZARD_NO_DATA}
    return [
        {"step": 1, "id": "what", "question": "What would you like?", "options": options(_WIZARD_WHAT),
         "note": "Surprise me goes straight to the last step."},
        {"step": 2, "id": "class", "for": "new", "question": "Which class, and which ascendancy?",
         "classes": [{"name": c, "ascendancies": a} for c, a in _classes().items()],
         "note": "The ascendancy can be left to the AI."},
        {"step": 2, "id": "build", "for": "improve", "question": "What's your build?",
         "note": "Paste its Path of Building code (Path of Building: Import/Export Build > Generate), or describe it "
                 "in a few sentences."},
        {"step": 3, "id": "skill", "for": "new", "question": "Which main skill?",
         "note": "Name one (e.g. Spark), or leave it to the AI."},
        {"step": 3, "id": "keep_skill", "for": "improve", "question": "Keep your main skill?",
         "options": [{"value": k, "label": label, "detail": detail} for k, (label, detail) in _WIZARD_KEEP.items()]},
        {"step": 4, "id": "mode", "for": "new", "question": "What kind of build?",
         "options": options(_WIZARD_MODES, no_data)},
        {"step": 4, "id": "start", "question": "Check the choices and start."},
    ]


def _wizard_class(class_name: str | None, ascendancy: str | None) -> tuple[str, str]:
    """The class and ascendancy as the game names them; a ToolError says what's wrong."""
    classes = _classes()
    cls = _canonical(_arg(class_name, 40), list(classes))
    asc = _arg(ascendancy, 40)
    owner = {a.lower(): (c, a) for c, ascs in classes.items() for a in ascs}
    if cls not in classes and cls.lower() in owner and (not asc or asc.lower() == cls.lower()):
        cls, asc = owner[cls.lower()]  # an ascendancy given as the class
    if not cls:
        raise ToolError("a new build needs a class (or choose what='surprise' to let the AI pick everything)")
    if cls not in classes:
        raise ToolError(f"{cls!r} isn't a class: {', '.join(classes)}")
    if asc:
        asc = _canonical(asc, classes[cls])
        if asc not in classes[cls]:
            raise ToolError(f"{asc} isn't a {cls} ascendancy: {', '.join(classes[cls])} (or leave it to the AI)")
    return cls, asc


def _wizard_skill(skill: str | None) -> str:
    """The skill as the game names it; one Path of Building doesn't know is refused, with the nearest names."""
    names = [x["name"] for x in _data("skills") if x.get("name")]
    skl = _canonical(_arg(skill, 80), names)
    if skl and names and skl not in names:
        import difflib

        near = difflib.get_close_matches(skl, names, n=3, cutoff=0.6)
        raise ToolError(f"{skl!r} isn't a skill Path of Building knows" + (f" (did you mean {', '.join(near)}?)" if near
                        else "") + ": use its exact name, or leave it to the AI")
    return skl


def _wizard_keep_code(build: str) -> tuple[str | None, str]:
    """A pasted Path of Building code (or PoB's XML) is kept on this computer and passed on by its id; a
    description stays text. Returns (build_id, what the user said besides the code) or (None, the description)."""
    raw = str(build or "").strip()
    if raw.startswith(_XML_STARTS):
        from . import pob_import

        try:
            pob_import._parse_xml(raw)
        except pob_import.PobImportError as exc:
            raise ToolError(f"that Path of Building XML can't be read ({exc}): paste all of it, or the code from "
                            "Path of Building's Import/Export Build > Generate") from exc
        return _builds().put(raw), ""
    # a label glued onto the code ("pob=eNrt...", "PoB:eNrt..."): set apart, so it is a note and not the code
    raw = re.sub(r"(?<!\S)([A-Za-z]{1,15}[:=])(?=[A-Za-z0-9_+/-]{100,})", r"\1 ", raw)
    own = _own_build_text(raw)
    if not own.startswith(_OWN_CODE):
        return None, own[len(_OWN_DESCRIBED):]
    code = own[len(_OWN_CODE):].partition(_OWN_NOTES)[0]
    # A code's last line is long, so a note on the next line has its first word joined onto the code: give words
    # back (up to three) until the code is exactly a build's data.
    words = raw.split()
    start = end = None
    for i, word in enumerate(words):  # the code is made of whole words of the same split
        if not code.startswith(word):
            continue
        total, j = 0, i
        while j < len(words) and total < len(code):
            total += len(words[j])
            j += 1
        if "".join(words[i:j]).startswith(code):
            start, end = i, j
            break
    problem = None
    for stop in range(end, max(start, end - 4), -1) if start is not None else ():
        try:
            pobcode.decode("".join(words[start:stop]), strict=True)
        except pobcode.PobCodeError as exc:
            problem = problem or exc
            continue
        notes = _arg(" ".join(words[:start] + words[stop:]), _MAX_OWN_DESCRIPTION)
        return _builds().put("".join(words[start:stop])), notes
    raise ToolError(f"that isn't a Path of Building code ({problem or 'it was not found'}): paste the code from Path "
                    "of Building's Import/Export Build > Generate, or describe the build in words instead")


# the improve line's way of passing the build, for a build kept by its id (the plan otherwise as the prompt's)
_IMPROVE_PASS = "Pass my code as pob_code, or if I described it, write it as a build and pass it as original_build."
assert _IMPROVE_PASS in _MODE_LINES["improve"]
_WIZARD_NOTES = _MAX_OWN_DESCRIPTION  # what the user said besides the code: as long as a description


_WIZARD_PLANS: dict[str, tuple[float, dict[str, Any]]] = {}  # plan_id -> (made at, the plan), this server only
_WIZARD_PLAN_S = 3600
_PLAN_ID_RE = re.compile(r"w[0-9a-f]{12}")


async def _wizard_plan(avail: metagame.Availability, what: str, class_name: str | None, ascendancy: str | None,
                       skill: str | None, mode: str, build: str | None, build_id: str | None, keep_skill: bool,
                       notes: str | None) -> dict[str, Any]:
    """The plan for the player's answers: the same text the prompts give."""
    if what == "surprise":
        chosen, plan, args = "surprise me (the AI picks the class, ascendancy and main skill)", surprise_me(), {}
    elif what == "new":
        cls, asc = _wizard_class(class_name, ascendancy)
        skl = _wizard_skill(skill)
        plan = new_build(cls, asc, skl, mode)
        kind = _WIZARD_MODES[mode][0].lower()
        chosen = (f"a new {cls} build ({asc or 'ascendancy left to the AI'}), "
                  f"{'around ' + skl if skl else 'main skill left to the AI'}, {kind}")
        args = {"class_name": cls, **({"ascendancy": asc} if asc else {}), **({"skill": skl} if skl else {}),
                "mode": mode}
    else:
        if bool(build and build.strip()) == bool(build_id):
            raise ToolError("improve needs the user's build: build (their code or description) or build_id, one of them")
        keep_line = _WIZARD_KEEP[keep_skill][0].lower()
        if build_id:
            if not build_links.valid_id(build_id) or not await anyio.to_thread.run_sync(_builds().get, build_id):
                raise ToolError(f"build {build_id} isn't on this computer any more: ask the user for the code again")
            bid, said = build_id, _arg(notes, _WIZARD_NOTES)
        else:
            bid, said = await anyio.to_thread.run_sync(_wizard_keep_code, build or "")
        if bid:
            said = _arg(said, _WIZARD_NOTES)
            own = (f"My build is kept on this computer as build_id {bid}: pass build_id=\"{bid}\" to start_tuning_run "
                   "(not pob_code)." + (_OWN_NOTES + said if said else ""))
            plan = ("Use the Exalt Engine tools to improve my Path of Exile 2 build.\n"
                    + _MODE_LINES["improve"].replace(_IMPROVE_PASS, f'Pass build_id="{bid}": my build is kept on '
                                                                    "this computer.") + "\n"
                    + _KEEP_SKILL_LINES[keep_skill] + "\n"
                    "Check get_patch_notes for recent changes that help or hurt this build first.\n" + _LOOP + "\n"
                    + own)
            chosen = f"improve my build (kept as {bid}), {keep_line}"
            args = {"build_id": bid, **({"notes": said} if said else {})}
        else:
            plan = improve_my_build(said, "yes" if keep_skill else "no")
            chosen = f"improve my build (as I described it), {keep_line}"
            args = {"build": said}
        args["keep_skill"] = keep_skill
    out: dict[str, Any] = {"wizard": "plan", "chosen": chosen, "call": {"what": what, **args}, "plan": plan,
                           "next": "Follow the plan now, as if the user had written it, starting with its first step."}
    if what == "new" and mode != "open" and not avail.usable:
        out["mode_note"] = _WIZARD_NO_DATA
    return out


def _keep_wizard_plan(out: dict[str, Any]) -> dict[str, Any]:
    """Keep the card's plan here for an hour; the AI gets it back by its id (the plan's call)."""
    now = time.monotonic()
    for pid in [k for k, (at, _) in _WIZARD_PLANS.items() if now - at > _WIZARD_PLAN_S]:
        del _WIZARD_PLANS[pid]
    while len(_WIZARD_PLANS) >= 50:
        del _WIZARD_PLANS[next(iter(_WIZARD_PLANS))]
    pid = "w" + secrets.token_hex(6)
    out = {**out, "call": {"plan_id": pid}}
    _WIZARD_PLANS[pid] = (now, out)
    return out


@mcp.tool(
    name="start_wizard", title="Start a build (guided)",
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False),
    meta={"ui": {"resourceUri": START_CARD_URI}},
)
@_tells_update
async def start_wizard(
    ctx: Context,
    plan_id: Annotated[str | None, Field(max_length=20, description="The plan the user chose on the card, as their message names it.")] = None,
    what: Annotated[Literal["new", "improve", "surprise"] | None, Field(description="Only with the user's own answers: in apps without the card, or with no_card=true when the card isn't showing. Leave empty to get the steps. new: a new build; improve: the user's own build; surprise: the AI picks everything.")] = None,
    class_name: Annotated[str | None, Field(max_length=40, description="new: the class.")] = None,
    ascendancy: Annotated[str | None, Field(max_length=40, description="new: the ascendancy, or empty to let the AI choose.")] = None,
    skill: Annotated[str | None, Field(max_length=80, description="new: the main skill, or empty to let the AI choose.")] = None,
    mode: Annotated[Literal["open", "off-meta", "refine-meta"], Field(description="new: open (default, strongest meta or not), off-meta or refine-meta.")] = "open",
    build: Annotated[str | None, Field(max_length=200_000, description="improve: the user's Path of Building code, or their description of the build.")] = None,
    build_id: Annotated[str | None, Field(max_length=20, description="improve: the build's id, as an earlier start_wizard call gave it.")] = None,
    keep_skill: Annotated[bool, Field(description="improve: true (default) keeps the main skill; false lets it change.")] = True,
    notes: Annotated[str | None, Field(max_length=_WIZARD_NOTES, description="improve with build_id: what the user said about their build besides its code.")] = None,
    no_card: Annotated[bool, Field(description="true only when the user says the card isn't showing, or answers the steps in the chat themselves; with the answers they gave in the chat.")] = False,
) -> dict:
    """A guided start for a player who isn't sure what to ask for, or who asks for a build without naming a class,
    skill, item, idea or build of their own ("make me a strong build"): four short steps (what they want; class and
    ascendancy, or their own build; main skill, or keep it; kind of build). Call it without answers to get the
    steps: apps that show cards show them as buttons, and the user's message then names a plan_id to call it with.
    Without a card, or when the user says it isn't showing (then with no_card=true), ask the steps' questions and
    call it with the user's answers. Never fill in an answer the user didn't give."""
    avail = _meta_availability()
    if plan_id is not None:
        kept = _WIZARD_PLANS.get(plan_id) if _PLAN_ID_RE.fullmatch(plan_id) else None
        if kept is None or time.monotonic() - kept[0] > _WIZARD_PLAN_S:
            raise ToolError(f"plan {plan_id} isn't on this server (it was made over an hour ago, or the server has "
                            "restarted since): call start_wizard with no answers to show the card again")
        return dict(kept[1])  # a copy: the update notice is added to results, not to the kept plan
    if what is None:
        if _card_shown(ctx):
            # The app said it shows cards, but ChatGPT and Claude Desktop sometimes don't draw this one: the line
            # to the user names the ways out, and this reply carries the questions for them.
            how = ("The user is choosing on the card shown with this result. Say one short line that they can pick "
                   "there, that if no card shows they can say so and you'll ask here, and that \"show the card\" "
                   "brings it back. Then stop and wait: their message will start with \"" + _WIZARD_MESSAGE + "\" and "
                   "name a plan_id to call start_wizard with. While the card shows, don't ask these questions in the "
                   "chat, and don't answer them yourself. If they ask for the card again, call start_wizard with no "
                   "answers again for a fresh one. If the user says there's no card, or answers the steps in the chat "
                   "instead, then and only then carry on in the chat: ask " + _WIZARD_QUESTIONS + " Then call "
                   "start_wizard with their answers and no_card=true, and follow the plan it returns. "
                   + _WIZARD_NO_FILL)
        else:
            how = _WIZARD_ASK
        return {"wizard": "steps", "steps": _wizard_steps(avail), "how": how, "version_line": _version_status(ctx)["line"]}
    if _card_shown(ctx) and not no_card:
        raise ToolError("the user picks on the card: call start_wizard with no answers and wait for their message "
                        "(it names a plan_id). If they already told you what they want, skip the wizard and start "
                        "the run from what they said. If they say the card isn't showing, or answered the steps in the "
                        "chat, ask them any steps still open in the chat and pass their answers with no_card=true.")
    return await _wizard_plan(avail, what, class_name, ascendancy, skill, mode, build, build_id, keep_skill, notes)


@mcp.tool(
    name="start_card_choose", title="Start card: the player's choices",
    description="Used by the Start wizard's card only: checks the player's choices and keeps the plan for the AI, "
                "which gets it from start_wizard with the plan_id.",
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False),
    meta={"ui": {"resourceUri": START_CARD_URI, "visibility": ["app"]}},
)
async def start_card_choose(
    what: Annotated[Literal["new", "improve", "surprise"], Field(description="new, improve or surprise.")],
    class_name: Annotated[str | None, Field(max_length=40)] = None,
    ascendancy: Annotated[str | None, Field(max_length=40)] = None,
    skill: Annotated[str | None, Field(max_length=80)] = None,
    mode: Annotated[Literal["open", "off-meta", "refine-meta"], Field()] = "open",
    build: Annotated[str | None, Field(max_length=200_000)] = None,
    keep_skill: Annotated[bool, Field()] = True,
) -> dict:
    return _keep_wizard_plan(await _wizard_plan(_meta_availability(), what, class_name, ascendancy, skill, mode, build,
                                                None, keep_skill, None))


@mcp.tool(
    name="start_card_data", title="Start card: pictures and skills",
    description="Used by the Start wizard's card only: class or ascendancy portraits, the skill names it suggests, "
                "and the link to the local viewer's Start a build page.",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
    meta={"ui": {"resourceUri": START_CARD_URI, "visibility": ["app"]}},
)
async def start_card_data(
    class_name: Annotated[str | None, Field(max_length=40, description="Empty: every class's portrait and the skill names. A class: its ascendancies' portraits.")] = None,
) -> dict:
    classes = _classes()
    if class_name:
        cls = _canonical(_arg(class_name, 40), list(classes))
        if cls not in classes:
            raise ToolError("not a class")
        names = classes[cls]
        pictures = await anyio.to_thread.run_sync(lambda: {a: portraits.data_uri(cls, a) for a in names})
        return {"class_name": cls, "portraits": pictures}
    pictures = await anyio.to_thread.run_sync(lambda: {c: portraits.data_uri(c) for c in classes})
    return {"portraits": pictures, "skills": sorted({x["name"] for x in _data("skills") if x.get("name")}),
            "start_url": await anyio.to_thread.run_sync(_start_page_link)}


@mcp.prompt(title="Start here (guided)")
def start_here() -> str:
    """Not sure what to ask for? Four short steps to start a build."""
    return ("Help me start a Path of Exile 2 build: call start_wizard and take me through its steps, then follow the "
            "plan it gives you.")


_COMPLETE_SOURCES = {
    ("new_build", "class_name"): lambda ctx: sorted(_classes()),
    ("new_build", "ascendancy"): lambda ctx: _ascendancies_for(ctx.get("class_name", "")),
    ("new_build", "skill"): lambda ctx: sorted({s["name"] for s in _data("skills") if s.get("name")}),
    ("new_build", "mode"): lambda ctx: list(_NEW_BUILD_MODES),
    ("improve_my_build", "keep_skill"): lambda ctx: ["yes", "no"],
    ("build_around_unique", "unique"): lambda ctx: sorted({u["name"] for u in _data("uniques") if u.get("name")}),
}


def _ascendancies_for(class_name: str) -> list[str]:
    classes = _classes()
    cls = _canonical(class_name.strip(), list(classes))
    if cls in classes:
        return classes[cls]
    return sorted({a for asc in classes.values() for a in asc})


def complete_argument(prompt: str, argument: str, value: str, context: dict[str, str] | None = None) -> Completion | None:
    """Suggestions for a prompt argument: names starting with what was typed first, then names containing it."""
    source = _COMPLETE_SOURCES.get((prompt, argument))
    if source is None:
        return None
    typed = (value or "").strip().lower()
    options = source(context or {})
    starts = [o for o in options if o.lower().startswith(typed)]
    contains = [o for o in options if typed and typed in o.lower() and o not in starts]
    matches = starts + contains
    return Completion(values=matches[:100], total=len(matches), has_more=len(matches) > 100)


@mcp.completion()
async def _complete(
    ref: Any, argument: CompletionArgument, context: CompletionContext | None
) -> Completion | None:
    if not isinstance(ref, PromptReference):
        return None
    return complete_argument(ref.name, argument.name, argument.value, (context.arguments if context else None) or {})


def serve() -> None:
    """Run the MCP server over stdio. `exalt-engine` (entry.py) calls this."""
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    if note := translated_note(_engine.luajit):
        log.warning("%s", note)
    portraits.ensure_in_background()  # first start: fetch the class pictures quietly; never waits
    icons.ensure_in_background()  # and the skill icons
    _start_viewer()
    updates.ensure_in_background()  # at most once a day: is a newer version out? never waits
    mcp.run()


main = serve  # backwards compatible name


if __name__ == "__main__":
    serve()
