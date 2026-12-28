# 10 — End-to-end sequence, from question to reel

```mermaid
sequenceDiagram
 actor Owner
 participant App as React + FastAPI
 participant State as Azure Table
 participant Blob as Azure Blob
 participant Draft as Draft Job
 participant KG as Visvarupa MCP
 participant GPT as Foundry GPT-4.1-mini
 participant Produce as Produce Job
 participant Speech as Azure Speech
 participant Flux as FLUX.2 Pro
 participant Render as Remotion inside job
 Owner->>App: Submit question + profile
 App->>State: Persist one episode, revision 1; reserve draft run
 App->>Draft: ARM manual start, trusted identity
 App-->>Owner: 202; stage view polls
 Draft->>State: Claim run; M0
 Draft->>KG: M1 initialize + catalogue
 Draft->>Blob: capability manifest
 Draft->>GPT: M2 plan and research choices
 Draft->>KG: discovery → expansion → exact get_verse
 KG-->>Draft: receipts and verified data
 Draft->>Blob: M2 evidence + provenance
 Draft->>GPT: M3 grounded script + review
 Draft->>Blob: M3 candidate + hash
 Draft->>State: awaiting_approval; draft exits
 State-->>App: committed progress and pointers
 App-->>Owner: graph, sources, exact reviewed script
 Owner->>App: Approve revision/hash
 App->>State: Atomic approval/reserve production run
 App->>Produce: ARM start
 App-->>Owner: 202; observe production
 Produce->>Blob: load exact approved script/evidence hash
 Produce->>GPT: M4 storyboard
 Produce->>Blob: M4 manifest
 Produce->>GPT: M5 expressive voice direction
 Produce->>Speech: Andrew English + Madhur exact Sanskrit
 Speech-->>Produce: waveform and word events
 Produce->>Blob: M5 audio + measured timeline
 Produce->>GPT: M6 visual direction + review
 Produce->>Flux: still images (selected references)
 Produce->>Blob: M6 assets + measured shot mapping
 Produce->>GPT: M7 creative cinematography cues
 Produce->>Render: compile → render → verify
 Render-->>Produce: MP4 + render report
 Produce->>Blob: M7 private final manifest and assets
 Produce->>State: complete / warning; job exits
 State-->>App: committed final video ref
 App-->>Owner: private portrait reel and download
```

At each stage, publish validated manifest pointer only AFTER durable bytes exist. Owner can view real intermediate data while the worker runs. No request handler waits for the complete job. M6 visuals and M7 timeline adapt to actual M5 length. Failed stage stops only eligible downstream steps; safe artifacts remain inspectable.

Standalone `Tao_Architecture.svg` summarizes infrastructure and exact execution boundaries at a glance. The full Mermaid sequence above explains when storage receives and provides inputs.
