"""Optional source-grounded M6 art direction, independent of the storyboard contract."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Literal

from backend.agents.visual_context import VisualContext, VisualFailed, canonical_bytes, sha256

StyleMode = Literal["0", "1", "2", "3"]
STYLE_NAMES = {
    "0": "current",
    "1": "rich_golden_silhouette",
    "2": "minimal_atmospheric_silhouette",
    "3": "soft_cinematic_animated_illustration",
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
    "3": (
        "Soft cinematic 2D animated illustration, semi-realistic stylized figures with "
        "expressive drawn faces, subtle linework, muted natural palette, soft painterly "
        "backgrounds and coherent natural light. No photography. Source-appropriate historic "
        "attire or explicitly approved contemporary settings."
    ),
}
_REFERENCE_ROOT = Path(__file__).with_name("style_references")
_REFERENCE_MANIFEST = json.loads((_REFERENCE_ROOT / "manifest.json").read_text())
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
    "vedic": (
        "Use the actual verified Vedic passage and approved scene for context. Natural "
        "landscape, ritual or hymnic imagery only when supported; avoid assigning later "
        "epic characters, exact dates or speculative ritual details."
    ),
    "yoga": (
        "Convey the approved Yoga Sūtra concept through grounded practice, reflection or "
        "ordinary life as appropriate. Avoid substituting a different scripture's scene, "
        "deity or claim about historical practice."
    ),
    "epic_other": (
        "Use the particular approved epic narrative or ordinary-life metaphor. Do not "
        "reuse Krishna and Arjuna imagery, attribute unsupported identities, or make "
        "visual staging a historical assertion."
    ),
    "shakta": (
        "Use respectful imagery of the actual approved Śākta scene, source-supported "
        "characters and symbols only; do not invent deity iconography or conflate texts."
    ),
    "nondual_dialogue": (
        "Follow the actual non-dual passage and scene, with suitable reflective or "
        "dialogic imagery; avoid inventing teachers, historical eras or settings."
    ),
    "trika": (
        "Select source-appropriate reflective visual motifs from the approved Trika "
        "context; do not treat abstract concepts as literal historical scenes."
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
        # Reviewed locus prefixes from the live canon inventory. This is optional art
        # guidance, never workflow identity/routing. Unknown/mixed always fall back.
        categories.add(
            {
                "bg": "epic_gita",
                "up": "upanishadic",
                "rv": "vedic",
                "av": "vedic",
                "yv": "vedic",
                "ys": "yoga",
                "mbh": "epic_other",
                "vr": "epic_other",
                "vr-ce": "epic_other",
                "dm": "shakta",
                "ag": "nondual_dialogue",
                "ks": "trika",
            }.get(prefix, "generic_or_mixed")
        )
    return next(iter(categories)) if len(categories) == 1 else "generic_or_mixed"


def profile_for(context: VisualContext, mode: StyleMode = "0") -> dict:
    if mode not in STYLE_NAMES:
        raise VisualFailed("Unknown M6 visual style mode")
    profile = {"mode": mode, "name": STYLE_NAMES[mode], "version": "1" if mode == "0" else "2"}
    if mode != "0":
        category = setting_category(context)
        name = (
            ("golden_katha" if category == "upanishadic" else "golden_gita")
            if mode == "1"
            else ("minimal" if mode == "2" else "animated")
        )
        profile.update(
            {
                "setting_category": category,
                "setting_guidance": _SETTING[category],
                "art_direction": _STYLE[mode],
                "priority": _PRIORITY,
                "style_exemplar": {"id": "style:" + name, **_REFERENCE_MANIFEST[name]},
            }
        )
    return {**profile, "sha256": sha256(canonical_bytes(profile))}


def selected_style(context: VisualContext) -> dict:
    """Mode zero's absent profile is the backward-compatible original contract."""
    value = context.payload.get("visual_style")
    if value is None:
        return profile_for(context)
    if not isinstance(value, dict):
        raise VisualFailed("Invalid M6 visual style profile")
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
    mode = selected_style(context)["mode"]
    if mode == "0":
        return ""
    specifics = (
        "For human figures render anonymous, non-detailed faceless silhouettes; convey emotion "
        "by posture and gesture, never visible eyes, facial expression or realistic skin detail. "
        "Object-only shots retain the same illustration style without adding people."
        if mode in {"1", "2"}
        else "Render consistent soft cinematic drawn 2D animation; expressive drawn faces are "
        "welcome. Do not alternate with live-action photography or faceless silhouette style."
    )
    return (
        STYLE_INSTRUCTION + " " + specifics + " For human figures use appropriate historically "
        "inspired garments in historical settings, and contemporary dress only where explicitly "
        "grounded in the approved scene. The exemplar is style only, never an identity or scene "
        "source. For a material style mismatch use an existing semantic major issue, not minor "
        "aesthetics; realistic photos are not accepted as animation or silhouettes. Minor palette "
        "variations and legitimate silhouette occlusions are not material defects. "
        "Complete creative and revised prompts must avoid incompatible positive rendering details."
    )


def style_context(context: VisualContext) -> dict:
    """Keep the exact mode-zero LLM payload unchanged."""
    return {"visual_style": selected_style(context)} if "visual_style" in context.payload else {}


def style_matches(value: dict | None, selected: dict) -> bool:
    # Old mode-zero artifacts had no style provenance. Nondefault modes never
    # match absent, altered or earlier revision profiles.
    return value == selected or (value is None and selected["mode"] == "0")


def style_exemplar(context: VisualContext) -> tuple[dict, bytes] | None:
    """Actual owner-approved pixels, not creative identity or location references."""
    exemplar = selected_style(context).get("style_exemplar")
    if not exemplar:
        return None
    raw = (_REFERENCE_ROOT / exemplar["file"]).read_bytes()
    if sha256(raw) != exemplar["sha256"]:
        raise VisualFailed("Style exemplar hash mismatch")
    return {"asset_id": exemplar["id"], "role": "style"}, raw


def style_prefix(context: VisualContext) -> str:
    """Fixed renderer constraint; no free creative prose or scene additions."""
    mode = selected_style(context)["mode"]
    if mode == "0":
        return ""
    if mode == "1":
        look = (
            "Rich golden silhouette illustration, opaque faceless dark silhouettes, fine "
            "gold contours, textured antique ochre and warm natural environments."
        )
    elif mode == "2":
        look = (
            "Minimal atmospheric silhouette illustration, anonymous opaque navy-charcoal "
            "faceless figures, thin soft gold contours, muted amber dusk, layered mist."
        )
    else:
        look = (
            "Soft cinematic drawn 2D animation, semi-realistic illustrated expressive "
            "faces, muted palette, gentle painterly backgrounds and consistent linework."
        )
    return (
        "RENDERING STYLE: " + look + " For people use source-appropriate attire, with historic "
        "garments in historic settings. No photography. Follow the current scene, not the "
        "exemplar's subjects or composition. "
    )


_PHOTO = re.compile(
    r"\b(?:photorealistic|photo-realistic|live-action|realistic photograph|"
    r"photographic realism|digital photograph)\b",
    re.I,
)
_FACE = re.compile(
    r"\b(?:visible eyes|detailed eyes|expressive eyes|gentle eyes|eyes gentle|eyes focused|"
    r"face calm|calm face|facial expression|expressive face|detailed face|realistic face|"
    r"visible facial features|detailed facial features|realistic skin|facial details|skin texture|"
    r"subtle smile|gentle smile|soft smile|illuminating face|resolved expression|"
    r"focused depth on hands and face)\b",
    re.I,
)
_SILHOUETTE = re.compile(
    r"\b(?:faceless silhouette style|opaque dark silhouette|anonymous black silhouette)\b", re.I
)
_NEGATION = re.compile(
    r"\b(?:no|not|never|without|avoid|exclude|rather than|instead of|free of)\b", re.I
)


def style_prompt_errors(context: VisualContext, prompt: str) -> list[str]:
    """Only specific positive contradictions, never require literal aesthetic words."""
    mode = selected_style(context)["mode"]
    if mode == "0":
        return []
    errors = []
    for pattern in [_PHOTO, _FACE if mode in {"1", "2"} else _SILHOUETTE]:
        for match in pattern.finditer(prompt):
            before = re.split(r"[.;:!?]", prompt[max(0, match.start() - 100) : match.start()])[-1]
            if _NEGATION.search(before):
                continue
            errors.append(f"Selected style conflicts with positive creative cue: {match.group()!r}")
    return list(dict.fromkeys(errors))


def style_submission_errors(context: VisualContext, prompt: str, refs: list[dict]) -> list[str]:
    """Validate the actual compiled renderer control and ordered role contract."""
    exemplar = style_exemplar(context)
    if not exemplar:
        return []
    errors = []
    if not prompt.startswith(style_prefix(context)):
        errors.append("Final provider prompt lacks exact selected rendering style")
    if not refs or refs[0] != exemplar[0] or sum(r["role"] == "style" for r in refs) != 1:
        errors.append("Final provider request must contain one style-only exemplar as image 1")
    if "Reference image 1 is for style. STYLE ONLY:" not in prompt:
        errors.append("Final provider prompt lacks style-only image 1 role instruction")
    return errors
