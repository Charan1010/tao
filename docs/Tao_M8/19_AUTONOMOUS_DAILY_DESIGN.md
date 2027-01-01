# Tao autonomous daily reel: staged implementation

Status: design + phase 1 offline prototype. No live scheduler, publication permission,
provider request, Azure change or account credential is part of phase 1.

## Goal and boundaries

One distinct, source-backed philosophical reel per India calendar day, with 5/6pm IST
chosen by the owner. Decide whether that is generation start or publication deadline;
for the latter, start earlier and skip a missed deadline rather than publishing late.
5pm IST = 11:30 UTC; 6pm IST = 12:30 UTC. Keep existing private studio and manual
approval semantics. A future owner-configured autonomous policy replaces the individual
manual approval only for an autonomous episode; it is not a blanket bypass. The daily
job is disabled by default, as is external publication. No public paid access.

## Existing code to reuse, not replace

- `backend/workflows/contracts.py`: EpisodeInput requires explicit paid authorization
  for live mode; owner identity, stage manifests, immutable artifact pointers and Approval.
- `backend/workflows/coordinator.py`: deterministic uuid5 owner/request idempotency,
  reserve-before-dispatch, ETag/SQLite CAS, exact script and M3 manifest approval, worker
  claim and stage provenance. No retry API or autonomous authorization currently exists.
- `backend/api/main.py` _launch / _reconcile_exit already distinguish uncertain ARM start
  from confirmed rejection; refactor as shared internal service later. Never impersonate
  owner browser headers or bypass origin/Easy Auth. `backend/api/azure_execution.py`
  AzureJobStarter already starts exact separate Draft/Produce jobs.
- `backend/workflows/draft.py` M2 keeps successful verse receipts and permits partial
  research in manual mode; M3 verifies receipt hashes and writes script/context/report.
  Autonomous mode requires evidence for the central question and no essential gaps.
- `backend/workflows/produce.py`, produce_audio, produce_visual, produce_video run real
  M4-M7 after approval. M7 COMPLETE is only a private review result; final render plan
  publication_blocked can be true. M7 records private_review_required even on success.
- `backend/workflows/boundary.py` checks ownership before LLM calls. Image, speech and
  video calls use separate guarded paths. `produce_visual.py` increases the per-stage
  LLM allowance by asset count. Existing per-stage caps are not a daily spend cap.
- `backend/storage/azure_runtime.py` uses explicit ManagedIdentityCredential, not a
  developer/auth fallback. `infra/studio.bicep` jobs are manual, retry limit zero.
- PR #108 introduces opening anticipation hooks; use that exact merged baseline when
  building the live integration. Preserve recorded replays unchanged.

## Proposed runtime and state machine

A scheduled Container Apps Job (UTC cron; one replica, no platform auto retries), dedicated
user-assigned MI with only exact Draft/Produce dispatch and state/artifact permissions.
No public API route. Separate publication identity with narrowly scoped video access and
Meta OAuth token from Key Vault. Daily operations use one-time owner policy authorization, not a new human approval each day. Private storage and existing Entra owner-only app remain.

DailyState primary key: owner/policy ID + Asia/Kolkata calendar date. Create-only
reservation; CAS for transitions. Keep policy version, frozen topic/fingerprint, previous
topic history, budget ledger, attempt 1/2, deterministic idempotency key
daily-YYYY-MM-DD-attempt-N, episode/revision/run IDs, ARM operation/execution references,
M3 and final artifact hashes, evaluator version/results, publication container/media ID
and permalink, timestamps and safe terminal code. No overwriting prior attempt.

Planned → draft_reserved → draft_running → draft_review → authorized_produce →
produce_reserved → producing → final_review → publish_reserved → uploaded →
publish_pending → published. Other outcomes: skipped, failed, budget_exhausted,
uncertain_start, uncertain_publish. Reconcile from stored execution and provider state
after restart. Neither an expired lease nor timeout proves a provider action failed.
If confirmed recoverable generation failure and remaining budget, one fresh episode
attempt with deterministic key; preserve history. No retry for unknown billing/ARM
outcome, invalid source/quality, failed publish of ambiguous outcome, or exhausted budget.
No more than one successful publish for one day. No silent catch-up or duplicate repost.

Phase 1 is only local dry-run topic planning, CAS and simulation result. It uses separate
SQLite state, no network/provider interface (except injected pure topic proposals later),
and cannot consume the real day's publication reservation. Exact normalized duplicate
and theme rotation are deterministic; semantic duplicate evaluation comes later.

## Independent gates and aggregate spend

Topic: autonomous scheduler calls a dedicated bounded LLM seed generator inside Azure, with vetted corpus/theme pool, recent 30-day normalized/semantic similarity ledger,
one short actionable question (30-60 seconds) clearly fitting source coverage. No
invented quote. Generated questions are suggestions, not scripture claims.

Before automatic production, read and verify all committed M2/M3 manifests and bytes.
Independent rubric judge sees exact script and verified evidence, not author scores.
Validate factual/source alignment, hook and payoff, smooth narrative, no unsupported
claims or essential gaps. Machine approval is a separate provenance field/artifact
(`source=autonomous`, policy/day, evaluator version, hashes); compare exchange with exact
candidate. Human route remains unchanged. Abstain if judge unavailable or unsure.

Before external publish: require exact verified M7 video/render report hashes; non-demo,
publication_blocked=false, source/visual/audio/caption validity and independent quality
gate, no serious unresolved warning, final hook/pacing and anatomy/continuity checks,
truthful caption/source credit and AI disclosure. Persist publication authorization
separate from merely COMPLETE; do not override public/replay restrictions.

Future aggregate ledger: before every billable action (topic/LLM incl. retries/judges,
images, speech, render allowance), atomically reserve pessimistic maximum units/cents
against day/month policy. Record provider request ID and actual usage on success;
retain worst-case reservation when outcome is unknown. Abort before a call if the
reservation exceeds hard limits, including retry. No existing Azure cost alert is a hard
cap. Use reviewed regional meter rates; account for reference-image charges. Set
price/version and limits under owner review. Avoid video animation and keep max images
low. Budget must include all stage-specific independent model instances.

## Publishing (future, not phase 1)

The current Meta dashboard exposes Unified Login. The separate setup runbook is authoritative:
use Graph Facebook v27.0 /me/assigned_instagram_accounts and verified account ID/scopes/expiry.
The legacy direct Instagram Login path, selected explicitly only if supported, uses the verified
Creator account @tao_sutradhara: pin immutable IG account ID and only authorize `instagram_business_basic` and
`instagram_business_content_publish` (use current API permission, not older documentation
wording). Obtain/refresh the long-lived token (usually 60 days) securely, alert on expiry,
store only in Key Vault. No passwords or browser automation. Use short-lived read-only
SAS for exact final video Blob, never entire container or raw source artifacts; no
Instagram Login resumable upload assumption. POST /{ig-user-id}/media with media_type=REELS,
video_url, caption, is_ai_generated as applicable. Persist returned container ID; poll
status until FINISHED, then /media_publish exactly once. Reconcile ambiguous timeout via
container publication state and recent media; if uncertain, halt and alert. Persist
remote media ID and permalink. SAS expiry/revocation and private token redaction mandatory.

Official references:
- [Instagram API with Instagram Login](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/)
- [Instagram content publishing](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/content-publishing/)
- [Long-lived Instagram access tokens](https://developers.facebook.com/docs/instagram-platform/instagram-api-with-instagram-login/business-login/)
- [Azure scheduled jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs)
- [Azure Blob user delegation SAS](https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-user-delegation-sas-create-python)

## Phased PR sequence and test gates

1. Local DailyState immutable key/topic, CAS store and offline dry-run interface; topic
   rotation/deduplication, concurrent same-day reservation and restart tests. No paid
   calls, no publication, no infrastructure changes.
2. After #108 is merged: shared launch/reconcile, dedicated Azure daily state adapter,
   policy/aggregate spend ledger + provider reservation wiring, topic generator, machine
   approval and judge gate; run actual M0-M7 offline fixtures plus tests for stale
   hashes, duplicate dispatch, crash/restart, failed or uncertain runs, bounded retry,
   no manual regression, insufficient evidence, budget exhaustion and judge abstention.
3. Add explicit external publisher adapter/fake HTTP tests; verified account mismatch,
   token expiry, container readiness, no publish on any critical blocker, timeout
   reconciliation/no duplicates, exact media ID and permalink.
4. Separate Bicep/MI and owner-gated scheduler configuration, disabled defaults; no
   launch on standard CI or deployment. Review infra/actual provider costs before
   enabling. One deliberate capped live generation-only validation, then explicit
   single publication test, then daily activation on owner-approved policy. Monitor
   actual costs, terminal outcomes, verified link and safe failure reason.

Owner config (future): TAO_DAILY_ENABLED=false; TAO_DAILY_PUBLISH_ENABLED=false;
TAO_DAILY_CRON_UTC; TAO_DAILY_TIMEZONE=Asia/Kolkata; TAO_DAILY_MAX_ATTEMPTS=2;
TAO_DAILY_TARGET_SECONDS=45; TAO_DAILY_MAX_IMAGES=8; daily/monthly ceilings and
versioned owner policy, exact IG ID, token secret name. Keep public-demo mode incompatible
with live daily generation. No launch until permissions, paid limits, schedule semantics
and real integration have been reviewed.


## Publisher interface handoff

The separate offline Instagram reference adapter exposes Config(enabled=False, expected
account ID/name, pinned API version), Publisher(config, http, ledger, token, signed_url,
sleep, validator), and Episode(episode_id, final video Path, caption). Its synchronous
transport and explicit validator belong in the isolated publication worker, not the
async studio/daily orchestrator event loop. Adapt local Ledger to Azure CAS (one partition
for account/day/episode + content fingerprint dedupe) and bind the publisher input to
the verified immutable M7 hash and autonomous approval artifact. A successful Outcome
must be reconciled to a verified permalink before the day is marked published. A separate
Key Vault refresh MI writes refreshed credentials; the publisher reads only. Keep
insights permission/metrics separate and optional. The independently tested reference
adapter is not yet integrated or deployed; review exact Meta documentation and render
format compatibility before the next PR. Reference setup docs use current Meta
[content publishing](https://developers.facebook.com/documentation/instagram-platform/content-publishing)
and [Business Login](https://developers.facebook.com/documentation/instagram-platform/instagram-api-with-instagram-login/business-login).

## Phase 2 offline checkpoint

AzureDailyStore uses an injected TableClient, dry-run partition prefix, date key,
create-only insertion and ETag conditional replacement. SDK-shaped fake responses
verify CAS conflicts; no deployed account is used.

daily_approval.review_dry_run reconstructs exact context from hash-verified M2 receipts,
checks M3 provenance and canonical narration, rejects insufficient coverage and gaps,
then requires a typed independent assessment tied to both exact artifact hashes.
Its immutable MachineReviewProof(source=machine_offline, dry_run=True) is review evidence,
not an Approval. AWAITING_APPROVAL remains unchanged. Tests replay captured MCP receipts
with a scripted independent-judge test double; this does not establish real judge quality.

LocalDailyBudget atomically reserves integer micro-USD exposure against day and month,
deduplicates call IDs, preserves worst-case reservation for unknown outcomes, settles
actual usage once, and blocks subsequent calls after cost underestimation. This is a local
reference for future Azure aggregate budget storage. No provider calls are wired to it.

Next: Azure shared budget ledger (one atomic policy/month partition, counters and individual
reservations), real bounded topic and independent judge adapter, policy-bound episode
reservation and genuine autonomous approval provenance, shared launch/reconcile and
provider call guards. No runtime switch should activate live daily generation until
these are tested. Do not treat a dry-run proof as permission to spend or publish.

## Phase 3 budget and text adapter checkpoint

AzureDailyBudget (backend/storage/daily_budget_azure.py) is a production-shaped async
adapter using injected TableClient, with an explicitly dry-budget partition prefix.
Each policy/month holds one counter row (daily exposures, monthly total, immutable
rate policy, underestimate lock) and call rows. Reserve/settle commit counter update
and call create/update in the same ETag-conditional transaction. Retry only 409/412
conflict; a missing/ambiguous transaction reply never grants new provider-call permission.
Call IDs include original IST day, so recovery uses the same partition. SDK-shaped
fake tests cover concurrent reservations, a transaction committed before a lost reply,
conditional conflict, daily/month ceiling, unknown usage and understated cost lock.

BoundedDailyText (backend/workflows/daily_llm.py) adapts the existing LanguageModel
interface but starts disabled. It uses typed schemas, explicit text-only input/output
limits and price-policy version, reserves pessimistic cost before issuing one call,
settles provider-reported token usage, retains the reservation after ambiguous failure
or missing usage, and refuses repeated call IDs. Byte-size input estimation plus schema
overhead is a conservative *local allowance*, not a certified deployment tokenizer bound.
DailyTopicGenerator and DailyIndependentJudge have separate prompts and deterministic
call IDs; generator proposes real questions, not source claims, filters exact duplicates
against recent topics; an independent judge receives exact script/evidence hashes and
must be critically evaluated on held-out real tasks. No real SDK client is constructed
and neither adapter is wired to an Azure job. No actual provider prices assumed.

## Billable operation inventory and enforcement plan

Existing code anchors are the exact pre-PR-108 main checkout. The following must each
share one policy/day/attempt ledger, not create isolated per-stage budgets. All future
live daily work must fail closed unless the shared guard and reviewed pricing are present.

| Operation | Existing entry point | Required reservation before charge | Settlement / retry |
|---|---|---|---|
| Daily topic LLM | daily_llm.DailyTopicGenerator → BoundedDailyText (new reference) | Max input/output tokens; structured output and no tools | Usage from response; unknown stays reserved; no repeated call ID |
| M0 input/state | WorkflowCoordinator.create_episode, draft job ARM launch | ACA draft-job max duration / resource shape and expected bounded storage/logging allowance, reserve prior to dispatch | Actual compute meters delayed; keep reserve until reconciled, unknown ARM start stops retry |
| M1 catalog, M2 retrieval | draft._plan_and_research, VisvarupaMcpClient, EntityCatalogue | Public read-only MCP not billed by Tao model provider, enforce bounded tool calls/time and storage/compute allowance | Verify actual tool receipt/status, no unbounded fallback |
| M2 planner + researcher LLM | draft.py guarded_model(runtime.research_model(), work, Stage.M2); boundary.GuardedModel.complete | Attach aggregate guard before every complete call, include tool history, schema and output token upper bound, not only per-instance BudgetedLanguageModel | Reported usage, preserve unknown; bounded existing 429 retries only verified rejections |
| M3 script LLM/repair | draft._script guarded_model → Scriptwriter.write | Each completion/repair separately, within existing attempt and total budget | Per-call usage, no automatic unknown retry |
| M3 independent judge | daily_llm.DailyIndependentJudge (reference) | Separate bounded evaluator text call, exact immutable artifact hashes | Reject low quality or unknown; never auto-approve via draft writer |
| M4 storyboard LLM/repair | produce_audio._storyboard guarded_model → StoryboardPlanner.create | Every complete/repair separately, exact approved input | Usage, reject invalid storyboard |
| M5 narration directions LLM | produce_audio._audio guarded_model → audio_omni | Every direction/repair complete, bounded text request | Reported usage, no silent downgrade |
| M5 Speech | produce_audio._GuardedSpeech.synthesize wraps runtime.speech, AzureSpeechSynthesizer.speak_ssml_async; Omni delegates multiple shots/verse recitations | Each actual delegate speech call including verse voice, upper bound billable character count from validated SSML and correct voice SKU | Azure billable chars reconciled from actual input/provider usage; unknown retains reservation |
| M6 visual direction + critique LLM | produce_visual.run_visual_stage guarded_model director AND reviewer; visual_pipeline | Every text/multimodal complete incl. critiques/repairs; include image-token upper bound for actual resolution/provider and refs (text-only adapter not adequate) | Usage; no more calls if estimated cost/tokens cannot be bounded; preserve existing max image limits |
| M6 FLUX image generation | produce_visual._GuardedImageProvider.generate → AzureFluxImageProvider.generate | Each submitted image incl. replacement, dimensions, reference images, model tier and requested count | Provider response/usage reconciliation; unknown generation may have billed; no blind resubmit |
| M7 cinematic editor LLM | produce_video.run_video_stage guarded_model; cinematic_editor | Each multimodal/editor attempt, actual image references and 12k current output cap accounted; conservative bound | Usage, no silent assumption missing usage is zero |
| M7 rendering + music mix | runtime.render, Remotion/FFmpeg; optional mix_still_water | ACA production compute reserve before job launch, bound runtime and disk/storage; no additional model-based video/music generation today | Verified render hash, actual meter reconciliation, no re-run merely to fix optional post-process |
| M7 independent final review | planned separate visual/audio/source-quality checks | Text/vision model calls or local check compute reserved explicitly | Independently bound result to exact final hash; publication_blocked=false required |
| Upload/publish | planned isolated Instagram adapter + staged Blob | Include publisher compute/storage/egress estimate, scoped SAS and exact account; no third-party scheduler fees assumed | Request IDs/status and media ID; no retry uncertain publish |

The common GuardedModel checks ownership but presently generates random telemetry IDs, not
budget reservations. Introduce stable provider-call identifiers scoped to day, attempt,
episode/revision/run, stage and persisted call sequence; reserve atomically before actual
network invocation. Never let a restarted process reuse a previously reserved call as
permission to dispatch. Explicitly price multimodal inputs (do not reuse text byte
heuristic). Include ACA resource limits/timeout, existing independent worker caps, storage,
and platform costs in the policy. Billed service prices and actual meter reconciliation
are owner-reviewed; budget alerts remain alerts, not hard provider-level spending stops.

Instagram reference adapter remains separate until final-review provenance and spend
policy are wired. It preflights a portrait MP4 including audio bitrate; current M7's
optional approved Still Water mixed derivative is 192kbps AAC versus adapter's ≤132kbps
requirement, so create and verify an explicitly conforming authorized derivative (not
silently fall back to unverified output). Publication worker must verify mixed/master
hashes and rights, no arbitrary track generation or external asset. No Meta call yet.

**No claim of a global live spending ceiling:** topic and judge interfaces plus Azure
transactional reference have offline tests. M0–M7 stage and job guards, exact live
authorization transition, real scheduler, and publication adapter still need integration.

## Phase 4 offline orchestrator checkpoint

DailyDemoDriver is an actual persisted scheduling rehearsal (separate local SQLite
execution CAS ledger, immutable owner/policy/day/account binding). The constructor
requires an explicitly enabled demo coordinator, ScheduledPolicy.enabled is false by
default, and live/publication flags are Literal[False]. It accepts the bounded
LlmSeedSource via injected fake model, remembers the seed and checks exact recent
30-day duplicates before any episode launch. Only the reservation/phase CAS winner
starts each injected demo executor. A pending seed/draft/produce or uncertain dispatch
is never blindly repeated. A durable episode binding stores policy/day/attempt and
uses deterministic coordinator idempotency key. Only a proven job_start_rejected
permits one new attempt retaining the old episode ID. Other failed/review outcomes stop.

The coordinator's existing human approve route is unchanged for ordinary episodes.
The new internal approve_autonomous_demo invokes review_dry_run itself, verifies the
immutable machine review proof and exact policy/day/owner/episode/revision/M2/M3/script
hashes, then reserves Produce with Approval.source=machine_offline and proof pointer.
It cannot accept live mode or paid authorization, and no browser route exposes it.
Production claims verify machine proof identity and bytes. Existing human Approval
records default to source=human and have no machine proof.

Integration tests execute recorded M0–M3 and real M4–M6 stage machinery with fake
speech/image/model providers, then synthetic M7 manifest bytes to exercise state
completion and hash-checked publication gate. This is not an actual rendered video
test: synthetic demo is always publication_blocked, even at COMPLETE. Tests cover
same-day contention/restart, unique episode retry, unknown launch, judge rejection,
LLM-driven seed and duplicate-day skip. The Instagram reference implementation and
setup notes are included in the local branch as a standalone disabled-by-default
adapter (fake transport tests only). DailyDemoDriver has no real publisher hook.
Local publisher freezes exact caption AND video hash; before integration bind both to authorized
M7 artifact and replace local
publisher ledger with distributed atomic account/episode/content CAS, verify a
permalink from Meta, validate compliant audio rendition and enforce M7 quality proof.

Remaining blockers before live enablement: Azure distributed execution CAS and durable
daily leases; shared real stage provider/compute reservation integration; dedicated
managed-identity dispatch; one-time versioned owner spend and account policy; production
machine approval provenance (separate from explicitly offline proof), calibrated real
judge with abstain behavior, final audiovisual/caption review and explicit immutable
publication authorization, actual rendering and Meta provider test, secure token refresh,
Bicep/schedule configuration and owner-approved rollout. None of the demo code can enable
live publishing by toggling a switch.


### Current Meta handoff

The isolated publisher reference now defaults to the Unified Login flow used by the
owner's actual dashboard, Graph Facebook v27.0, verifies the exact assigned Instagram
account and required publishing scopes plus reviewed token expiry/non-expiry. Legacy
direct Instagram Login is explicit opt-in, never automatic fallback. Read
20_INSTAGRAM_OUTPUT_SETUP.md for the current account/permission and security setup.
The fake-HTTP tests passed; no Meta token, real transport or live call is present.

## Foundation safety hardening (PR #109)

The reference publisher, bounded text adapter, seed/judge and demo dispatcher interfaces
reject unmarked transports before any external I/O, budget reservation, token/SAS
lookup or daily reservation. Only explicitly marked offline test doubles (or the built-in
ScriptedLanguageModel for text) may execute. An enabled test flag is not live authorization.
No real transport or production account token is wired. The publisher is an HTTP protocol
rehearsal, not a route from an arbitrary media file to a live account.

Machine review proof model itself enforces assessment hash equality, evidence set,
no blockers and rubric thresholds; autonomous approval and worker claim reconstruct
committed M2/M3 source context and compare exact proof policy/day, owner, revision,
source and candidate hashes. Disabled coordinator refuses offline-bound claims.
Ordinary human create/approve API rejects machine-binding and proof fields.

Before live activation, additionally resolve these specific gaps:

- The live owner policy/account identifier and current Asia/Kolkata calendar date must
  come from trusted job configuration/clock, not caller-supplied parameters. The
  offline budget deliberately supports historical dates and fake policy IDs.
- A global unresolved-charge/underestimate lock must survive a month boundary, or
  a reviewed reconciliation must clear it. The current budget is per policy/month
  and cannot guarantee that cross-month exposure is blocked.
- Daily state exact dedupe is atomic within one policy/day but an overlapping
  cross-day invocation can propose the same topic before either day commits.
  Use a shared unique fingerprint reservation transaction over the window and
  a bounded scheduler lease before enabling live execution.
- Pin the final M7 source, exact authorized caption and destination account to
  immutable publication quality authorization, then verify the staging receipt
  binds the exact derivative hash and URL before any external upload. No publisher
  method accepts a true live HTTP adapter on this branch.
- Publisher CAS terminal pollers must return the persisted state, not stale guessed
  outcomes (covered here). Real transport still requires TLS verification,
  authorized account-bound credentials, redirect rejection, bounded read-only GET
  retries, no blind POST retries and sanitized errors. Staging SAS security, Meta
  token scope/expiry verification, and actual media/permalink reconciliation still
  require live integration and testing.
- The active Meta dashboard uses Unified Login, graph.facebook.com and scopes
  instagram_basic + instagram_content_publish. Direct Instagram Login is explicit
  legacy mode only, graph.instagram.com with instagram_business_basic +
  instagram_business_content_publish; both require verified expiry/non-expiry.
  Never substitute these scopes or fall back automatically.

## Consolidated integration (follow-on to #109)

The preceding sections describe the foundation and remain as historical design evidence.
The follow-on integration adds a separate owner-only live generation entrypoint; it does not
turn on production. See 21_INSTAGRAM_PUBLICATION_GATE.md and the manual pilot runbook.

Implemented:
- Same Storage Account, separate Azure Table execution/owner grant/publication permit/
  publication ledger boundaries. Full daily execution state is ETag-protected; exact
  topic fingerprints are reserved atomically with the daily planned state across dates.
- Separate scheduled-live episode binding with current IST date, attempt and exact owner
  policy hash. Public manual approval cannot approve scheduled episodes; workers lacking
  the internal authority cannot claim them. The machine-live proof is distinct from
  machine-offline and pins M2 receipt-reconstructed evidence, M3 script, revision and
  the independent review. An independent pinned judge deployment and rate card are required.
- Every paid model/image/speech adapter invocation and renderer/derivative operation in
  the scheduled runtime is reserved against owner policy. The global/month/call ledger
  transaction conservatively retains unresolved exposure across months; actual metered
  token costs settle, successful unmetered media charges keep the approved ceiling.
  No paid retry of ambiguous operations. One new episode attempt only after a confirmed
  terminal generation failure, no unresolved charge/overrun and remaining budget.
- Separate M8 metadata model and semantic judge use exact canonical narration/source
  context, output title/caption/topic-specific hashtags, reject unsupported claims and
  preserve an immutable selected candidate. M7 blocked warnings prevent promotion.
  The publication derivative copies picture packets exactly and conforms AAC/MP4, proof
  revalidates source and derivative bytes. Neither metadata nor judge grants publication.
- One-shot explicit separate owner publication permit matches exact account, approved
  source/revision, final video, derivative proof, caption, and semantic review. Graph
  TLS fixed host, no automatic POST retries, version-pinned private staging SAS, atomic
  publication dedupe, bounded status polls and unknown-outcome freeze.
- Private Azure job configuration (generation versus publisher identity) defaults to
  disabled. Optional standing publication after a successful pilot requires an exact
  owner grant, separate activation flag and schedule; existing manual UI and prerecorded
  demo remain separate.

**Pre-live facts and limits:** these are offline tests and SDK-shaped mocks, not calls
to the deployed Azure models, storage or Instagram account. Actual owner-approved
prices/limits and deployment aliases must be supplied, including full context input
reservation and independent judge model. Provider reservations bound configured charge
estimates; not a guaranteed cap on the entire Azure invoice (storage/network, worker
startup, non-provider CPU and other workloads are separate). The job has a bounded
runtime and zero infrastructure retries. External KG calls are read-only and already
bounded by research limits. Real M6 visual judge and M7 rendering/QC, token scope and
expiry, actual Meta media acceptance and permalink need a paid one-shot pilot. Token
refresh/renewal is an owner task before expiry; the job stops safely. M8 semantic
review scores the caption/hashtags, not an imaginary video viewing. The existing
visual quality review plus M7 technical quality gate must succeed, and the first
live output still requires a human one-shot exact publication permit. Unattended daily publishing requires separate explicit standing grant and activation
after a successful pilot; generation scheduling alone never authorizes posting. The
standing publisher polls only today’s already-prepared M8, derives an exact-output
permit under bounded owner-approved policy, and revalidates grant plus upstream proofs
just before both Meta POSTs. A daily reservation/receipt cannot be overwritten by a new grant.
