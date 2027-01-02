#!/usr/bin/env bash
# Offline compiler validation only. No Azure login, ARM what-if or deployment.
set -euo pipefail
out="${1:-/tmp/tao-infra}"
mkdir -p "$out"
if [[ -n "${BICEP_BIN:-}" ]]; then
  compiler="$BICEP_BIN"
else
  compiler="$out/bicep"
  curl -fsSL https://github.com/Azure/bicep/releases/download/v0.50.24/bicep-linux-x64 -o "$compiler"
  printf '%s  %s\n' '34ed5bae619f0f3ed2a131ea8b297a4a7236ca848ff31118a36732b52885a01f' "$compiler" | sha256sum -c -
  chmod +x "$compiler"
fi
export DOTNET_BUNDLE_EXTRACT_BASE_DIR="$out/dotnet"
"$compiler" --version
"$compiler" build infra/bootstrapping.bicep --outfile "$out/bootstrap.json"
"$compiler" build infra/studio.bicep --outfile "$out/studio.json"
python3 scripts/check_infra.py "$out/bootstrap.json" "$out/studio.json"

"$compiler" build infra/daily.bicep --outfile "$out/daily.json"
python3 scripts/check_daily_infra.py "$out/daily.json"
