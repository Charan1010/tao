# Tao V3: Final registry-driven research architecture

**Scope:** M2 researcher, from the planner's questions to the evidence package for M3. V3 refers to this design revision, not a released software version. This is the agreed design after reviewing the Katha and Gita failures. The latest targeted fixes still need an integrated rerun.

## 1. Why we changed the architecture

Initially, we were giving all the tools to the LLM and asking it to choose the tools and their parameters. Search canon was extremely inefficient for many of our free-text queries. Changing keywords or hardcoding Shreyas as a fallback was not the actual fix.

We created our own local entity-disambiguation tool using Vishwaroopa's index. Now we first find the actual entity IDs and references. We use the outputs of that tool as the parameters for downstream calls.

We then introduced a trusted registry so we could stop the model from inventing parameters. The important change is that this registry grows after every successful tool call, not just the initial lookup. The next layer of tools depends on what we actually discovered.

**Python decides which calls are allowed. The LLM decides which allowed calls are useful.**

## 2. Final registry-driven research flow

```text
User question
     ↓
Planner → angle + ordered research questions
     ↓
Next research question
     ↓
Reuse relevant verified evidence already collected
     ↓
Is there a genuine discovery gap?
  NO  → synthesize / assess existing evidence
  YES → lookup_entities (default first discovery)
                ↓
        Resolve matching entities
                ↓
┌─────────────────────────────────┐
│ TRUSTED REGISTRY (entire episode)│
│ Exact IDs, types, loci, receipts │
│ Deduplicate; no 24-item cutoff   │
└────────────────┬────────────────┘
                 ↓
      Determine eligible tools
                 ↓
   LLM chooses relevant next path
                 ↓
        See routing map below
                 ↓
        Python pre-call checks
   valid type + trusted provenance
      + no duplicate + budget
                 ↓
       Execute eligible tool
                 ↓
      Successful tool response
          ├─ New IDs / loci
          │     → update registry
          └─ Verified verse text
                → evidence store
                 ↓
     Enough evidence for the story?
      NO → back to eligible tools
      YES → grounded RQ findings
                 ↓
       Next RQ if still needed
                 ↓
     Final evidence-package judgment
                 ↓
    Save evidence + cited findings
        + gaps + audit history
                 ↓
         M3 scriptwriter
```

## Tool routing within the loop

```text
Registry holds...
│
├─ Entity / concept ID
│   → get_entity_network (up to 5)
│   → connected IDs + cited loci
│
├─ Exact verse locus
│   → get_verse
│   → passage + linked references
│
├─ Valid cross-text hub
│   → compare_concept (if relevant)
│   → appearances + cited loci
│
├─ Two eligible endpoints
│   → find_sutra_path (if relevant)
│   → graph path + cited loci
│
├─ Karma-chain ID
│   → trace_karma_chain (if relevant)
│   → chain steps + cited loci
│
└─ Discovery gap, no useful route
    → search_canon (one focused word)
    → discovered IDs, hubs, chains,
      endpoints and exact loci

ALL successful outputs
          ↓
Extract every valid reference
          ↓
Deduplicate → trusted registry
          ↓
Re-evaluate eligible tools
```

## 3. What happens inside the loop?

### Before the first discovery call

The planner gives us the angle and the list of research questions. The researcher receives the current question, the episode's angle, compact Vishwaroopa context and tool descriptions. First check the evidence from earlier questions. If a genuine gap remains, perform local entity lookup; do not start by blindly searching the canon again.

### Populate the registry

The registry is a Python data structure, shared across all research questions for the current episode. At the start it is empty unless trusted inputs have already been supplied or discovered. Each successful result can add more references.

| Registry entry | What it represents | Example |
|---|---|---|
| Entity ID | An actual graph node, including figures, places, concepts or events | `upan:concept/shreyas` |
| Concept / hub | A discovered concept and, where available, a genuine cross-text comparison hub | `canon:concept/dharma` |
| Verse locus | Exact address of an individual verse | `up:katha.1.2.1`, `bg:2.47` |
| Text anchor | A text or broader section reference; not automatically a verse | `up:katha.1.2` |
| Karma-chain ID | A discovered chain reference | `mbh:chain-144` |
| Endpoint pair | Two discovered references eligible for graph-path traversal | Shreyas and Preyas concept IDs |

For each reference, retain its exact value, type, originating tool and receipt, and any useful label or metadata. Concepts remain valid entities for network traversal. A concept with no hub is not automatically a valid comparison input.

Do not use another LLM to populate the registry. Python parses the structured fields and any legitimately returned reference fields. Store every distinct valid reference, even if only a small ranked selection is shown to the model. Remove the old 24-candidate cutoff. Do not register failed outputs, guessed IDs or echoed request parameters.

### Determine the next eligible tool

The registry makes the following calls possible. They are **options, not mandatory parallel calls**.

| Tool | When we can call it | What it can discover / return |
|---|---|---|
| `lookup_entities` (local) | Default discovery when information is missing. Generate focused queries from the research question and index context. | Resolved IDs, types, aliases, first loci and hub fields |
| `get_entity_network` | Exact discovered entity or concept ID accepted by the network tool. Initial expansion up to five connections. | Connected entities, relationships, exact cited loci and hubs |
| `get_verse` | Exact valid discovered verse locus which has not already been fetched | Actual passage/translation, attribution, source, linked references, parallels and chain references |
| `compare_concept` | Relevant discovered cross-text hub; meaningful comparison needed | Appearances, bridges, relationships and cited loci |
| `trace_karma_chain` | Relevant discovered chain ID or supported focused keyword query; tracing events/causes is useful | Chain steps, connected references and exact loci |
| `find_sutra_path` | Two discovered endpoints of types the tool accepts; the relationship is relevant | Intermediate entities, graph relationships and cited loci |
| `search_canon` | Only if a genuine discovery gap remains. Use one focused word as the fallback, rather than repeating ineffective free-text queries. | Entity IDs, hub IDs, exact loci, chain IDs and other discovery leads |

All seven tool outputs are parsed for eligible references. For example, a comparison can uncover additional exact loci, which unlock get verse, and a verse can uncover a chain ID, which unlocks trace karma chain. This creates multiple possible routes while keeping the starting point and the validation rules reliable.

### Before execution: check the call

Python checks:

1. Is the argument structurally valid for this tool?
2. Was the exact identifier actually discovered earlier, and is its type compatible?
3. Have we already executed this call or fetched this verse?
4. Do we still have enough discovery budget without using the protected finalization reserve?

Free-text discovery queries are the exception to ID membership checks; the model may generate those dynamically, subject to the tool's query constraints. An invented chain ID must not masquerade as a keyword query.

If a verse address is unknown, do not fetch it or keep asking for it. Redirect the model towards an eligible network expansion or discovery route. If the same tool call was executed earlier, reuse the actual existing evidence. If the request asks for more than five initial network connections, cap the breadth rather than refusing a valid entity.

### After execution: update and continue

- Successful result: extract all valid new references, deduplicate and add them to the registry. If the result is a verified passage, store the actual text and receipt as evidence.
- Empty or failed result: record the reason, but do not treat it as new progress.
- Repeated cached requests: return existing evidence without another MCP call. Do not let identical requests loop indefinitely.
- At most two consecutive no-progress turns: stop ordinary tool selection and assess the accumulated evidence with tools disabled. Only reopen discovery for a material unresolved gap if budget permits.
- Recalculate tool eligibility from the updated registry and pass the model a compact view of the relevant candidates, not the entire archive each turn.

## 4. Concrete example: why the registry matters

### Bhagavad Gita: act without attachment to results

The merged run discovered `gita:concept/nishkama-karma` via lookup but wrongly rejected network expansion, because the ID was registered as a concept and the network guard only accepted ordinary entity IDs.

A direct five-connection call subsequently returned Gita 2.47, 2.43 and 12.11 among its citations. The intended corrected flow is:

```text
lookup_entities("niṣkāma karma", corpus="gita")
                ↓
Trusted concept: gita:concept/nishkama-karma
                ↓
get_entity_network(trusted ID, limit=5)
                ↓
Register exact cited loci: 2.47, 2.43, 12.11
                ↓
Select relevant, not-yet-retrieved loci
                ↓
get_verse → verified passages
                ↓
Grounded explanation of the research question
```

The point is not to hardcode 2.47: the network result discovered it. The direct tool call confirmed this path exists. We still need to verify the corrected flow in an end-to-end paid run.

### Katha Upanishad: Shreyas and Preyas

The same category bug rejected `upan:concept/shreyas`. A direct five-connection expansion returned Katha 1.2.1, 1.2.2 and Isha 2 among its citations. The researcher can select the relevant exact verses and avoid fetching any that were already retrieved. A broad Katha 1.2 section address still fails the individual-verse contract; loosening that guard would not solve the problem.

### Comparison and karma chains

A live Dharma comparison showed that the old 24-candidate cap discarded all the cited verse loci. The new design retains every distinct legitimate locus in the registry, even when only selected references are visible to the model. Capture the actual hub field from lookup and chain references from successful tools so these paths are eligible when the question requires them. Do not call comparison or chain tools just because they exist.

## 5. Completion, budget and downstream handoff

- The objective is enough grounded material to build a good episode, not to complete tool calls for their own sake.
- Reuse the findings and passage text across RQs. Synthesize each useful question's findings and assess coverage.
- The final evidence-package judgment asks whether the accumulated evidence can answer the original question and support the intended story. A redundant or skipped RQ is not an automatic failure. A missing essential claim is still a genuine gap.
- Proposed episode cap agreed with us: 30 LLM calls and 150,000 total tokens, protect the final three model calls and enough tokens for synthesis/assessment/packaging. Align workflow, provider and researcher enforcement; do not let discovery consume the reserve. Keep the per-RQ live-call guard.
- Track actual LLM calls and tokens, attempted tool calls, live MCP calls, local lookups, cache hits and refusals separately.
- Save verified evidence progressively. On budget exhaustion, finish using what we have and record any unresolved gap. Never drop collected valid evidence.
- Keep the full evidence JSON and tool receipts for audit. Give the scriptwriter a compact set of relevant verified passages, cited grounded findings and claim-to-source links. Researcher interpretations are not scripture quotations.

## 6. The engineering decision in interview terms

| Initial problem | Design decision | Why |
|---|---|---|
| Blind free-text search and hallucinated parameters | Local entity disambiguation first | Starts from actual IDs and improves the chance of successful downstream calls |
| All tools dynamically available | Registry determines tool eligibility | Keeps flexibility while preventing unsupported calls |
| Valid concept rejected by entity guard | Type-aware validation | Reject invented IDs without rejecting real graph entities |
| Hub/locus data lost from successful tools | Full typed extraction and deduplication | Preserve all valid routes; cap model context, not the registry |
| Cached-verse loops | Shared evidence and pre-call/no-progress checks | Reuse already-paid model work and avoid redundant inference |
| Budget expires mid-research | Reserved finalization and progressive persistence | Pass useful results downstream even when exploration must stop |
| Thin evidence or automatic RQ failure | Grounded whole-package assessment | Judge the quality of the story material, not just completion counts |

**What we should say in an interview:** We did not just give the model more tools or increase the token budget. We looked at the actual failed calls, made entity disambiguation the default starting point, and built a registry of real tool outputs. The model still chooses relevant paths, but Python validates the parameters and controls when calls can happen. The registry grows as the model explores, so one successful tool can unlock the next. That is the difference between a fully dynamic agent and a controlled, evidence-driven agent.

Implementation checks: replay the Katha and Gita regressions, exercise each of the seven real output shapes, ensure no valid compatible IDs/loci are dropped, reject invented or section-level verse IDs, test duplicate/no-progress behavior and enforce protected finalization. The actual live tool checks established the discovery routes; integrated retest is still pending.
