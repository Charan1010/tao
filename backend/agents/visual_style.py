"""Optional source-grounded M6 art direction, independent of the storyboard contract."""

from __future__ import annotations

from typing import Literal

from backend.agents.visual_context import VisualContext, VisualFailed, canonical_bytes, sha256

StyleMode = Literal["0", "1", "2"]
STYLE_NAMES = {
    "0": "current",
    "1": "rich_golden_silhouette",
    "2": "minimal_atmospheric_silhouette",
}
_STYLE = {
    "1": (
        "Rich illustrated world: opaque dark faceless silhouettes, fine warm golden contour "
        "lines, textured antique ochre with restrained rust and green accents, richly composed "
        "natural environments, dimensional light and handcrafted detail. Keep every figure "
        "readable and maintain consistent silhouette identity through clothing and shape."
    ),
    "2": (
        "Calm minimal atmospheric illustration: dark navy and charcoal faceless figures, subtle "
        "thin soft-gold edging, muted amber parchment dusk, gently layered mist, sparse "
        "compositions with ample breathing room, restrained surface texture and clear simple "
        "framing suitable for gentle later camera motion. Maintain readable silhouette identity."
    ),
}
_SETTING = {
    "epic_gita": (
        "An epic-era-inspired Indian landscape is a visual idiom, not a historical assertion. "
        "Use grounded artisan, gardener and ordinary-life motifs when supported by the scene; "
        "chariots, warriors or battlefield imagery only when specifically warranted by the "
        "approved story. Do not turn every character or shot into Krishna and Arjuna."
    ),
    "upanishadic": (
        "Quiet woodland, hermitage, rural paths and natural surroundings when appropriate to "
        "the approved scene. Show manuscripts as unmarked aged pages; verified verse overlays "
        "are made later, not in the artwork. Never force a hermitage or manuscript into a "
        "different scene."
    ),
    "generic_or_mixed": (
        "Select a setting from the approved story and evidence for each scene; do not assume "
        "a single era, region, tradition or named character. Use grounded, culturally respectful "
        "environments without inventing source facts."
    ),
}
_PRIORITY = (
    "Selected art style governs rendering, palette and figure treatment above incompatible M4 "
    "photorealism or face-detail language. Preserve all approved story meaning, roles, identities, "
    "objects, camera/transition intent, evidence constraints and exact timing; adapt the setting "
    "to each actual scene. Use this same style for complete prompts, corrective prompts, inserts "
    "and quality review; never approve a material anatomy, coherence, source or text defect "
    "merely because the image is stylized. No lettering, glyphs or readable marks in artwork."
)


def setting_category(context: VisualContext) -> str:
    """Classify verified locus prefixes, not topic keywords or speculative history."""
    categories = set()
    for row in context.payload["research"]["evidence_registry"].values():
        if row.get("verification_status") != "verified_quote":
            continue
        locus = row.get("locus")
        if not isinstance(locus, str) or ":" not in locus:
            continue
        prefix = locus.split(":", 1)[0].lower()
        categories.add({"bg": "epic_gita", "up": "upanishadic"}.get(prefix, "generic_or_mixed"))
    return next(iter(categories)) if len(categories) == 1 else "generic_or_mixed"


def profile_for(context: VisualContext, mode: StyleMode = "0") -> dict:
    if mode not in STYLE_NAMES:
        raise VisualFailed("Unknown M6 visual style mode")
    profile = {"mode": mode, "name": STYLE_NAMES[mode], "version": "1"}
    if mode != "0":
        category = setting_category(context)
        profile.update(
            {
                "setting_category": category,
                "setting_guidance": _SETTING[category],
                "art_direction": _STYLE[mode],
                "priority": _PRIORITY,
            }
        )
    return {**profile, "sha256": sha256(canonical_bytes(profile))}


def selected_style(context: VisualContext) -> dict:
    """Mode zero's absent profile is the backward-compatible original contract."""
    value = context.payload.get("visual_style")
    if value is None:
        return profile_for(context)
    expected = profile_for(context, value.get("mode"))
    if expected != value or value.get("mode") == "0":
        raise VisualFailed("Invalid or stale M6 visual style profile")
    return expected


def with_style(context: VisualContext, mode: StyleMode = "0") -> VisualContext:
    profile = profile_for(context, mode)
    payload = {k: v for k, v in context.payload.items() if k != "visual_style"}
    if mode != "0":
        payload["visual_style"] = profile
    return VisualContext(payload, context.raw_files)


STYLE_INSTRUCTION = (
    "\nFor this request, visual_style in the structured input is the approved art direction. "
    "Apply its priority rule above conflicting visual-rendering instructions elsewhere. "
    "Do not infer factual identity from shared style. Intentional faceless silhouette and "
    "natural occlusion are not defects; visible impossible anatomy and other material "
    "defects still require assessment. Preserve the selected style in every revised prompt."
)


def style_instruction(context: VisualContext) -> str:
    return STYLE_INSTRUCTION if selected_style(context)["mode"] != "0" else ""


def style_context(context: VisualContext) -> dict:
    """Keep the exact mode-zero LLM payload unchanged."""
    return {"visual_style": selected_style(context)} if "visual_style" in context.payload else {}


def style_matches(value: dict | None, selected: dict) -> bool:
    # Old mode-zero artifacts had no style provenance. Nondefault modes never
    # match absent, altered or earlier revision profiles.
    return value == selected or (value is None and selected["mode"] == "0")
