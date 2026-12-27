# Style reference conditioning (M6)

Mode 0 remains unchanged, including provider prompt, factual references and
cache identity. The styled paths are now:

- **1:** rich golden faceless silhouette illustration.
- **2:** minimal atmospheric faceless silhouette illustration.
- **3:** soft cinematic animated illustration, expressive drawn faces allowed.

Each nondefault mode selects an owner-approved reference illustration in
`backend/agents/style_references`. Mode 1 selects its Gita or Upanishad
example according to verified source locus, with a generic style-only fallback.
Mode 2 uses one panel of the calm golden-outline concept. Mode 3 uses one
actual semi-realistic animated pottery frame from the prior owner-approved
M6 output; it is explicitly the illustrated treatment, not the photographic
frames also found in that run. The four reference images are single frames,
under 1 megapixel, with deterministic SHA-256 provenance. They are not new
factual evidence, identity references or scene templates.

The actual Azure FLUX.2-pro request attaches the chosen reference as
`input_image` (image 1), with up to two previously approved factual references
in `input_image_2` and `input_image_3`. Its fixed role instruction limits
it to palette, linework and atmosphere: never copy the reference characters,
objects, exact pose, setting or composition. Natural clothing and historic
attire follow the approved scene's actual source and setting; do not convert
every scene into a chariot scene. Object-only scenes do not acquire figures.

The complete provider-bound prompt has a fixed renderer-level style clause,
the director's story-specific creative text, ordered fixed reference-role
instructions and the existing no-generated-text guard. Before submission,
clearly contradictory positive rendering phrases receive targeted validation
feedback. This is deliberately not a comprehensive keyword blacklist:
normal negative wording and object-only scenes are valid, expression by
gesture and natural occlusion are allowed, and mode 3 can include expressive
illustrated faces. The same reference and style expectations are used by the
existing image and sequence reviewer. Material style mismatch is evaluated
as semantic mismatch; shared source/anatomy/text/safety standards are not
lowered. Minor artistic variations remain advisory. Existing repair and image
submission budgets do not change.

The profile and its exemplar hash are recorded in request, report and
handoff manifests. New style versions deliberately reject resume against
old nondefault styles; use a fresh run. No extra model role is introduced;
only invalid prompts may require the existing bounded correction. Mode 0
can still resume pre-profile artifacts.

Offline tests check exact reference bytes/order and prompt validation using
mocked provider requests, not creative generation. Live image quality and
Azure availability require the owner's authorized manual test.
