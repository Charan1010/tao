#!/usr/bin/env bash
# Runs only on a local or GitHub Actions Docker engine; no ACR push / Azure calls.
set -euo pipefail
tag="${1:-tao-ci}"
volume="tao-replay-${RANDOM}-$$"
api="tao-api-${RANDOM}-$$"
cleanup() {
  docker rm -f "$api" >/dev/null 2>&1 || true
  docker volume rm "$volume" >/dev/null 2>&1 || true
}
trap cleanup EXIT
docker volume create "$volume" >/dev/null
# All three images run as the same non-root UID.
for role in api draft produce; do
  test "$(docker image inspect "${tag}-${role}" --format '{{.Config.User}}')" = "10001:10001"
done
shared=(--rm -v "$volume:/data" -e STUDIO_MODE=demo -e STUDIO_STORAGE=local -e STUDIO_EXECUTOR=local)
reserve="$(docker run "${shared[@]}" --entrypoint python "${tag}-draft" -m scripts.container_replay reserve)"
read -r episode rev drun < <(python3 -c 'import json,sys; d=json.loads(sys.argv[1]); print(d["episode_id"],d["revision"],d["run_id"])' "$reserve")
docker run "${shared[@]}" "${tag}-draft" --episode-id "$episode" --revision "$rev" --run-id "$drun" --mode draft --demo-replay
approval="$(docker run "${shared[@]}" --entrypoint python "${tag}-draft" -m scripts.container_replay approve --episode-id "$episode")"
prun="$(python3 -c 'import json,sys; print(json.loads(sys.argv[1])["run_id"])' "$approval")"
test "$drun" != "$prun"
docker run "${shared[@]}" --shm-size=512m "${tag}-produce" --episode-id "$episode" --revision "$rev" --run-id "$prun" --mode produce --demo-replay
docker run "${shared[@]}" --entrypoint python "${tag}-draft" -m scripts.container_replay verify --episode-id "$episode"
# The lean API image only inspects this already-completed offline episode. Normal production
# dispatch goes to Azure Jobs. There is no Docker socket mounted into the API.
docker run -d --name "$api" -v "$volume:/data" -e STUDIO_MODE=demo -e STUDIO_STORAGE=local -e STUDIO_EXECUTOR=local "${tag}-api" >/dev/null
for n in $(seq 1 30); do
  if docker exec "$api" python -c 'import urllib.request; assert urllib.request.urlopen("http://127.0.0.1:8000/api/health").status == 200' 2>/dev/null; then break; fi
  sleep 1
done
docker exec -e EPISODE_ID="$episode" "$api" python -c '
import json, os, urllib.request
base = "http://127.0.0.1:8000"
def get(path): return urllib.request.urlopen(base + path)
assert get("/").status == 200
assert get("/studio-assets/devanagari.woff2").status == 200
episode=json.load(get("/api/episodes/"+os.environ["EPISODE_ID"]))
assert episode["status"] == "complete" and len(episode["stages"]) == 8
video=next(a for a in episode["stages"][7]["artifacts"] if a["role"]=="video")
req=urllib.request.Request(base+video["url"], headers={"Range":"bytes=0-31"})
with urllib.request.urlopen(req) as response:
    assert response.status == 206 and len(response.read())==32
print("TAO THREE-CONTAINER REPLAY VERIFIED", episode["episode_id"])
'
