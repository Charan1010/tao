# Recorded Gita / Katha replay

Hosted Replay uses the original two review questions, saved planner/research,
scripts, storyboard, narration, selected FLUX images, and completed Remotion
reels. It makes no new provider calls or renders. Human approval of the exact
recorded script still precedes production; verified original bytes are written
to the private per-episode Blob Storage namespace with normal stage manifests.
Review warnings and publication restrictions remain in force.

The routine deployment seeds a content-addressed pack in existing private ACR
from six pinned GitHub Actions artifacts. The original receipt, still image,
waveform source and video file hashes are verified against their source records
and a pinned pack manifest. Later builds restore the pack from ACR without
requiring expiring GitHub artifacts. No new Azure role, service or secret is
required, and no media bytes are committed to the public repository.

Duration and visual style are fixed by the sample (Gita 1:47 and Katha 2:40,
atmospheric style). Fixture-only CI still tests the synthetic offline runtime.
To test the original sample pack offline, download the six pinned artifacts to
m2.zip through m7.zip and use scripts/build_recorded_replay.py to construct
backend/workflows/recorded_replay_data.zip; run tests/test_recorded_replay.py.
