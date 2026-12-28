# 11 — Existing repository audit and first implementation map

Repository: [Charan1010/tao](https://github.com/Charan1010/tao). M0–M7 manual workflows are implemented; final 540x960 private Gita/Katha M7 render previews succeeded and were approved for moving on. User selected Andrew and measured Madhur. Existing latest PR61 merged, verified earlier main commit 105d4f12dda68ffdd939b0069cbe86bfdbefa6ea. Refresh remote main before branch; local inspected worktree is PR61 head 7839e18, equivalent feature code but not a substitute for checking merge base.

| Existing file | Evidence / gap | Implementation decision |
|---|---|---|
| backend/job.py | parsed UUID/revision/mode, logs and readiness; job_main returns EXIT_NOT_IMPLEMENTED | wire real stage runner; no duplicate workflow engine |
| backend/api/main.py | only /api/health | implement authorized episode APIs and execution adapters |
| backend/core/config.py | local/azure enum; one azure_job_resource_id; historic voice and target defaults | explicit draft/produce resource IDs and frozen profile; preserve CLI defaults for regressions, set new production defaults explicitly |
| backend/core/state.py | allowed transition guard, existing lifecycle | extend if needed; existing statuses kept |
| backend/storage/interface.py / local.py | immutable ArtifactStore and atomic local put; no episode-state storage or Azure implementations yet | add manifest and StateStore plus Azure counterparts |
| backend/storage/episode_selection.py | generalized UUID/revision selectors + legacy fixture aliases from compatibility PR | production selects exact current UUID/rev; keep test adapters separate |
| scripts/demo_research.py | generates its own UUID, target hard-coded 75, local directory, index | extract shared service receiving API identity/target/store |
| scripts/demo_scriptwriter.py, demo_storyboard.py | connect to exact snapshots but own local store/provenance | extract reusable run_one logic; inject artifacts/state |
| scripts/demo_audio.py, demo_visual.py | validated measured timeline and scene logic, snapshot IO tied to manual artifact workflows | shared services with materialized pinned stage input, no title-based routing |
| backend/agents/video_context.py, scripts/demo_video.py | compile and verify real media; PINS legacy CI defaults and CLI digits-only guard | replace production dependence with typed source pins; keep numeric replay adapter. Renderer now actual Remotion. |
| renderer/remotion/ | Node/Typescript render entry point, lockfile and scene compositing | use existing renderer, add proper Linux image and headless dependency/font checks |
| backend/providers/visvarupa_mcp.py, backend/agents/catalog.py, visvarupa_catalog.json | current read-only pin, nine reviewed corpora, live source metadata, fallback unknown coverage | reuse; live read-only smoke then evidence-based graph adapter, don't hard-code corpus cases |
| .github/workflows/ | manual per-stage integration + CI | keep as regressions; add explicitly manual release gates and local E2E tests |
| README + docs/architecture/ | prior one Job two modes/FFmpeg architecture, stale milestone progress | update with new two-job/Remotion design; retain historical thought process |
| Dockerfile, infra/main.bicep | initial conventional paths not found in repo | confirm layout fresh, implement release pieces only in scoped PR |
| Frontend | Remotion renderer exists, not a user studio | new React/Vite frontend and FastAPI static deployment |

Known evidence: Gita final M7 107 s, Katha 159.7 s; three verified Sanskrit recitations with measured timeline and audio envelope zero measured lag, both private preview and publication blocked for review. Katha two visual style flags, Gita limited cinematic cue fallback. These are rehearsal-quality results; actual arbitrary-topic end-to-end deployed test is still required. No claim that all source corpora were tested live with paid generation.

## First coding gate
Before new Azure SDKs, implement local durable state and manifest contract (02) with cross-process CAS/immutable commit pointer tests; wire actual path in 03, then API/04. Avoid frontend faking outputs while the backend is still a stub. UI fixture demo may be built and tested, transparent demo label. Final full front-end gate requires actual workflow outputs with stage events. Continue with stacked PRs based on previous verified code. If a test falsifies a doc assumption, record and correct it.

## No silent breaking change
Retain successful M2–M7 manual integration entry points. Tests for actual approved artifacts, arbitrary episode identity and noncinematic manifest variants remain. Avoid hard-coded current runs, earlier source catalogue assumptions, paid calls during PR CI, or moving original exact source artifacts into unknown file formats.

## PR A — local state foundation implementation

Added the storage-neutral StateStore CAS interface, an offline-only SQLite metadata adapter
(no cloud SQL service), typed versioned stage manifests, and a WorkflowCoordinator. This
provides idempotent create, exact owner/script/hash approval, one durable execution claim,
explicit confirmed/unknown launch outcomes, ordered stage publication, verified artifact
hashes, insufficient-evidence review outcome and preservation of committed outputs on
failure. Repeated create keys compute the same canonical episode UUID to avoid a cross-
partition atomicity problem when the Azure Table adapter is added.

This PR intentionally does **not** wire the real agents, provision resources, start paid
calls, or implement HTTP routes. The state tests use synthetic per-role artifact bytes
to verify the state/ownership/integrity contract, not a claim of a rendered real video.
Revision regeneration, heartbeat/reconciliation, actual stage events and Azure Table/Blob
adapters are subsequent gates; the original manual CI pipelines still work unchanged.

## PR B1 — actual draft execution (M0–M3)

The local job entry point now runs the real catalog, planner, ResearchAgent, ReceiptLedger,
evidence verification and Scriptwriter. It uses the caller's reserved episode UUID, revision,
question and duration; no historical GitHub run ID or corpus-family routing. M0/M1/M2 output
manifests are persisted before each next stage reads them, and M3 revalidates saved receipt
hashes and exact quotations. Model calls recheck ownership before every request. A source
or script review failure retains a private diagnostic manifest without advancing the stage
or enabling production. Job 1 exits at awaiting_approval or needs_review.

Read-only live MCP exploration on 28 December returned actual discovered entities and exact
loci outside the original demos: Yoga Sutras `yoga:concept/chitta` → `ys:1.2`, Vedic
Saṃhitās `veda:concept/rita` → `rv:1.1.8`. Captured raw search/network/verse responses
are attributed to Viśvarūpa and retained with hashes in the test fixture. Two tests replay
those exact graph responses through the real entry point with explicitly scripted LLM
responses, proving both source types can reach M3 review. Additional tests prove insufficient
evidence/invalid script cannot reach approval and demo cannot silently call live services.
These offline replays do not claim a new paid live film or full arbitrary-corpus editorial quality.

No Azure provisioning, paid model request or automatic publishing. Local state is used
until adapter gate. Production job (M4–M7), reconciliation, UI event projection and actual
deployment remain separate subsequent changes.

## PR B2 — approved production input, storyboard and measured narration (M4–M5)

The production claim now feeds the real StoryboardPlanner, shared audio director and
synthesizer pipeline through exact M3/M4 manifests. The M3 script bytes and approved hash
are checked before storyboard and again before audio. The application UUID for draft
and produce runs is recorded directly; no synthetic historical GitHub run IDs.
Andrew Dragon HD Omni sentence direction and Madhur measured Sanskrit are the frozen
V1 voice profile. The job materializes only verified inputs to a unique temporary
directory, offloads disk reads/hashes, rechecks ownership for every actual speech or
LLM request, commits measured WAV/timing/recitation clips plus diagnostic metadata.
If duration exceeds three minutes, stop at M5 before any image spend. Script validation
failures, audio-direction failures and excessive measured duration retain a failure
manifest without committing a ready pointer or modifying the approved script.

Real Yoga Sutras and Vedic receipt replays pass M0–M5 through current validators; M5 uses
explicitly marked synthetic audio in offline tests. No live pronunciation claim.
The public produce job entrypoint is deliberately still disabled until M6 and M7 are
wired to the same claim, so no user operation can accidentally launch a half-pipeline.
Next gate: update M6 visual context's **numeric CI run ID assumptions** and M7 compiler
pins to support the application UUID contract, and verify actual rendered handoff.

## PR B3 — M6/M7 production job and renderer gate

M6 reads the same immutable manifests, uses the existing visual pipeline, source-derived
style and exact measured audio; M7 compiles only hash-pinned files and locally executes
the same Remotion renderer, then verifies output video, sample count, dimensions and audio
sync before publishing the final manifest. Application UUID run pins are explicit; legacy
manual CI pins retain their original strict verification. Source-aware visual guidance
now covers the actual live Vedic and Yoga locus prefixes as well as other reviewed corpus
families, with generic/mixed fallback; guidance does not route the workflow.

The complete local job entrypoint runs M4–M7 in one approved produce claim. A synthetic
demo must explicitly be marked and cannot use the live compiler path; the video displays
a synthetic-media watermark, demo report is publication-blocked, and live video cannot
silently pass with empty/silent narration. Live M6 retains cinematic direction/review;
synthetic demo uses the ordinary measured-fixture path rather than pretending to have
live speech. An absent or broken installed renderer is now checked **before** any live
media/model generation so we don't spend on an impossible final render.

Regression: downloaded and SHA-256-verified the actual approved M5/M6 archives (runs
52225453608/52227443566), then compiled both with the updated M7 compiler. Exact durations
106.9768333 s (3210 frames) and 159.6862083 s (4791 frames); all three original verse groups
preserved. New-corpus Yoga and Vedic replays reach M6 and M7 compilation without CI run IDs.
Local JavaScript typechecking passed. Local full Yoga demo reached a valid 351-frame render
plan, but this cloud workspace's Chromium launcher points at an absent binary; managed
browser dependency download timed out. Do not claim local encoded video success. An actual
complete short M0–M7 demo render is added to the existing Remotion CI job (working browser
environment). No remote inference, cloud resource provisioning or publication.

## PR C1 — private HTTP API, real local process dispatch and ARM adapter

Implemented authenticated episode creation/list/inspection, exact M3 hash approval,
idempotent create reservation, start receipts, owner-scoped semantic artifact retrieval
(with range-friendly streaming), and stage manifest views. The HTTP event loop awaits
only durable reservation and process/ARM start acceptance: actual research, Speech,
FLUX and Remotion remain in the independent job process. Local Popen runs the existing
job module in a detached session and writes private run logs. Confirmed process exit
without a checkpoint is reconciled; uncertain start never causes automatic resubmission.
Real HTTP test starts a separate offline Yoga draft process, waits for M3, and reads
the actual script and byte range; concurrency tests verify duplicate create/approve
only dispatch once and the health endpoint stays responsive during a delayed launch.

Two explicitly recorded question choices are available in local demo mode; arbitrary
questions are rejected rather than receiving a canned answer. Live accepts arbitrary
supported questions only with configured providers and explicit billed-call approval.
Local auth is loopback-only. The Azure adapter assumes mandatory Container Apps Easy Auth
on the main ingress port, plus exact Entra tenant/object ID server-side; cloud mode
cannot silently fall back to local state or anonymous auth.

AzureJobStarter uses the documented 2025-07-01 ARM job start protocol, injected async
managed-identity token acquisition, two distinct configured job resource IDs, and the
trusted deployed job template. It refuses topology/retry drift, retains image/resources
and secret references, overrides only opaque application IDs/mode, accepts the exact
execution identifier or preserves a same-subscription 202 operation reference. One POST
at most; no retries on ambiguous status. Mocked ARM tests validate the protocol and
read-only reconciliation; no real Azure resource or operation was created. Actual
Azure credential/storage wiring and deployment are still separate gates.

Official contracts:
- [Container Apps Jobs Start](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/jobs/start?view=rest-resource-manager-containerapps-2025-07-01)
- [Jobs Get](https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/jobs/get?view=rest-resource-manager-containerapps-2025-07-01)
- [Container Apps authentication](https://learn.microsoft.com/en-us/azure/container-apps/authentication)

Next: durable stage/process events including actual MCP relation direction, waveform and
per-shot progress; then the polished React studio. The existing full Remotion offline
CI replay is upgraded to use real HTTP and independent job child processes.

### Studio event and waveform contract

The state row and immutable stage manifests remain the source of truth. Progress
is an advisory, append-only stream with an episode-local cursor. SQLite assigns
the next sequence under the same transaction that checks revision, run, claim,
and active stage. The future Azure Table implementation must preserve that
guard and sequence allocation atomically; do not infer ownership from a client
supplied cursor. The owner-authenticated API exposes bounded events at
`GET /api/episodes/{episode_id}/events?after=0&limit=100`; no raw provider
prompts or model reasoning enter it. A telemetry outage cannot turn a valid
artifact into a failed stage. Stage completion is always read from committed
manifests rather than invented percentages. A stale job may not append.

M2 graph nodes and edges originate only in actual persisted tool receipts:
entity-network direction is preserved; verse links without explicit direction
are drawn without arrows. Retrieval is not proof of evidence verification.
Source results are bounded display projections, not routing rules. M5 reports
returned synthesis requests, M6 reports returned candidates (not yet selected
images); completed stage outputs identify the selections. The waveform is
computed from actual PCM master audio in the production worker, pinned to its
SHA-256 and measured sample count. An offline silent replay therefore has a flat
waveform. No fake activity animation is needed.

### Studio frontend

A small, separately locked React bundle is served by FastAPI from the same origin.
No public app/API credentials, third-party scripts, or generated asset paths are
trusted by the browser. Owner auth protects the HTML and two known bundle files;
CSP restricts media, scripts, styles, and data to the service origin.

The left rail is the workflow state; right panels scroll vertically and optionally
follow the currently running stage. Click a stage to inspect it without taking
control of processing. The only mutations are creation (stable request idempotency
key through uncertain failures) and approval of the exact script hash shown.
Live draft/produce opt-ins are separate; recorded-demo mode is clearly labelled.
Polling uses one bounded cursor with cancellation when switching episodes; repeated
polls never replay the jobs. JSON is displayed as text, not injected HTML.
The browser smoke uses the actual private FastAPI service and two child jobs,
checks the approval gate, real graph, waveform, image sequence and final video,
then verifies a narrow responsive viewport. The demo produces no paid inference.

### Azure storage and managed identity (M8)

The same application coordinator now uses actual asynchronous Azure SDK
adapters when explicitly configured with both Azure storage and Azure Jobs.
No storage files are mounted between containers, no account keys enter the
application, and no resource is created by startup. The app and independent
job entrypoint open/close their own managed identity, Blob and Table clients.

* **Blob:** create-only Block Blobs, SHA-256 metadata and byte count, verify
  actual bytes before treating duplicate upload as idempotent. Read-only media
  delivery first verifies the full committed hash for the exact service ETag
  (bounded in-memory verification cache); then a conditional single-range
  stream, with no SAS or credentials to the browser. Cache miss costs one
  additional read but avoids delivering tampered bytes. All user artifact URLs
  still resolve through owner, revision, stage and semantic role checks.
* **Table:** one partition per deterministic episode UUID; one `state` row,
  and ordered `event-000001` rows. Create-only reservation uses the owner's
  idempotency-key hash and the exact request hash. State updates use the
  observed service ETag, and event append increments sequence and adds its
  row in one partition transaction with that same ETag guard. Stale workers
  cannot append after another stage/claim. Side-effect uncertainty is never a
  reason to automatically redispatch a potentially billed job.
* **Tradeoff:** episode point lookup and per-episode event range queries are
  indexed. Private owner-history listing scans matching state rows and keeps
  only the requested newest records in memory. This is deliberate V1
  simplicity, not a claim that owner-history lookup is indexed or horizontally
  scaled. Add a separate owner/time index if measured usage requires it.
* **Identity:** public Azure storage endpoints are constructed from a validated
  account name. ManagedIdentityCredential is explicit (system-assigned or
  specified user-assigned client ID); there is no DefaultAzureCredential or
  shared-key fallback. Startup performs read-only storage checks. Azure
  app mode fails closed unless both Azure Jobs and Azure storage are set and
  Entra owner authentication is required. The jobs use separate scratch
  directories and the exact same storage contracts.
* **Testing:** real Azure Python SDK calls against local Azurite 3.38.0 prove
  create-only idempotency, competing reservation, stale ETag rejection,
  transactional event cursors, source-derived graph, exact M0–M6 replay
  across separate SDK clients, immutable blob handoff and ranged reads.
  This uses a fixed loopback emulator and public development account only.
  Browser/Remotion CI independently verifies the full M0–M7 offline path.
  Managed identity and role assignments are not verified against a live
  Azure subscription until deployment is authorized.

Microsoft design references: [Azure Tables query design](https://learn.microsoft.com/en-us/azure/storage/tables/table-storage-design-for-query),
[async TableClient](https://learn.microsoft.com/en-us/python/api/azure-data-tables/azure.data.tables.aio.tableclient),
[async BlobClient](https://learn.microsoft.com/en-us/python/api/azure-storage-blob/azure.storage.blob.aio.blobclient),
[Azurite](https://learn.microsoft.com/en-us/azure/storage/common/storage-connect-azurite).

### Three container targets (M8)

A shared locked Python layer gives all executors the same contracts and library
versions. The API target adds only the built React bundle; the draft target
is the M0–M3 job entrypoint; the produce target adds locked Remotion/Node,
system Chromium and FFmpeg. All run as UID/GID 10001 without an Azure CLI,
registry credential, Docker socket or baked provider secret.

This deliberately uses three targets from one Dockerfile rather than three
independent images maintained by different source trees. One commit SHA pins
compatible API/draft/produce builds in ACR. The API remains lean and
nonblocking; browser/FFmpeg dependencies and their CPU/memory demands are
isolated to production. The producer preflights the installed browser before
paid generation. The Python lock is shared even though some provider modules
are unused in the draft/API; V1 keeps one dependency graph for simpler tested
handoffs rather than separate incompatible environment lockfiles.

CI builds all three images without pushing a registry image or provisioning
any resource. A local named volume is created solely for an offline
three-container test: helper reserves one new episode; actual draft container
runs and exits; helper approves the exact committed script; actual produce
container runs and exits; API container reads the finished manifests and
serves a verified byte range. The demo uses recorded graph receipts and
explicit synthetic media. This volume is **not** part of Azure deployment:
Azure Blob and Table are the shared durable handoff. The app does not invoke
Docker and never mounts a Docker socket.

References: [uv Docker integration](https://docs.astral.sh/uv/guides/integration/docker/),
[Speech SDK platform prerequisites](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/quickstarts/setup-platform),
[Azure Container Apps Jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs).
