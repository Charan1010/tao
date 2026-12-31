# Tao — Architecture Decision Record & Interview Notes
**25 December 2026 | Design and implementation learning companion**

This records architectural decisions and the reasoning behind them. Distinguish designed components from verified implementation: M0–M2 foundation, MCP and research have been exercised; the later script/review, production, UI and Azure deployment stages are planned. Do not claim full media production or production-scale benchmarks have already been completed.

## 1. System purpose

Produce short, grounded Indian philosophy videos with a human reviewing the draft script before expensive media generation. Requirements: credible sources, coherent narrative, repeatable execution, inexpensive idle operation, and a responsive API even while generation takes minutes.

## 2. End-to-end deployment design

```text
React UI
   │ POST draft
   ▼
FastAPI / Azure Container App (API)
   │ create episode state; trigger job via Azure control plane
   │ return episode ID / accepted status
   ▼
Azure Container Apps Job execution: mode= DRAFT
   Planner → Researcher (local index + Visvarupa MCP)
                 → grounded evidence package
            → Scriptwriter → draft + citations
            → store revision & mark AWAITING_APPROVAL
            → EXIT
   │
   ▼
UI reads episode state and draft; human reviews
   │ POST approve (specific immutable revision)
   ▼
FastAPI validates approval and triggers production
   ▼
Azure Container Apps Job execution: mode= PRODUCE
   Storyboard → narration (Azure Speech)
              → stills (FLUX)
              → timestamps + scene manifest
              → deterministic Python / FFmpeg assembly
              → store video + manifest; mark complete
              → EXIT

Durable storage: Blob artifacts + Table state
Image build: GitHub CI → Azure Container Registry → deployment
Identity: managed identity / Entra and least-privilege access
```

Important correction: the agreed design uses **one job definition/image with two independent executions or modes**, not necessarily two persistent Job resources. The logical split matters: draft ends at approval; produce begins only after approval. API and job runtime are different resources/processes even when sharing an image.

## ADR-01 — Responsive API, separate execution jobs
**Decision.** FastAPI accepts commands, persists state, starts a background Azure job, then returns. Long-running research and media production execute outside the serving process.

**Why.** Awaiting an asynchronous HTTP request can free the event loop while I/O is pending. That alone does not solve long-duration workflow reliability or CPU-heavy rendering: synchronous FFmpeg orchestration, parsing or CPU work can occupy process resources, and an API replica can restart/scale independently. A separate job isolates duration, memory, CPU and failure lifecycle from request serving. No requirement for the HTTP client to hold a connection open for minutes.

**Alternatives.** 
- Synchronous endpoint: simple prototype, poor experience for long work; ties completion to request lifetime.
- asyncio.create_task / in-process background task: suitable for brief noncritical work but no durable execution guarantee across API restarts.
- Thread/process pool: valuable for blocking/CPU tasks within an execution, not a substitute for durable job state.
- Queue + permanent workers: useful for high-volume workloads with buffering, concurrency control and backpressure, but more operational pieces for a low-frequency studio.

**Trade-off.** Job startup latency and orchestration complexity; API gets simpler resource profile. Job isolation doesn't automatically guarantee idempotency or recovery.

**Interview answer.** “I separated the online request plane from the long-running compute plane. The API only accepts and tracks work, while jobs run independently. This is both event-loop responsiveness and failure/lifecycle isolation.”

## ADR-02 — Human approval is a durable workflow boundary
**Decision.** Draft and produce are separate job executions. The draft job stores its result and exits; the approve endpoint validates a specific revision and triggers the produce job.

**Why.** An approval can take hours or days. Keeping a job alive waiting on the human wastes resources and creates a fragile in-memory dependency. The approved script must be the exact input to production, so no silently regenerated script after approval.

**Alternative.** One job with a sleep/poll approval loop: simple sequential code, poor cost/recovery. A durable workflow engine could represent a long wait without compute; not necessary at current complexity.

**Implementation implications.** Persist episode status, draft and revision identity; require valid approval transition; ensure repeated approvals cannot launch duplicate costly production. Re-run a failed stage against its recorded revision rather than overwriting approved inputs. Handle job trigger failure and state reconciliation.

**Interview answer.** “I model approval as a persist-and-exit boundary, not a blocking await. The second execution consumes an immutable approved revision.”

## ADR-03 — No queue initially; explicit scaling path
**Decision.** API triggers Azure Container Apps Jobs through the Azure control plane in draft/produce mode; no queue or always-running worker initially.

**Why.** Current product has low-volume, manually initiated episodes with a human approval boundary. Direct job triggering is simpler. Queue is not necessary just because an operation is asynchronous.

**When to change.** If demand grows or job starts must be buffered, add a durable queue, worker concurrency limits, backpressure, retries/dead-letter handling and idempotency. Bound simultaneous expensive provider calls instead of letting replicas overwhelm LLM/image quotas.

**Comparison to AI Logistics Assistant.** In the logistics assistant, interactive RAG responses are latency-sensitive and frequent, while ingestion can be heavy. Queue-backed ingestion and separate workers become stronger choices as upload traffic grows. Tao's draft/produce tasks are coarse, rare and durable. Choose the orchestration primitive based on volume, duration, reliability and resource profiles, not fashion.

## ADR-04 — Persist state and artifacts separately
**Decision.** Structured episode state and revisions in Azure Table Storage, large artifacts in Blob Storage. Archive raw research receipts; separately retain curated evidence, script, media and final video.

**Why.** Progress cannot live only in process memory or the container filesystem. Blob is appropriate for large immutable objects; state records support lookup of status, revision and references. A separate job must recover inputs without depending on a specific API replica.

**Trade-off.** Blob/Table writes are not automatically a single atomic transaction. Use explicit stage transitions, stable artifact keys, optimistic concurrency and reconciliation. Repeated requests and execution retries should not overwrite approved artifacts or duplicate side effects.

**Interview answer.** “Stateless API replicas share durable state, and each job can reconstruct work from stored episode and revision references.”

## ADR-05 — Separate semantic planning from graph retrieval
**Decision.** Planner returns topic, angle and ordered research objectives. Researcher sees the original question, catalogue context and real tool definitions; chooses a route for each RQ.

**Why.** The original AI-generated planner produced keywords/filters before it knew source IDs. This constrained the researcher with potentially wrong assumptions, as the failure ledger documents.

**Alternative.** Planner performs all retrieval decisions in advance: easy to orchestrate, brittle under unknown source topology. One unconstrained agent for planning, retrieval and writing: harder to test, debug, budget and enforce provenance.

**Trade-off.** Extra stage/call versus clearer contracts and independent validation. Keep plan small, meaningful and source-agnostic.

## ADR-06 — Knowledge graph plus local entity resolution, not blind semantic search
**Decision.** Use the external Visvarupa graph via MCP; Tao-local lookup_entities searches its published index to obtain candidate entity identities. The lookup uses exact/alias/substrings/token-overlap/fuzzy matching and returns a shortlist. No local vector database or embeddings required at current scale.

**Why.** Graph lookup is powerful when identity and relationships are known. The remote search_canon tool is lexical discovery rather than general natural-language semantic retrieval; many phrase searches returned zero. Local resolution bridges the user's language and the actual indexed identifiers.

**Alternative.** Vector retrieval can return semantically nearby passages even without exact IDs; it would introduce embedding/index infrastructure and need provenance. Full-catalogue prompts consume many tokens. Hardcoded query variants overfit one evaluation. Later a hybrid semantic candidate retriever may help if measured lookup recall is inadequate.

**Trade-off.** Local index freshness, alias/corpus normalization, fuzzy false positives/negatives; validate candidates and cite actual verses. Cache/version the index, don't silently treat a failed match as absence.

**Interview answer.** “The LLM handles semantic intent. A deterministic resolver maps that intent to known graph IDs. MCP traverses the graph, and actual passages establish evidence.”

## ADR-07 — Guarded dynamic tool orchestration
**Decision.** The LLM chooses relevant entities/relationships and emits tool names plus arguments in each decision turn. Python enforces availability, argument types, provenance, deduplication and budgets.

```text
Question → planner → each RQ
                         ↓
                lookup_entities
                         ↓
           select relevant resolved candidates
             ├─ entity ID → get_entity_network (initial limit 3)
             │                          ↓
             ├─ exact valid verse locus ─────────────┐
             ├─ relevant hub → compare_concept ──────┤
             └─ two relevant endpoints → find_sutra_path
                                                   │
        unresolved discovery gap → search_canon     │
                      (one word)                  │
         ├─ entity / hub / endpoints / exact locus ─┤
         └─ chain ID → trace_karma_chain ──────────┤
                                                   ↓
                          relevant cited loci → validate/deduplicate
                                                   ↓
                                               get_verse
                                                   ↓
                             grounded findings and assessment
```
All branches are conditional, not parallel mandates. Any valid new lead may feed a later eligible route.

**Why.** Unconstrained tools can produce invented parameters and needless retries. A fully rigid pipeline would suppress valid graph exploration. Input contracts give reliability while leaving research judgment dynamic. Canon single-word fallback is an explicit initial guard, not a universal property of all searches.

**LLM call vs tool call.** A single model response may request several independent calls. Python executes eligible requests, returns matching results, and the next model invocation uses those results. Dependent calls cannot safely run before their required IDs arrive. Tool history uses matching assistant tool_calls and tool-role tool_call_id.

**Interview answer.** “The model decides what is relevant; my harness decides what is legal and executable. We use a small state machine and a typed registry, not a big hardcoded script.”

## ADR-08 — Resource budgets and graceful finalization
**Decision.** Per-RQ retrieval limit plus episode-wide model calls and token allowance. Latest agreed proposed test settings: 30 calls, 150k tokens, reserve last 3 calls and initially 25k tokens for finalization. Existing test workflow had 20/120k.

**Why.** Agent loops are expensive, and stopping at the hard cap can lose useful evidence. Reserve enough capacity to finish assessment, and save verified data immediately. An incomplete artifact is valid output but not permission to script ungrounded content.

**Trade-off.** More strict caps can force incomplete research. Too generous caps encourage unnecessary exploration. Measure input/output usage, stop reasons, coverage and narrative quality to tune the envelope. Azure RPM/TPM rate controls differ from cumulative Tao limits.

## ADR-09 — Evidence package as a stage contract
**Decision.** Archive receipts and research trace separately from the curated scriptwriter handoff. The latter should contain verified quotations, source loci/attribution, grounded per-RQ explanations, claim-to-evidence links, relevant graph context and gaps. Python checks coverage/status; human approves script.

**Why.** Raw retrieval doesn't equal verified evidence, and a pass on a short-answer test doesn't guarantee a rich episode. An early passing Katha run retained only a single verse despite useful interpretation and additional leads. A Gita run lost a retrieved important verse at its budget limit.

**Trade-off.** More detail supports narrative quality but increases context. Curate relevant material rather than dumping the entire graph. Preserve unsupported leads only as leads.

## ADR-10 — Deterministic media assembly guided by AI artifacts
**Decision.** Planned production: storyboard as structured scene descriptions; precompute narration audio and timing; generate requested visuals; use deterministic Python/FFmpeg with a timeline/manifest to assemble final video. Optional animation deferred.

**Why.** LLMs are good at semantic decisions and creative planning, not precise frame/timestamp arithmetic. The actual TTS audio duration drives synchronization; scene durations and render settings are validated and reproducible. Persist intermediate assets so expensive generation needn't repeat after an assembly failure.

**Alternatives.** Agent directly produces arbitrary shell/render commands: flexible but brittle and difficult to reproduce. Fully generative video: more expense, less predictable visual timing. Start with stills and narration; add motion after the core is reliable.

**Interview answer.** “AI generates the creative specification; deterministic code executes timing, media processing and validation.”

## ADR-11 — One image, separate compute profiles; scale with demand
**Decision.** Share code/image and use explicit modes/entrypoints for API and jobs. Azure Container Apps hosts the request plane, and Jobs execute finite work. API can start small, while job resources are sized for the workload. GitHub CI builds an image into ACR and Bicep describes infrastructure.

**Why.** Avoid duplicating code and release versions across containers. Separate serving resource allocation from compute/media requirements, with idle job compute not running continuously. A single API worker with correct async I/O is suitable to start; replicas increase serving throughput only if CPU/IO and downstream bottlenecks permit.

**Trade-off.** Shared image can be larger than a split API/media image. Later split images if startup time/dependency footprint becomes material, not prematurely. Rate limits, Azure budget, render CPU/memory and artifact storage remain independent scaling constraints.

**Security design.** Managed identities and least privilege for ACR, storage and job trigger access; keep provider credentials in secure configuration; don't expose the credentials to UI or logs. Validate approved revision authorization. Audit prompts, calls and artifact provenance. These are design commitments, not evidence all permissions are already configured.

## ADR-12 — Test-driven iteration and model/provider flexibility
**Decision.** Separate provider adapter and deterministic harness; unit tests for schemas, lookup, validation, budgets and protocol; live MCP and authorized Azure integration tests using consistent questions. Test both happy path and forced failure. Manual paid-call authorization on workflow.

**Why.** Prompt quality cannot be evaluated from syntactically valid code. The integration logs surfaced missing entity lookups, malformed history and budget loss despite prior unit tests passing. A cheap small model can be suitable if retrieval is well constrained; don't upgrade model before diagnosing the source contract.

**Trade-off.** Live tests cost tokens and can vary. Keep small reproducible fixtures, pin relevant versions, track per-stage metrics and distinguish deterministic regressions from model behavior. Save failure traces and evidence.

## Interview comparison: Tao vs AI Logistics Assistant

| Dimension | Tao | AI Logistics Assistant |
|---|---|---|
| Primary goal | Grounded video episodes | Interactive document-grounded answers |
| User interaction | Async draft, human approval, production | Latency-sensitive query path |
| Retrieval | Entity catalogue + graph traversal + verified verse | Document ingestion and vector/RAG retrieval |
| Compute | Long finite jobs, media assembly | Async serving, embedding/ingestion workers as needed |
| Durability | Episode/revision state and immutable artifacts | Document/index state and request/conversation metadata |
| Scaling focus | Concurrent jobs, LLM/media quota, cost per episode | Throughput, p95 latency, concurrency, ingestion backpressure |
| Success metric | Source fidelity and usable episode narrative | Grounded answers, latency, throughput, retrieval relevance |

## High-value interview questions

1. **Why not run everything in the API?** Separate long-running compute and recovery lifecycle from request handling. Async doesn't make heavy CPU work nonblocking or guarantee durability.
2. **Why two phases?** Human approval requires a durable state boundary. The draft exits and production uses a fixed approved revision.
3. **Why no queue?** Early low-volume direct job triggers reduce moving parts. Add buffering/backpressure when workload justifies it.
4. **Why not pure vector search?** Existing graph contains explicit concept relationships and citations; entity resolution unlocks them. Vector retrieval is a possible complement, not a prerequisite.
5. **How did you improve agent reliability?** Diagnose actual tool semantics, simplify planner, use typed entity/locus resolution, constrain tool eligibility and validate provenance.
6. **How do you control cost?** Shared retrieval state, context compaction, tool dedupe, per-RQ/episode budgets, finalization reserve, paid test gate. Separate application budgets from provider limits.
7. **What happens if a job fails half way?** Persist stage state and receipts incrementally; resume/retry from known artifacts, mark incomplete; don't auto-promote partial evidence.
8. **How do you prevent hallucinated citations?** Only retrieved verses become verified evidence; interpretations are linked to sources, and script/review must respect those links.
9. **What will you scale first?** Measure CPU, active job concurrency, event-loop responsiveness, downstream TPM/RPM and p95 latency. Identify bottleneck before adding replicas.
10. **What did you do rather than just rely on AI code?** Own contracts, inspect actual traces, reproduce failures, choose architectural alternatives, impose invariants and test changes against real regressions.

## Future decision template
For every new architectural choice, record:
- Context / constraints.
- Options considered.
- Decision and why it fits this system.
- Trade-offs / consequences / failure modes.
- How to validate that it works; evidence and version.
- When the decision should be revisited.
- A concise interview explanation.

Companion: Tao_Failure_Ledger.md. Historical source: [Tao repository](https://github.com/Charan1010/tao), prior architecture/design discussion and reviewed run traces. This is a living interview companion; extend it alongside future implementation milestones.



---

# Appendix A — Final researcher pipeline submitted to Copilot

This is the actual final tool-routing handoff used for the architectural changes. It is reproduced from the supplied text, with Markdown headings and the tool table formatted for readability. It expands ADR-07. The scope at the time was tool routing and parameter validation; the later finalization-budget decision remains in ADR-08.

From ChatGPT/Jarvis — Final researcher tool-routing specification

Implement this routing policy in Tao's researcher. It consolidates our latest live Katha/Gita analysis and supersedes previous routing diagrams. **Scope: tool routing, descriptions and argument validation.** Leave final-assessment budget reservation for the separate follow-up.

## 1. Final flowchart
```
                 CURRENT RESEARCH OBJECTIVE
                            │
                  LLM generates query terms
                            │
                  lookup_entities (LOCAL)
                            │
          ┌─────────────────┼───────────────────┐
          │                 │                   │
    Relevant entity     Relevant hub /     Missing useful match
        ID found        endpoints / locus      or discovery gap
          │                 │                   │
          ▼                 │                   ▼
get_entity_network          │             search_canon
(initial limit=3)           │          (one-word fallback)
          │                 │                   │
 Connected entities         │            Classify results:
 + cited verse loci         │            entity ID / hub ID /
          │                 │            chain ID / endpoints / locus
          │                 │                   │
          │                 └────────┬──────────┘
          │                          │
          │         OPTIONAL ROUTES — choose only if useful
          │         ├─ Entity ID → get_entity_network (top 3)
          │         │                 └─ cited loci
          │         ├─ Hub ID → compare_concept
          │         │             └─ cited loci
          │         ├─ Chain ID → trace_karma_chain
          │         │               └─ cited loci
          │         ├─ Two endpoints → find_sutra_path
          │         │                   └─ cited loci
          │         └─ Exact verse locus → direct retrieval
          │                          │
          └─────────────┬────────────┘
                        ▼
              Select relevant verse loci
                Validate + deduplicate
                        │
                    get_verse
                        │
                Verified verse evidence
                        │
                 Assess current RQ
                        │
          More evidence? → further targeted exploration
```

## 2. Model-facing tool descriptions

| Tool | Description / expected input | Appropriate next action |
|---|---|---|
| `lookup_entities` | Local first-step discovery. Search one named concept/entity, or a small set of independent concepts in separate calls, against the published index's labels and aliases. Return ranked actual IDs, hub IDs and first loci. | Select relevant candidates, normally expand their IDs. |
| `search_canon` | Live discovery fallback for a specific unresolved need. Use one focused search word, not a sentence, combined independent concepts or an entity ID. | Classify the returned entity, hub, episode, chain or exact locus and route accordingly. |
| `get_entity_network` | Expand a resolved `entity_id`; return connected entities, relationship types and cited verse loci. Initial `limit=3`. | Select relevant cited loci for `get_verse`, or expand a newly discovered relevant entity if necessary. |
| `get_verse` | Retrieve actual scripture text and attribution for a valid exact `locus`. Never use entity IDs or text/episode boundaries as verse addresses. | Use source-backed evidence for the current objective. |
| `compare_concept` | Compare how a resolved cross-text concept or hub appears across scriptures. ONE `concept` argument; only when a relevant hub exists and comparison is needed. | Select useful cited loci and call `get_verse`. |
| `trace_karma_chain` | Trace consequences of actions using a discovered chain ID or relevant focused chain keywords (`query_or_id`). Only when the question requires karmic relationships. | Fetch supporting cited loci with `get_verse`. |
| `find_sutra_path` | Find a graph path between two resolved endpoints (`from`, `to`) when the question requires that connection. | Inspect intermediate entities/edges and fetch relevant cited loci with `get_verse`. |

## 3. Rules to enforce in the researcher harness

**Fixed in Python:**

- First discovery turn exposes only local `lookup_entities`. Model chooses query terms.
- Parse tool outputs into a registry of typed, provenance-backed candidates: entity IDs, cross-text hubs, chain IDs and valid verse loci. Validate the next call against the required input type; never invent a reference.
- Default entity expansion to `limit=3`; increase only for an explicit evidence gap. Deduplicate network and verse retrieval. Do not force expansion of every candidate.
- Make `search_canon` available as backup for an unresolved discovery gap. Enforce the single-word fallback rule in the model-facing wrapper. Preserve meaningful multiword names in local lookup. Do not alter the external MCP server schema.
- Block unsupported comparison calls (e.g. hub-null Śreyas/nishkama karma), invalid identifiers, repeated empty searches and duplicate successful retrieval. Maintain complete assistant/tool response groups in history.
**Dynamic in the LLM:**

- Generate queries, decide which matching candidates actually relate to the research question, select relationships and cited verses, and choose a specialist route only when justified by the objective. Do not interpret the diagram as all branches running in parallel.
- When an exact relevant verse locus is already discovered, direct `get_verse` is allowed; expansion is the normal route for finding additional evidence, not an obligation if sufficient evidence already exists.
- Treat lookup results, graph relationships and citations as discovery leads. Retrieve the actual verse through MCP before citing it.
## 4. Tests

Keep the same Azure GPT-4.1-mini and two existing evaluation questions. Verify local lookup is used first; top-three network expansion and valid cited verse retrieval work; comparison/chain/path calls occur only with the correct inputs; and `search_canon` no longer wastes repeated calls on long phrases. Report the original query, each tool call/arguments, actual result, selected candidate IDs, failure reason and verified evidence. Compare the successful relevant call rate and wasted discovery calls to the previous reports.

No hardcoded Katha/Gita query words or rigid mandatory specialist chains. The goal is reliable discovery and grounded research, not simply fewer tool calls.
