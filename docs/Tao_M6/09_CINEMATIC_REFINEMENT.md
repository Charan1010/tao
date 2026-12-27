# M6 cinematic generation in one workflow (before M7)
Fresh generation is the normal production path. The same workflow plans the full film, adapts each current shot prompt using actual earlier selected stills and intended next shots, generates once per base asset, then reviews the actual sequence and selectively repairs or inserts only within the existing image budget. Optional prior-run resume is for recovery or comparison, not a required second workflow.
No M2–M5 edits, no new approved M4 shot IDs or rewriting the audio.

- Requires explicit live artifact mode, actual M5 timing, LLM director plus image reviewer,
  paid-call confirmation. Workflow field `cinematic_refine` defaults true; prior M6 is optional.
  Set it false to reproduce the baseline. Costs count NEW image submissions; the default cap
  is 17 for 13 base assets and up to four optional additional submissions.
- The global director gives the ordered episode look and canonical anchors. Before each first
  fresh FLUX submission, a bounded GPT direction call sees the whole plan, the immediate prior
  and next planned shots, exact beats/research/timing, and actual selected available earlier
  images. It adapts just the current prompt, optionally requesting an earlier reference if useful
  and capacity permits; canonical dependencies cannot be removed. Future images do not exist yet.
  The previous image informs palette, atmosphere, focal/screen direction and match-cut bridges
  without forcing unrelated people or props into a new scene. If one targeted adaptation
  remains invalid after correction, use the already validated global direction for that asset
  and record the fallback; actual-image sequence review still runs.
- Obvious extra limbs, duplicated bodies, impossible object contact and legible generated text
  are quality defects, not just aesthetic scoring preferences. Bounded repair is concrete and
  targeted; base-image budget is reserved first. Post-batch repair of an anchor that has already
  physically conditioned selected descendants is deferred and marked needs review, rather than
  replacing it silently and claiming those descendants match its new bytes. Failed or budget-
  deferred material repairs preserve the original and remain unresolved in the final manifest.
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

The owner selects cinematic mode with prior M6 blank for a fresh production-like run.
A complete prior artifact can still be reused for targeted refinement; partial prior artifacts
can resume missing images. No separate workflow is required.

## Sequence-review reliability
Whole-film review receives compact ID-linked approved facts and ordered contact sheets of actual
selected stills (at most six high-detail labeled tiles per sheet). Individual-image review still
inspects each candidate and reference at higher resolution; the sequence view evaluates bridges,
not hidden detail. Geometry is advisory and all IDs/cues still undergo local validation.
Only an explicitly classified non-safety HTTP 400 permits a single alternate review transport
(smaller sheets, JSON-object mode for schema rejection with identical local schema checks).
Uncertain transport, unknown rejection, content filtering and safety errors are never retried.
One transport fallback and one output validation correction are independent, with at most three calls per sequence stage. The same images and canonical facts remain present on the correction. No unresolved sequence repairs or missing assessment are reported as complete.
