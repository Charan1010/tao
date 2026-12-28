# 01 — Architecture and runtime boundaries

## Logical topology
```mermaid
flowchart LR
  U([Owner]) -->|HTTPS + Entra| A[Container App: FastAPI + React]
  A -->|reserve / poll| T[(Table: episode state)]
  A -->|authorized read| B[(Private Blob: artifacts)]
  A -->|ARM start draft| D[Manual Job 1: M0–M3]
  A -->|ARM start after approval| P[Manual Job 2: M4–M7]
  D -->|checkpoint and receipts| T
  D --> B
  P --> T
  P --> B
  D --> K[Visvarupa MCP]
  D --> L[Foundry GPT-4.1-mini]
  P --> L
  P --> S[Azure Speech]
  P --> F[Foundry FLUX.2 Pro]
  P --> R[Remotion + Chromium + FFmpeg: local child processes]
  C[ACR] -. image pull .-> A
  C -. image pull .-> D
  C -. image pull .-> P
```

Azure Container Apps Environment is a hosting, networking and logging boundary, not an individual container. In either chosen environment, a Container App serves requests; each Job has independent resource configuration and finite executions. A Job definition is reusable and each start creates an execution. Separate executions for a new episode must not share mutable scratch files. Nothing assumes a queue consumer or persistent background thread.

## Runtime layers
| Layer | Responsibilities | Explicitly not responsible for |
|---|---|---|
| Browser | Question, stage navigation, polls, media preview, approval | Model calls, credential access, approval enforcement |
| FastAPI | Auth, validation, durable creation/reservation, ARM start, polling, permissioned artifact delivery | Research, speech, images, rendering |
| Draft Job | M0 bootstrap frozen config, M1 tool compatibility, M2 research, M3 grounded script and review | Media generation or awaiting human in a running container |
| Produce Job | Validate approval, M4–M7 sequential orchestration; bounded intra-stage work; persist checkpoints | Changing the approved script or triggering arbitrary jobs |
| Private storage | Blob artifacts by revision and attempt; Table metadata and state/ownership | Ad hoc inference based on blob existence |
| Managed services | Chat inference, image inference, Speech synthesis | Owning application lifecycle or timing policy |
| M7 local render | Deterministic compile, creative cues, bounded rendering, verification | Remote model-driven video generation |

### Compute decisions
Initial size hypotheses (not promises of available SKU): API 0.5–1 vCPU, 1–2 GiB; draft 1 vCPU / 2 GiB; production 2–4 vCPU / 4–8 GiB or available valid Consumption pair based on cold-start and render benchmarks. Remotion Chromium can consume substantial RAM per tab; start renderer concurrency 1–2, measure peak memory and throughput before increasing. Draft/produce replica completion count 1, parallelism 1, conservative timeout and retries. One API replica initially if responsiveness matters; scale-to-zero option if cost matters more than cold start. Check actual region and supported pairs, no blind provisioning.

**Important:** two jobs enable independently sized compute and lifecycles; they are not a CPU optimization of the API. They may share an environment but each has a separate execution sandbox and resource allocation. Separate environment improves isolation from shared networking/quota changes, not automatically required to achieve concurrency.

## Sequential dependency contract
M0 reserves identity and freezes config; M1 verifies MCP tools/catalog baseline; M2 discovers and validates receipts; M3 creates a script report and reviewed candidate. Draft persists a manifest and exits; owner approval creates a new run bound to the exact hash. M4 plans visual roles and provisional timings; M5 creates spoken English and Sanskrit, measures actual waveform/sample counts; M6 creates visuals tied to the new M5 timeline; M7 compiles and renders. The final manifest includes recorded provenance and warnings even when technical preview is valid. A film isn't approved to publish merely because it exists.

## Environment choice
Reuse existing personal Logistics environment only after checking tenant/subscription, workload profile, subnet/ingress, logs, quota, costs, and permission to share the boundary. Keep separate Tao app/job identities and storage regardless. Prefer separate Tao environment if Logistics is company-owned, production-critical, dedicated profile with contention, incompatible regional constraints, or network policy differs. Use explicit Bicep parameter for existing environment resource ID versus new environment. Do not mutate Logistics resources to make Tao fit.

## Baseline sources
Repo: https://github.com/Charan1010/tao • Main observed after PR61: 105d4f12dda68ffdd939b0069cbe86bfdbefa6ea. Earlier docs/architecture specify a single Job with two application modes and FFmpeg; this design supersedes those two decisions with two Job resources and existing Remotion M7. Existing supported source scope remains unchanged.
