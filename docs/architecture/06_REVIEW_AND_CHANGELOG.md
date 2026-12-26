# 06 — Architecture review and change log

**Purpose:** record every change, correction or clarification made to the architecture in files 00–05 during implementation. If an item is not listed here, files 00–05 apply unchanged. Read this file last; where it conflicts with 00–05, this file wins.

## Review verdict (24 Dec 2026)

All of 00–05 were reviewed before coding. **The architecture is sound and is adopted as-is.** No component, resource, model, storage choice or workflow was redesigned. The changes below are:

- **Verified-fact updates** from live, free, read-only probes of the Visvarupa MCP endpoint (no Azure, no paid calls).
- **Consistency fixes** where the baseline (00) and the detailed contracts (01–05) disagreed — the README already says the detailed contracts win; these entries name the winner explicitly so nobody has to guess.
- **Small gap-fills** (missing state transitions, a hash definition, Windows-specific process handling) needed to implement the existing design.

Still **unverified** (to be checked at their milestones, per the spec): GPT-5.6 Luna deployment/parameters (M2), Azure Speech SDK on Linux + Entra auth (M4), FLUX.2 Pro request/response shape (M4), MiniMax fal route (M6), Container Apps Jobs start API version/template schema (M8).

## 26 Dec 2026 — M5 narration/timing implementation update

- Added M5 narration pipeline implementation (`backend/agents/audio.py`) that joins approved M3 + M4 artifacts by episode/revision and source hashes, compiles exact canonical narration into SSML, synthesizes one coherent WAV, and emits measured sample-clock timing artifacts.
- Added provider adapter (`backend/providers/azure_speech.py`) with deterministic offline fake synthesis for CI plus optional live Azure Speech integration loaded lazily at runtime.
- Added manual workflow (`.github/workflows/audio-integration.yml`) for explicit paid live runs using downloaded M4 artifacts and opt-in authorization gate.
- M5 remains narration-only: no music/SFX generation, no M6 image generation, no M7 FFmpeg assembly in this milestone.

---

## A. Verified facts about the Visvarupa MCP server

Probed live on 24 Dec 2026 with raw JSON-RPC and with the official SDK.

| # | Finding | Effect on design |
|---|---|---|
| A1 | `tools/call` results for `get_verse`, `search_canon` and `get_entity_network` include **`structuredContent`** (typed JSON) alongside the Markdown `content[0].text`. 02 §4.2 said the tested result "uses Markdown text". | Evidence extraction is **deterministic from `structuredContent`** (no LLM extraction, no Markdown scraping). Markdown text is used only as bounded LLM context. See B3. |
| A2 | Tools advertise **no `outputSchema`**, so `structuredContent` shape is unofficial and may change. | Parse with tolerant Pydantic models; if a required field (locus, text, licence, alignment) is missing, the evidence is *unverifiable* and the run surfaces it — never fall back to scraping. |
| A3 | Server **does not enforce `additionalProperties: false`** — `get_verse({"locus":"bg:2.47","bogus":1})` succeeded. | Client-side JSON Schema validation is the **only** guard. Mandatory before every call (already required by 02 §4.1; now known to be load-bearing). |
| A4 | Requests with the default `Python-urllib` User-Agent get **HTTP 403** (Cloudflare). | Always send an explicit `User-Agent: tao/<version>`. |
| A5 | Tool-level errors: HTTP 200, `result.isError: true`, `structuredContent: {"error": "...", "hints": ["bg:1.1", ...]}`. Unknown tool: JSON-RPC error `-32602` with the valid tool list. | Tool errors are returned to the model as a tool result (it may correct a locus) and count against the call budget. `-32602` should be impossible because of the allowlist; treat as a protocol error. |
| A6 | `initialize` → protocol `2025-11-25`; server supports `2025-11-25, 2025-06-18, 2025-03-26, 2024-11-05`. No `Mcp-Session-Id` header (stateless). `notifications/initialized` → HTTP 202, empty body. Responses are `application/json` (SSE parsing still supported). | Matches 00 §4 / 02 §4. |
| A7 | All six tools carry annotations `readOnlyHint: true, destructiveHint: false, idempotentHint: true`. | Allowlist check additionally **refuses any tool whose `readOnlyHint` is not `true`** (defence in depth). |
| A8 | `get_verse` fields: `sanskrit.{devanagari, iast, source, licence}`, `english.{text, alignment, translator, licence, source, source_title, kind, status}`, `english_section.{translator, alignment:"section", excerpt, via}`. Spelling is **`licence`**. `english.status` was `"auto"` for bg:2.47. | Map `english` → evidence translation fields; **never** map `english_section` to `english_translation` (00 §3.2 rule). Persist `english.status` as `translation_status` and show it to the human reviewer. |
| A9 | Three distinct identifier namespaces: search selector (`bhagavad-gita`), entity-id prefix (`gita:concept/karma`), verse-locus prefix (`bg:2.47`). Server-advertised locus prefixes: `bg, ys, mbh, vr, up, rv, dm, ag, ks`. | The static corpus registry stores selector + title only. Loci are valid **only** if backed by a `get_verse` receipt — never by a regex of known prefixes. |
| A10 | Official `mcp` SDK is now **2.4.1** with breaking API changes vs 1.x (`streamablehttp_client` → `streamable_http_client`, snake_case result fields, `httpx2`). 2.4.1 was verified working against the server. | See B1. |

## B. Decisions and corrections

### B1. MCP client implementation: thin in-house JSON-RPC client (02 §4.2 allowed either option)

Chosen: a small async JSON-RPC Streamable-HTTP client on `httpx` (`backend/providers/visvarupa_mcp.py`). Reasons: (1) the SDK just made breaking changes (A10); (2) we must store and hash the **exact raw response bytes** as receipts; (3) the spec requires bounded retries on 429/5xx that the SDK does not provide; (4) the server is stateless and JSON-only, so the protocol surface is small. The client still handles SSE responses, protocol negotiation, the `MCP-Protocol-Version` header and an optional session header. `mcp==2.4.1` is a verified fallback if we ever need it.

### B2. Pinned tool definitions (prompt-injection hardening of 02 §4.3)

Tool names/descriptions/schemas from `tools/list` are third-party text that would be sent to the LLM. We commit a **reviewed snapshot** (`backend/providers/visvarupa_tools.json`) of the six allowlisted tools. **Superseded in part by C8:** schemas are no longer required to match exactly. Live schemas are used after targeted compatibility checks; the reviewed snapshot still supplies the trusted descriptions and the baseline for those checks.

The server's `initialize.instructions` text is stored in the catalog snapshot for reference but is **never** used as a system/developer prompt.

### B3. Evidence extraction source (refines 00 §3.2 / 02 §6)

`evidence.json` records are built by Python from the `structuredContent` of a `get_verse` receipt. The LLM only *selects* which receipt/locus supports which claim; it cannot supply quote text, translator, licence or URL.

### B4. Canonical contracts where 00 and 01–05 differ

| Topic | 00 (superseded) | Canonical |
|---|---|---|
| Blob layout | `episodes/{id}/revisions/{revision}/…`, single `mcp_receipts.json` | 04 §3: container `episodes`, `{episode_id}/revisions/{0001}/…`, `receipts/R01.json` + `mcp_receipts_index.json` |
| Artifact route | `GET /api/episodes/{id}/artifacts/{name}` | 05 §1: `GET /api/episodes/{id}/revisions/{rev}/artifacts/{kind}` |
| Storyboard `motion` | string (`"slow_zoom"`) | 03 §3: object `{"type": "slow_zoom_in", "start_zoom": 1.0, "end_zoom": 1.08}` |
| FFmpeg invocation | `subprocess.run([...], check=True)` | 01 §4.1: `asyncio.create_subprocess_exec` in the job (argument arrays, no shell) |
| State machine | 00 §6.2 | 04 §5 plus the additions in B5 |

### B5. State machine gap-fills (04 §5)

04 §5 had dead ends. Added transitions (everything else unchanged):

- `needs_review → draft_requested` (regenerate) — previously `needs_review` had no exit.
- `failed → draft_requested` (regenerate) and `failed → starting_draft | starting_production` (explicit `/retry` from a safe checkpoint, same revision).
- `starting_draft | starting_production → failed` (ARM definitively rejected the start).
- `scripting | reviewing | verifying → failed` (errors can occur in every active state, not only the three listed).

```mermaid
stateDiagram-v2
  [*] --> draft_requested
  draft_requested --> starting_draft
  starting_draft --> researching
  starting_draft --> start_unknown: ambiguous ARM result
  starting_draft --> failed: start rejected
  researching --> scripting
  scripting --> reviewing
  reviewing --> researching: insufficient evidence
  reviewing --> scripting: revise
  reviewing --> awaiting_approval: pass
  reviewing --> needs_review: limit reached
  needs_review --> draft_requested: regenerate
  awaiting_approval --> production_requested: approve current revision
  awaiting_approval --> draft_requested: regenerate
  production_requested --> starting_production
  starting_production --> producing
  starting_production --> start_unknown: ambiguous ARM result
  starting_production --> failed: start rejected
  producing --> rendering
  rendering --> verifying
  verifying --> complete: bundle manifest valid
  researching --> failed
  scripting --> failed
  reviewing --> failed
  producing --> failed
  rendering --> failed
  verifying --> failed
  start_unknown --> failed: confirmed no run
  start_unknown --> researching: reconciled draft
  start_unknown --> producing: reconciled production
  failed --> draft_requested: regenerate
  failed --> starting_draft: retry draft checkpoint
  failed --> starting_production: retry production checkpoint
```

The allowed-transition table lives in code (`backend/core/state.py`) and is unit-tested.

### B6. Approval hash definition (unifies 04 §2.4 and 05 §1)

05 approved only `script_sha256`; 04 requires binding to the evidence and config too. Resolution: the draft job writes `draft_manifest.json` listing the SHA-256 of `research_plan.json`, `evidence.json`, `script.json`, `review.json` and the channel-config hash. The approval request carries **`draft_manifest_sha256`** (replaces `script_sha256`). All hashes are over the **exact stored bytes** — never over re-serialized JSON.

### B7. Windows local executor (refines 01 §6)

- `LocalJobStarter` spawns the job with `subprocess.Popen([abs_venv_python, "-m", "backend.job", ...])` (returns immediately), not `asyncio.create_subprocess_exec`: uvicorn on Windows may run a `SelectorEventLoop`, which cannot spawn asyncio subprocesses.
- Use `creationflags=CREATE_NEW_PROCESS_GROUP` so Ctrl+C / reload of the API console does not kill a running local job; job stdout/stderr go to a per-run log file.
- Inside the job (`asyncio.run`, Proactor loop on Windows) FFmpeg uses `asyncio.create_subprocess_exec` as specified.

### B8. Local data location (new setting `STUDIO_DATA_DIR`)

This workspace is inside a OneDrive-synced folder. OneDrive can transiently lock files (breaking atomic `os.replace`) and would sync gigabytes of WAV/PNG/MP4 scratch. Local state/artifacts therefore default to `%LOCALAPPDATA%\Tao` on Windows (`~/.local/share/tao` elsewhere), overridable with `STUDIO_DATA_DIR`. Atomic local writes retry briefly on `PermissionError`.

**Exception (owner request, 24 Dec 2026):** test/demo runs (`scripts/demo_research.py`) write their small JSON outputs to `runs/` inside the project (git-ignored; `--out` overrides), with a per-run `report.md` (whole run in one file, rebuilt by `scripts/show_run.py`) and an append-only `runs/index.jsonl`, so the owner can inspect plans, receipts and evidence directly. Create-only hard-link writes were verified on the OneDrive path. Large media (M4+) still goes to `STUDIO_DATA_DIR`.

### B9. Runtime pins

- Python **3.12** (available locally via uv; Azure SDKs support it). Dependency management with **uv** (`pyproject.toml` + `uv.lock`).
- HTTP client: **`httpx2`** (Pydantic-maintained successor to `httpx`; Starlette and the MCP SDK have both moved to it, and Starlette's TestClient warns on plain `httpx`).
- Docker base (M8): `python:3.12-slim-bookworm` + FFmpeg + fonts; Azure Speech SDK Linux prerequisites (`libssl3`, `ca-certificates`, `libasound2`) to be verified at M4.
- Speech with Entra ID requires a custom-subdomain resource and an `aad#<resourceId>#<token>` authorization token — verify at M4; key via Container Apps secret reference is the fallback.

### B11. Source control and CI/CD (mirrors ai-logistics-assistant)

- GitHub repo `Charan1010/tao` (private), `main` + `feature/*` / `hotfix/*`, Conventional Commits, PR per milestone, merge commits.
- CI on push/PR: uv-locked install, ruff lint + format check, secret scan, offline pytest; live MCP smoke as a non-blocking job.
- **Registry is Azure Container Registry, not GHCR** (00 §5, 05 §3). The logistics project published to GHCR; this project does not. CD (M8) will: build once → run container smoke tests → push `<acr>.azurecr.io/tao:<git-sha>` → update the Container App and Job to the same digest. GitHub authenticates to Azure via OIDC workload-identity federation with `AcrPush` scoped to the registry only; Container App/Job pull with managed identity (`AcrPull`), ACR admin user disabled.
- No automatic deployment of infrastructure: Bicep `what-if` in CI, `deploy` only via manually-approved GitHub environment.

### B12. Project name: **Tao** (owner decision, 24 Dec 2026)

The product is named **Tao** (repo `Charan1010/tao`, package/User-Agent/image `tao`, local data `%LOCALAPPDATA%\Tao`) so it is not branded with the name of the third-party Visvarupa knowledge graph. Naming rule:
- **Our product** = Tao, everywhere (UI, API title, docs, repo, container image, Azure resource names).
- **The external service** keeps its own name wherever we *refer to* it: `VisvarupaClient`, `visvarupa_mcp.py`, `VISVARUPA_MCP_URL`, and source credits. Visvarupa's data is CC BY 4.0, so episode packages must still say "Source: Viśvarūpa" with a link — attribution is required, not optional.
- The name does not change scope: content stays Indian philosophy only; "No Taoism" in 00 still applies.

### B10. Environment notes (not architecture)

- FFmpeg/ffprobe are **not installed** on this machine; required from M5 (`winget install Gyan.FFmpeg`).
- `npm` PowerShell shim is blocked by execution policy; use `npm.cmd`.
- 00 §1 states this is a personal project that must not use employer resources. This workspace is on a corporate OneDrive path; the owner should confirm that is acceptable or move the repository to personal storage.

---

## C. Pre-M2 hardening (independent review of M0/M1, 24 Dec 2026)

An external review of the merged M0/M1 code asked for eight fixes before M2. None was already handled; all are implemented with regression tests.

| # | Requirement | Implementation |
|---|---|---|
| C1 | No tool calls before initialization + discovery + compatibility succeed | `VisvarupaClient.ready`; `connect()` sets it only after all three; failure, reconnect and `close()` reset it. `allowed_tools()`, `validate_call()`, `call_tool()`, `function_definitions()` raise `McpNotReady` otherwise. An owned HTTP client is closed on `close()` and when `async with` fails to connect. |
| C2 | Enforce 2 MiB while streaming | Requests use `httpx2` streaming; `Content-Length` over the limit is rejected up front and the body is read chunk-by-chunk, aborting as soon as it exceeds `max_response_bytes`. |
| C3 | Mode-specific readiness | `Settings.missing_settings_for(mode)`: **draft** = LLM + Visvarupa MCP URL; **produce** = LLM + Speech + FLUX, plus `AZURE_VIDEO_BASE_URL`/`AZURE_VIDEO_DEPLOYMENT` only when `ENABLE_ANIMATION=true`. `/api/health` reports `live_ready` and missing setting **names** per mode. A live job checks only its own mode and exits with code 4 if unconfigured. |
| C4 | Broader secret scan that never prints values | `scripts/check_secrets.py` scans **every git-tracked text file** (code, config, docs, workflows, fixtures) for storage keys, SAS signatures, private keys, OpenAI-style/GitHub tokens, uppercase env-style `*_KEY/SECRET/TOKEN/PASSWORD` assignments, quoted credential fields and bearer tokens, plus tracked `.env` files. Output is `path:line: rule` only. CI runs it instead of the old grep step. |
| C5 | Redact structured credentials | `redact()` handles `key: value`, `key=value`, and quoted dict/JSON forms (`'Authorization': 'Bearer …'`, `"api_key": "…"`, values with spaces), connection-string `AccountKey=`, standalone `Bearer` tokens and SAS query parameters. |
| C6 | Verified quotation = original attributable text that matches its receipt | `EvidenceRecord`: `verified_quote` requires quoted text; original text requires source + licence. `backend/agents/evidence.py`: `evidence_from_verse()` builds records only from a successful `get_verse` receipt (hash-checked raw bytes, requested locus = returned locus, trusted `https://visvarupa.pages.dev/` URL, verse-aligned translation with translator + licence; section-aligned text never used). Unattributed text is dropped (→ `verified_locus_only`). `verify_evidence()` re-derives the record from the receipt and rejects any differing source field; only `context`/`interpretation` (labelled editorial fields) may be added. `quotation_supported()` checks a quoted phrase verbatim (whitespace-normalized). |
| C7 | Invalid `JOB_MODE` → usage error | Environment defaults bypass argparse `choices`/`type`; invalid mode, episode ID, run ID or revision from env now produce `parser.error` → exit code 2. |
| C8 | Targeted schema compatibility (replaces exact-match pinning in B2) | On every connect: `tools/list` is read; for each allowlisted tool `check_compatibility()` exposes the **live input schema** with the **trusted reviewed description**. **Harmless (logged, allowed):** new optional parameters, changed limits/defaults/descriptions, `additionalProperties` changes. **Incompatible:** schema invalid or not an object, reviewed parameter removed/renamed or type changed, parameter newly required, tool missing, `readOnlyHint` not true, `destructiveHint` true. Incompatible **required** tools (`search_canon`, `get_verse`) → `ToolCompatibilityError` (draft stops with a clear reason); incompatible **optional** tools are disabled with a warning. New server tools are logged as *unreviewed* and never exposed. LLM arguments are validated against the live schema. The planner gets `capability_catalog()` (tool names + one-line summaries + corpus selectors); the research agent gets the exact schemas via `function_definitions()`. Live `get_verse` results are checked against evidence requirements (C6), and the smoke script now fails if bg:2.47 does not produce a verified quotation. |

## D. M2 decisions (planner, research agent, receipts)

| # | Decision | Why |
|---|---|---|
| D1 | **One LLM API: Chat Completions** on the Azure OpenAI **v1** endpoint (`https://RESOURCE.openai.azure.com/openai/v1/`) through the official `openai` SDK (3.76, `AsyncOpenAI`, no `api-version`). Function tools for research; `response_format: json_schema, strict: true` for plan/conclusion. SDK auto-retries are **off** (`max_retries=0`); only HTTP 429 is retried (≤3, Retry-After honoured). 5xx/timeouts/connection errors raise `LlmError` without retry because the call may already have been billed. | 05 §4 asks for one API; Microsoft docs (v1 API page, checked 24 Dec 2026) show the plain `OpenAI` client with `base_url`; 01 §6/04 §6 forbid blind retries of billed POSTs. |
| D2 | `strict_json_schema()` derives the structured-output schema from the Pydantic model, inlining `$ref`s, requiring every field and dropping length/range keywords; Pydantic re-validates the full constraints afterwards. Planner and conclusion each get one bounded repair attempt. | Strict mode accepts only a JSON-Schema subset; the real contract stays in code. |
| D3 | The planner gets `build_catalog()` (capability names + one-line summaries, corpus selectors, channel scope, ≤30 previous topics, compatibility notes) — never tool schemas. The owner's `target_seconds` overrides whatever the model returns. | 02 §2; the budget is the owner's decision. |
| D4 | Research loop: tool results go back to the model as `[Rnn · tool · untrusted source data …]` + excerpt bounded to 8,000 chars (full bytes stay in the receipt). Every tool call gets a tool reply, including refusals (unknown tool, invalid/malformed args, budget exhausted). Refusals cost a round but not an MCP call. An MCP transport/protocol failure raises `ResearchFailed` — no unsourced fallback. | 02 §4.3, §6; prompt-injection hardening. |
| D5 | When the loop ends, a separate structured call makes the model **select receipt IDs only** (`ResearchConclusion`). Python builds and re-verifies evidence from each selected `get_verse` receipt (C6), dedupes loci, caps at 8 and records rejected selections with reasons. `sufficient` is true only if the model says so **and** at least one `verified_quote` exists. | The LLM can never supply quote text or attribution. |
| D6 | Receipts are numbered continuously per revision (`ReceiptLedger`, so later review-driven research passes continue R04, R05…) and stored byte-for-byte at `receipts/Rnn.json`. Each research pass writes `attempts/research-NN/{mcp_receipts_index.json, evidence.json}`; promoting the accepted pass to the canonical `evidence.json` belongs to the M3 draft workflow. | 04 §3 immutability; reviewing → researching loops (04 §5). |
| D7 | `LocalArtifactStore`: keys validated segment-by-segment; create-only writes via temp file + hard link (atomic, cross-process); identical re-write is idempotent; different bytes raise `ArtifactExists`; brief retry on Windows `PermissionError`. | 04 §5, 06 B8. |
| D8 | `scripts/demo_research.py` runs catalog → planner → research → persistence with a **scripted** model against the **live, free** Visvarupa server. `--llm azure` requires `--authorize-paid-calls`, `STUDIO_MODE=live` and the Azure settings. The job's `draft` mode is wired in M3 together with scripting, review and episode state. | M2 acceptance without paid inference. |

**Verified live (free):** demo run produced R01–R04 (search, entity network, bg:2.47, bg:2.48) and two `verified_quote` records (Swami Swarupananda, public domain), stored under `%LOCALAPPDATA%\Tao\artifacts\<episode>/revisions/0001/`.
**Still unverified (needs an owner-configured deployment):** GPT-5.6 Luna acceptance of strict `json_schema`, tool-calling quality, `reasoning_effort` values, token usage, Entra auth (scope `https://ai.azure.com/.default`).

## E. M2 follow-up: safety fixes, planner context index, real-model testing (24 Dec 2026)

| # | Change | Detail |
|---|---|---|
| E1 | Budget-aware finalization (package-level) | Budget exhaustion no longer auto-fails sufficiency. Discovery stops before reserved finalization capacity is consumed; then a package-level assessment judges readiness against the original question, angle and target duration. Budget cutoff is recorded as execution state, separate from evidence quality. |
| E2 | MCP client hygiene | A failed **direct** `connect()` now closes an owned HTTP client (injected clients stay open for their owner). Tool schemas shown to the LLM go through `llm_safe_schema()`: live validation rules are kept (types, enums, limits, required, additionalProperties), while every server-authored `description`/`title`/`examples`/`$comment` is removed or replaced by the reviewed text. Validation still uses the unmodified live schema. |
| E3 | Azure credential redaction | Adds `SharedAccessKey`, primary/secondary keys, subscription keys, connection strings and env-style `<PREFIX>_KEY/_SECRET/_TOKEN/_PASSWORD` names (`AZURE_SPEECH_KEY`, `AZURE_OPENAI_API_KEY`, `AZURE_CLIENT_SECRET`, `XAI_API_KEY`). Token counts and `SharedAccessKeyName` are untouched. |
| E4 | **Planner context index** (`backend/agents/catalog.py`, `visvarupa_catalog.json`) | Describes what the *external* Visvarupa graph covers, via its read-only MCP **resources** (discovered live: `visvarupa://canon`, `visvarupa://text/{slug}`; `hubs` is 24 KB and is not used). **1 Overview** (planner, ≤6,000 chars): scope, totals, tools, the 9 texts with tradition, selector, locus prefixes and live verse/entity counts. **2 Selection**: stemmed, diacritic-insensitive keyword hints from the reviewed registry, plus a structured model choice constrained to an `enum` of selectors; unknown selectors rejected; ≤3 corpora. **3 Details** (selected corpora only, ≤1,500 chars each): theme, category, section hierarchy (e.g. `upanishad › part › section › mantra`), counts, text editions/licences. Per-chapter listings are not exposed by the server and are recorded as `unknown`, never invented. **4 Research** receives the details of the plan's corpora as labelled reference data; tool schemas stay exact. |
| E5 | Versioned artifact | `catalog_snapshot.json` per revision: `schema_version`, `index_version` (content hash), overview, selection (hints, model choice, rejected), details, provenance (endpoint, server/protocol version, each resource URI + SHA-256 + time, registry version), `refresh_strategy`, `fallback`, `context_limits`, warnings. Raw resource bytes are stored under `catalog/`. Fallback: if a resource is unavailable or unparsable, the reviewed registry supplies names/traditions and coverage is `unknown`. Resource reads are allowlisted (`visvarupa://canon`, `visvarupa://text/<slug>` only). |
| E6 | Plan contract redesign | `ResearchPlan` now contains `topic`, `angle`, `audience`, `target_seconds`, and ordered `research_questions` objects (`id`, `question`). Required planner fields for search terms, inferred tradition, candidate sources, and preferred corpora were removed. User corpus/tradition constraints remain explicit request inputs and are validated separately. |
| E7 | Provider-neutral LLM | `OpenAICompatibleChat` behind `LanguageModel`, one implementation of request shape, tool-call parsing and retry policy. Provider rules are separate: `AzureOpenAIChat` (v1 URL check; production default), `ollama_chat` (plain HTTP only on loopback), `groq_chat` (https://api.groq.com only), and `xai_chat` (https://api.x.ai only). `BudgetedLanguageModel` enforces hard per-run request and token limits (`LLM_MAX_CALLS`, `LLM_MAX_TOTAL_TOKENS`, `LLM_MAX_OUTPUT_TOKENS`). `build_language_model()` refuses paid providers without explicit authorization. Draft readiness checks the selected provider's settings. |
| E8 | Duplicate-call guard | Identical tool calls (same name + arguments) are refused, citing the earlier receipt; no MCP request, no budget spent. |
| E9 | Manual Groq workflow | `.github/workflows/llm-integration.yml`: `workflow_dispatch` only, requires typing `YES`, secret `GROQ_API_KEY`, hard budgets. Never part of normal CI. **Not run in CI by default**. |
| E10 | Regression hardening: no-progress and reuse | Each RQ now receives prior verified passages + grounded findings (not IDs alone), no-progress turns are bounded (cached/refused/repeated loops trigger assessment), MCP dispatch enforces discovered-ID prerequisites for entity/locus/hub/chain/path arguments, and telemetry separates attempted calls, live MCP calls, cache hits, local lookups and refusals. |

**Real-model baseline results (Ollama `qwen2.5:3b`, CPU, against live Visvarupa MCP — free):**

| Run | Model-selected corpora / tools | Outcome |
|---|---|---|
| Katha Upanishad: good vs pleasant | `upan` (correct; hint + model agreed); `search_canon` then 7 `get_verse` calls guessing loci (`up:katha.1.1` ×4) | All guessed loci returned tool errors; **insufficient, no evidence** (correct). Found: model wrote `"Principal Upanishads (upan)"` as a selector → fixed with E6 enum; repeated identical calls → fixed with E8. 13 LLM calls, 40,735 in + 1,688 out tokens, 358 s. |
| Acting without attachment to results | keyword hints missed "attached" → model chose `upan, ashta, trika`; 3 `search_canon` calls | Model drifted to "detachment in spiritual practice" and **invented receipt IDs R04–R08** in its conclusion → all rejected ("unknown receipt"); **insufficient, no evidence** (correct). Hints fixed with stemming (E4; regression test added). 7 LLM calls, 20,100 in + 2,909 out tokens, 645 s. |

Conclusion: the harness is provider-neutral and its safety boundaries held against a real, weak model (invalid corpora, invented loci, invented receipt IDs and repeated calls were all contained). A 3B CPU model cannot complete source research on its own, so **no real model has yet produced verified evidence end to end**. Next: a stronger local model (e.g. `qwen2.5:7b`/`14b`, a multi-GB download) or the owner-authorized Azure GPT deployment. A Windows-only `ConnectionResetError` printed by asyncio at interpreter shutdown is cosmetic (after all artifacts are saved).

## Change log

| Date | Milestone | Change |
|---|---|---|
| 2026-12-24 | Review | Sections A and B recorded. README table links this file. |
| 2026-12-24 | M0 | `pyproject.toml`/`uv.lock`, `.env.example`, `.gitignore`, `backend/core/{config,logs,models,state}.py`, `backend/api/main.py` (`GET /api/health`), `backend/job.py` (validated CLI; workflows exit code 3 until M2+). Added settings `STUDIO_DATA_DIR`, `MAX_RESEARCH_ROUNDS`, `MCP_TIMEOUT_SECONDS`, `MCP_MAX_RETRIES`. Approval contract field `draft_manifest_sha256` (B6). Tests: `tests/test_m0_foundation.py`. |
| 2026-12-24 | M1 | `backend/providers/visvarupa_mcp.py` (B1/B2), pinned `backend/providers/visvarupa_tools.json`, `scripts/smoke_mcp.py`, replay fixtures `tests/fixtures/mcp/live_capture.json`, `tests/test_mcp.py` (allowlist, schema, SSE, retries, malformed responses, drift). Live smoke: PASS, protocol 2025-11-25, get_verse(bg:2.47) ≈30–200 ms, byte-identical responses across runs. |
| 2026-12-24 | Repo | Git repository, CI workflow, PR template, `.gitattributes`; source-control/CI/CD conventions in B11 (ACR, not GHCR). |
| 2026-12-24 | Rename | Product renamed to **Tao** (B12); external Visvarupa service references and attributions unchanged. |
| 2026-12-24 | Pre-M2 | Review fixes C1–C8: MCP readiness guard, streaming size cap, per-mode readiness, tracked-file secret scanner, structured redaction, receipt-verified evidence (`backend/agents/evidence.py`), job env validation, targeted schema compatibility. Tests: 42 → 95 offline (+ live). |
| 2026-12-24 | M2 | `backend/providers/azure_llm.py` (D1–D2, scripted model), `backend/agents/{catalog,planner,researcher}.py` (D3–D6), `backend/storage/{interface,local}.py` (D7), `scripts/demo_research.py` (D8); dependency `openai`. Tests: 95 → 129 offline (`test_llm`, `test_storage_local`, `test_research`). |
| 2026-12-24 | M2 follow-up | E1–E9: budget ⇒ insufficient, MCP client cleanup + LLM-safe schemas, Azure credential redaction, planner context index from Visvarupa MCP resources (`catalog_snapshot.json`), simplified plan contract, provider-neutral LLM (Azure/Ollama/Groq/xAI) with hard budgets, duplicate-call guard, manual Groq workflow. Tests: 129 → 170 offline. Two real Ollama baseline runs against live MCP (results in §E). |
| 2026-12-24 | M2 follow-up | Demo/test run outputs now go to project `runs/` (git-ignored) with `runs/index.jsonl` (B8 exception); previous runs copied there. Research now also persists `attempts/research-NN/transcript.json` (model turns, refused calls, conclusion exchange); demo saves `run.json`; `scripts/show_run.py` renders each run as one `report.md`. Tests: 170 → 171 offline. |
| 2026-12-25 | M2 regression fix | Research loop now reuses prior verified passage content/findings across RQs, bounds no-progress cached/refused loops, applies stricter discovered-ID prerequisites for specialist MCP tools, separates tool-attempt/cache/live/refusal accounting, and uses package-level finalization judgement for `ready_for_scripting` vs partial outcomes. Tests: 171 → 188 offline (`tests/test_research.py` + targeted regressions). |
