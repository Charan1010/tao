# Tao V4: Final registry-driven research architecture (M2)

**Checkpoint:** 25 December 2026. PR [#15](https://github.com/Charan1010/tao/pull/15), merged commit [f8a0f4c](https://github.com/Charan1010/tao/commit/f8a0f4c6b5eb9832f799fdf01cadcce7347418f0), live integration [run #11](https://github.com/Charan1010/tao/actions/runs/51771934367).

This is the working M2 baseline we decided to freeze before M3 scriptwriting. V4 is a documentation version, not a software release. It supersedes the V3 routing priorities while retaining the registry-driven design. Both latest research queries successfully exercised the core discovery loop. Katha passed; Gita was budget-limited but its verified evidence supports the central question for a short pilot. This is a retrieval milestone, not a claim that every possible query or every philosophical interpretation has been validated.

## 1. The idea

We first do entity disambiguation using our local Vishwaroopa index. Instead of deciding tools and inventing parameters blindly, the model uses the actual IDs and verse loci that the tools return. Python stores those in a typed registry. Every successful tool result can expand the registry and unlock the next layer of calls.

The key improvement over V3 is **the three-tool priority loop**: lookup entities, expand useful entity networks, fetch relevant verses, then repeat the expansion and retrieval. The other four tools still exist but are deferred while eligible core actions remain.

We keep research dynamic in the sense that the LLM chooses the focus and relevant candidates. Python controls what is eligible, validates the arguments and enforces limits. This is not a fixed sequence of hardcoded keywords or verse numbers and not a completely autonomous Python queue executor: the implemented loop asks the LLM to propose calls, constrains those calls, and redirects it when the core path is being skipped.

## 2. End-to-end flow

```text
User question
      |
      v
M1 Planner -> topic, angle, ordered research questions
      |
      v
M2 Researcher (current RQ + angle + graph context)
      |
      +--> Reuse verified passages and grounded prior findings
      |         |
      |         +--> Enough relevant evidence? -> assess existing evidence
      |
      v  if discovery needed
lookup_entities (local index; first discovery tool)
      |
      v
Classify actual result IDs, types and first loci
      |
      v
+-----------------------------------------------+
| TRUSTED REGISTRY                              |
| episode-wide discovered references            |
| + current-question references                 |
| Valid IDs and exact verse loci, deduplicated   |
| Provenance retained in tool/result records    |
+----------------------+------------------------+
                       |
                       v
     Pending core actions calculated in Python
                       |
                       v
     LLM chooses relevant eligible calls
                       |
                       v
         Python validates before execution
                       |
         +-------------+-------------+
         |                           |
         v                           v
  get_entity_network             get_verse
  (max 5 connections)          (exact locus)
         |                           |
         +-------------+-------------+
                       v
  Classify successful results, update registry
  Save verified verse texts and tool receipts
                       |
                       v
         Recalculate pending actions
             |                   |
    Evidence insufficient     Enough evidence
             |                   |
         repeat loop             v
                          Synthesize/assess RQ
                                 |
                          Next RQ if relevant
                                 |
                          Final package judgment
                                 |
                          evidence.json + receipts
                                 |
                          M3 Scriptwriter
```

## 3. Immediate routing rules (after lookup and after expansion)

The same classification applies to both discovery and network expansion. A single lookup may return multiple candidates, and each candidate may include an exact first locus. Direct verse retrieval and graph expansion are complementary paths.

```text
Successful result
      |
      +-- actual expandable entity or concept ID
      |       -> register entity -> get_entity_network
      |
      +-- exact individual verse locus
      |       -> register verse -> get_verse
      |
      +-- both of the above
      |       -> both routes eligible independently
      |
      +-- text/chapter/section anchor only
      |       -> register as context, NOT verse or
      |          ordinary network candidate
      |
      +-- empty/error/no useful actionable candidate
              -> if no pending valid core work remains
                 and evidence is insufficient:
                 different focused lookup
```

| What is available | Next eligible action |
|---|---|
| Relevant unattempted entity IDs only | Network expansion |
| Relevant unattempted exact loci only | Verse retrieval |
| Both types available | Both actions are possible in the same turn or successive turns. Fetch relevant loci directly; expansion discovers further citations. |
| Neither actionable type, discovery still needed | A materially different lookup is allowed. |
| Only failed, completed or invalid candidates remain | Do not block fresh discovery. |
| Enough grounded evidence or reserve reached | Assess and finalize using collected material. |

In particular, this is **not** a mandatory network call followed by a verse call regardless of output. That would fail if lookup returns only a verse or no valid entity.

## 4. How the registry works

The local catalogue reads the published Visvarupa index. Lookup accepts a named entity/concept/alias query, optional corpus and kind filters, and a limit (default 20, range 1–50). It returns ranked matches with ID, label, kind, first locus, aliases, hub and match information. This is discovery, not primary scripture evidence.

Python parses actual structured tool outputs and reference patterns, not an LLM's invented IDs. It registers distinct values by type. The code maintains question and episode registries and combines them when validating calls.

| Bucket | Meaning / example | Eligible use |
|---|---|---|
| entity_id | Valid graph entity including expandable concepts, e.g. `upan:concept/shreyas` | get_entity_network |
| hub_id | Explicit cross-text hub, e.g. `canon:concept/dharma` | compare_concept, when relevant and permitted |
| concept_or_hub | Concept/hub references used by routing and endpoints | Discovery/context |
| karma_chain | Discovered chain ID | trace_karma_chain |
| verse_locus | Exact leaf verse e.g. `up:katha.1.2.1`, `bg:2.47` | get_verse |
| text_anchor | Text/section reference e.g. `up:katha.0` | Context only, not an individual verse to fetch |
| endpoint_pair | Pair of discovered path endpoints | find_sutra_path |

A graph concept is an entity for network expansion. Do not classify it so narrowly that the validator rejects it. An explicit hub field must be retained for a future comparison. Do not apply the old global 24-candidate limit to the trusted registry; display and context limits are separate.

### Preventing hallucinated parameters

Before the tool is sent to MCP, Python checks the schema and tool-specific input contract.

- Network expansion requires an exact previously discovered entity/concept ID in the entity registry; normalize the initial connection limit to at most five.
- Verse retrieval requires an exact previously discovered verse locus or an already retrieved locus. A text anchor, section address, range or verse zero is not a verse. The final code uses an explicit locus classifier with corpus-specific checks; the server remains authoritative about whether the reference exists.
- No format-only acceptance of invented IDs. A real-known-to-the-model verse that has not been discovered in this episode is still not an eligible parameter.
- A failed tool response is not verified evidence. Only successful get_verse receipts can become verified quotations; Python re-derives them from receipts. Graph descriptions and LLM findings are not themselves scripture quotations.

This prevents undiscovered or incompatible identifiers from being passed as though they were verified facts. It does **not** eliminate all potential hallucination: relevance selection and interpretive claims still need assessment, and a syntactically valid discovered address can fail on the remote server.

## 5. Code-level conditions: final correction

The previous priority guard considered a failed verse permanently pending. In the final implementation, the pending sets exclude both successful and attempted references, and verse loci are filtered by the exact-verse classifier. These sets are maintained per research question; the retrieval/result cache is shared across the episode.

Simplified from the actual implementation (not standalone production code):

```python
pending_loci = {
    locus for locus in registry["verse_locus"]
    if is_exact_verse_locus(locus)
    and locus not in fetched_loci
    and locus not in attempted_verse_loci
}
pending_entities = (
    registry["entity_id"]
    - expanded_entities
    - attempted_entity_ids
)

has_core_work = bool(pending_loci or pending_entities)

# First discovery turn: expose lookup only.
# In subsequent turns, the LLM sees the current registry
# and pending actions, and proposes relevant calls.

if proposed_tool == "lookup_entities" and has_core_work:
    refuse_and_redirect_to_core_actions()
elif proposed_tool in DEFERRED_TOOLS and has_core_work:
    refuse_and_redirect_to_core_actions()
else:
    validate_schema_and_trusted_arguments()
    check_duplicate_or_cached_result_and_budget()
    mark_core_attempt()
    result = execute_or_reuse()
    if result.success:
        register_valid_typed_references(result)
        if proposed_tool == "get_verse":
            preserve_verified_passage(result)
    else:
        record_failure(result)

# Loop again; successful results expand the registry,
# attempted failed results no longer block fresh discovery.
```

The live implementation marks core attempts before calling its execution handler. It also tracks locally repeated lookup signatures and empty discovery, normalizes tool signatures for cache reuse, and bounds consecutive no-progress turns at two. When the model proposes a final assessment with an unresolved gap and pending core work, the harness can redirect it to those core candidates. After bounded no-progress it assesses rather than looping forever. This is a guarded LLM decision loop, not an automatic unconditional scheduler of every reference.

### What happens to the other MCP tools?

| Deferred tool | Valid route when a genuine gap requires it |
|---|---|
| search_canon | One focused word; no repeated empty search, no guessed entity ID as query |
| compare_concept | Actual discovered cross-text hub |
| trace_karma_chain | Discovered chain ID or supported focused chain query |
| find_sutra_path | Two previously discovered endpoints |

The three core tools are prioritized in the current milestone. The other four are deferred while pending core work exists, not deleted from the API. Neither final test needed a successful call to any of the four.

## 6. What actually happened in the final live run

### Katha — the good and the pleasant

```text
lookup("Śreyas and Preyas")
    |
    +--> R01 get_verse Katha 1.2.1
    +--> R02 network Preyas (5)
    +--> R03 network Shreyas (5)
           |
           v
       R04 get_verse Katha 1.2.2
       R05 get_verse Katha 1.1.23
       R06 get_verse Katha 1.1.26
       R07 get_verse Katha 1.1.27
           |
       RQ01 findings and assessment
           |
       Later RQs reuse prior receipts
           |
       R08 network attention-capture dilemma (5)
           |
       package judgment -> PASS
```

Five successful verse retrievals, three successful distinct expansions, two passages selected as verified evidence (1.2.1 and 1.2.2), three RQs assessed answered. The contextual earlier passages are in the raw receipts and mentioned in findings. Two network-receipt selections were correctly rejected as quotations. The handoff contains the first RQ's written findings; later RQs have support references but no separate prose. This is enough for a short episode; the contextual receipts can help build a more developed story.

### Bhagavad Gita — action without attachment to results

```text
lookup("Karma Yoga")
    |
    +--> R01 get_verse 3.1
    +--> R02 get_verse 2.43
    +--> R03 get_verse 2.39
    +--> R04 get_verse 1.15
    |
    +--> R05 network niṣkāma karma (5)
               |
               +--> R06 get_verse 2.47
               +--> R07 get_verse 12.11
                         |
                    RQ01 findings
                         |
                    RQ02 reuses evidence,
                    R08 expands karma (5)
                         |
                    RQ02 findings
                         |
                    RQ03 reserve reached
                         |
                    partial budget-limited package
```

Six successful verse retrievals, two distinct network expansions, five selected verified passages (2.47, 2.43, 12.11, 2.39, 3.1), approximately 4,674 characters of RQ01/RQ02 findings. Gita 1.15 was not selected. Gita 3.1 is Arjuna's question, not itself a direct teaching about detachment; use it only as context. 2.47 and 12.11 directly support the core teaching. A more detailed episode could benefit from additional practical guidance on equanimity.

| Metric | Katha | Gita |
|---|---:|---:|
| Research rounds | 10 | 11 |
| Live MCP calls, all successful | 8 | 8 |
| Network expansions | 3 | 2 |
| Verse retrievals | 5 | 6 |
| Selected verified verses | 2 | 5 |
| Total LLM invocations | 15 | 14 |
| Total input + output tokens | 97,742 | 127,664 |
| Official evidence gate | Sufficient | Insufficient, budget-limited |
| Our judgment for 75-second pilot | Ready | Ready for central question |

Do not equate a completed GitHub workflow with a passing evidence gate: the workflow's strict sufficiency enforcement step was skipped. Do not present Gita as an automated pass. The important achievement is the observed network-to-verse retrieval path in both queries and relevant verified material for scripting.

## 7. Failure ledger specific to this architectural flow

Every change came from a failure we observed, rather than asking AI to randomly change the code.

| Iteration | Initial design / symptom | Diagnosis | Change | Observed outcome / next problem |
|---|---|---|---|---|
| 1. Search canon as first tool | Free-text search often empty; model repeated failing searches | Wrong entry point for reliable graph discovery; swapping or hardcoding keywords is not a real fix | Local lookup over Vishwaroopa index; model chooses search terms | Katha began retrieving valid loci |
| 2. Unrestricted downstream tools | Model invented verse addresses and entity IDs; unsuccessful compare attempts | Parameters were not grounded in previous tool results | Typed registry; require exact discovered IDs and compatible types | Incorrect guesses blocked; valid identifiers still needed better classification |
| 3. Correct ID, wrong category | Gita turn 3 niṣkāma karma and Katha turn 6 Shreyas network calls refused | Concept was in a separate bucket although network accepts concepts as entities | Accept trusted concept IDs for graph expansion, limit 5 | Direct expansion showed Gita 2.47 and Katha 1.2.2; later integration confirmed |
| 4. Valid references lost | Hub field ignored; actual Dharma comparison lost all verse loci after 24-candidate cutoff | Registry extraction incomplete even when upstream tool succeeded | Capture full structured references, explicit hubs, deduplicate without arbitrary registry truncation | PR #13 repaired typed registry extraction; tool use still optional |
| 5. Wasted model turns on cached evidence | Katha repeated cached verses 12 turns across RQs; Gita ran out of tokens | Cache pointer alone and no-progress loops left the model without useful next action | Share actual passage text/findings, cache, no-progress guard and reserve | Handoff became richer; cache repeats still can occur without live MCP duplication |
| 6. Registry knew IDs, no expansion | PR #13 Katha passed with one verse; Gita failed with no selected evidence. Neither ran network expansion | Eligibility didn't establish priority; repeated lookup and refused canon searches displaced graph traversal | PR #14: prioritize lookup, network, verse loop; defer four other tools; allow new lookup if nothing actionable | Gita reached 2.47 and 12.11; Katha hit a stricter-guard bug |
| 7. Text anchor treated as verse | PR #14 Katha fetched `up:katha.0`, server said verse numbers start at 1 | Broad locus pattern accepted a text reference as a verse | PR #15: exact verse classifier, register text-level loci as anchors, exclude them from verse queue | Latest Katha retrieved five real verses with no MCP errors |
| 8. Failed pending action blocked discovery | After the Katha verse failed, even fresh lookup was refused; repeated refusals | Pending sets subtracted successful results only, so the failure stayed pending forever | Track attempted entity IDs and verse loci; exclude from pending; enable recovery lookup when queues empty | PR #15: both real retrieval loops executed; all 16 live calls succeeded |

## 8. Finalization, budget and handoff

The workflow and researcher now agree on an episode ceiling of 30 LLM calls and 150,000 total tokens, with a protected reserve of 3 model calls and 25,000 tokens for finalization. Code also sets 40 rounds, 40 total live tool calls and 10 per question, with at least one tool slot per remaining question. Check the configured runtime limits when running again. Every actual model invocation consumes budget; cached results and local lookup are tracked separately from live MCP calls. Stop ordinary exploration before using the reserve. The Gita run reached the reserve threshold after two answered questions, preserving the collected information. This does not mean the retrieved passages were discarded.

The scriptwriter consumes the approved relevant verified verses (exact Sanskrit, English translation, attribution, source and evidence ID) and grounded researcher findings/claim mappings. The full evidence JSON, raw receipts and report preserve the audit trail and additional contextual material. Use only exact received verse text for quotes. A network relation is a discovery clue, not scripture. Curate any context from raw receipts before passing it to the model.

**Next step: M3.** Build narrative around authentic verse reveals, then test storytelling quality on these two evidence packages. Defer further retrieval tuning until an actual scripting gap or regression proves that it is needed. That is how we avoid repeatedly changing a working design.

## 9. Source references

- [Final researcher source (pinned checkpoint)](https://github.com/Charan1010/tao/blob/f8a0f4c6b5eb9832f799fdf01cadcce7347418f0/backend/agents/researcher.py)
- [Entity catalogue](https://github.com/Charan1010/tao/blob/f8a0f4c6b5eb9832f799fdf01cadcce7347418f0/backend/agents/entity_catalogue.py)
- [Workflow settings](https://github.com/Charan1010/tao/blob/f8a0f4c6b5eb9832f799fdf01cadcce7347418f0/.github/workflows/llm-integration.yml)
- [Registry repair PR #13](https://github.com/Charan1010/tao/pull/13), [core-loop PR #14](https://github.com/Charan1010/tao/pull/14), [failed-locus recovery PR #15](https://github.com/Charan1010/tao/pull/15)
- [Before recovery: live run](https://github.com/Charan1010/tao/actions/runs/51767780732), [final live run](https://github.com/Charan1010/tao/actions/runs/51771934367)

Keep the V3 architecture and full failure ledger as historical records. This document records the final implemented behavior and why we arrived there.
