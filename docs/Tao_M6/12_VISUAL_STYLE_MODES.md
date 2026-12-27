# M6 visual style modes

Choose **Visual style** in the manual M6 workflow, or `--visual-style 0|1|2`
in `scripts/demo_visual.py`.

| Mode | Art direction |
|---|---|
| 0 (default) | Original M6 cinematic art direction, unchanged creative prompts, schemas and cache identity. |
| 1 | Rich golden silhouette illustration: dark faceless figures, fine golden outlines, textured ochre, rust/green accents and detailed artistic environments. |
| 2 | Minimal atmospheric silhouette: navy/charcoal figures, soft fine golden edges, muted amber, layered mist, sparse composition and gentle-motion-friendly framing. |

The new modes require the LLM director; they do not change the pinned
M2–M5 artifacts, exact approved script or shot timing, M6 v3 continuity and
repair loops, safety/text constraints, image budget or paid authorization.
A verified Gita locus prefix maps to an epic-inspired Indian setting;
verified Upanishad loci map to quiet woodland/rural/heritage surroundings.
Unknown or mixed corpora use scene-grounded settings without an invented
historical claim. These settings are creative guidance, not new factual
assertions; approved story intent takes priority. Chariots/warriors are
not added merely because the source is Gita, and manuscripts remain blank.
The LLM writes complete prompts; Python does not append creative prose to
image requests. Intentional silhouette occlusion is not judged as a
missing body part, but obvious material anatomy defects still count.

Nondefault profiles override only conflicting visual-rendering language in
M4. The chosen profile is sent to the existing director, image critic,
targeted repair and sequence assessment; no additional model call is
introduced. The same profile also guides optional inserts and correction
of invalid compiled prompts. Mode 0 preserves the original model payload.

Reports, request records, and handoff manifests identify the selected
profile and its hash. A nondefault profile participates in image cache
identity, even if two requests happen to contain identical prompt text.
Resume checks reject mismatched profile/version, while pre-profile mode
0 artifacts remain compatible. To compare styles, use a fresh run with
prior M6 blank and select the desired mode; both episodes can use the
same mode with automatically selected appropriate settings.

Offline fixture output is synthetic and can verify selection, prompt
transport, budget, validation, artifact provenance and resume/cache
isolation only. It is not a genuine FLUX style preview. A fresh authorized
live run is required to judge the final visual quality.
