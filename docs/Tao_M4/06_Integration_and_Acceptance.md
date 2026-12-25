# M4 integration and acceptance

## Offline CI every PR
Use actual bundled M3 fixtures, scripted provider only to test deterministic contracts (not evidence of creative quality).
1. Load real script/context/report; stable adapter and exact UTF-8 reconstruction. Embedded/standalone spoken and silent quote regression; no duplication. Malformed input fails before call.
2. Reject missing/duplicate/out-of-order/unknown units, mixed beat shot, dangling asset/unknown quote, wrong profile, wrong display, missing/extra fields, narration injection, unsupported enums, quote wrong beat. Valid references hydrate exact text/credits.
3. Pause/hold assigned once; estimates add correctly; preserve warning on excess runtime. Excess duration/shot count nonblocking; no paid retry merely for warnings.
4. Targeted repair structural error, max 3 total; save attempted issues. Valid draft accepted first; no extra judge/format calls.
5. Fail explicitly on expired/mismatched/missing artifact; no fallback. Continue all requested episodes and upload diagnostics. Preserve earlier M0–M3 tests, Ruff and security checks.

## Manual paid workflow
.github/workflows/storyboard-integration.yml, named M4 storyboard integration (manual, paid), workflow_dispatch only. Inputs:
- input_mode=m3_artifact default; explicit fixture mode offline.
- m3_run_id required in live mode; default suggested 51839237702, never implicit latest.
- m3_artifact_name optional; default azure-m3-scriptwriter-runs-{m3_run_id}.
- episode_selection gita/katha/both (both default); resolve episode/revision from actual downloaded paths and metadata; no hardcoded IDs in reusable adapter.
- aspect_ratio 9:16 default, 16:9 configurable.
- allow_paid_calls YES required (reuse M3 auth and configured provider/secrets; no paid call otherwise). Reuse LLM_MAX_TOTAL_TOKENS and output caps; surface truncation rather than silently increasing budget.

Use existing actions/download-artifact cross-run path with explicit run-id, action read permissions and repository token. Validate selected run/name and actual M3 script.json/context/report source identity; provenance includes M3 and M2 source runs. No M1–M3 generation, no MCP calls, media APIs or UI. Execute both selected episodes independently, actual Azure LLM. Capture status and diagnostics; workflow fails only for genuine invalid/unavailable output, not advisory timing. Upload all output and diagnostic files if always(); name azure-m4-storyboard-runs-{github.run_id}. Include full JSON, Markdown, reports and attempts. No mock response in live mode.
 
## Exit gate
- Runtime prompt loaded exactly, schema and deterministic invariants enforced.
- Both real LLM outputs created from selected M3 artifact, available for inspection. Unit refs match approved narration, quote payload exact, profile, asset reuse, timing estimate and artistic intent coherent.
- Owner reviews cinematic continuity, visual variety, source readability, proper mobile composition, production cost and sound direction. No claim actual visuals/voice/music generated.
- Report PASS / FAIL / BLOCKED with relevant evidence, tests and run links. No silent simplification. Stop at M4 before M5.
