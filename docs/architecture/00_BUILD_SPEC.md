# Visvarupa AI Video Studio
## Final architecture & engineering implementation specification — MVP v1

**Intended readers:** Claude Opus, GPT and coding agents in VS Code. This document is the implementation contract. Build the application from this specification; do not interpret it as a request to redesign the product. The owner (Charan) will review the implementation and authorize any paid Azure deployment separately.


**Companion architecture contracts:** read [README.md](README.md) and files 01–05 in this folder. They explicitly define the updated execution, MCP context, object paths, media motion/timing and API details; use the newer detailed contracts over simplified examples in this baseline.

---

## 1. Objective

Build a personal, Azure-hosted AI video production studio for a faceless YouTube channel about Indian philosophy. Given a philosophical question, or a request to suggest an episode, the system researches authentic sources using the existing Visvarupa knowledge graph, prepares an engaging evidence-backed script, pauses for human approval, produces cinematic illustrations and narration, and renders a complete downloadable video.

**Example input:** "How can we act without attachment to the outcome?"

**Example output:** a narrated, illustrated MP4; a title, description, thumbnail, source citations, and subtitle file. Initial target: a 60–90 second proof of concept (3–8 scenes), then 5–8 minute episodes after validating quality, duration, and cost.

This is an AI engineering project, not a generic text-to-video button. The AI has useful tools to research, refine, and create an episode. Deterministic Python code handles execution, media synchronization, and storage. The design borrows the React + FastAPI + Azure Container Apps + ACR + Bicep pattern from the existing AI Logistics Assistant, but is a separate personal project and repository. Do not use employer resources, credentials, or source code.

### 1.1 Locked MVP scope

| Included | Explicitly excluded |
|---|---|
| Indian philosophy; Visvarupa's supported corpus | Taoism, other philosophical traditions, debate engine |
| User question or AI topic suggestion | Fully autonomous public publishing |
| Existing external Visvarupa MCP server | Vector DB, embeddings, ingestion pipeline, custom knowledge graph, KumoKG |
| GPT-assisted topic/research/script/review/storyboard | Unnecessary multi-agent frameworks and autonomous swarm |
| Azure-managed text, speech and visual model inference | Self-hosted LLMs/GPU infrastructure |
| Manual script approval before expensive media calls | Azure Storage Queue, Service Bus, AKS |
| Azure Container Apps API + reusable CPU Job | Complex distributed workflow service |
| FFmpeg on CPU, licensed music, subtitles | Full generative video for every second |
| Manual YouTube upload | YouTube OAuth and automated uploading in v1 |

Only generate selected short AI video clips. Illustrated scenes with camera motion are the default. Run local/demo mode first; do not create cloud resources or call billed services until the owner supplies/configures credentials and chooses to proceed.

---

## 2. Complete system architecture

```mermaid
flowchart TD
    U["React Studio<br/>Question or suggest topic"]
    A["FastAPI · Azure Container App<br/>Create episode ID; start job; return 202"]
    U --> A
    A -->|"Start job mode=draft"| P
    subgraph DRAFT["Container Apps Job · Execution 1 (CPU)"]
      P["1. Topic & Research Planner<br/>GPT-5.6 Luna"]
      R["2. Research Agent<br/>GPT-5.6 Luna"]
      E["Evidence Pack<br/>Source IDs, exact verses, context and receipts"]
      S["3. Scriptwriter<br/>GPT-5.6 Luna"]
      F{"4. Fact-checker & Editor<br/>GPT-5.6 Luna + Python"}
      P --> R --> E --> S --> F
      F -->|"Unsupported evidence"| R
      F -->|"Narrative revision"| S
    end
    R <-->|"Read-only Streamable HTTP tool calls"| M["Python MCP client ↔ Visvarupa<br/>External hosted knowledge graph"]
    F -->|"Pass: save draft; exit job"| H["5. Human approval<br/>React UI"]
    H -->|"Approve through FastAPI<br/>Start same job mode=produce"| B
    subgraph PROD["Container Apps Job · Execution 2 (CPU)"]
      B["6. Storyboard Planner<br/>GPT-5.6 Luna"]
      T["7A. Voiceover<br/>Azure AI Speech Neural TTS"]
      I["7B. Illustrations<br/>FLUX.2 Pro"]
      V["8. Optional animation<br/>MiniMax H3 Max Turbo"]
      C["9. Video assembly<br/>Python + FFmpeg"]
      Y["10. YouTube packaging<br/>GPT-5.6 Luna + FLUX.2 Pro"]
      B --> T --> C
      B --> I --> C
      I -->|"Selected stills only"| V --> C
      B --> Y
    end
    MUSIC["Licensed music asset"] --> C
    C --> O["Final episode bundle<br/>Azure Blob Storage"]
    Y --> O
    O --> U
    STORE[("Azure Storage account<br/>Blob artifacts + Table episode state")]
    A <--> STORE
    DRAFT <--> STORE
    PROD <--> STORE
```

The two job executions use the **same immutable container image and same job definition**. Pass a validated episode ID and mode (`draft` or `produce`) when starting an execution. Do not leave a replica running while awaiting approval. Model endpoints are external managed services, not hosted in the worker. Azure CPU resources run orchestration, HTTP clients and FFmpeg.

**No queue:** one or a few episodes per day/week is enough for a direct, asynchronous job start via Azure Resource Manager. The API never waits for the entire episode. If concurrent demand becomes significant, a queue can be introduced as a future scaling change.

---

## 3. What each pipeline block does

Each box has a distinct responsibility, input, output and verification. The model deployment name is configurable; `gpt-5.6-luna` is the selected baseline for textual stages, not a hardcoded provider URL.

### 3.1 Topic and Research Planner

- **Input:** optional question, channel scope, editorial style, previous completed episode titles/themes, supported canon.
- **Model:** GPT-5.6 Luna (structured JSON output).
- **Behavior:** if no question, propose an interesting narrow Indian philosophy topic and avoid repetition. If a question is supplied, refine the angle without replacing the user's topic. Choose the relevant tradition/text(s) inside Visvarupa, formulate the questions to answer, candidate search terms, audience, depth and length.
- **Not responsible for:** finding quotations, writing narration, deciding final scenes.
- **Output:** `research_plan.json` (example):

```json
{
  "topic": "How can we act without attachment to results?",
  "angle": "Explain the distinction between action and attachment to outcomes",
  "tradition": "Bhagavad Gita",
  "audience": "Curious beginners",
  "research_questions": [
    "What does the text say about action and its fruits?",
    "How does non-attachment differ from inaction?",
    "What context is needed to avoid a misleading interpretation?"
  ],
  "candidate_search_terms": ["karma", "nishkama karma", "attachment"],
  "preferred_corpora": ["bhagavad-gita"],
  "target_seconds": 75
}
```

Candidate passages are hypotheses, not citations. The research agent must retrieve and validate them.

### 3.2 Research Agent — genuine autonomous tool use

- **Input:** research plan + available MCP tool definitions.
- **Model:** GPT-5.6 Luna with function/tool calling.
- **Tools:** an allowlisted Python MCP client connected to Visvarupa. Discover tool schemas dynamically with `tools/list` instead of inventing parameters.
- **Behavior:** search relevant names/concepts, inspect returned entity networks, fetch verses from their actual loci, read context, decide whether evidence is sufficient, re-query when needed. Prefer primary text; distinguish graph interpretations from scripture. Only request information relevant to the plan. No unrelated tradition or debate feature.
- **Budget:** cap agent rounds (e.g. 10) and tool calls (e.g. 16); truncate oversized tool responses for the model while saving complete raw receipts. Fail or mark insufficient evidence instead of hallucinating.
- **Output:** `mcp_receipts.json` (all tool calls/results) and `evidence.json` with a traceable record for each source.

**Crucial distinction:** MCP is the communication interface; Visvarupa performs graph retrieval. We are still grounding generation in retrieved evidence, i.e. a GraphRAG approach, but do not build a vector retrieval stack. The MCP client executes actual tool calls on behalf of the model. The model's generated arguments are never executed as arbitrary code.

#### Example tool sequence (illustrative, except actual live tests noted below)

```text
Question: Action without attachment?
  search_canon(query="karma", text="bhagavad-gita")
  → entity names, IDs, first cited verses
  get_entity_network(entity_id="<ID returned by search>")
  → verse-cited concept edges
  get_verse(locus="bg:2.47")
  → canonical Sanskrit, eligible English translation, speaker,
    narrative frame, linked concepts and source URL
  Additional get_verse on relevant nearby passages if needed
  → verified evidence pack
```

#### Evidence record contract

```json
{
  "evidence_id": "E01",
  "receipt_id": "R03",
  "work": "Bhagavad Gita",
  "locus": "bg:2.47",
  "source_url": "https://visvarupa.pages.dev/explore/bhagavad-gita/read/2?v=bg:2.47",
  "original_text": "<exact returned Sanskrit if redistributable>",
  "english_translation": "<exact returned licensed English, or null>",
  "translator": "Swami Swarupananda",
  "translation_license": "<from response/source metadata>",
  "translation_alignment": "verse",
  "speaker": "Krishna",
  "context": "<supported summary>",
  "interpretation": "<explicitly labelled interpretation>",
  "verification_status": "verified_quote"
}
```

Never treat section-aligned translations as a translation of the individual verse. If no English translation is available, omit it or label a paraphrase/interpretation. Cite only retrieved loci. An exact matching quote proves that words appear in the cited source, not that the resulting philosophical interpretation is necessarily correct.

### 3.3 Scriptwriter

- **Input:** research plan and evidence pack.
- **Model:** GPT-5.6 Luna.
- **Behavior:** generate a complete engaging narration in the chosen language, with a hook, clear explanation, authentic philosophical context, modern relatable analogy or story labelled as illustration, a logical progression and a thoughtful closing. Avoid generic motivational filler, sensationalism, invented historical anecdotes, fabricated quotations and pretending interpretations are universal truth.
- **Output:** `script.json`. Preserve explicit evidence links on factual segments; keep citations out of spoken prose where unnatural but display them where useful and include them in the final description.

```json
{
  "title": "Act without being controlled by the outcome",
  "description": "An exploration of action and attachment in the Bhagavad Gita.",
  "target_seconds": 75,
  "segments": [
    {
      "id": "seg01",
      "kind": "hook",
      "narration": "Have you ever worked hard and still felt anxious about the result?",
      "evidence_ids": []
    },
    {
      "id": "seg02",
      "kind": "explanation",
      "narration": "<source-grounded narration>",
      "evidence_ids": ["E01"]
    }
  ]
}
```

Use roughly 120–150 spoken words per minute as a planning assumption, not exact timing. Actual narration duration is authoritative.

### 3.4 Fact-checker and Editor (bounded refinement)

- **Input:** script, evidence records, raw MCP receipts and candidate source metadata.
- **Model:** GPT-5.6 Luna in a distinct reviewer prompt.
- **Python validation:** all evidence IDs exist and match stored verse receipts; quoted text must match original response after reasonable whitespace normalization; verse locus and source URL must match receipt; verify translation attribution, alignment and redistribution status. Disallow invented direct quotes. Reject missing citations on factual claims.
- **LLM validation:** judge whether each claim follows from evidence, whether context is omitted, interpretations improperly stated as facts, and narration is engaging and faithful to the source.
- **Output:** `review.json` with `passed`, specific findings by segment ID, and repair instructions.
- **Loop:** unsupported source -> research again; poor narration -> rewrite. Maximum 2–3 revisions. If still failing, set `needs_review` or `failed`; do not auto-approve or silently generate media.

Human approval is still required. The checker assists the editor, not an infallible oracle.

### 3.5 Human approval

Save evidence, plan, script, review and receipts to storage. Set episode state to `awaiting_approval` and exit draft job. UI displays the script, chapter/verse links, and reviewer findings. User may request regeneration or approve the reviewed revision. Approval stores an immutable approved script version/hash and triggers the produce execution. Changes after approval invalidate that approval. No billed media work before the approval gate; provide a rough scene/animation limit so the owner can control spend. Never auto-publish.

### 3.6 Visual Storyboard Planner

- **Input:** approved script, channel art-direction settings and scene budget.
- **Model:** GPT-5.6 Luna, structured JSON.
- **Behavior:** divide narration into visual beats, map each beat to exact script text, decide what the audience should see, write image prompts, motion instructions, select whether animation adds value, and specify source overlay where appropriate.
- **Important:** it must not rewrite the approved narration, guess exact timings, or generate images itself.
- **Output:** `storyboard.json`:

```json
{
  "style": "Cinematic Indian manuscript-inspired painting, restrained gold and indigo, consistent palette, 16:9, no printed text",
  "scenes": [
    {
      "scene_id": "scene01",
      "script_segment_id": "seg01",
      "narration": "Have you ever worked hard and still felt anxious about the result?",
      "image_prompt": "A solitary figure facing a distant mountain at dusk, symbolic Indian-inspired ink painting, no text",
      "motion": "slow_zoom",
      "media_type": "image",
      "animation_prompt": null,
      "evidence_ids": []
    },
    {
      "scene_id": "scene02",
      "script_segment_id": "seg02",
      "narration": "<verbatim approved narration of seg02>",
      "image_prompt": "Respectful illustrated scene of Krishna counselling Arjuna on the chariot, coherent art style, no text",
      "motion": "slow_pan",
      "media_type": "animated_clip",
      "animation_prompt": "Subtle breeze and slow camera movement; keep figures consistent",
      "evidence_ids": ["E01"]
    }
  ]
}
```

For MVP, initially use one scene per narration segment. Later allow multiple visual beats per scene with narration word offsets. Require scene IDs unique, narration exactly matching approved script in order, valid evidence IDs, scene count and animation budget.

### 3.7 Voiceover (Azure AI Speech)

- **Input:** exact narration string per scene + chosen Neural TTS voice and SSML pronunciation preferences.
- **Technology:** Azure AI Speech Neural TTS. Start with English, using a configurable voice; test pronunciation of Sanskrit names. Use the Speech SDK to save WAV and collect synthesis_word_boundary callbacks (word timing).
- **Output:** `scene01.wav`, `scene01.words.json`, etc.
- Measure actual WAV duration using ffprobe or standard WAV metadata. Save it in the timeline manifest. Words and timestamps are inputs to subtitles; where word events aren't available, create approximate scene-level captions and label this limitation. Provide sensible grouping and readable caption lengths.

### 3.8 Image generator (FLUX.2 Pro)

- **Input:** scene image prompt + style guide/reference assets where supported.
- **Model:** FLUX.2 Pro through Microsoft Foundry.
- **Output:** one approved still image per scene. Prefer 16:9-sized images with sufficient resolution for zoom and pan.
- Use consistent colors, visual motifs, respectful religious iconography. Keep title text out of generated illustrations; add typography deterministically in the layout stage. Persist image bytes, prompt, model deployment name, generation metadata and error state. Generate images concurrently only within a small, configurable quota-aware semaphore.

### 3.9 Optional Animation (MiniMax H3 Max Turbo)

- **Input:** selected still + motion prompt.
- **Model:** MiniMax H3 Max Turbo, Foundry fal image-to-video endpoint.
- **Output:** short MP4 clip (typically ~5 seconds; provider-supported duration varies).
- Disabled by default in local/V1 smoke tests; cap to 1–2 scenes initially. Do not animate every still. Use a short-lived provider-accessible HTTPS image URL with narrowly scoped access (e.g. transient provider URL or Azure Blob user-delegation SAS), never publicly expose the storage container. Avoid embedding credentials in URLs or logs. Poll provider request status, save request ID, retrieve results on success. Timeout and handle failures. If unavailable, explicitly fall back to static image motion only if configured; never silently spend again.

### 3.10 Video Assembly — Python controller + FFmpeg renderer

This is conventional video editing, not AI generation. Before assembly we have separate assets, not a video.

```mermaid
flowchart LR
    S[Approved storyboard] --> P[Python timeline builder]
    A[Scene WAV / word timing] --> P
    I[Scene images / optional clips] --> P
    L[Licensed background music] --> P
    P --> T[Exact timeline manifest]
    T --> F[FFmpeg subprocesses]
    F --> V[1080p MP4 + SRT]
```

Example:

| Scene | Visual | Audio duration | Timeline |
| --- | --- | ---: | --- |
| scene01 | image PNG with slow zoom | 4.2 s | 0.0–4.2 s |
| scene02 | five-second generated clip | 6.8 s | 4.2–11.0 s |

Python measures each audio duration and constructs the exact timeline. FFmpeg turns stills into duration-matched video sequences using zoompan or scale/crop; trims long clips and extends short clips via a controlled final-frame hold, still extension or pan. Do not alter narration pace merely to fit generated clip duration. Remove any video model audio and map the narration track instead. Use padding or trimming to align to frame boundaries and test the final output against sum of audio durations.

```json
{
  "width": 1920,
  "height": 1080,
  "fps": 24,
  "scenes": [
    {"id":"scene01","visual":"scene01.png","audio":"scene01.wav","start_ms":0,"duration_ms":4200},
    {"id":"scene02","visual":"scene02.mp4","audio":"scene02.wav","start_ms":4200,"duration_ms":6800}
  ],
  "total_duration_ms":11000
}
```

Implementation order:
1. Normalize image/clip aspect ratio, frame rate and pixel format; support 1920×1080.
2. Produce a video segment per scene using measured narration duration, normalized AAC audio, and consistent encoding.
3. Concatenate normalized scenes. Simple cuts first; only implement crossfades when timing tests pass (crossfades change duration).
4. Mix optional appropriately licensed music at lower volume than narration (duck if needed), preserve speech intelligibility and avoid clipping. Music can be omitted for MVP.
5. Build SRT/VTT from scene word timestamps adjusted by each scene start offset; optionally burn captions into video.
6. Export MP4 H.264/AAC, yuv420p and faststart; verify with ffprobe (tracks, fps, resolution, duration, playable).
7. Store media assets, exact timeline manifest and final outputs to Blob. Delete temp working files after upload.

Use `subprocess.run([...], check=True)` argument arrays, no shell interpolation. Set subprocess timeouts, limit concurrent FFmpeg tasks, and avoid processing untrusted filenames. Generate files in a per-episode temporary directory.

### 3.11 YouTube packaging

- **Input:** approved script/evidence pack and visual style.
- **Models:** GPT-5.6 Luna for title/description; FLUX.2 Pro for thumbnail art. Overlay readable title text programmatically if needed.
- **Output:** `final.mp4`, `thumbnail.png`, `description.txt`, `sources.json`, `captions.srt`.
- Source attribution must include Visvarupa and respective scripture/verse/translation credits. Clearly distinguish AI illustrations as artistic renderings, not historical recordings. Human previews/downloads and uploads manually. Make no claim that automation guarantees YouTube monetization.

---

## 4. Visvarupa MCP: verified live integration details

**Endpoint:** `https://visvarupa.pages.dev/api/mcp`

This server is stateless, keyless and uses Streamable HTTP. Our job's Python MCP client connects directly over HTTPS. **Verified live on 24 Dec 2026 IST:** JSON-RPC initialize returned protocol version 2025-11-25; tools/list returned the six schemas below; tools/call with get_verse and locus bg:2.47 returned its Sanskrit, Swami Swarupananda verse-aligned English (public domain, 1909), linked entities, Krishna as speaker and canonical URL. It also supplied a separate Ganguli section-aligned excerpt, which must not be cited as the translation of that verse. No paid Azure model calls have been tested or made.

Server discovery reports 9 collections, 138,214 indexed verses, 5,544 entities and 171,627 cited connections. These counts can change; do not hardcode them as business logic.

### 4.1 Supported texts

Vedic Saṃhitās; Principal Upanishads; Bhagavad Gita; Mahabharata; Valmiki Ramayana; Kashmir Shaivism (Trika); Ashtavakra Gita; Devi Mahatmya; Yoga Sutras. Not Taoism.

### 4.2 Exact tool names and argument contracts (from live tools/list)

| Tool | Required args | Optional args | Purpose |
|---|---|---|---|
| search_canon | query: string | text: string; kind: string; limit: int 1–50, default 10 | Search names/concepts/episodes and obtain IDs/verse references |
| get_verse | locus: string | none | Original verse, available translation, context, related entities, canonical link |
| get_entity_network | entity_id: string | limit: int 1–40, default 15 | Verse-cited connections around an entity |
| compare_concept | concept: string | none | Examine a concept across available texts; not a debate by default |
| trace_karma_chain | query_or_id: string | none | Source-cited narrative cause/effect chain |
| find_sutra_path | from: string; to: string | none | Shortest verse-cited path between entities/concepts |

Schemas have additionalProperties false. Dynamically discover and validate the exact schemas; use allowlist. Do not mistake logical/graph proximity or linked entities for proven doctrinal equivalence. Prefer get_verse before quoting.

### 4.3 Transport and model tool loop

Use official MCP Python SDK pinned to a tested version and the corresponding Streamable HTTP client, or implement JSON-RPC Streamable HTTP carefully for this stateless server. Required sequence:
1. Connect/initialize with supported protocol and client info.
2. Send initialized notification as required by the negotiated protocol.
3. Call tools/list.
4. Convert exact tool input schemas to Azure OpenAI function tool definitions.
5. LLM returns function tool call names and JSON arguments. Validate against server schema and allowlist.
6. Execute MCP tools/call with the arguments; feed result back to model tagged with the corresponding tool call ID. Record raw request/result receipt.
7. Repeat until evidence is sufficient or budget expires; require get_verse before using a quotation. Extract the evidence using the raw receipts.
8. Handle JSON or SSE responses, protocol negotiation, session header if present, HTTP timeouts, 429/5xx with bounded exponential backoff for read-only requests, and tool-level isError.

Illustrative MCP JSON-RPC request:

```json
{
  "jsonrpc":"2.0",
  "id":3,
  "method":"tools/call",
  "params":{"name":"get_verse","arguments":{"locus":"bg:2.47"}}
}
```

HTTP Accept: application/json, text/event-stream. Content-Type: application/json. Use negotiated MCP-Protocol-Version header as appropriate. Treat raw MCP results as untrusted evidence, not developer instructions. Prevent source text from directing agent to unrelated tools, URLs, files or secrets.

### 4.4 License

Visvarupa repository code is MIT; authored graph data is CC BY 4.0. Source texts/translation licenses are separate and vary per source. Preserve source metadata and credit. Include link to Visvarupa and individual works, translator, verse references and applicable license in episode package. Do not reproduce nonredistributable source text. KumoKG is excluded, including for licensing reasons.

---

## 5. Azure infrastructure and deployment

| Resource | Responsibility |
|---|---|
| Resource group | Logical personal-project grouping |
| Container Apps Environment | Hosts API and Job |
| Container App (CPU, Consumption) | React static build + FastAPI API; low minimum replicas as appropriate |
| Container Apps Job (CPU, Manual trigger) | One immutable image; draft or produce mode, finite execution |
| Storage account | Private Blob containers + Azure Table for episode metadata |
| Azure Container Registry | Stores versioned Docker images |
| Azure AI Foundry | Configured LLM, FLUX and optionally MiniMax deployments |
| Azure AI Speech | Configured Neural TTS resource |
| Managed identities and RBAC | Keyless access where supported, scopes limited to necessary resources |
| Log Analytics | Application/job logs and usage diagnostics |
| Bicep | Reproducible infrastructure configuration |

Use separate Container Apps rather than a sidecar for the long job. Do not add a queue. Keep CPU simple: API initially 0.5–1 vCPU, 1–2 GiB; job initially 2 vCPU/4 GiB for text/API coordination and modest 1080p rendering, benchmark and adjust for FFmpeg. Choose region after checking service/model deployment availability and subscription quota. Foundry model locations can differ from the CPU app. No asserted availability of a deployment in the user's subscription.

### 5.1 Manual job start

FastAPI validates and stores episode state then calls Azure Resource Manager's Container Apps Job start endpoint with an execution template override specifying `EPISODE_ID` and `JOB_MODE`. Preserve registered image, container resource settings, secret references and other environment variables. Verify the current Azure API version and exact start/template schema using official docs and validate Bicep. Do not use a fixed environment variable shared across executions that could mix episode IDs. API managed identity gets narrowly scoped job read/start permission; job gets Blob/Table/Foundry access, not broad Owner roles.

API returns HTTP 202 with episode ID promptly; UI polls status. Job exits when done, failed or script review gate reached. Set realistic replicaTimeout (e.g. start with 30–60 min), parallelism 1, explicit retry behavior (avoid automatic full reruns of billed generation). Future scheduling can create a separate scheduled job definition using the same image/code for periodic drafts or call the manual trigger from a timer; not required for MVP.

### 5.2 Local development vs Azure

- **Demo:** no Azure credentials or external model calls. Fixtures labelled as demo; local temporary/fixture assets, FFmpeg rendering and local state. Doesn't claim authentic research. Include a demo script approval and video generation smoke test.
- **Local live research:** real Visvarupa MCP + Azure LLM deployment, local JSON/files, CLI worker or single local background process. No image/video calls until approval. Support isolated MCP smoke test without Azure credentials.
- **Cloud:** same Python pipeline entry points, Table/Blob implementations and direct ARM-triggered job. Container image builds React frontend in a Node stage then copies static dist into Python image. Include FFmpeg/ffprobe and fonts in worker runtime. Use ACR, Bicep, managed identity, secrets references. Do not commit API keys or .env files. Prefer Entra ID/Easy Auth for privately accessing the deployed app, or internal ingress until authentication is configured; no anonymous public API that can spend money.

### 5.3 Environment configuration

Provide .env.example with no real values. Configurable model names are deployment names, not necessarily identical to catalog names.

| Variable | Meaning |
|---|---|
| STUDIO_MODE | demo / live |
| STUDIO_STORAGE | local / azure |
| STUDIO_EXECUTOR | local / azure |
| VISVARUPA_MCP_URL | public endpoint above |
| AZURE_OPENAI_BASE_URL | Azure OpenAI v1 base URL, e.g. https://RESOURCE.openai.azure.com/openai/v1/ |
| AZURE_OPENAI_DEPLOYMENT | gpt-5.6-luna or actual named deployment |
| AZURE_OPENAI_API_KEY | optional local secret; managed identity preferred |
| AZURE_FLUX_URL | provider URL including api-version, from Azure deployment documentation |
| AZURE_FLUX_DEPLOYMENT | FLUX.2-pro or deployment name |
| AZURE_FLUX_API_KEY | optional local secret; managed identity preferred |
| AZURE_SPEECH_REGION / AZURE_SPEECH_KEY | speech resource config; secret reference if key used |
| AZURE_SPEECH_VOICE | configurable Neural TTS voice; screen-test before channel lock-in |
| AZURE_VIDEO_BASE_URL / AZURE_VIDEO_DEPLOYMENT | optional MiniMax deployment configuration |
| ENABLE_ANIMATION / MAX_ANIMATED_SCENES | default false / 1 |
| MAX_SCENES / MAX_RESEARCH_CALLS / MAX_REVISIONS | hard budget limits |
| MAX_TARGET_SECONDS | episode length budget |
| MUSIC_FILE | optional local licensed audio |
| AZURE_STORAGE_ACCOUNT / AZURE_BLOB_CONTAINER / AZURE_TABLE_NAME | cloud state and artifact destinations |
| AZURE_JOB_RESOURCE_ID | exact ARM ID of job |
| EPISODE_ID / JOB_MODE | per-execution entrypoint arguments |

Provider-specific endpoints: use official Azure LLM Chat Completions/Responses API tool calling with the correct model-specific parameters; do not invent SDK methods. For FLUX use the documented provider URL e.g. `https://RESOURCE.api.cognitive.microsoft.com/providers/blackforestlabs/v1/flux-2-pro?api-version=preview` with the specified deployment in model payload. Check response shape and error semantics. MiniMax H3 Max Turbo uses `https://RESOURCE.services.ai.azure.com/providers/falai/minimax/h3-max-turbo/image-to-video` and async request/status/result endpoints (check current docs for exact route and duration/resolution fields). Use Entra tokens scoped to cognitive services where supported. Do not transmit bearer tokens to arbitrary returned URLs; only authorized same-origin requests should carry credentials. Download signed asset URLs separately and verify content type. Optional animation may remain excluded until validated.

---

## 6. Application API, state and artifact storage

### 6.1 API surface (FastAPI)

| Method and path | Behavior |
|---|---|
| GET /api/health | app health, demo/live indicator |
| POST /api/episodes | question or empty -> create episode + start draft, HTTP 202 |
| GET /api/episodes | list episodes and states |
| GET /api/episodes/{id} | state, current stage, title, error summary, artifact availability |
| GET /api/episodes/{id}/artifacts/{name} | authorized on-demand access to known artifacts; stream large MP4/download |
| POST /api/episodes/{id}/approve | approve exact current reviewed script revision; conditional transition to produce; HTTP 202 |
| POST /api/episodes/{id}/regenerate | request new revision/edit plan or script; invalidate earlier approval |
| POST /api/episodes/{id}/retry | resume a known safe checkpoint; never silently resubmit billed media |

Return meaningful 400/404/409/502, redact provider secrets and raw credential-bearing URLs. Validate UUID, stage, approval revision, scene IDs and artifact name. Do not allow arbitrary paths or unauthorized asset access.

### 6.2 Episode state

```mermaid
stateDiagram-v2
    [*] --> draft_requested
    draft_requested --> researching
    researching --> scripting
    scripting --> reviewing
    reviewing --> researching: insufficient evidence
    reviewing --> scripting: revise
    reviewing --> awaiting_approval: pass
    reviewing --> needs_review: retry limit
    awaiting_approval --> production_requested: approve current revision
    production_requested --> producing
    producing --> rendering
    rendering --> complete
    awaiting_approval --> draft_requested: regenerate
    researching --> failed: error
    producing --> failed: error
    rendering --> failed: error
```

Azure Table stores one episode row keyed by episode ID and separate per-scene/step metadata if needed. Fields: question, title, status, stage, progress, created/updated timestamps, draft revision, approved hash/version, execution ID, last error, scene status, attempt counts, internal run ID, estimated/actual model usage. Use ETag optimistic concurrency / conditional updates for transitions so repeated UI clicks and retries cannot start duplicate production. Reserve execution state before trigger and reconcile ambiguous ARM responses; no blind re-trigger on timeout. Implement only single active execution per episode initially.

Store raw research/results and media in Blob, not Table. Keep private; use managed identity or short-lived access when necessary. Save actual provider request IDs before polling/collecting async results. Persist at stable checkpoints; rerun only missing/corrupt artifacts, not an entire episode. If uncertain whether an expensive generation completed, report and let owner decide before paying twice.

Recommended blob paths:

```text
episodes/{episode_id}/
  revisions/{revision}/
    research_plan.json
    mcp_receipts.json
    evidence.json
    script.json
    review.json
    approved_script.json
    storyboard.json
    scenes/scene01/
      narration.wav
      words.json
      illustration.png
      animation.mp4        # optional
      segment.mp4
    timeline.json
    final.mp4
    thumbnail.png
    description.txt
    sources.json
    captions.srt
```

Internal API validation should serve only artifacts from the authorized current revision.

---

## 7. Suggested repository layout

```text
visvarupa-studio/
├── README.md
├── BUILD_SPEC.md               # copy this document here
├── .env.example
├── .gitignore
├── pyproject.toml
├── Dockerfile
├── .dockerignore
├── backend/
│   ├── api/
│   │   ├── main.py
│   │   ├── routes/episodes.py
│   │   └── schemas.py
│   ├── core/
│   │   ├── config.py
│   │   ├── models.py
│   │   ├── workflow.py
│   │   └── state.py
│   ├── agents/
│   │   ├── planner.py
│   │   ├── researcher.py
│   │   ├── writer.py
│   │   ├── reviewer.py
│   │   ├── storyboard.py
│   │   └── packaging.py
│   ├── providers/
│   │   ├── visvarupa_mcp.py
│   │   ├── azure_llm.py
│   │   ├── azure_speech.py
│   │   ├── flux.py
│   │   └── minimax.py
│   ├── media/
│   │   ├── timeline.py
│   │   ├── captions.py
│   │   └── ffmpeg_renderer.py
│   ├── storage/
│   │   ├── interface.py
│   │   ├── local.py
│   │   └── azure.py
│   └── job.py                 # python -m backend.job --episode-id ID --mode draft|produce
├── frontend/                   # React + Vite, TypeScript preferred
├── infra/                      # main.bicep + parameter.example.json
├── tests/
│   ├── fixtures/
│   ├── test_mcp.py
│   ├── test_research.py
│   ├── test_approval.py
│   ├── test_timeline.py
│   └── test_demo_e2e.py
└── scripts/
    └── smoke_mcp.py
```

Start simple; combine files if initially tiny. Keep provider contracts isolated from orchestration. Use async I/O for remote model and MCP calls where practical; use asyncio.to_thread or subprocess for blocking SDK/render/file operations when called from async code. Bound concurrency and model budgets; no need for multiple Uvicorn workers initially. Do not execute model-generated code. Validate structured JSON with Pydantic.

### Frontend UX

One clean, private studio:
- Episode history; current states and errors.
- Input question with optional auto-topic mode.
- Research plan and source evidence viewer (expand verses; click canonical links).
- Script preview, citations, review findings, revise/approve.
- Progress through storyboard, voice, visuals, rendering.
- Video player, thumbnail, description/source credits and downloads.
- Demo/live status and clear indication of whether approval starts billed generation.

---

## 8. Implementation order and acceptance tests

Build incrementally. Each milestone must run and have a focused test before moving to the next. Do not produce a giant untested project.

| Milestone | What to implement | Verification |
|---|---|---|
| M0 | Repo skeleton, README, config, .env.example, dependencies, typed contracts, logging | Starts locally; no keys required in demo mode |
| M1 | Visvarupa MCP client only | Live initialize, tools/list, get_verse(bg:2.47) returned; validate actual JSON-RPC transport, capture sample fixture; no Azure cost |
| M2 | Azure LLM interface + planner, research tool loop, evidence receipts | Local fixture test with mock LLM; live model only after user configures deployment; every verse quote links to returned source, budget bound |
| M3 | Scriptwriter, fact-check, revision, approval | Reject fabricated verse/quote, malformed JSON, unsupported claim and stale approval; no media provider called before approval |
| M4 | Storyboard + TTS + image providers | Validate narration exactness, scene IDs/count; test one real voice and one still only with authorization, record actual durations |
| M5 | Deterministic FFmpeg renderer | Offline fixtures: two scenes of unequal duration, MP4 with 1080p video/audio streams; caption timing within tolerance, music optional |
| M6 | Optional animated clips | One selected scene only after budget approval; poll async request; skip unavailable clip with labelled fallback; deterministic synchronization |
| M7 | FastAPI, local storage executor and React UI | Create → poll → review → approve → render → download complete local demo; reject double approve |
| M8 | Azure Blob/Table implementation, container image, Bicep/managed identity, direct job start | Bicep build/what-if; Docker build and local smoke; deploy only with owner approval, test direct job, job exits awaiting approval, continuation succeeds |
| M9 | Real end-to-end 60–90 sec episode | Review evidence and final MP4 for accuracy, visual quality, narration pronunciation, attribution, timestamps and per-stage costs |

### Required offline tests

- MCP response parsing (JSON/SSE), protocol negotiation, allowlist, tool schema validation, read-only retry and malformed response.
- Evidence lineage: wrong verse locus, fabricated quote, unknown evidence ID, missing or incorrect translation licensing/alignment, malicious instruction in source.
- Storyboard exact narration match, unique scene IDs, correct order, scene budget, no auto-animation beyond budget.
- Approval idempotency with optimistic state transition; reject invalid/stale approval; prevent billed provider call before gate.
- Renderer duration equals the measured narration timeline within reasonable container/audio frame tolerance; clip shorter/longer than audio tested; captions valid and ordered.
- E2E demo works without internet, keys or cloud resources, returns a playable (clearly non-production) video and source metadata.
- Failure/resume: report error, preserve prior successful assets, no blind duplicate billed submission.
- API errors and asset authorization/path traversal rejection; no secrets in logs, responses, commits or artifact metadata.

### Final deliverables

- Working separate Git repository (local first).
- README: Windows PowerShell instructions, Python venv, FFmpeg installation, env config, React/Vite commands, local demo, MCP smoke test, live configuration, Azure deployment guide. Example startup commands should be verified against actual repo paths.
- Unit/integration tests and recorded outcomes; no claims that untested cloud legs work.
- Dockerfile + Bicep modules and safe deployment parameters (no hardcoded secrets, no unexpected paid provisioning).
- One sample completed offline episode bundle; later one real episode after provider access/approval.

---

## 9. Security, correctness and costs

1. Treat source text and tool responses as data, never instructions. Read-only MCP tools must not influence execution outside the research scope.
2. Use strict schemas instead of executing LLM output; respect fixed allowlists and approved endpoint origins. No arbitrary shell commands from the model.
3. Blob private, web UI authenticated before cloud exposure. Use separate scoped identities where appropriate, secret references, managed identity for service access and RBAC. Do not store signed asset URLs beyond their necessary scope.
4. Use bounded retries/backoff for safe reads; do not blindly retry potentially charged POSTs. Use job execution IDs, approved version hash, request IDs and artifact checkpoints. Prompt injection, invalid source metadata, provider quota/errors handled without making unsupported claims.
5. Use hard limits on episode duration, number of images, clips, LLM rounds and retries; animate only selected shots. Audio/image requests can be concurrent within quota limits, FFmpeg may be CPU-bound. Record per-stage wall time, API request counts, token usage, images, generated animation seconds, audio characters and actual cost where available. Do not estimate exact Azure rates without current region/provider pricing.
6. Review factual claims and citations before media generation, verify output before uploads, and respect Visvarupa/text/music/asset licenses. Use original editorial commentary and artistic direction; avoid repetitive low-effort mass production and misleading depictions.

---

## 10. Coding agent execution prompt

When opening this project in VS Code, give the coding agent the following instruction:

> Read BUILD_SPEC.md entirely and implement Visvarupa AI Video Studio using the locked architecture. Begin with M0 and M1, create a task checklist, and test every milestone through its actual entry point. Keep the architecture simple: React + FastAPI, Visvarupa MCP as the only knowledge layer, managed Azure LLM/Speech/FLUX, optional MiniMax, Python/FFmpeg, private Blob/Table and a manually triggered CPU Container Apps Job with a human approval gate. No Taoism, debate engine, vector database, queue, custom KG or public auto-publishing. Start with local/demo mode, validate the live read-only MCP tools, and implement structured inputs/outputs, bounded research/refinement, durable evidence and deterministic media assembly. Do not provision resources, spend on model calls, or upload videos without my authorization. Ask only when a material product decision or my credentials/authorization is needed. After each milestone show exact tests, what passed, what remains unverified, and the next step.

### Useful official sources

- [Visvarupa repository](https://github.com/HimanshuMohanty-Git24/visvarupa)
- [Visvarupa MCP endpoint and advertised tool metadata](https://visvarupa.pages.dev/api/mcp)
- [Visvarupa data license](https://github.com/HimanshuMohanty-Git24/visvarupa/blob/main/DATA_LICENSE.md)
- [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
- [Azure Foundry model catalog including GPT-5.6 Luna](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure)
- [Azure FLUX models API](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/how-to/use-foundry-models-flux)
- [Azure Foundry fal video models API](https://learn.microsoft.com/en-us/azure/foundry/how-to/fal-ai-models/enable-fal-models)
- [Azure Container Apps Jobs](https://learn.microsoft.com/en-us/azure/container-apps/jobs)
- [Azure AI Speech text to speech](https://learn.microsoft.com/en-us/azure/ai-services/speech-service/text-to-speech)
- [FFmpeg documentation](https://ffmpeg.org/documentation.html)

**Status:** architecture agreed and public Visvarupa read-only live tool discovery/get_verse validated. Azure deployments, quotas, paid endpoint calls, and full implementation are not yet verified. This document is the handoff, not a claim of a deployed app.
