# Tao — Failure Ledger

*My interview notes on what went wrong with the initial AI-generated code, what we understood from the failures, and what we changed.*

The main section uses my own words from the voice transcript, arranged in the order that makes sense for the project. Speech fillers are omitted where they don't affect the meaning. Additional issues from the actual run logs are kept separately near the end.

# 1. Planner was generating unnecessary metadata

## Initial design and failure

We were initially providing a lot of output as metadata, but we were not kind of using that. We were outputting a list of questions, and filters that should be applied downstream in the pipeline.

Those filters were not efficient, and that was kind of spoiling the pipeline downstream.

The planner was creating those keywords and book-level filters without having the knowledge of what kind of tools are available.

## Change we made

We simplified the planner. We made sure that the planner was going to only output the angle, the topic and the list of questions.

The researcher should figure out how to retrieve the information, not blindly take the keywords and book-level filters that the planner has created.

## Result

We have a simpler planner output, and the downstream pipeline is no longer dependent on the planner guessing the retrieval parameters.

# 2. Planner output fields did not have clear descriptions

## Initial design and failure

Initially, while providing the output schemas, we were not mentioning field descriptions.

The model knew the fields it needed to return but did not have enough information about what we wanted in each field.

## Change we made

We added field descriptions to the planner's output schema.

## Result

In my words: “Later when we added field descriptions, things became much better. Planner is able to provide much better output.”

This is our observation from the development process, not a separately measured improvement percentage.

# 3. Researcher was not using the list of questions properly

## Initial design and failure

Before, researcher was not using the list of questions. It was directly taking the keywords and the book-level filters that the planner had created.

The planner was creating that without having the knowledge of what kind of tools are available, and researcher was acting on the tools without having the knowledge of the Vishwaroopa index itself.

## Change we made

We brought both of them together in the researcher. We provided some context regarding what is there in Vishwaroopa and designed the idea of looping through the questions.

For each question, we were providing:

- The angle.
- The Vishwaroopa context.
- The research question itself.
- The available tools and what parameters they accept.

Based on that, the researcher can generate the next level of retrieval parameters.

## Result

Instead of going blindly with the keywords and book-level filters, we were researching each question with the context of the graph database and the tools.

This still didn't solve the biggest issue: the tool calls themselves were failing.

# 4. Researcher was repeatedly calling tools that were failing

## Initial design and failure

Initially, in the researcher prompt, we were only mentioning two tools prominently. I think those were search canon and get verse, or get entities. The exact old prompt needs to be checked for the names.

There was also one more failure where search canon was repeatedly getting called and the failure was happening repeatedly. We were wasting a lot of tool calls initially.

## Diagnosis

The researcher was repeatedly trying the same path even though that path was not giving us good information. It was not making good use of the other tools.

## Change we made

We made the actual tool descriptions available to the researcher and added guidance to stop following an unsuccessful path.

My own explanation:

“Don't, if you're experiencing repeated failures, abandon that path and go to a different path where you call a different tool with different parameters.”

## Result

The model had a better chance of trying a different way of getting information instead of repeatedly failing with the same search. This is something we observed helping, although the exact effectiveness of the repeat-call checks still needs to be tested across runs.

# 5. Search canon was extremely inefficient, and changing keywords was not the actual fix

## Initial design and failure

The main thing was how we completely changed the tool calls because it was kind of a disaster before.

Search canon had the highest failure rate. Although we kind of guessed that there might be some kind of fuzzy matching going on on the Vishwaroopa server side, that fuzzy matching was not giving us good results. Free-text search most of the time was failing.

For example, the first Katha test tried ten searches and did not get a verified verse. Changing "shreyas preyas" to different combinations of English words still did not solve the problem.

## Diagnosis

Even when we ask AI what kind of changes we should make, especially you were saying instead of a certain keyword, use some other keyword.

“But that's not the actual fix, right? Like you can't hard code the keywords.”

Hardcoding Shreyas would make this particular request work, but what about the next request? If we install a fixed fallback for every example, it will become a rule-based search instead of the AI choosing the right search based on what it is researching.

We cannot rely on free-text search always finding the correct records.

## Change we made

We decided to get information from the index first. We stopped relying on search canon as the main entry point.

We had to create our own in-house tool mechanism to first do entity disambiguation.

## Result

We identified the actual problem with our retrieval approach rather than continuing to change the words in the prompt. Search canon is retained only as a controlled backup for a real discovery gap, not a hardcoded keyword fallback for every question.

Note: fuzzy matching on the server side was our hypothesis, not something we confirmed from the server implementation.

# 6. Downstream tool calls were hallucinating parameters

## Initial design and failure

The model was picking the tools dynamically. It was hallucinating its own parameters.

Let's say search canon is giving the paragraph range. It is randomly submitting certain verse names down the stream. It is calling get verse or these functions, but the parameters coming from the output of search canon were not efficient.

The model was not necessarily getting an actual verse ID that it could use, so it was assuming what to pass to the next tool.

## Diagnosis

The query that the model creates cannot be taken directly as input for every downstream tool.

A name, entity ID and verse ID are not the same thing. For get verse, we need an actual verse address; for entity expansion, we need an actual entity ID.

## Change we made

That is why we first do entity disambiguation. The input to downstream tools should come from information we have actually retrieved, not from the model guessing.

## Result / next check

We demonstrated that valid entity IDs and verse loci lead to successful tool calls. We also agreed to check that Python rejects *every* invented identifier before the downstream tool call.

This is similar to the AI Logistics Assistant: if the user has not supplied a shipment ID, we don't allow the model to hallucinate one. In Tao, that ID should come from an upstream tool result instead of directly from the user.

# 7. We created our own local entity-disambiguation tool

## What we changed

We are initially creating a query. We are not creating the query blindly. We are taking the initial context of the Vishwaroopa graph database and based on that it is creating some query.

But still, we can't take that query directly as input for entities or for further down the pipeline.

So that's why we are first doing entity disambiguation.

We created our own internal tool, get entities.

Actual name in our code: `lookup_entities`. It is our own local tool, not an existing Visvarupa MCP tool.

It searches the published [Vishwaroopa API index JSON](https://visvarupa.pages.dev/data/api-index.json), which contains actual entity names, aliases, IDs and references. We match the query against that index, then give the model a short list of matches, not the whole index.

## Result

“That was a good entry point because it had the highest success rate.”

The important thing is that the output provides the parameters that are needed to expand on the entity, and the verse references that can help us get the parameters for get verse.

The model is no longer just guessing a name and sending it straight to a remote tool. It can select an actual entity from the matching results.

For example, lookup for Shreyas and Preyas found the actual entities. The researcher could then use their IDs for the entity network and retrieve real Katha verses.

Not every first locus in the index is an exact verse ID. Check it before calling get verse.

# 8. We created conditional tool flows instead of keeping everything dynamic

## Initial design and failure

Once we added the local tool, we still had the problem that the model was choosing freely between all the tools.

One run could use lookup entities and get useful results. Another run could directly go to search canon and keep failing, even though it was running the same code.

## Diagnosis

“Instead of keeping everything dynamic, we have to create some kind of conditional flow.”

The output we are getting from get entities is providing us the parameters that will serve as a downstream input for the rest of the tools.

## Change we made

“If you have this kind of parameters as output from get entities, then call these tools. Call get verse if you have verses; expand on the entities if you are getting the entity ID.”

This was the earlier intended flow (see section 13 for the latest registry-driven version):

```text
Research question
      |
      v
Lookup entities (our local index search)
      |
      +--> Actual entity ID
      |       |
      |       v
      |    Get entity network (top 3 connections)
      |       |
      |       v
      |    Discovered verse IDs
      |       |
      +-------+--> Get verse (only valid, relevant IDs)
```

We can also use other tools when we have the right parameters:

- A suitable cross-text hub for compare concept.
- A karma-chain ID or supported focused query for trace karma chain.
- Two valid endpoints for find sutra path.
- Search canon as a single-word backup only when there is an actual discovery gap.

Any of these tools can return more verse IDs that can be passed to get verse, if those IDs are valid and relevant.

The model is still deciding which concepts and evidence are useful. Python should make sure that the tools are only called when the required parameters are available. The conditional flow is about controlling the calls, not hardcoding Shreyas or the actual answers.

## Result

“We kind of created this conditional flow which kind of improved the success rate and finally we are kind of at a decent place on extracting information.”

The latest Katha integration test passed both research questions with eleven LLM calls. The full routing and parameter checks still need regression tests, and the Gita test revealed another issue.

# 9. Other failures we found from the run logs

These are additional issues from our earlier debugging, kept short so the main story is easy to remember.

### 9a. First research question used the entire tool budget

- **Failure:** The first RQ used all ten tool calls; the second RQ never got researched.
- **Change:** Loop over each research question, set a tool-call allowance for each, and keep a separate overall episode budget.
- **Result:** Individual RQs became easier to research and assess. The episode-wide budget can still run out.

### 9b. Message history was not sent properly

- **Failure:** Azure rejected the model request after the history was trimmed.
- **Diagnosis:** A tool response was left in the messages list but the corresponding assistant tool call was removed.
- **Change:** Keep a tool request and all its responses together when trimming. Return a result for each request, even if skipped.
- **Result:** The cause was reproduced. Test the case where the budget is exhausted in the middle of a tool-call batch.

### 9c. The Gita corpus name did not match the index

- **Failure:** Lookup entities returned zero for Gita even when the concept was present.
- **Diagnosis:** The researcher passed bhagavad-gita, while the catalogue uses gita.
- **Change:** Match the different corpus names to the actual index scope.
- **Result:** Diagnosed and reproduced; awaiting confirmation of the fix in the next run.

### 9d. Research ran out of budget before delivering the results

- **Failure:** One run hit our 20-LLM-call cap; the later Gita run hit our 120k-token cap. It had already retrieved BG 2.47, but it was not included in the final selected evidence.
- **Change:** Proposed 30 calls / 150k tokens, with the final three calls and enough tokens reserved for assessment. Save retrieved evidence as we go.
- **Result:** Awaiting retest. The researcher should not be dropped abruptly without delivering whatever useful results it collected.

### 9e. We passed the test but the handoff was too small for a good story

- **Failure:** Katha passed both research questions with one verified verse. Turn 3 had developed useful information, and entity expansion found more verse IDs, but those leads weren't explored and the final evidence package didn't retain the important explanation.
- **Change:** Keep both the actual verified verses and the grounded explanations developed while researching. Consider other relevant verses that improve the story. Assess whether we have enough information for a meaningful two or three minute video.
- **Result:** Proposed change, not yet verified.

### 9f. Repeated tool calls wasted model calls and tokens

- **Failure:** The model called the same verse multiple times and kept repeating search queries. Caching the verse avoids another live request, but we still used LLM calls and context.
- **Change:** Maintain shared history across research questions. Reuse the evidence we already have instead of asking for the same verse again. Stop retrying an unsuccessful search without a meaningful change.
- **Result:** Needs retest and usage comparison. The user observed around one million cumulative tokens across experiments; that's not the per-episode limit.

### 9g. The report was hard to understand

- **Failure:** R01/R02/R03 were tool receipts, not research questions. We could not easily see where one RQ ended and the next started.
- **Change:** Group the report by research question, with model turns, requested tools, receipts, results and assessment under each one. Show how many calls and tokens were used.
- **Result:** Proposed improvement for the next run.

# 10. The next failure: our validation was rejecting valid tool calls

## Initial design and failure

We wanted to stop the model from hallucinating parameters, just like the shipment ID check in our AI Logistics Assistant. Here, however, the IDs come from previous tool results instead of the user.

We created a registry of trusted results in Python. But after merging that change, some calls that were previously working started getting rejected before reaching the MCP server.

- Gita, model turn 3: lookup had returned the valid concept ID `gita:concept/nishkama-karma`. Get entity network was rejected.
- Katha, model turn 6: lookup had returned `upan:concept/shreyas`. Get entity network was rejected too.

The model was passing the same concept ID it had actually discovered. It wasn't hallucinating it.

## Diagnosis

Python was putting concept IDs in a different category from entity IDs. Get entity network was only checking the entity-ID category, even though Vishwaroopa accepts concepts as graph entities.

We also checked the other rejections instead of removing validation altogether:

- Katha 1.2 is a section, not an individual verse. A direct server call failed; Katha 1.2.1 worked.
- Gita turn 10 proposed exact verses including 2.47, but the reproduced turn-nine lookup returned only 2.43 and 1.15. The other addresses weren't discovered in that run. Rejecting the invented parameters was correct.
- The underlying problem was that we had blocked the valid network expansion that could have discovered those verses.

## Change we agreed on

Accept discovered entity **and concept IDs** for get entity network. Make the initial connection limit five instead of three. For every downstream tool, accept only an exact trusted input of a type that the tool actually supports. Keep get verse strict: a discovered exact verse locus, not a chapter or section address.

## Result / next check

We tested the network tool directly with five connections. Niṣkāma karma returned Gita 2.47, and Shreyas returned Katha 1.2.2 among other citations. That confirmed that fixing the guard can open the missing discovery path. The integrated fix must still be rerun and compared with the earlier reports.

# 11. The registry itself was not capturing all the valid outputs

## Initial design and failure

If the way we store the discovered things is not precise enough, we might reject valid tool requests down the pipeline.

We were using Python to extract IDs and loci from tool outputs, not asking another LLM to classify them. That is good for reliability, but the extraction rules were incomplete.

## Diagnosis

- Lookup returns a hub field, but the registry population didn't explicitly capture it. That can stop compare concept from being called with a valid hub.
- The registry extractors cut off the candidate list at 24. In a real Dharma comparison, this removed **all the verse loci**, even though the tool returned valid references. A successful comparison could therefore fail to unlock get verse.
- We need to capture the outputs of all seven tools, not just lookup entities. A network expansion, comparison, chain, path or verse can discover more valid parameters.

## Change we agreed on

Extract the full structured results, store each distinct valid ID/locus with its type and original tool receipt, and deduplicate. Remove the 24-candidate cutoff from the trusted registry; a shortlist displayed to the LLM can still be limited. Do not register fabricated inputs, error responses, or mere echoes of requested parameters. Ensure the right type is accepted by each downstream tool.

## Result / next check

The live tool-output review confirmed the extraction gaps. Tests need to cover each actual response shape and the next call that it unlocks, including hub discovery, chains, graph endpoints and exact verse loci. This is a targeted fix to the existing architecture, not a reason to allow every model-generated ID.

# 12. We had the evidence already, but the model kept calling the same tool

## Failure

In a post-merge Katha run, the first question retrieved Katha 1.2.1 and 1.2.2. The second question kept requesting those cached verses for 12 consecutive model turns. No new MCP retrieval happened, but we wasted LLM calls and tokens.

## Diagnosis and change

The new research question knew the IDs but the cache response was only a receipt pointer. Give later questions the relevant passage text, citations and grounded findings, not just the ID. Before another LLM turn, check whether there is already enough evidence. Before a tool call, check whether it is valid, cached or already attempted. Stop after two consecutive no-progress turns (including repeated/empty lookup or refusals), assess with tools disabled, and only reopen discovery for a real gap if budget remains.

Keep the agreed conservative episode budget (30 LLM calls / 150,000 tokens proposed, with the final three calls and sufficient tokens protected for wrap-up; align all workflow and provider guards). Count every actual LLM invocation. Track attempted tools, cache hits and live MCP calls separately. Do not lose retrieved evidence if research stops early.

## Result / next check

Shared findings are now present in the evidence JSON in a later Gita run. The full archive should be kept, while the scriptwriter receives only the relevant verified passages and grounded findings. Judge the whole evidence package against the original question and story needs, not just the number of completed research questions. A later Gita run still lacked direct evidence on acting without attachment and hit budget; the quality gate identified a real gap. Do not remove the judgment just to make the test pass.

# 13. Final tool flow: the registry decides which tools can be called next

**Our design decision:** first do entity disambiguation when we need discovery. Based on what we get from lookup entities, expand the registry. Based on the registry, decide which further tools can be called. When those tools return more information, the registry grows again and unlocks the next layer of tools.

This is the final agreed flow, superseding the earlier top-three and lookup-only sketch in section 8. It describes the intended architecture; the newest fixes still need integrated testing.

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

**Tool routing within the loop**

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

**Rules:** A lookup is the default discovery entry point, not a mandatory repeat when existing evidence is enough. Python controls eligibility; the LLM controls relevance. A focused chain-query route is also possible when the tool supports it and the question needs it. A rejected or failed call must redirect discovery, not repeat blindly. Keep exact-verse validation strict. Stop ordinary discovery before the budget reserve and finalize with the evidence already collected.

# 14. We fixed the registry, but the model still wasn't calling entity expansion

After the changes in PR #13, we ran the Katha and Gita questions again. The registry was much better: it was accepting discovered concept IDs and storing the hub fields. But if we look at the actual tool calls in both reports, get entity network hasn't been called even once.

- Katha passed with one verified verse and eleven LLM calls. It fetched the first locus directly and repeated lookup and cached retrieval.
- Gita found niṣkāma karma in model turn six. It didn't expand that concept even though we had budget left. It repeatedly tried search canon with multiword queries that were refused, then stopped with no selected verified quotations.

**Diagnosis:** Just giving a tool the right parameters and making it eligible isn't enough. The model can still choose a different path.

**Change:** We decided to prioritize three tools: lookup entities, get entity network, get verse. If we have useful discovered entities or loci, continue on those paths before trying more lookup or canon search. The model still decides which entities and verses are relevant; Python makes the routing conditional.

**Result:** PR #14 made the Gita loop work, but another failure in Katha showed us we needed to be more precise about the conditions.

# 15. Lookups can return multiple verses without any network expansion

We saw this clearly in Gita. The first lookup, "acting without attachment to results", returned nothing. The next lookup, "Karma Yoga", found candidates and their first loci. The model could fetch four verses from those loci without doing a network expansion first.

**Diagnosis:** Lookup entities doesn't return only entity IDs. It returns different types of references, including exact verse loci. We can't force the same sequence for every result.

**Change:** If lookup returns a valid entity, expand the network. If it returns a valid exact verse locus, get the verse. If it returns both, both routes should be eligible. If it returns neither, try a different lookup. After get entity network, the same conditions should apply to the newly discovered entities and verse loci.

**Result:** The Gita run successfully fetched directly discovered verses and then expanded the niṣkāma karma network, which led to Gita 2.47 and 12.11. A second network expansion also succeeded. We had enough source material for a short script even though the automated gate was budget-limited.

# 16. Katha: a locus is not always an exact verse locus

After enforcing the core loop in PR #14, Katha got worse. In the first lookup it returned a text-level match and the first locus was `up:katha.0`. The model called get verse and the server returned an error: verse numbers start at 1.

**Diagnosis:** It was a real discovered locus, but not an individual verse. Python checked the broad format and trusted membership without correctly differentiating a text anchor from an exact verse.

**Change:** Keep the text anchor in the registry for context, but not in the verse queue. Validate the granularity of a verse address for the corpus. Apply this classification to lookup and network results, not only the final get verse call.

**Result:** PR #15 fixed the locus classification. In the latest Katha run there was no failed get verse call.

# 17. Katha: a failed verse was still considered pending

The problem didn't stop at the one failed call. The model tried another lookup for "good and pleasant" and got refused with the message that eligible discovered entities or loci remained. It tried the failed verse again, which was correctly refused as an unchanged failed call, then another fresh lookup was refused too.

**Diagnosis:** We had made the priority guard too strict. The code was calculating pending verse loci as discovered minus successfully fetched. Since Katha zero wasn't successfully fetched, the code kept treating it as an opportunity to discover more evidence even after it failed.

**Change:** Calculate pending work as valid discovered references minus both completed and attempted actions. Mark attempts before execution and keep failed calls out of the pending queue. If there's no valid pending work and we still need information, allow a materially different lookup. Don't force the model back to a failed parameter.

**Result:** PR #15 added tests for classifying a text anchor and for excluding a failed verse or network attempt from the pending queue. The Katha live run now retrieved five verses and expanded three entities without tool errors.

# 18. We needed code-level conditions, not just English instructions

We discussed why we should not just keep telling the LLM to prioritize network expansion in English. We wanted explicit conditional logic: if an entity ID is available do network expansion, if exact loci are available get verse, if both then both can be eligible, if neither then look up entities again.

**Change:** The final implementation calculates the pending sets in Python and validates the calls proposed by the LLM. Every successful tool output can add new valid references to the registry. The loop is repeated with the new pending sets until there is enough evidence, no meaningful progress, or the finalization reserve is reached.

When we do not obtain new information, the code limits no-progress turns, records errors and refuses duplicate discovery rather than calling the same thing endlessly. Four specialist tools remain available in the design but are deferred while useful core work remains. We didn't hardcode Shreyas or Gita 2.47.

**Result:** The final live run actually shows the network-to-verse-to-network path. In Katha a network expansion produced additional verses, and another expansion on the attention-capture dilemma followed. In Gita an expansion on niṣkāma karma found 2.47 and 12.11, and another expansion on karma executed later.

# 19. We should not judge a run only by the final pass/fail flag

We initially kept getting insufficient results even when some of the important verses had been retrieved. We also saw a pass with just one verse, which may be too little for a good video. We need to see the actual information that we extracted, not only the status.

**Change:** Judge the original question and the amount and relevance of evidence for the script. Preserve the quality gate but distinguish a real missing passage from a budget-limited or redundant subquestion. Keep the full audit history and pass grounded findings and verified quotes to M3.

**Result:** In the final run Katha officially passed with two selected verses and contextual leads. Gita was budget-limited but has five selected passages and about 4,674 characters of findings covering two questions. In our independent judgment both are ready for a short 75-second pilot; Gita's missing equanimity discussion could limit a more developed episode. We should not claim that Gita automatically passed.

# 20. Retrieval and evidence selection are two different things

In the final Katha run, we actually fetched five verses but only two were selected as verified evidence. Two selection requests pointed to graph-network receipts instead of verse receipts and Python correctly rejected them. The earlier narrative verses remain in the audit receipts and are mentioned in the findings.

**Lesson:** Network expansion discovers relationships and citations. Get verse is where the actual verified passage comes from. For scripting we can curate relevant context from already retrieved receipts, but only successful get verse passages should be used as exact scripture quotations. Researcher explanations should remain clearly labeled as interpretations. This is important even when the tool-call parameters themselves are grounded.

# 21. Final checkpoint: freeze M2 and move to scripting

We have now tested the core loop on both questions. The final push is PR #15, merged at `f8a0f4c`. The Azure workflow is [run #11](https://github.com/Charan1010/tao/actions/runs/51771934367). All sixteen live MCP calls succeeded. We are at a much better place than where we started.

| Final live results | Katha | Gita |
|---|---:|---:|
| Network expansions | 3 | 2 |
| Successful verse calls | 5 | 6 |
| Selected verified verses | 2 | 5 |
| Total LLM calls | 15 | 14 |
| Total tokens | 97,742 | 127,664 |
| Automated result | Pass | Budget-limited |
| Our judgment for 75-second script | Ready | Ready for central question |

The important thing we learned was that every fix came from a real failure. A validator can stop a hallucinated parameter, but it can also wrongly block valid exploration if the registry classifies references incorrectly or doesn't clear failed work. We kept the registry and corrected the classifier, routing priority and stopping logic rather than throwing away the architecture. The final working flow is documented separately in `Tao_V4_Final_Registry_Driven_Research_Architecture.md`.

# Results we can actually mention in an interview

- First Katha Azure run: ten search calls and no verified quotation; zero of two research questions answered.
- Later Katha run: eleven LLM calls in total, two of two research questions passed, one unique verified verse. This proves the narrow research pipeline improved, not that the story is complete.
- Later Gita run: seventeen LLM calls, one of three research questions answered; exceeded the application's token budget after already retrieving an important verse.
- Do not quote a 99% failure rate as a measured overall statistic. It describes how bad the initial calls felt, not a controlled evaluation.

Historical code checkpoints: [planner redesign](https://github.com/Charan1010/tao/commit/177ba46), [initial Azure test](https://github.com/Charan1010/tao/commit/ce011a0), [local entity catalogue review](https://github.com/Charan1010/tao/commit/40bf745), [later research implementation](https://github.com/Charan1010/tao/commit/50254da).

# Summary table — the failure ledger

| # | Initial design | Symptom | Diagnosis | Change | Result / next failure |
|---|---|---|---|---|---|
| 1 | Planner outputs questions, keywords and book filters | Filters were spoiling the downstream pipeline | Planner doesn't know what tools are available | Simplify to topic, angle and questions | Simpler output; researcher must decide how to retrieve |
| 2 | Output schema without field descriptions | Planner output wasn't clear enough | Model doesn't know what each field means | Add field descriptions | Better planner output observed |
| 3 | Researcher uses planner's keywords and book filters | Researcher isn't using the list of questions properly | Researcher lacks the Vishwaroopa context | Loop through questions; provide angle, question, graph context and tools | Each question is researched with context; tool calls still fail |
| 4 | Only a small set of tools mentioned in the prompt; repeated retries | Search canon called repeatedly and kept failing | Model keeps following an unsuccessful path | Give tool descriptions; abandon failed path and try a different tool/parameters | Less wasted searching intended; verify repeat-call checks |
| 5 | Search canon as entry point | Free-text searches mostly fail | Searching with different keywords isn't the actual fix; server fuzzy matching was only a hypothesis | Stop relying on search canon; use local entity disambiguation first | Better starting point; no hardcoded Shreyas |
| 6 | Model guesses downstream parameters from broad search results | Hallucinated verse addresses; failed calls | Paragraph/book range is not a verse ID | Use actual IDs and check downstream parameters | Correct ID retrieval works; reject invented IDs on every route |
| 7 | No reliable entity disambiguation | Query can't directly be used for downstream tools | We need the actual entity ID | Build local lookup_entities over the published index | Finds real entities and useful references; not every first locus is a verse |
| 8 | All tools available dynamically | Different runs choose very different routes | Adding a tool doesn't ensure it gets used | Conditional flow based on actual outputs; lookup then network/get verse; optional branches | Katha passed both objectives; Gita still failed |
| 9a | Shared search budget | First RQ uses all tool calls | Later questions starved | Per-RQ limits and explicit loop | Individual assessments; overall budget still matters |
| 9b | Trim messages independently | Azure error | Tool response lost matching request | Keep full tool exchanges together | Cause reproduced; test interrupted batches |
| 9c | Free-form corpus labels | Gita lookup returns nothing | bhagavad-gita isn't the index prefix | Map to actual corpus IDs | Diagnosed; retest |
| 9d | Let discovery consume all budget | Important retrieved evidence lost at cutoff | No reserved final assessment | Reserve calls/tokens; save evidence as it arrives | Proposed; retest at forced exhaustion |
| 9e | Evidence enough for a short answer | Passed with one verse; useful research discarded | Doesn't measure what's enough for a video | Keep grounded explanations, relevant verses and citations | Proposed; judge 2–3 minute video readiness |
| 9f | Repeated cached verses and search retries | Wasted LLM calls and tokens | We already had the information | Shared history; reuse it and avoid repeated queries | Proposed; measure usage |
| 9g | Flat report | RQ IDs and tool receipts confusing | Transitions and assessments aren't shown clearly | Report grouped by RQ and model turn | Proposed; verify against next run |
| 10 | Strict validation, separate ID categories | Valid Shreyas and niṣkāma karma network calls refused | Concepts registered separately although they are valid graph entities | Accept trusted entity/concept IDs; initial limit 5; keep exact verse validation | Direct network tests returned Katha 1.2.2 and Gita 2.47; integrated retest pending |
| 11 | Extract a limited list of discovered parameters | Hub IDs missed; comparison loses valid verse loci | Hub field ignored; fixed 24-item cutoff | Capture all valid typed outputs from every tool; deduplicate | Real comparison confirmed the cutoff dropped every verse locus; retest parser and guards |
| 12 | Cache verse but pass only receipt to next RQ | Twelve repeated cached requests with no new evidence | Model knows IDs but needs actual evidence; repeated turns waste tokens | Share text and findings, pre-call checks, no-progress exit, protected finalization | Richer Gita handoff observed; check budget and retrieval after fixes |
| 13 | Model freely chooses from tools | Available tools not used or invalid routes attempted | No reliable connection between discovered outputs and next eligible calls | Registry-driven conditional routing with dynamic LLM relevance decisions | Agreed final design; verify every route in integration tests |
| 14 | Registry-based eligibility without priority | Zero network expansions in both PR #13 runs | Model keeps searching despite useful IDs | Prioritize three-tool loop in Python | Gita expands and finds central evidence; Katha exposes new failure |
| 15 | Assume lookup only returns entities | Gita lookup gives several direct verse loci | Lookup returns different reference types | Independent conditions for entity and verse routes; repeat on network outputs | Direct verse retrieval plus useful graph expansion both work |
| 16 | Broad locus format plus registry membership | Katha 0 rejected by server | Text anchor mistaken for a verse | Exact verse classifier; keep text anchors separate | Latest Katha gets five real verses |
| 17 | Pending = discovered minus successful | Failed Katha locus blocks every fresh lookup | Failure stays pending forever | Track attempted references; allow new lookup when no actionable core work | PR #15 recovery confirmed |
| 18 | Prompt-only routing priority | Model avoids useful expansion | No explicit conditional flow | Typed pending sets and guarded model decisions; loop after successful outputs | Both final runs exercise expansion and retrieval |
| 19 | Judge only by gate flag | Pass can be thin; budget-limited run can have useful evidence | Status isn't the same as story readiness | Inspect actual passages and grounded findings | Katha ready; Gita also ready for central question, not automated pass |
| 20 | Treat graph receipts as quotations or discard context | Katha selected only two of five retrieved verses | Discovery vs verified verse vs research finding are distinct | Verify quote receipts; retain full archive, curate for scriptwriter | Network receipt selections correctly rejected; context preserved for audit |
| 21 | Continue refactoring even after core path works | Too much time spent on M2 | Need test actual downstream story now | Freeze final baseline and proceed to M3 | Sixteen live MCP calls successful across both tests |

The point of this ledger is to show how we made changes based on the actual failures, instead of just asking AI to change the code every time. Keep adding to it as we build the next parts of Tao.
