# Visvarupa Studio

Personal AI video studio for evidence-grounded Indian-philosophy explainers. Architecture and
build contract: [docs/architecture/README.md](docs/architecture/README.md) (read
[06_REVIEW_AND_CHANGELOG.md](docs/architecture/06_REVIEW_AND_CHANGELOG.md) last; it records every
change to the original design).

## Status

| Milestone | State |
|---|---|
| M0 — skeleton, config, typed contracts, logging, health API, job CLI | Done, tested |
| M1 — Visvarupa MCP client (live smoke + offline fixtures) | Done, tested |
| M2–M9 | Not started. No Azure resources exist; no paid calls have been made. |

## Prerequisites (Windows PowerShell)

- [uv](https://docs.astral.sh/uv/) (manages Python 3.12 and the virtual environment)
- Node.js 20+ for the frontend (from M7). If PowerShell blocks `npm`, use `npm.cmd`.
- FFmpeg + ffprobe on `PATH` (from M5): `winget install Gyan.FFmpeg`

## Setup

```powershell
uv sync                      # creates .venv with Python 3.12 and installs dependencies
Copy-Item .env.example .env  # optional; demo mode needs no values
```

Local state and artifacts default to `%LOCALAPPDATA%\VisvarupaStudio` (outside OneDrive);
override with `STUDIO_DATA_DIR`.

## Commands

```powershell
uv run pytest                          # offline tests (no network, no keys)
uv run pytest -m live                  # free, read-only test against the public Visvarupa MCP
uv run ruff check .                    # lint
uv run python scripts/smoke_mcp.py     # live MCP smoke: initialize, tools/list, get_verse(bg:2.47)
uv run uvicorn backend.api.main:app --host 127.0.0.1 --port 8000 --workers 1
#   then open http://127.0.0.1:8000/api/health
uv run python -m backend.job --episode-id <uuid> --mode draft --revision 1 --run-id <uuid>
#   validates arguments; draft/produce workflows arrive in M2–M6 (exits with code 3 for now)
```

### Maintaining the MCP contract

`backend/providers/visvarupa_tools.json` is a reviewed snapshot of the six read-only tools. If
the server changes a schema or read-only flag, the client refuses to run (`SchemaDriftError`).
After reviewing the change:

```powershell
uv run python scripts/smoke_mcp.py --write-pin --save-fixtures
git diff backend/providers/visvarupa_tools.json tests/fixtures/mcp/live_capture.json
```

## Git workflow

Same conventions as `ai-logistics-assistant`:

- `main` is always green and deployable. No direct commits; everything lands through a PR.
- Branch per milestone or feature: `feature/m2-research-agent`, `feature/m5-ffmpeg-renderer`;
  urgent fixes on `hotfix/<topic>`.
- [Conventional Commits](https://www.conventionalcommits.org/): `feat:`, `fix:`, `docs:`, `test:`,
  `ci:`, `chore:`, `refactor:`, optional scope such as `fix(mcp):`. CI enforces this on PRs.
- PRs use [.github/PULL_REQUEST_TEMPLATE.md](.github/PULL_REQUEST_TEMPLATE.md), stay small
  (one milestone or less), and merge with a merge commit after CI passes.
- CI ([.github/workflows/ci.yml](.github/workflows/ci.yml)): ruff, secret scan, offline pytest,
  plus an informational live Visvarupa MCP smoke check.
- Container images go to **Azure Container Registry** (not GHCR), added at M8 with GitHub OIDC
  federated login to Azure — no long-lived registry passwords in GitHub secrets.

## Safety defaults

`STUDIO_MODE=demo`, animation off, hard budgets in `.env.example`. Never commit `.env`. Nothing
here provisions Azure resources or calls billed models.
