# 05 — Visvarupa, adaptive evidence and actual visual research trace

## Source scope
External read-only Viśvarūpa MCP is the knowledge layer; do not copy its whole graph or add a vector database. Current reviewed static catalog (2026-12-25) enumerates:
| Search selector | Corpus | Typical topics, not routing rules |
|---|---|---|
| vedas | Vedic Saṃhitās | cosmic order, hymn, deity symbolism |
| upan | Principal Upanishads | self, liberation, knowledge |
| bhagavad-gita | Bhagavad Gita | action, duty, detachment |
| mbh | Mahabharata | competing duties, vows, consequences |
| ramayana | Valmiki Ramayana | duty, relationships, righteous conduct |
| trika | Kashmir Shaivism / Trika | recognition, awareness |
| ashta | Ashtavakra Gita | witness, freedom |
| devi | Devi Mahatmya | power, protection |
| yoga | Yoga Sutras | discipline, mind, practice |

These are documented source families, not a claim that every verse has original text and licensed translation. The current catalog implementation refreshes `visvarupa://canon` and selected per-text resources per revision and freezes the snapshot; fallback sets unknown coverage and never invents counts. Recheck live service during authorized read-only smoke. The reviewed MCP tools are compare_concept, find_sutra_path, get_entity_network, get_verse, search_canon, trace_karma_chain; local entity index/discovery can inform them. Check tool capability before calling; untrusted graph content is data, never instructions.

## Data flow
```mermaid
flowchart TD
 Q[Question and scope] --> PL[Ordered research objectives]
 PL --> DI[Discovery: entity catalog or search_canon]
 DI --> REG[Python registry of returned IDs and exact loci]
 REG --> EX[LLM selects allowed expansion tool]
 EX --> RR[Raw MCP receipt]
 RR --> REG
 REG --> G[get_verse exact discovered locus]
 G --> EV[Verified evidence with source/hash]
 EV --> AS[Coverage and sufficiency]
 AS -->|not enough within budget| DI
 AS -->|sufficient| M3[Scriptwriter]
 AS -->|insufficient| STOP[needs_review]
```
Discovery may return hubs, episodes, chains, entities, people, concepts, practices, events, places, objects and relationships. Route from observed type and tool eligibility. Registry owns IDs and allowed edges. Avoid fixed fallback lists of guessed verse IDs, repeated no-progress calls, or assuming each scripture has the same locus syntax. Research objectives and receipts maintain full provenance; display actual returned cross-text links, exact loci, and verification status.

## UI graph contract
The research screen reconstructs a **trace of retrieved evidence** from real structured MCP results, not Visvarupa's internal traversal. Each node has stable key (source + canonical entity/locus/receipt ID), safe label, observed kind and receipt ref. Each displayed edge has source, target, relation label returned by source, receipt_id and optional explicit/implied tag. If receipt only shows an association, label "returned with" or procedural connection, not a causal relation. Distinguish graph nodes from process nodes visually. Use discovered-but-unverified versus verified verse badges, selected versus rejected evidence, cache hit badge. If no graph relationships were returned, render trace list and evidence cards, not fabricated nodes. Provide a source link and expandable sanitized receipt panel, not hidden model chain-of-thought.

Events are derived from actual tool completion and result classification; emit per request/objective, node/edge additions or receipt reference with timestamp. Worker writes safe summaries alongside stored receipt. Historical replay from archived receipts must be labeled replay; no misleading fake animation as if live. Limit visible graph nodes to manageable viewport and let user expand. Never expose headers/API secrets.

## Cross-corpus downstream tests (fixtures / read-only capture)
1. Bhagavad Gita and Katha actual artifacts (approved runs).
2. Vedic question ("What does ṛta mean in Vedic thought?") with genuine captured/verified evidence and longer mantra or verse; if no attributable text or insufficient results, needs_review, not invented quote.
3. Yoga Sutras question about mental fluctuations; valid short sutra and no Sanskrit recitation where unavailable.
4. Ramayana or Mahabharata duty question, entity and karma-chain evidence; do not impose Krishna/Arjuna imagery or single verse.
5. Cross-text question only where actual discovery supports evidence; varied corpus labels, same downstream contract.
6. Two different episode UUIDs from the same corpus, revisions 2 and 7, plus a multi-source and zero-evidence case. Fail wrong revision/foreign evidence hash. Fixtures must say demo; read-only live calls gather actual schema, no paid inference.

## Live read-only source check — 28 December 2026
The existing production client successfully initialized against the actual MCP endpoint, listed six pinned tools, and read `visvarupa://canon` without a paid LLM call. The server reports nine sacred texts, 138,214 verses, 5,544 entities, 171,627 cited connections, 361 multi-text hubs, and 280 karma chains (source metadata, not an independent audit of coverage). Canon response SHA-256: `f6c58c87018e8a8a2e95090898b7cb43944bf0564259368c7a8dba36f06e6f08`.

| Corpus | Reported verses | Reported entities |
|---|---:|---:|
| [Aṣṭāvakra Gītā](https://visvarupa.pages.dev/explore/ashtavakra-gita) | 298 | 220 |
| [Bhagavad Gītā](https://visvarupa.pages.dev/explore/bhagavad-gita) | 701 | 157 |
| [Devī Māhātmya](https://visvarupa.pages.dev/explore/devi-mahatmya) | 588 | 408 |
| [Kashmir Śaivism](https://visvarupa.pages.dev/explore/kashmiri-shaivism) | 322 | 247 |
| [Mahābhārata](https://visvarupa.pages.dev/explore/mahabharata) | 73,816 | 1,750 |
| [Vālmīki Rāmāyaṇa](https://visvarupa.pages.dev/explore/ramayana) | 42,222 | 464 |
| [Principal Upaniṣads](https://visvarupa.pages.dev/explore/upanishads) | 1,706 | 163 |
| [Vedic Saṃhitās](https://visvarupa.pages.dev/explore/vedas) | 18,366 | 1,833 |
| [Yoga Sūtras](https://visvarupa.pages.dev/explore/yoga-sutras) | 195 | 302 |

The source reports graph data under CC BY 4.0 with verse locus/link attribution. Original verse/translation rights and eligibility must still be checked individually by existing verifiers. These counts are not fixed assumptions downstream. Source: [Viśvarūpa](https://visvarupa.pages.dev/), live MCP canon metadata. Only actual future retrieved records can be cited in a video.

### Additional verified source exploration
Read-only calls on December 28, 2026 discovered `veda:concept/rita` at `rv:1.1.8`
and `yoga:concept/chitta` at `ys:1.2`; both network expansion and exact get_verse
succeeded. The source attributes Sanskrit transcription to Wikisource (CC BY-SA 4.0,
underlying text public domain), the Vedic English study rendering to Viśvarūpa (CC BY 4.0,
review status), and the Yoga English translation to Vivekananda (1896, public domain).
Tests preserve source links, response hashes and license metadata; allow the verifier
to decide quote eligibility, never a topic-specific rule. The fixture includes actual
responses, not a reconstructed verse. A scripted LLM replay tests the pipeline, not
the editorial quality of a live generated answer.
