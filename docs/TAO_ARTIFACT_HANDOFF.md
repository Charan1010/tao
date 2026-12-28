# Fresh episode artifact handoff

Production selection must use the immutable episode UUID and revision, never a guessed topic or
corpus name. The manual M3–M7 workflows now default to `episode_selection=all`, so a new M2 question
can flow through each stage whether the question concerns the Gita, an Upanishad, a Veda or another
source supported by the research catalog.

- `all` processes all distinct episode/revision pairs in the selected upstream artifact.
- `UUID` selects exactly one episode and is rejected if multiple revisions would match.
- `UUID/revision` selects an explicit revision (for example, `.../2` or `.../0002`).
- `gita`, `katha`, and `both` remain compatibility aliases for the original two audition UUIDs;
  they are not classifications of fresh research questions.

For a fresh manual run, start M2 with a question and pass each completed run's ID downstream:
M3 consumes M2; M4 consumes M3; M5 consumes M4 and its pinned M3; M6 consumes exact M2, M3, M4,
and the new M5 run; M7 consumes the matching M5 and newly produced M6 runs. Keep all the source
run IDs consistent. A newly recorded narration cannot be stitched to the old M6 timing manifest.
Do not reuse a mismatched snapshot. For a single new question, leave `episode_selection=all`.

## Dragon HD Omni compatibility

M5 measures real PCM samples and shot intervals. Omni does not support SSML bookmarks, so
unit/span timing may be unavailable; do not fabricate those times. Word events and shot timing
are sufficient for M7 captions and frame synchronization; optional measured insert candidates in
M6 are omitted if timing is absent. M7 uses actual measured silence for verse holding, and the
accepted source text for verse cards. Both classic and Omni share this contract.

The current M7 portrait/short profile still requires no more than 180 seconds of measured audio;
longer episodes require a future explicit longform profile, not silent truncation. M6's selected
images and human-review warnings remain mandatory. If M6 explicitly ran without cinematic
refinement, M7 can derive one cue per approved storyboard shot from exact M5 timing; motion
stays conservative because cinematic sequence geometry/assessment is absent. True cinematic
runs must still produce the verified matching cinematic sequence manifest.

Offline regression and mock provider tests establish identity, artifact and timeline compatibility,
not the visual quality of a new paid model generation. M2's corpus catalog and evidence
verification still apply. Sanskrit spoken recitation is a separate feature.
