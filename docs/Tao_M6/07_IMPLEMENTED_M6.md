# Implementation notes — M6
The design ZIP is documented in 00–06; this file records actual interfaces and limitations.

- Uses the existing `AZURE_FLUX_URL`, `AZURE_FLUX_DEPLOYMENT`, `AZURE_FLUX_API_KEY` (not new AZURE_IMAGE aliases). Accepts resource base URL or the full documented FLUX.2-pro path. Only the Pro model API is implemented in this milestone. The application has **not** called a paid endpoint.
- Fixture M3/M4 data reused from docs/Tao_M5/fixtures, byte hashes checked. Offline CI derives a clearly marked synthetic M2 envelope from already public curated M3 fixtures; optional M5 is absent from default fixture. No new raw M2 or M5 snapshots or WAVs are published. The complete source snapshots remain in the private design ZIP; the exact live artifact loader was locally verified against both original archived episodes. Actual artifacts load from explicit run IDs and episode/revision/attempt paths. Gita has partial M2 evidence coverage; accepted M3 open gap retained, not changed or quietly treated as verified.
- LLM director sees the whole curated context, source-qualified evidence IDs and allowed source paths once. M2/M3 matching evidence records share source references; differing curated values preserved. Strict JSON schema + local cross-record validation. Initial full response, repair only missing IDs with full context and accepted rows or one full retry if invalid. No more than two director calls.
- One still per non-null asset. References limited to earlier canonical IDs (acyclic by construction), technically valid candidate anchors only; actual human approval remains pending. No generated text or paid call for null verse cards. Style guide and prompt in docs/Tao_M6.
- Provider uses official Azure BFL route, width/height 1152x2048, seed, one image, PNG request; verified actual dimensions/format, decode and hash. Supported response shapes are URL or base64 envelopes; the exact deployment's shape requires the owner's one-image live smoke. Unknown queued/async shape retains ID and fails closed, never guesses a polling URL or re-bills an uncertain submission. Download from allowlisted service hosts only, without Azure credentials/redirects. 429 reports retry delay for operator; no blind auto retry. No claim all provider variants already proven.
- Local artifact store has immutable cache reservations and result/hash verification. New attempt number for retry with same local store (cached matching request/ref bytes reused); GitHub fresh runner cannot automatically recover previous local cache. User can download artifacts and use existing local store, or later integrate persistent Blob cache. No automatic M6 workflow paid retry on failure.
- Review default human/contact sheet. Optional `llm` critique actually sends candidate and reference images to Azure LLM, schema validation and fixed rubric; `llm_repair` enables at most two targeted repairs per episode within total image submissions, retains all other rows and original candidates. LLM scores guide triage, never substitute human approval. Unavailable reviewer produces explicit partial/needs_review.
- Workflow default `artifact`, pinned accepted IDs, both, LLM, human review, 13-image cap and **no paid authorization**. User chooses smoke or fixture or live. One smoke image not included in the full artifact workflow by default to avoid automatic extra spend. No change to M5. No M7 renderer yet.
- Contact sheet is a review artifact only; synthetic fixture images contain a visible fixture label, never mistaken for real art. Final shot manifest includes exact M4 overlay/motion/hold fields; duration and source link use M5 optional measured hints (no new timestamps).

CLI commands (local offline only or explicit authorized live):
```text
uv run python scripts/demo_visual.py --input-mode fixture --episode-selection both --llm scripted --out-dir runs
# Next live test: user triggers GitHub Actions. For local artifact mode see --help.
```

The [official Microsoft Foundry FLUX sample](https://github.com/microsoft-foundry/foundry-samples/tree/main/samples/python/black-forest-labs/flux) uses the native FLUX route, count of one (n), and data[0].b64_json response. The adapter implements that response plus the documented URL form; live smoke still required.

## Follow-up: reviewer validation and resume
A live reviewer may return malformed or locally invalid JSON even with structured output.
The critic now records raw review response, finish reason and field-level validation errors,
then makes one bounded correction call against the **same** image and reference context.
Transport failures of unknown billing outcome are not retried. If the critic is still
unavailable, a technically valid image can serve as a conditioning candidate so the remaining
chain continues; the asset stays needs_review and the episode remains partial. A rejected
anchor is still blocked. Critical issues and major text/source/safety violations reject even
when the other scores are high.

The optional manual workflow input `resume_m6_run_id` downloads the named previous artifact
and restores its validated applied direction, exact-request image cache and prior visual reviews
that still satisfy the current rubric. It verifies identical M2-M5 source identity, deployment,
asset/shot IDs, request configuration, and actual image hashes before any paid call. Incompatible
input or corrupted cache fails closed. Cached images are not new image submissions; genuinely
missing assets and bounded quality repairs use the new allowance. A prior invalid review is retried
on the existing cached image, not resynthesized. The selected latest candidate seed is preserved;
if an anchor is repaired, its changed reference hash invalidates dependent cache keys. The new
artifact is complete and contains the reused cache entries needed for another resume. Only
accepted technically verified candidate images may serve as inputs; all still need human review.

No live model calls were used to verify the fix; real prior-artifact replay used a mock provider.
