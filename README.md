# Tao · Sūtradhāra

![Tao · Sūtradhāra — Seed to Reel](docs/architecture/tao-banner.svg)

**Plant a seed. Create a reel.**

[Public showcase](https://tao-studio.thankfulsky-13529b85.centralindia.azurecontainerapps.io/) · [Pipeline diagrams](#architecture) · [Setup](#setup) · [Deployment design](docs/Tao_M8/00_READ_ME_FIRST.md)

Tao is a knowledge-graph-based agentic AI pipeline that converts a philosophical thought into
an evidence-grounded cinematic reel. It plans research, retrieves and verifies source passages,
writes a script, creates a storyboard, synthesizes expressive narration, directs and reviews
images, and assembles the final film.

The current knowledge source is [Viśvarūpa](https://visvarupa.pages.dev/), the scripture knowledge
graph created by **Himanshu Mohanty**. Tao builds on its graph and read-only MCP tools. The
LLM layer supports configured Azure OpenAI, Ollama, Groq, Gemini and xAI research adapters;
the current production visual and speech stack is Azure FLUX, Azure Speech and Remotion.
Additional knowledge graphs and media providers would require separately implemented and
reviewed adapters; they are not automatically interchangeable today.

## Architecture

[Engineering history and failure ledger](docs/engineering_history/README.md) — original design decisions, actual research failures and fixes, and stage-specific implementation notes.

[![Whole Tao pipeline, M0–M7](docs/architecture/overview.png)](docs/architecture/overview.png)

| Stage | Workflow |
|---|---|
| [M1 · Planner](docs/architecture/m1-planner.png) | Turn a seed into ordered research objectives |
| [M2 · Researcher](docs/architecture/m2-researcher.png) | Discover entities, expand the graph and retrieve exact source passages |
| [M3 · Scriptwriter](docs/architecture/m3-scriptwriter.png) | Write a grounded narrative; validate citations; approve the exact revision |
| [M4 · Storyboard](docs/architecture/m4-storyboard.png) | Map approved narration to ordered shots |
| [M5 · Audio](docs/architecture/m5-audio.png) | Direct speech and measure the actual audio timeline |
| [M6 · Image generation](docs/architecture/m6-image-generation.png) | Direct, generate, review and select images |
| [M7 · Final reel](docs/architecture/m7-final-reel.png) | Compile measured cues, render and verify the final video |

The diagrams preserve the original PR #100/#102 live pipeline reference. The public demo now replays curated, already generated media without running these stages. The later M6 update publishes the first usable image immediately, swaps retained replacements quietly, and does not show rejection labels.

The deployed private studio uses a FastAPI API, independently dispatched Azure Container Apps
Jobs, Azure Blob/Table Storage, ACR and Entra Easy Auth. Read more in
[architecture](docs/architecture/README.md) and [deployment design](docs/Tao_M8/00_READ_ME_FIRST.md).

## Public demo vs. private studio

The public launch mode is **read-only**. Visitors choose one of two bundled, previously
recorded examples (Bhagavad Gita and Katha Upanishad), browse the recorded stages and play the
pre-generated reel. They cannot submit custom questions, start jobs, access private episodes,
call an LLM or MCP, synthesize speech, generate images, render video, or approve production.
The public route table has no Azure clients and exposes only selected local media and a
sanitized presentation; if the pinned replay bundle cannot be verified, it stays unavailable.
Original private review assets and all live code remain intact.

For the owner-approved **Tao routine update** deployment, set GitHub environment variable
`TAO_PUBLIC_DEMO_ONLY=true` (default). Easy Auth excludes only the six exact public presentation
paths; private routes remain protected. All job entrypoints are disabled in this mode.
The existing pinned replay archive is restored before image build. Do not expose the raw
archive, research traces, keys or storage. To restore owner-only live operation later,
set `TAO_PUBLIC_DEMO_ONLY=false` and run the same reviewed deployment workflow; the full private
UI and provider controls return, with public exclusions removed. Do not toggle only the API
environment variable because the worker mode and ingress protection must change together.

Local quickstart (private/offline development):
```bash
uv sync --locked
npm --prefix frontend ci
npm --prefix frontend run build
uv run uvicorn backend.api.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

Use `STUDIO_PUBLIC_DEMO_ONLY=true` for local public-mode route testing; the actual pinned
archive must already be available (otherwise the app returns 503). See below for additional
development and live validation commands.

## Prerequisites (Windows PowerShell)

- [uv](https://docs.astral.sh/uv/) (manages Python 3.12 and the virtual environment)
- Node.js 20+ for the frontend (from M7). If PowerShell blocks `npm`, use `npm.cmd`.
- FFmpeg + ffprobe on `PATH` (from M5): `winget install Gyan.FFmpeg`

## Setup

```powershell
uv sync                      # creates .venv with Python 3.12 and installs dependencies
Copy-Item .env.example .env  # optional; demo mode needs no values
```

Local state and artifacts default to `%LOCALAPPDATA%\Tao` (outside OneDrive);
override with `STUDIO_DATA_DIR`. Test/demo runs (`scripts/demo_research.py`) instead write to
`runs/` in this folder (git-ignored), so you can inspect them directly:

```
runs/index.jsonl                                   one line per run: question, provider, model, result
runs/artifacts/<episode>/revisions/0001/
  report.md                                        THE WHOLE RUN in one readable file (start here)
  run.json                                         question, provider, model, timings, total LLM usage
  catalog_snapshot.json                            compact corpus overview + deterministic keyword hints
  catalog/entity_index_snapshot.json              cached Visvarupa api-index.json snapshot (+ source/hash/time/attribution)
  research_plan.json                               planner output: topic, angle, audience, ordered rqXX objectives
  receipts/R01.json ...                            raw Visvarupa MCP response for every tool call
  attempts/research-01/mcp_receipts_index.json     each tool call: tool, arguments, error flag, latency, hash
  attempts/research-01/transcript.json             model turns, tool calls, per-question assessments, per-question traces
  attempts/research-01/evidence.json               researcher output: verified evidence, rejections, sufficiency, notes, usage
```

`uv run python scripts/show_run.py [episode-id-prefix]` (re)builds `report.md` for one or all runs.

## Commands

```powershell
uv run pytest                          # offline tests (no network, no keys)
uv run pytest -m live                  # free, read-only test against the public Visvarupa MCP
uv run ruff check .                    # lint
uv run python scripts/check_secrets.py # secret scan of tracked files (prints locations only)
uv run python scripts/smoke_mcp.py     # live MCP smoke: compatibility + verified bg:2.47 evidence
uv run python scripts/demo_research.py # context index + planner + research, scripted model, live MCP (free)
uv run python scripts/demo_scriptwriter.py --llm scripted --fixture-mode --fixture gita --target-seconds 90
uv run python scripts/demo_scriptwriter.py --llm scripted --fixture-mode --fixture katha --target-seconds 90
#   explicit offline fixture mode (deterministic, no paid calls)
uv run python scripts/demo_scriptwriter.py --llm azure --model gpt-4.1-mini --research-index runs/index.jsonl --episode-selection both --m2-run-id 51771934367 --target-seconds 90 --authorize-paid-calls
#   manual live mode (paid) from real M2 artifacts; no fixture fallback
uv run python scripts/demo_storyboard.py --llm scripted --fixture-mode --fixture both --aspect-ratio 9:16
#   explicit offline M4 fixture mode (deterministic, no paid calls)
uv run python scripts/demo_storyboard.py --llm azure --model gpt-4.1-mini --m3-artifact-dir m3-input --m3-run-id 51839237702 --episode-selection both --aspect-ratio 9:16 --authorize-paid-calls
#   manual live M4 mode (paid) from downloaded M3 artifact snapshots
uv run python scripts/demo_audio.py --input-mode fixture --episode-selection both --voice en-IN-NeerjaNeural --out-dir runs
#   offline M5 fixture mode: audio_context + direction + SSML + synthetic measured timeline artifacts
uv run python scripts/demo_audio.py --input-mode fixture --episode-selection both --director-mode llm --llm scripted --voice en-IN-NeerjaNeural --out-dir runs
#   offline M5 LLM-director audition mode (scripted model, no paid calls)
uv run python scripts/demo_audio.py --input-mode artifact --snapshot-root m4-input --m3-snapshot-root m3-input --m4-run-id 51860709263 --episode-selection both --director-mode deterministic --live --authorize-paid-calls --out-dir runs
#   manual live M5 mode (paid) from split M3/M4 artifact snapshots; requires explicit authorization
uv run python scripts/demo_audio.py --input-mode artifact --snapshot-root m4-input --m3-snapshot-root m3-input --m4-run-id 51860709263 --episode-selection both --director-mode llm --llm azure --model gpt-4.1-mini --voice en-IN-NeerjaNeural --live --authorize-paid-calls --out-dir runs
#   manual live M5 LLM-director mode (paid Azure OpenAI + Azure Speech)
$env:OLLAMA_MODEL="qwen2.5:3b"; uv run python scripts/demo_research.py --llm ollama --question "..."
#   same pipeline with a real local model (free); azure/groq/xai need --authorize-paid-calls
$env:GROQ_API_KEY="<secret>"; $env:GROQ_MODEL="openai/gpt-oss-20b"
uv run python scripts/demo_research.py --llm groq --authorize-paid-calls --question "..."
$env:GEMINI_API_KEY="<secret>"; $env:GEMINI_MODEL="gemini-2.0-flash"
uv run python scripts/demo_research.py --llm gemini --authorize-paid-calls --question "..."
#   paid live runs against Visvarupa MCP; artifacts still go to runs/
uv run uvicorn backend.api.main:app --host 127.0.0.1 --port 8000 --workers 1
#   then open http://127.0.0.1:8000/api/health (per-mode live readiness)
uv run python -m backend.job --episode-id <uuid> --mode draft --revision 1 --run-id <uuid>
#   requires a reserved episode in local workflow state and matching execution mode
#   draft/produce both wired locally; 2 usage, 4 config or explicit replay missing
```

### Maintaining the MCP contract

`backend/providers/visvarupa_tools.json` is the reviewed baseline for the six read-only tools.
Harmless server changes (new optional parameters, changed limits or descriptions) are logged and
allowed; the LLM always sees the reviewed descriptions. If `get_verse` or `search_canon` change
incompatibly (removed/retyped/newly-required parameters, lost read-only flag), the draft stops
with `ToolCompatibilityError`; other tools are disabled instead. New server tools are never
exposed until reviewed. After reviewing a change, re-baseline:

```powershell
uv run python scripts/smoke_mcp.py --write-pin --save-fixtures
git diff backend/providers/visvarupa_tools.json tests/fixtures/mcp/live_capture.json
```

## Git workflow

Same conventions as `ai-logistics-assistant`:

- `main` is always green and deployable. No direct commits; everything lands through a PR.
- Branch per milestone or feature: `feature/m2-research-agent`, `feature/m5-ffmpeg-renderer`;
  urgent fixes on `hotfix/<topic>`.
- [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`, `test:`,
  `ci:`, `chore:`, `refactor:`, optional scope such as `fix(mcp):`. CI enforces this on PRs.
- PRs use [.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md), stay small
  (one milestone or less), and merge with a merge commit after CI passes.
- CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)): ruff, secret scan, offline pytest,
  plus an informational live Visvarupa MCP smoke check.
- Container images go to **Azure Container Registry** (not GHCR), added at M8 with GitHub OIDC
  federated login to Azure — no long-lived registry passwords in GitHub secrets.

## Safety defaults

`STUDIO_MODE=demo`, animation off, hard budgets in `.env.example`. Never commit `.env`. Nothing
here provisions Azure resources or calls billed models.

Manual paid CI:
- Run **LLM integration (manual, paid)** with `authorize_paid_calls=YES` for live M2 checks.
- Run **M3 scriptwriter integration (manual, paid)** to produce M3 script snapshots from an explicit M2 run.
- Run **M4 storyboard integration (manual, paid)** with `allow_paid_calls=YES` and explicit `m3_run_id` to consume selected M3 snapshots and produce storyboard artifacts.

### M6 visual generation

See [the M6 implementation and reference package](docs/Tao_M6/00_START_HERE.md) and
[actual CLI/run notes](docs/Tao_M6/07_IMPLEMENTED_M6.md).

```powershell
uv run python scripts/demo_visual.py --input-mode fixture --episode-selection both --director-mode llm --llm scripted
```

Manual paid workflow **M6 visual integration (manual, paid)** consumes explicit M2/M3/M4
snapshots and optional exact M5 timing snapshot; use `allow_paid_calls=YES` only when desired.
Set existing `AZURE_FLUX_URL`, `AZURE_FLUX_DEPLOYMENT` variables and `AZURE_FLUX_API_KEY` secret.
The separate smoke mode calls FLUX once. M6 distinguishes technical readiness from human
approval. No video rendering, generated text, audio or automatic publishing in M6.

### M8 local studio API (offline, explicit samples)

Start with `STUDIO_MODE=demo`, `STUDIO_STORAGE=local`, `STUDIO_EXECUTOR=local`, and
`STUDIO_AUTH=local`. Bind Uvicorn only to loopback (no public ingress):
`uv run uvicorn backend.api.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers`.
The API uses the real job entry point in separate OS processes. Demo accepts only the
two exact recorded sample questions listed by `GET /api/config`; outputs are marked
synthetic where applicable. A different question requires explicit live mode and
configured providers; no hidden fallback. The local production job needs installed
Remotion packages, actual Chromium and ffmpeg/ffprobe. Use the full offline HTTP
smoke in Remotion CI to verify the two-child-process lifecycle without paying for
inference. Azure hosting will use distinct Job resource IDs and Entra-protected
ingress, not the loopback development auth policy.

### Private stage-by-stage studio (M8)

From the repository root, install the locked dependencies and build the same-origin
React bundle. The browser is separate from the long-running jobs.

```bash
uv sync --locked
npm --prefix renderer/remotion ci
npm --prefix frontend ci
npm --prefix frontend run build
uv run uvicorn backend.api.main:app --host 127.0.0.1 --port 8000 --no-proxy-headers
```

Visit `http://127.0.0.1:8000`. The default is a labelled offline recorded replay,
using public-source Yoga Sutras or Vedic receipts, scripted editorial direction,
synthetic images and silent fixture audio. It runs a real draft job; review
the committed script and approve it to start the separate production job.
For live use, the cloud adapters, deployment settings and explicit per-job paid
authorization are required; no public publishing is part of this studio.

The stage rail and scrollable vertical panels show the actual input/output
and persisted status. The source graph is a bounded projection of retrieved
receipts, not invented tool activity. Audio waveform is measured from the exact
narration WAV. Image sequence uses selected manifest-backed image bytes, and
the final video is the validated private review MP4. No client-side API keys.

Azure runtime adapters (M8): configure `STUDIO_STORAGE=azure`,
`STUDIO_EXECUTOR=azure`, `STUDIO_AUTH=entra`, the two separate Job resource
IDs, owner Entra tenant/object IDs, storage account/container/table names and
optionally `AZURE_MANAGED_IDENTITY_CLIENT_ID` for a user-assigned identity.
The account, table, container, managed identities, RBAC, API ingress
authentication and job definitions must exist before running this configuration.
There is no local-storage or account-key fallback in the Azure app mode.
The user's approval and explicit paid opt-in remain required for live
production. The local Azurite integration is opt-in and never uses cloud
credentials: `TAO_TEST_AZURITE=1 uv run pytest tests/test_azure_storage.py`
with Azurite 3.38.0 listening on loopback ports 10000 and 10002.

Build the three local container targets (no registry push):

```bash
for role in api draft produce; do
  docker build --target "$role" --tag "tao-ci-$role" .
done
bash scripts/check_container_images.sh tao-ci
```

The test runs actual independent draft and produce containers, then verifies
the final private reel through the lean API image. Its local volume and silent
demo audio are test fixtures only. Production uses managed Azure storage and
Azure Jobs.

The Azure infrastructure templates are in `infra/`. Validate them without
Azure credentials:

```bash
bash scripts/build_infra.sh
```

This downloads a pinned official Bicep compiler, verifies its hash, compiles
the bootstrap and studio templates, and checks key security invariants.
Review `docs/Tao_M8/07_AZURE_DEPLOYMENT.md` before any resource provisioning.
The example parameter files contain placeholders, not working credentials
or deployment targets.

**Owner deployment:** follow [the gated M8 runbook](docs/Tao_M8/12_DEPLOYMENT_RUNBOOK.md).
The workflow is manual-only on main, requires the exact confirmation phrase,
protected GitHub environment/OIDC and green main CI for the exact commit.
No Azure resources, registry pushes or model calls occur during normal CI.

### Private daily generation and one-shot Instagram publishing

The scheduled runtime is separate from the manual UI. Both live-generation and
publication switches default to false. See
[autonomous design](docs/Tao_M8/19_AUTONOMOUS_DAILY_DESIGN.md) and
[publication gate](docs/Tao_M8/21_INSTAGRAM_PUBLICATION_GATE.md).
The owner-only local replay entrypoint is `python -m backend.daily_job --dry-run
--policy-id ... --instagram-account-id ...`. Real generation uses
`python -m backend.daily_live_job --generate` in a separately permissioned Azure
managed-identity job only after a current owner grant and reviewed provider/cost
configuration. It creates a private candidate, never posts. The separate publisher
`python -m backend.daily_live_job --publish --permit-id UUID` requires an exact
one-shot owner permit for the verified final artifact and caption. After a successful one-shot pilot, a separate bounded owner standing grant and an explicit
standing-publisher schedule can run `--publish-standing` unattended against today’s independently
reviewed exact M8 candidate. It remains disabled by default, with daily dedupe and grant revocation.
No deployment, credentials or schedule are automatically activated by a merge.
