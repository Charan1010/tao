# M6 cinematic v3 (production workflow)

This supersedes the cinematic refinement/first-pass rewrite flow in notes 09 and 10.
M2–M5 inputs and measured shot timing remain immutable. Use cinematic mode,
the LLM director, and LLM repair in one fresh workflow.

1. The episode director produces complete text-free prompts and an authoritative
   continuity anchor registry, using the whole episode and adjacent shot intent.
   The v3 wire schema removes the independently writable asset reference and
   continuity-ID lists. Python derives those from validated registry membership,
   choosing earlier approved person, location and object references; it never
   invents membership or appends free creative text. The fixed reference-role
   instructions permit new poses and composition. Invalid responses can receive
   bounded, exact validation feedback before any image is submitted.
2. FLUX receives the approved prompt and actual selected eligible reference
   pixels. The same vision reviewer evaluates the resulting candidate, relevant
   reference pixels and neighboring scene intent. A material problem can receive
   a complete corrected prompt in that response. Python validates it and allows
   at most one additional paid generation per asset across both review phases.
   No separate repair director is required. A replacement must explicitly improve
   the actual original without introducing or increasing material defects; otherwise
   the original usable candidate remains. Uncertain submissions are not blindly retried.
3. Once the whole selected sequence exists, the same reviewer role reviews an
   ordered actual-image contact sheet. It can propose targeted revised prompts
   for material continuity issues. A replacement can use actual neighboring
   images in the comparison, within the remaining budget and one-replacement
   rule. Canonical reference images with already selected descendants are not
   replaced in a way that invalidates those descendants. There is no recursive
   whole-sequence repair/assessment loop. Geometry and transition advice touching
   changed pixels is omitted and the assessment scope is explicit.
4. Optional measured inserts use remaining capacity only after base assets and
   bounded repairs. Preserve the exact original audio intervals and source shot
   IDs. Across the two current episodes, 13 base images plus four possible
   additional submissions fit a 17-image cap; later episodes retain repair
   capacity. An insert cannot consume capacity required for an ungenerated base.

## Handoff contract

- A missing/corrupt asset or invalid source/timing contract remains a technical
  blocker. A technically usable image with unresolved review is retained, with
  explicit warnings, not falsely approved. A successful technical handoff can
  be `ready_with_warnings`, with `technical_handoff_ready=true` and
  `publication_blocked=true`. Inspect all flags and review artifacts prior to
  publishing; the M7 handoff may be used for a reviewable rendering.
- A review rejection, unavailable review, deferred sequence repair, or worse
  replacement is recorded. Withhold unsuitable reference pixels for downstream
  assets without fabricating a new identity. Source/safety issues require human
  review rather than silent acceptance.
- A resumed artifact can reuse matching verified candidate bytes and the exact
  reference subset previously submitted. A fresh run leaves prior M6 blank.

## Verification

Offline scripted tests verify the call graph, canonical wire contract,
actual-image reviewer payload, direct repair, preservation of worse originals,
bounded submissions, source/timing and handoff flags. They cannot prove the
creative quality or live provider availability of a future Azure run.
