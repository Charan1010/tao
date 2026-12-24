## Description
<!-- What this PR accomplishes and which milestone (M0–M9) / gate (G1–G10) it covers -->

Implements: Mx — [name]

## Changes
-

## Checklist
- [ ] Conventional Commit messages (`feat:`, `fix:`, `docs:`, `test:`, `ci:`, `chore:` …)
- [ ] `uv run ruff check .` and `uv run ruff format --check .` pass
- [ ] `uv run pytest` passes (offline; no keys, no network)
- [ ] No secrets, `.env`, SAS URLs or keys committed
- [ ] `.env.example` updated if new settings were added
- [ ] Any deviation from docs/architecture 00–05 recorded in `06_REVIEW_AND_CHANGELOG.md`
- [ ] README status / commands updated
- [ ] No paid Azure calls or resource provisioning without owner authorization

## Testing done
```powershell
uv run pytest
uv run python scripts/smoke_mcp.py   # if MCP-related
```

## Cost / Azure impact
<!-- None | new resource | new billed call (with budget caps) -->
None

## Breaking changes
None
