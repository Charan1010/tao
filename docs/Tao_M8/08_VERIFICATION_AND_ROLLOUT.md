# 08 — Delivery sequence, tests and release gates

## Commit/PR discipline
One stack based on current main after PR61; fetch exact latest main before first branch. Branch each subsequent PR from previous tested **head**, with base previous feature branch until parent merges; after each owner merge, rebase or retarget carefully, re-run tests, check no duplicate/conflicting diffs. Never branch successive layers from stale main. User merges PRs in order; no paid CI or deploy on pull_request. Use Conventional Commits, CI lint/secret scan/Python tests/Remotion tests, plus first new frontend/build tests.

| PR / gate | Build | Must demonstrate before moving on |
|---|---|---|
| A foundational state | typed run/stage/approval/manifest contracts, local cross-process CAS, immutable commit pointer, mode-specific settings | duplicate approval and claim, wrong hash, orphan blob, stale revision, state survives process restart |
| B genuine orchestration | extract shared M2–M7 stages from demo wrappers, wire job entry, input identity and run manifests; real offline providers and local execution | one arbitrary question/fixture flows draft→await approval (no media)→produce, preserves identity, produces actual preview MP4, no demo ID assumptions |
| C API + launch + events | FastAPI routes, local subprocess and AzureJobStarter adapter, safe event stream/poll, scoped artifacts, approvals/refusal | slow work does not block health/status; duplicate create/approve from parallel requests triggers exactly once; ambiguous ARM start reconciles |
| D UI | tuned stage workspace, graph and trace, script approval, storyboard, waveform, image sequence, video viewer | local E2E from browser, correct state and all real sample outputs, mobile/keyboard, stale network, loading/draft/failure |
| E Azure runtime/infrastructure | Docker images, Azure Blob+Table adapters, Bicep, ACR/OIDC, managed identity/auth, deployment workflow | local container render, adapter contract tests, Bicep lint/build/what-if, resource inventory/estimate, no cost without approval |
| F private deployment | configure owner/region, approved Azure provisioning, deploy digest and verify private runtime; run offline integration then explicit new-topic live test | Entra owner + cross-user denial, job isolation, durable state reset, actual M7 preview, report and measured cost |

PR sizes can be split if a stage is too big; preserve dependency order. Don't skip test gates to claim frontend finished. Code review includes "what evidence falsifies these design choices?", compare alternatives, inspect actual execution and failure artifacts. Keep README and architecture docs current; original one-job/FFmpeg assumptions superseded.

## Offline integration evidence
Use actual Gita/Katha approved snapshot replay (reference runs M2 51771934367; M3 51839237702; M4 51860709263; M5 measured 52225453608; M6 52227443566; M7 52230683696). These are regression data, NOT deployment defaults. State and manifest pins must be computed from new UUID/revision; adapt legacy numeric source pins only for offline imports. Use fixture providers for a fresh non-Gita/Katha topic without paying, with actual captured source receipts licensed/verified; mock provider responses clearly labeled. Show app/job logs and final video technical verification (no audio mismatch, verified verse cards and exact measured timeline). Use altered verse count/longer mantra, no Sanskrit available, no applicable graph edges, and multiple episodes of same corpus. All tests run without private credentials by default.

## Failure matrix
| Fault | Expected behavior |
|---|---|
| two concurrent create calls same idempotency key | same episode/run receipt; different payload conflicts |
| duplicate approval or duplicate execution | one CAS reservation/claim, zero additional billed calls |
| stale or altered script revision/hash, unrelated artifact ID | 409/validated stop before any media |
| API restart mid job | job unaffected, status from durable Table on refresh |
| worker killed after upload but before pointer | orphan blob never "ready"; validated reconciliation |
| ARM POST timeout | start_unknown; no blind duplicate job |
| paid provider submit ambiguous | record uncertainty, no repeat without policy/user approval |
| M2 insufficient or no evidence / schema changed | needs_review; no fabrication, no media |
| unverified original text or unsupported recitation | explicit verified fallback/needs_review; no invented quote |
| M5 clip/timeline too long, audio bytes wrong | fail with artifact diagnostics; no truncated shloka/wrong timing |
| M6 usable selected frame but style warning | technical preview allowed, visible warning, not automatic publication |
| M6 missing required image / incompatible manifest | stop M7 before render |
| render crash or missing sync | preserve input/checkpoint; fail/needs review, not complete |
| nonowner tries guessed artifact ID/Range request | deny |
| concurrency/API stress (slow demo provider) | responsiveness, bounded threads and child processes, real metrics |
| disconnected/reopened studio | reconnect from event cursor/state; no invented stages or stale artifacts |

## Measurements and production quality gate
API wall time and p50/p95 only after enough samples; ARM acceptance vs job startup vs execution; stage wall time, LLM tokens, MCP receipt/round count, Speech chars, FLUX submits/retries, render peak memory/CPU/scratch; Blob I/O/bytes; end-to-end elapsed excluding human wait for compute cost; UI playback and graph event lag. Baseline one question. Later load test concurrent episodes with quota-aware admission; not now. User needs correct, readable, narratively compelling reel and clear actual mechanism, not only 200 responses.

## Review before deployment
Confirm personal subscription, permitted region, private Entra owner IDs, reuse boundary, actual current resource rates, quotas and explicit max budget. No new paid resources/services or live model run until approved. Verify what-if; keep rollback to previous digests/config. No automatic user approval, no publication.
