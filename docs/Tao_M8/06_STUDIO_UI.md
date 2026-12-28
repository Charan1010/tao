# 06 — The Tao creative studio: an inspectable vertical reel journey

## Aesthetic direction
High-end editorial studio, warm near-black navy, calm ivory text, restrained saffron/gold accent for active stage and verified evidence. No neon dashboard clutter. Use typographic hierarchy, generous whitespace, subtle film-like transitions. Desktop is a workspace, not a pile of cards; mobile collapses rail into sticky stage chips. Use responsive CSS and respect prefers-reduced-motion. Sanskrit fonts (tested Devanagari glyph coverage) load locally or with approved dependency. Avoid implying a model's internal reasoning is available.

```text
┌───────────────────────────────────────────────────────────────────────────────┐
│ TAO / STUDIO              episode title / revision / live or demo        •    │
├───────────────────┬───────────────────────────────────────────────────────────┤
│ + New question     │ M2  ·  SOURCE-GROUNDED RESEARCH       [input | details]  │
│ Recent episodes    │ ┌─────────────────────────────────────────────────────┐ │
│                   │ │ QUESTION → objectives → discovery                  │ │
│ ● M0  Input        │ │      concept ── actual returned edge ── entity     │ │
│ ✓ M1  Connect      │ │             ╲             ╱                       │ │
│ ◉ M2  Research     │ │           verified verse / receipt                 │ │
│ ○ M3  Script       │ └─────────────────────────────────────────────────────┘ │
│ ─ approval ─     │    2 accepted records  • 3 receipts • actual status    │
│ ○ M4  Storyboard   │    [Expand evidence]       [next stage ↓]              │
│ ○ M5  Voice        │                                                          │
│ ○ M6  Visuals      │      M3 / SCRIPT (next section; vertical snap)          │
│ ○ M7  Reel         │                                                          │
└───────────────────┴───────────────────────────────────────────────────────────┘
```
Left rail always shows confirmed state, active stage, warning vs failure, and approval checkpoint. Right viewport scroll-snap proximity, keyboard navigation stage rail, touch swipe, next/previous buttons. Auto-follow active stage only if enabled and user isn't inspecting earlier output; pause follow on manual navigation. Snap proximity rather than trap long script/graph content. Loading states show honest progress without invented percentage; use actual count when known. Each reel has three consistent layers: INPUT / PROCESS / OUTPUT, with hero visual and collapsible technical drawer. Each event animation follows persisted ordered timestamp.

## Stage screen specification
| Stage | Input | Process (actual events) | Output/experience |
|---|---|---|---|
| M0 | question, duration, selected style/voice | validate, reserve unique episode/run, draft launch | question card + accepted ID, frozen profile, cost/authorization badge |
| M1 | MCP endpoint and reviewed capability map | initialize, compatibility, canon snapshot | tool list, counts only from live source, healthy/disabled tool badges |
| M2 | ordered objectives and discovered candidates | graph showing returned nodes/edges, live receipt events, verification; toggle graph/list | source cards, evidence IDs + original text/translation attribution, sufficiency & reasons |
| M3 | verified evidence and objective coverage | editorial beats, actual scriptwriter attempts/review | legible script, beat durations estimated, citation chips expand source, review warnings, Approve exact revision or request revision |
| M4 | approved script and M2 context | director maps beats to timed shots, verse display, visuals/motion plan | storyboard timeline/shot cards with planned duration and prompt details |
| M5 | exact shot text and voice plan | English Andrew Omni sentence direction, Madhur measured recitation, measured clips | waveform scrub, actual timestamps, speaker segment badges, verse/English markers, playback, planned vs measured timeline; optional editing later, no generated background music in V1 |
| M6 | measured timeline and storyboard/prompts/style | selected generation/refinement, actual previous reference, critic status | chosen image strip/grid in story order, shot timings, camera direction, flags, inspect original, verse cards clearly placeholders for M7 |
| M7 | verified M5/M6 pins and editorial cues | compile timeline, render frame progress if measured, verification | portrait video player (9:16), caption/audio sync verification, warnings, private download and source package |

Stage sections do not claim output before manifest commit. M3 approval sticky footer in appropriate stage only: reviewed hash, cost mode, approve production button disabled during request and server CAS. A reviewer can revisit past stage without changing active state. On failure show exact safe reason and link to preserved last successful output, retry only when server supports.

## Component architecture
React + TypeScript/Vite, single origin served from FastAPI build. Components: AppShell, EpisodeRail, NewEpisodeForm, StageViewport, StageHeader, ArtifactPanel, EventTimeline, GraphCanvas + ReceiptInspector, ScriptReader + ApprovalBar, StoryboardTimeline, AudioWaveform + ClipList, ImageSequence, ReelPlayer, TechnicalDrawer. State from typed API data and event cursors, not client-managed pipeline engine. Local demo fixture mode explicitly labeled with trace events replayed from saved sample outputs. No inaccessible hover-only actions. Test Chromium viewport desktop and mobile, keyboard, reduced motion, long script, disconnected poll, stage switching, and actual approved artifact playback. Avoid printing unfiltered model traces or raw secret-containing payloads.

## Technical choices
Graph visualization via a maintained browser graph library (evaluate current dependency at build), layout seeded by receipt graph, use simple SVG canvas initially if enough. Audio waveform from downsampled peaks calculated in job and stored JSON; not downloading giant wav for each poll. Browser requests media only when panel opened, Range playback support, lazy image loading, thumbnail sizes. UI never requests paid generation directly from provider; backend owns every operation. No YouTube upload button in demo.
