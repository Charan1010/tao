# Tao Studio — cinematic seed-to-reel walkthrough

## 1. Product objective

Tao is a **philosophy reel creator**, not another philosophical question-answering website. Viśvarūpa supplies the knowledge graph; Tao turns a creative seed into a meaningful short film. Keep the product wording focused on creation: **Plant a seed. Create a reel.** The input can be a question or philosophical idea, but the interface calls it a seed or reel brief, not a search query.

The website itself is the engineering showcase. A viewer watching a recorded walkthrough should understand what the agents and tools are doing, why there are multiple stages, and how verified scripture turns into a story, audio, images and a reel. Make it bold and cinematic without sacrificing readability.

## 2. Global visual and interaction contract

- One main stage canvas and a persistent left stage rail. Show flowing progression from Seed → Planner → Researcher → Scriptwriter → Approval → Storyboard → Audio → Imagery → Final Reel. Clearly distinguish active, completed, waiting and blocked.
- Remove the generic "Inspect the process" header, duplicated input question, "Follow progress" button in presentation mode, event counters/timestamps, scroll-to-next prompts, generic tool-activity lists and raw technical artifact links from the main walkthrough. Diagnostics remain available separately for debugging, never on the recording surface.
- Use the whole main viewport. Favor horizontal layouts and one compact representative output per stage; don't stack dozens of cards or force vertical scrolling during a normal 16:9 desktop recording. Details can be inspected outside the presentation. On small displays, preserve usable scrolling and accessible labels rather than clipping.
- Top-right tool/service rail: GPT-4.1 mini (or actual configured model), Viśvarūpa MCP, Azure Neural Speech, FLUX, Remotion. The active service pulses only while a real activity is in progress or a clearly labeled recorded event is being played back. Inactive services remain dim. Do not fabricate hidden reasoning, calls, image replacements or successful events.
- Show action sentences, e.g. “Planner agent is breaking the seed into research objectives,” rather than raw identifiers or repetitive “research LLM → researcher LLM” boxes. Use a single focused animated action, then representative output.
- Movement should be purposeful: messages flow between components, inputs become outputs, stage transition uses a subtle wipe, completed objectives get an unmistakable check/status. Avoid endless motion on completed states. Include reduced-motion support and keyboard accessibility.

## 3. Separate execution from presentation

The production backend must never sleep just to slow a UI animation. Persist events and render them on a presentation clock. In Live mode, real work can run ahead of the displayed progress. In Replay, consume original recorded events/artifacts; label them as replay rather than pretending the providers were called again.

Suggested minimum presentation beats (tunable after viewing): Seed 3–5 seconds; Planner activity at least 5 seconds and completed research objectives 8–10 seconds; Researcher 6–10 seconds per objective, with each discovery visibly revealed; Scriptwriter and Storyboard 6–8 seconds each after output becomes visible; Audio and Imagery enough to see their activity and outputs; keep Final Reel on screen. If backend takes longer, reflect truthful waiting/working rather than advance early. Respect human approval and actual failures. Autoadvance without scrolling. Allow pause/resume/restart playback for inspection and recording. Do not let the presentation clock block live processing or skip an approval.

## 4. Stage design

### M0 — Seed
- Start recording before entering a brief. Capture choosing duration and art direction (fixed and clearly labeled for archived Replay), then pressing Start Draft.
- Once sent, present the seed text once. Animate a seed being planted and beginning to germinate, suggesting a creative idea rather than a search. Reveal the initialization details one at a time with a text wipe: target reel duration in seconds, human-readable art direction, then the creative brief ready for Planner. Never expose internal codes such as style 2 or revision 1. Briefly show the available scripture/source context only when useful.
- Transition into Planner, with the active rail stage lit.

### M1 — Planner
- Action: “Planner agent is breaking the seed into research objectives.” A single glowing agent/process focal point. GPT indicator activates while planning.
- Compact source context: available Viśvarūpa scripture families and/or actual catalogue sources. Avoid displaying the seed a second time, full source atlas, generic model flow boxes or JSON.
- Reveal the actual research objectives one by one in horizontal cards. Pause once the plan is visible; a wipe/check sweep confirms the objectives are ready for the Researcher.
- Do not imply that a planner is calling a model when no real call or recorded data exists.

### M2 — Researcher (the hero sequence)
- Iterate over the actual research objectives in order. Put the active objective's text in large, readable focus and show other objectives as compact status chips.
- Each objective has an intelligible lifecycle: queued → researching → gathering evidence → evaluating coverage → answered / needs more research / bounded partial. Display only statuses justified by events/assessment. For cached results, show reuse explicitly. Do not present a refused or failed tool call as success.
- Explain current action in a sentence: finding entities, expanding entity network, retrieving a verified verse, checking remaining evidence. Show the actual tool name in a compact label when it is invoked. When a provider is working, pulse GPT or MCP in the service rail.
- Show three coordinated regions **simultaneously**: active objective/action, growing knowledge graph with discovered nodes and actual returned edges, and a compact vertical list of newly retrieved verse excerpts/entity registry. Add nodes/edges as actual results arrive; do not invent adjacency. Use receipt-derived source attribution, readable Sanskrit/English previews and real IDs only as optional details.
- For each research question, reset the focal graph to that question's evidence while maintaining overall progress. Build the registry, show verses filling in, then show “Evidence collected” / assessment outcome. Proceed to the next objective after a visible beat.
- Don't dump the full evidence handoff, repeated warnings, log timings, technical details, or artifacts in the presentation. A blocking failure must still be explicit; nonblocking gaps belong in a compact review indication outside the cinematic activity.

### M3 — Scriptwriter and approval
- Action: “Scriptwriter agent is composing a grounded narrative from the collected evidence.” Show GPT activity, then Python validation with a meaningful passed/retry/blocked state only when observed.
- Show a single representative script scene/beat: narrative text, scene purpose, verified verse or insight, approximate timing. Make it legible in one view, not a full log/JSON list. Allow optional full script review before approval.
- Pause on the result; explicit human approval remains the boundary. Never auto-approve a live paid run. For recorded replay the approval unlocks the recorded production artifacts.

### M4 — Storyboard
- Action: “Storyboard agent is translating the approved script into cinematic shots.” Show model activity and validation when available.
- Present one representative shot as a visual storyboard card: scene intent, composition, camera/motion direction, timing or transition. Prefer a deliberate preview over a stack of raw shot records. Keep the full shot list available outside the walkthrough for inspection.
- Hold long enough to absorb, then transition into Audio.

### M5 — Audio
- Explain the handoff visually: narration/voice director (GPT) → voice delivery plan → Azure Neural Speech synthesizes narration/recitation → measured audio waveform and timings. Highlight the actual active component rather than showing all as active.
- Show a compact real waveform and audio playback. If a recorded sample uses Andrew and Madhur, label from its actual metadata. Keep excessive audio technical detail out of the presentation. Animate waveform reveal once the audio is available.

### M6 — Image generation
- Show the actual workflow in a small horizontal active-component diagram: **Visual director (GPT) → FLUX generates candidate → Visual reviewer (GPT) → accept / bounded retry**. Highlight which action is taking place and how it flows to the next box. Show review and retry only when observed; retained warnings must not be rewritten as successful review.
- Explain cinematic composition: whole-film direction and scene continuity guide each image, not independent random stills. Present the candidate and selected image when those artifacts are available; no fake previews.
- Populate a horizontal chronological filmstrip; interleave actual verse cards at their exact shot positions. Show the selected imagery, framing, motion or transition briefly for the current shot. Do not require scrolling through vertical image stacks. Fit representative shots in view, with intentional horizontal traversal for longer sequences.
- Use FLUX, GPT and validation activity indicators based on the real events or clearly labeled recorded activity.

### M7 — Final reel
- Show “Remotion is combining the measured narration, selected visuals, verse cards and motion.” Make assembly feel alive using a compact audio + filmstrip convergence animation, and a Remotion activity pulse during actual rendering. If replay is displaying an existing rendered reel, label that honestly.
- Once verified, expand the final reel preview in the main area while the stage rail remains. Keep it visible with play/download and no automatic departure.

## 5. Record Demo

A full walkthrough, not a final-reel-only recording. Start **before the user fills the input**, capture the actual screen/tab interaction, duration/style selection, Start Draft, paced stage progression, script approval, production, and final reel. Record Demo exposes recording/stop/download controls; browser screen capture requires the user to select a tab/window, can optionally capture tab audio where supported, and must not capture other tabs or the microphone by default. Clearly signal recording; never start capture silently. If the browser lacks capture support, explain an external screen recorder is appropriate. This is separate from rendering the final philosophical reel.

## 6. Acceptance and rollout

1. Verify original Bhagavad Gita and Katha Upanishad archival Replay reaches the reel with original media and no new inference.
2. Verify the presentation clock preserves all stage minima and waits for actual data; no backend delays. Confirm human review remains intact.
3. Check the full walkthrough at laptop and 16:9 desktop sizes: stage rail visible, main content fits, horizontal layout, readable scripture, no log clutter.
4. Verify stage and tool pulse behavior for successful, cached, refused, invalid and retried operations; don't invent provider activity for older recordings without an event.
5. Verify Record Demo begins before form entry and produces a playable downloadable recording with explicit browser consent.
6. Check normal Live mode and error states, keyboard navigation, reduced motion, browser/Remotion smoke and no-cost replay tests.
7. Deploy only after CI succeeds using the established automatic main routine update. Iterate visually on the Seed, Planner and Researcher first, then later production stages; the design is a target, not a declaration all refinements are already complete.
