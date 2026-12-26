# Optional M6 cinematic refinement (before M7)
This is a second visual pass on a successful prior M6 run, not another full image generation.
No M2–M5 edits, no new approved M4 shot IDs or rewriting the audio.

- Requires explicit live artifact mode, matching prior M6 artifact and actual M5 timing,
  LLM director plus image reviewer, paid-call confirmation. Workflow field `cinematic_refine`
  defaults false, so the existing baseline remains reproducible. Costs count NEW image submissions.
- First sequence vision pass sees the actual ordered selected stills, M3 beat purpose and claims,
  M2 curated research, M4 shot treatment/framing/motion and M5 delivery/timing. It returns strict
  geometry/transition advice, at most two material repairs, and at most two optional close/detail
  inserts per episode. Exact IDs are checked and one invalid assessment correction is allowed.
- Enforce recurring person/location/object canonical reference links in Python. Keep existing
  references already using the canonical anchor, replace identity chains with canonical anchors,
  add missing reference bytes; maximum two references and earlier-anchor DAG. New image prompts
  explicitly number reference roles, what to preserve and what to change. Never re-generate a
  valid candidate solely to append reference text when its actual unchanged request is cached.
- Only use measured M5 span starts in ordinary shots >=12s, at least 4s either side of the
  cut; never insert in verse shots. Model chooses validated candidate ID rather than seconds.
  Each insert is a child visual cue, distinct asset ID I001/I002, parent image held until the
  chosen cut, close-up held until original shot end. Related reference image of parent asset
  preserves visual continuity. One candidate per insert; if it cannot be generated or approved
  the original shot remains intact, diagnostic retained. Optional targeted base repairs use
  existing bounded reviewer repair path and global cap. No new audio generation.
- Final sequence vision pass sees actual selected images and accepted inserted frames; validates
  geometry ID coverage and ordered adjacent cue pairs, emits approximate subject/focal/caption
  safe rectangles, crop margin, screen direction, confidence and transition bridge/advice.
  No regeneration from final review. Human approval is still required; estimated geometry
  cannot substitute actual renderer crop checks.
- New files: `cinematic_plan.json`, sequence assessment attempts, `insert_manifest.json`,
  `cinematic_sequence_manifest.json`, and exact sample-based `visual_cues` extension of
  `shot_visual_manifest.json`. Original `shots` remain intact, with actual asset refs; M7
  joins cues/geometry to M5 and executes bounded FFmpeg motion. Verse card read-hold placement
  and actual narration synchronization are still M7's responsibility.
- Tests: existing baseline tests plus mandatory anchors, missing Katha refs, idempotent
  conditioning prompt, real-cut selection, image-aware critic correction, cache-resuming
  cinematic integration and no prior input rejection. Prior successful M6 run replay was
  also exercised privately using real upstream artifacts and mock provider/reviewer: five
  canonical-anchor replacements + two mock insert images; eight base cache hits; unchanged
  episode sample ranges. This is not a new live creative output. No raw private artifacts
  are committed to Git.

The owner selects the first live cinematic pass using the pinned successful M6 artifact.
