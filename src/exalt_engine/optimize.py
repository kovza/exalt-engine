"""Turn an optimizer variant (PobEngine.optimize, lua/optimizer.lua) back into a CandidateBuild.

The optimizer rebuilds every variant from the same driver payload this module produces, so
`engine.score(apply_variant(build, variant).to_driver())` scores the variant exactly as the
optimizer reported it.
"""

from __future__ import annotations

from collections.abc import Callable

from .build_format import CandidateBuild, Catalyst, Gem, GemRef, ItemSpec
from .pob import PobEngine

_SPEC_FIELDS = ("slot", "base", "name", "implicits", "mods")


def _gem_name(ref: GemRef) -> str:
    return ref.name if isinstance(ref, Gem) else ref


def apply_variant(build: CandidateBuild, variant: dict) -> CandidateBuild:
    """`build` with the variant's rares, main-skill supports and runes.

    Each variant item replaces the input item at its `input_index` (0-based) or, for a new rare,
    is added after the input items, in order. Supports the variant keeps at the same position
    keep their original entry (and level); the others become plain names (level 1).
    """
    items = list(build.items)
    added: list[ItemSpec] = []
    for raw in variant.get("items") or []:
        spec = ItemSpec.model_validate({k: raw[k] for k in _SPEC_FIELDS if raw.get(k) is not None})
        index = raw.get("input_index")
        if index is None:
            added.append(spec)
        elif 0 <= int(index) < len(items):
            items[int(index)] = spec
        else:
            raise ValueError(f"variant item input_index {index} is out of range")
    items += added

    main = build.main_skill
    names = variant.get("main_supports")
    if names is None:
        supports = list(main.supports)
    else:
        supports: list[GemRef] = []
        for i, name in enumerate(names):
            original = main.supports[i] if i < len(main.supports) else None
            supports.append(original if original is not None and _gem_name(original) == name else name)
    new_main = main.model_validate({**main.model_dump(), "supports": supports})
    update: dict = {"items": items, "main_skill": new_main}
    if "runes" in variant or build.runes:
        # the optimizer fills every socket by its rule (lua/runes.lua), whatever the build had
        update["runes"] = variant.get("runes") or None
    if build.catalysts:
        # a re-rolled ring or amulet keeps its slot's kind, with the quality the new piece can have (lua/catalyst.lua)
        update["catalysts"] = [Catalyst.model_validate(c) for c in variant.get("catalysts") or []]
    if variant.get("attribute_preference") in ("strength", "dexterity", "intelligence"):
        # what the attribute nodes give: the split's counts, the rest the preference
        update["attribute_preference"] = variant["attribute_preference"]
        split = variant.get("attribute_split")
        update["attribute_split"] = split if isinstance(split, dict) and split else None
    return build.model_copy(update=update)


def optimize_build(
    engine: PobEngine,
    build: CandidateBuild,
    options: dict | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    driver_build: dict | None = None,
) -> dict:
    """Run the optimizer on a CandidateBuild. Each variant gets a `build` (the CandidateBuild as
    JSON-ready data) made with apply_variant. `driver_build` overrides `build.to_driver()`
    (e.g. server.driver_payload, which fills in an attribute preference); it must come from
    the same build."""
    payload = driver_build or build.to_driver()
    pref = payload.get("attribute_preference")
    if pref and not build.attribute_preference:
        # Keep what the optimizer ran with, so the variant builds score the same.
        build = build.model_copy(update={"attribute_preference": pref})
    result = engine.optimize(payload, options, on_progress)
    for variant in [*(result.get("variants") or []), *filter(None, [(result.get("all_totems") or {}).get("variant")])]:
        variant["build"] = apply_variant(build, variant).model_dump(by_alias=True, exclude_none=True)
    return result
