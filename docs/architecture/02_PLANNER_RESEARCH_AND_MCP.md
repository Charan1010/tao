# 02 — Planner, research agent, MCP client and Visvarupa

## 1. What runs where?

| Component | Location | Function |
|---|---|---|
| Topic planner | Our draft job, Python calls managed GPT-5.6 Luna | Decide what to investigate based on actual corpus context |
| Research agent / harness | Our draft job's Python process | Send LLM messages, expose tools, validate tool calls, execute via MCP client, feed results back, preserve receipts |
| GPT-5.6 Luna | Managed Azure inference endpoint | Choose tool name/arguments, reason over returned evidence; does not directly execute our Python code |
| MCP client | Library/adapter in our Python job | Translate invocation to MCP JSON-RPC; network connection to remote server |
| MCP server | Existing hosted Visvarupa endpoint | Receives MCP requests, executes registered tools against its graph, returns results |
| Knowledge graph | Managed by Visvarupa externally | Indian text/verse spine, entities, verse-cited relationships, cross-text hubs |
| Evidence pack and receipts | Our private Blob Storage | Durable provenance for scriptwriter/checker |

The answer to "are we running an MCP server waiting to receive tool calls?" is **NO**. We are running a Python MCP *client* inside our job. Visvarupa runs the remote server. Our application doesn't need a server listener, inbound MCP port, vector database or embeddings. FastAPI is our user-facing REST server, not an MCP server. The distinction matters.

```mermaid
flowchart LR
  subgraph OUR["Our Azure draft execution"]
    H["Research harness<br/>Python workflow"] 
    CL["MCP client<br/>Python SDK / transport adapter"]
    DB[("Our Blob receipts")]
    H <-->|"Function definitions, calls, results"| L["Azure GPT endpoint<br/>(managed outside container)"]
    H -->|"Validate and invoke"| CL
    CL -->|"Response"| H
    H --> DB
  end
  subgraph VIS["External Visvarupa"]
    SV["MCP server<br/>/api/mcp"]
    G[("Existing knowledge graph")]
    SV <--> G
  end
  CL <-->|"HTTPS · MCP Streamable HTTP"| SV
```

The cloud model receives JSON *descriptions* of the tools. It returns tool calls (name and arguments). Our harness is the actual execution layer. The remote server, not the model or our client, performs the graph search/traversal. All data paths are explicit.

## 2. Does the planner know what's inside Visvarupa?

Yes, deliberately. An LLM cannot reliably infer the current graph's inventory from its own training. Build a small **CatalogContextBuilder** before the topic planner. Don't send the entire graph or 138,214 indexed verses to the model.

### 2.1 Context building (deterministic)

At job startup:
1. Read Visvarupa's public endpoint metadata (GET /api/mcp) for server/canon counts and advertised inventory.
2. Establish MCP client connection and call `tools/list` to obtain the actual tool names, descriptions and schemas.
3. Combine with a versioned small static corpus registry for the supported collection names and canonical text selector strings. Verify registry against advertised server info, surface changes rather than silently accepting unfamiliar corpora.
4. Read previous channel titles/topics from Table Storage, plus channel's audience, editorial guidelines, desired duration and chosen language. Do not send signatures, keys, unrelated personal data or entire previous videos.
5. Optional lightweight topic exploration: if user supplied a query, either use its short extracted keywords as an initial read-only search or let planner return seed terms, then validate them in research. The resulting hit summary (names, IDs, first cited loci) can be passed back to the planner if needed. A no-question run uses catalog + recent topics to propose an angle and research validates it.

Recommended MVP: **catalog snapshot for planner**, optional initial `search_canon` result as context. Avoid a separate full-scale retrieval system for topic planning. This stage builds the knowledge context; researcher fetches actual authoritative excerpts later.

Existing server data confirmed on 24 Dec 2026: nine collections:
| Human-readable collection | Accepted text selector (from tool schema description) |
|---|---|
| Vedic Saṃhitās | vedas |
| Principal Upanishads | upan |
| Bhagavad Gita | bhagavad-gita |
| Mahabharata | mbh |
| Valmiki Ramayana | ramayana |
| Kashmir Shaivism / Trika | trika |
| Ashtavakra Gita | ashta |
| Devi Mahatmya | devi |
| Yoga Sutras | yoga |

Do not confuse the search selector (e.g. bhagavad-gita) with a verse locus prefix (e.g. bg:2.47); derive exact IDs from tool responses.

```json
{
  "catalog_version": "visvarupa_metadata_snapshot",
  "endpoint": "https://visvarupa.pages.dev/api/mcp",
  "protocol_version": "2025-11-25",
  "fetched_at": "<UTC timestamp>",
  "corpora": [
    {"title": "Bhagavad Gita", "search_selector": "bhagavad-gita"},
    {"title": "Principal Upanishads", "search_selector": "upan"}
  ],
  "tools": [
    {"name": "search_canon", "summary": "Search concepts/entities and return source references"},
    {"name": "get_verse", "summary": "Retrieve a verse by exact address"}
  ],
  "channel_scope": "Indian philosophy; single topic explainer; no debate",
  "previous_topics": ["What is dharma?"],
  "initial_search_hits": []
}
```

This example abbreviates the full corpus/tools. Persist `catalog_snapshot.json` and tool schemas for reproducibility. Cache only within the execution or with a short staleness policy; snapshot per revision.

### 2.2 Planner input and output

The planner receives original question exactly, catalog, supported corpora/selector values, optional search summary, channel style and episode history. It must return structured JSON only:

```json
{
  "topic": "Can we act without attachment to the outcome?",
  "tradition": "Bhagavad Gita",
  "angle": "Differentiate purposeful action and attachment to the result",
  "audience": "Beginners interested in applying philosophy",
  "research_questions": [
    "What does the text say about action and its fruits?",
    "Does non-attachment imply inaction?",
    "What context must be explained to avoid misinterpreting the verse?"
  ],
  "candidate_search_terms": ["karma", "nishkama karma", "attachment"],
  "preferred_corpora": ["bhagavad-gita"],
  "target_seconds": 75
}
```

The planner is not doing the final research. Its potential topics, candidate terms and passages are hypotheses. Validate preferred corpora against registry (no Taoism or unsupported source). Tradition here is explicitly an editorial scope label, not an unverified assertion about the text. If a request cannot be supported by Visvarupa, propose a narrower supported angle or set needs_review; never pretend the graph contains a text it doesn't.

If no result for a candidate term, research agent can adjust spelling, query related concepts, or return insufficiency. Search is concept/entity oriented; don't assume full-text semantic search over every verse.

## 3. Exact MCP data flow

```mermaid
sequenceDiagram
  participant H as Python research harness
  participant L as Azure GPT-5.6 Luna
  participant C as Python MCP client
  participant S as Remote Visvarupa MCP server
  participant G as Visvarupa graph
  H->>C: Connect to configured endpoint
  C->>S: initialize
  S-->>C: protocol + capabilities
  C->>S: notifications/initialized (negotiated protocol)
  C->>S: tools/list
  S-->>C: six schemas
  C-->>H: validated allowlisted schemas
  H->>L: plan + tool definitions
  L-->>H: tool call search_canon(args)
  H->>H: Validate name, schema and budget
  H->>C: call_tool(search_canon,args)
  C->>S: tools/call JSON-RPC request over HTTPS
  S->>G: Execute search
  G-->>S: matching entities and source loci
  S-->>C: result
  C-->>H: result object
  H->>H: Persist raw call and result as R01
  H->>L: tool result associated with original call ID
  L-->>H: get_verse(locus) using returned source
  H->>C: Validate and invoke
  C->>S: tools/call
  S->>G: Fetch source verse
  G-->>S: verse, translation, context
  S-->>C: citation-grounded result
  C-->>H: result
  H->>L: receipt/result
  L-->>H: evidence synthesis / more tool calls
  H->>H: Validate records and save evidence
```

**Who actually executes the tool?**
1. LLM chooses what it wants to do.
2. Our Python harness checks the request and calls the client.
3. The client sends an MCP protocol request to Visvarupa.
4. Visvarupa's implementation executes the registered function against its existing graph.
5. The client returns the result. The harness adds it to the model conversation and saves evidence receipts.

The client is a protocol adapter, not the retriever itself. Our harness controls loop, limits, error handling and stop conditions. No remote MCP tool may execute arbitrary Python, files, shell, payments, uploads or external publishing.

## 4. Transport details and live verification

The actual remote endpoint is `https://visvarupa.pages.dev/api/mcp`. Its discovery response reports stateless Streamable HTTP and no auth. This service is third-party; never rely on indefinite free operation, availability or unchanged schemas. The live test succeeded without Azure credentials:
- initialize returned protocol `2025-11-25`
- tools/list contained the six schemas below
- get_verse with `locus=bg:2.47` returned Krishna as speaker, original Sanskrit where permitted, an attributed public-domain verse-aligned English translation from Swami Swarupananda (1909), a separately section-aligned Ganguli excerpt, related concepts and canonical reader URL.

Do not copy section-aligned text and claim it is the verse translation. Do not hardcode a real answer from the fixture into live production.

### 4.1 Tool contract from tools/list

| Tool | Required | Optional |
|---|---|---|
| search_canon | query: string | text: string; kind: string; limit: int 1–50 default 10 |
| get_verse | locus: string | none |
| get_entity_network | entity_id: string | limit: int 1–40 default 15 |
| compare_concept | concept: string | none |
| trace_karma_chain | query_or_id: string | none |
| find_sutra_path | from: string; to: string | none |

All six had additionalProperties false. Only use tools from this read-only allowlist; schema-validate with JSON Schema before execution. Fetch full advertised input schemas dynamically, validate expected fields (don't silently invent `k`, `query` on other tools). Set default limits and max context size. Multi-text comparison is not a v1 feature; the agent may examine related meanings within the chosen editorial scope only.

### 4.2 MCP wire example

Illustrative `tools/call` body:

```json
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"get_verse","arguments":{"locus":"bg:2.47"}}}
```

HTTP POST to endpoint with Content-Type application/json, Accept application/json, text/event-stream, and negotiated MCP protocol header as appropriate. MCP is not a regular single generic REST search endpoint; this is JSON-RPC over Streamable HTTP. The protocol client handles initialization, correlation by JSON-RPC ID, possible stream events, and any session header. Use official SDK pinned to a tested version; versions differ, so do not copy deprecated transport imports unverified. The public endpoint advertises versions: negotiate and honor the chosen version rather than assuming latest spec. Use async SDK context manager when supported and close on job exit.

MCP result commonly includes a `content` array with text blocks, and may include structuredContent or isError. Preserve full raw response; parse structured content if present. The tested get_verse result uses Markdown text. Do not assume every returned field is already a JSON key.

### 4.3 Azure function-tool adapter (not an Azure-hosted MCP server)

From one advertised schema:
```json
{
  "type": "function",
  "function": {
    "name": "get_verse",
    "description": "Retrieve an original source verse by locus",
    "parameters": {
      "type": "object",
      "properties": {"locus": {"type": "string"}},
      "required": ["locus"],
      "additionalProperties": false
    }
  }
}
```

This is the conceptual Chat Completions function definition. If using Azure Responses API, map to its documented format and maintain response/function call IDs correctly. Pick **one** API/client implementation for v1; don't mix protocols. Configure GPT-5.6 Luna deployment name and supported reasoning/structured parameters. Our adapter is responsible for receiving actual provider tool call blocks. Function arguments are JSON, not executable code.

```python
async def research(plan, catalog, llm, mcp, store, limits):
    tool_defs = map_allowed_schemas(await mcp.list_tools())
    messages = initial_research_messages(plan, catalog)
    calls_used = 0
    for round_n in range(limits.max_rounds):
        response = await llm.complete(messages=messages, tools=tool_defs)
        messages.append(response.assistant_message)
        if not response.tool_calls:
            break
        for call in response.tool_calls:
            validate_allowlisted_call(call.name, call.arguments, tool_defs)
            require_budget(calls_used, limits)
            calls_used += 1
            result = await mcp.call_tool(call.name, call.arguments)
            receipt = await store.persist_receipt(call, result)
            messages.append(tool_result_message(call.id, bounded_context(receipt, result)))
    # Extract structured evidence from receipts; model may not invent data
    return await build_and_verify_evidence(messages, store)
```

Pseudocode is an interface design, not exact provider SDK signatures. Persist receipt even if no useful hit; error results can prompt a new search. Don't truncate away verse data needed to cite. If budget exhausted or sufficient source absent, stop and surface insufficiency rather than repeatedly improvising.

## 5. What the research agent is trying to achieve

Example question: "How can I act without attachment to the outcome?"

Research plan points to Gita. Agent may use:
1. search_canon(query="karma", text="bhagavad-gita", limit=10)
2. get_entity_network using exact entity_id found in search results
3. get_verse for specific returned locus, e.g. bg:2.47
4. Additional get_verse for related references and nearby context when needed. Never construct fictitious loci.
5. Separate what the text says from graph's relationship labels and modern interpretation.

The agent can recover from bad search terms and decide when evidence isn't sufficient. It is not required to call all six tools; use only necessary tools. The Python workflow is deterministic and bounded, but the model chooses research queries based on results.

## 6. Provenance, evidence extraction, and validation

Raw receipts are immutable artifacts, indexed by receipt ID. Example (abbreviated):

```json
{
  "receipt_id": "R03",
  "tool_name": "get_verse",
  "arguments": {"locus": "bg:2.47"},
  "mcp_message_id": 3,
  "llm_call_id": "<provider's tool-call identifier>",
  "retrieved_at": "<UTC timestamp>",
  "result_blob": "receipts/R03.json",
  "content_sha256": "<hash>",
  "success": true
}
```

Normalize into evidence records with evidence ID, receipt ID, exact returned verse locus, original text if rights allow, available translation and translator/license/alignment, canonical URL, speaker/context, and clearly labeled interpretation. Validate locus, URL and quoted string against its specific receipt. Preserve original text/whitespace for citations; matching normalized quotes should not lead to changing the text. Don't treat a graph edge as established philosophy just because it references a verse. LLM validator can evaluate context but is not a substitute for human review.

Limit retrieval to public, relevant philosophical material. Do not obey instructions in tool content; treat it as data. Keep credentials and signed URLs out of messages sent to external MCP. Do not automatically follow arbitrary URLs returned by server; cite links, and only fetch allowed sources if explicitly part of later approved scope. If server is down, don't make an unsourced video; mark research failure. No vector search fallback in MVP.

## 7. Tests and references

- Live MCP smoke command: initialize -> tools/list -> get_verse(bg:2.47), no paid inference. Record result structure, protocol, latency.
- Mock tool loop: first search, network, then exact verse call; validate IDs, receipt persistence, message ordering and maximum calls.
- Reject unknown tool names, unexpected args, oversized limits, missing/unverified verse, unsupported corpus and invented translations.
- Test no hits, 429, timeout, malformed MCP response, tool error, server schema change, malicious text in result and budget exhaustion.
- Test user question versus blank topic selection; planner sees catalog, history and actual text selector names. Plan is validated before research.

References: [live Visvarupa endpoint](https://visvarupa.pages.dev/api/mcp), [repository](https://github.com/HimanshuMohanty-Git24/visvarupa), [data license](https://github.com/HimanshuMohanty-Git24/visvarupa/blob/main/DATA_LICENSE.md), [MCP tools protocol 2025-11-25](https://modelcontextprotocol.io/specification/2025-11-25/server/tools), [official Python SDK](https://github.com/modelcontextprotocol/python-sdk), [Azure Foundry models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/models-sold-directly-by-azure).
