# Tao · Sūtradhāra — architecture

## Visual reference: seed to reel

[![Tao overview](overview.png)](overview.png)

| Stage | Workflow |
|---|---|
| [M1 · Planner](m1-planner.png) | Turn a seed into ordered research objectives |
| [M2 · Researcher](m2-researcher.png) | Discover entities, expand the graph and retrieve exact source passages |
| [M3 · Scriptwriter](m3-scriptwriter.png) | Write a grounded narrative; validate citations; approve the exact revision |
| [M4 · Storyboard](m4-storyboard.png) | Map approved narration to ordered shots |
| [M5 · Audio](m5-audio.png) | Direct speech and measure the actual audio timeline |
| [M6 · Image generation](m6-image-generation.png) | Direct, generate, review and select images |
| [M7 · Final reel](m7-final-reel.png) | Compile measured cues, render and verify the final video |

The diagrams preserve the original PR #100/#102 live pipeline reference. The public demo now replays curated, already generated media without running these stages. The later M6 update publishes the first usable image immediately, swaps retained replacements quietly, and does not show rejection labels.

The historical implementation handoff below is retained for context, not as the current deployment configuration. Current deployment uses a separate Draft job and Produce job, as shown above; consult the [root README](../../README.md) and [deployment design](../Tao_M8/00_READ_ME_FIRST.md) for current operation and security.

## Original implementation handoff

**To the VS Code coding agent:** read these files in order, then implement the milestones in the original Build Spec. The numbered architecture files clarify decisions that were not explicit in the first version. Where they add detail, use the newer detailed contracts; do not create alternate architectures or duplicate components.

| Document | Read for |
|---|---|
| [00_BUILD_SPEC.md](00_BUILD_SPEC.md) | Product scope, overall diagram, each pipeline stage and implementation milestones |
| [01_EXECUTION_AND_CONCURRENCY.md](01_EXECUTION_AND_CONCURRENCY.md) | Job modes, API response, worker processes, event loops, threads, concurrency, lifecycle |
| [02_PLANNER_RESEARCH_AND_MCP.md](02_PLANNER_RESEARCH_AND_MCP.md) | Planner context, Visvarupa discovery, MCP protocol and actual research agent/tool interactions |
| [03_SCRIPT_STORYBOARD_AND_MEDIA.md](03_SCRIPT_STORYBOARD_AND_MEDIA.md) | Script and storyboard contracts, audio timestamps, image/animation routing, exact FFmpeg timeline |
| [04_STORAGE_STATE_AND_RECOVERY.md](04_STORAGE_STATE_AND_RECOVERY.md) | What is stored before, during and after each execution, revisions, idempotency, retries |
| [05_API_UI_AZURE_AND_TESTS.md](05_API_UI_AZURE_AND_TESTS.md) | API/interface contracts, authentication, cloud resource topology, rollout and test gates |
| [06_REVIEW_AND_CHANGELOG.md](06_REVIEW_AND_CHANGELOG.md) | Implementation review: verified MCP facts, corrections and change log. Read last; it wins on conflicts |

## Decisions (do not redesign without asking)

- Indian philosophy only; no Taoism or debate for v1.
- Existing remote, read-only Visvarupa MCP service is the knowledge layer. Do not build a vector DB, graph DB or our own MCP server.
- One CPU Azure Container App for the HTTP API (React UI served with it), one manually triggered CPU Azure Container Apps Job. Two *application-level modes*: draft and produce. They are separate executions, not two threads or two Azure jobs.
- FastAPI launches the job via Azure Resource Manager and promptly returns an application episode ID (HTTP 202 after durable acceptance). UI polls; production never runs inside a web request or relies on a thread in the API replica. Azure execution ID is separate and can arrive later.
- Draft generates and vets narration and source evidence. It saves and exits. The human approves an exact revision; a fresh job execution generates assets and renders the episode.
- GPT-5.6 Luna (configured deployment), Azure Speech Neural TTS, FLUX.2 Pro, optional MiniMax H3 Max Turbo, deterministic Python + FFmpeg.
- TTS generates each scene narration. Actual audio sample counts define timing; storyboard does not invent exact timestamps. Image model receives visual prompt only; motion is applied by the editor or optional animation provider.
- One Azure Storage account, private Blob Storage for files, Table Storage for metadata/state. Local development has equivalent file-based fixtures and a separate job process. No queue, no Redis, no SQL database, no vector DB.
- Start with 60–90 seconds, 3–8 scenes, image animation off. Optional music only from owner-provided licensed asset. No automated publishing.
- Do not create paid resources, run paid model calls or implicitly enable an expensive video feature before authorization.

**Verified:** public Visvarupa endpoint was tested on 24 December 2026 IST: initialize, tools/list and get_verse(bg:2.47) succeeded. All Azure model/account provisioning and production execution remain untested.

## How to use the handoff

Open a new personal repository in VS Code, copy this directory to `docs/architecture/`, then prompt the coding agent:

> Read docs/architecture/README.md and every linked specification. Implement milestone M0 then M1 first. Make small tested changes, show the exact commands and outcomes. Use the detailed contracts in this folder. Do not deploy or call paid services without my authorization. Preserve all approved scope decisions. Do not invent provider API contracts; use current official docs and test with fixtures first.
