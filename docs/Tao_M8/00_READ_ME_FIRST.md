# TAO / M8 — from individual workflows to a private studio
**Design and implementation handoff | 28 December 2026**

Tao turns one original question about Indian philosophy into a source-grounded visual reel. M0–M7 are implemented and the existing Gita/Katha examples have reached approved private preview. This package is the contract for the next milestone, not a claim that Azure has been deployed.

## The experience we are building
A person asks one question, sees the research unfold, reviews and approves the exact script, then watches storyboard, narration, image generation and reel assembly. On the left: persistent episode history and a vertical progress rail. On the right: a full-height, scroll-snap, stage-by-stage workspace inspired by reels. Each stage shows actual inputs, meaningful process events, real outputs; no simulated trace presented as real.

## Read and implement in this order
| Document | Outcome |
|---|---|
| [01_ARCHITECTURE.md](01_ARCHITECTURE.md) | One clear topology and loop, isolation boundaries |
| [02_STATE_STORAGE.md](02_STATE_STORAGE.md) | Durable state, immutable artifacts, ownership and approval |
| [03_WORKFLOW_ORCHESTRATION.md](03_WORKFLOW_ORCHESTRATION.md) | Connect real M0–M7 and eliminate manual GitHub dependencies |
| [04_API_EXECUTION.md](04_API_EXECUTION.md) | Non-blocking API, job adapter, recovery and bounded work |
| [05_KNOWLEDGE_GRAPH_AND_ADAPTIVITY.md](05_KNOWLEDGE_GRAPH_AND_ADAPTIVITY.md) | Actual graph evidence and topic-independent contracts |
| [06_STUDIO_UI.md](06_STUDIO_UI.md) | Detailed design and stage visualization |
| [07_AZURE_DEPLOYMENT.md](07_AZURE_DEPLOYMENT.md) | ACR, Container Apps, two Jobs, Blob/Table, identity, release |
| [08_VERIFICATION_AND_ROLLOUT.md](08_VERIFICATION_AND_ROLLOUT.md) | Tests, failure injection, release gates and stacked PRs |
| [09_DECISIONS_AND_SCALING.md](09_DECISIONS_AND_SCALING.md) | Alternatives, objections, decisions and interview rationale |
| [10_FINAL_FLOW.md](10_FINAL_FLOW.md) | Final architecture, end-to-end sequence and resource ownership |
| [11_REPO_AUDIT.md](11_REPO_AUDIT.md) | Source-specific readiness and first implementation targets |

Also included: **Tao_Architecture.svg**, a standalone visual map. Diagrams in Markdown use Mermaid. Read the SVG or the Mermaid source even if your Markdown viewer cannot render Mermaid.

## Locked decisions
- FastAPI, one async worker initially, serving the React studio. Two separately configured manually-triggered Azure Container Apps Jobs: draft M0–M3; produce M4–M7. No pipeline execution in API request handlers.
- One question, one generated episode UUID; a revision changes on edits, not on stage transitions. Two job executions per approved revision, with distinct run IDs. No hard-coded scriptural family or historical CI IDs.
- Azure **Blob Storage** (private, block blobs) for artifacts; Azure Table Storage in the same storage account for small transactional metadata. No new graph database, queue or Redis for V1.
- Azure **Container Registry** (ACR) for OCI images; existing Foundry GPT-4.1-mini, FLUX.2 Pro and Azure Speech resources. English Andrew Dragon HD Omni; Sanskrit Madhur Neural measured profile. No music generator or publishing integration in this release.
- Existing AI Logistics Container Apps environment is eligible for reuse only if it is the user's personal compatible environment, quota/network/security are suitable, and a what-if confirms no change to Logistics. Otherwise provision a dedicated Tao consumption environment after owner approval.
- Existing M3/M4 content decisions are preserved. M5 measured audio is timing truth, not permission to rewrite the script. M6/M7 use exact verified manifests.
- No new billed cloud resources, public endpoint or paid model calls until the plan, region, budget and identity are approved. Deployment is private authenticated access; no automatic YouTube publication.

## How to work
Review each design against existing implementation, debate alternatives in decision log, then implement narrowly. Use a branch and draft PR per gate on latest previous branch. Test actual entry points; do not merely greenlight after unit tests. Do not merge on user's behalf. Retain original CLI workflows as regression/audition tools. Update this design when tests falsify an assumption, not when convenient.
