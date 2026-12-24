"""FastAPI application. HTTP handlers never run research or rendering (01 §3)."""

from __future__ import annotations

from fastapi import FastAPI

from backend.core.config import APP_VERSION, Settings, StudioMode, get_settings
from backend.core.logs import configure_logging


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    app = FastAPI(title="Tao", version=APP_VERSION, docs_url="/api/docs")

    @app.get("/api/health")
    async def health() -> dict[str, object]:
        missing = {mode: settings.missing_settings_for(mode) for mode in ("draft", "produce")}
        return {
            "status": "ok",
            "version": APP_VERSION,
            "mode": settings.studio_mode.value,
            "storage": settings.studio_storage.value,
            "executor": settings.studio_executor.value,
            "demo": settings.studio_mode is StudioMode.DEMO,
            # Setting names only, never values.
            "live_ready": {mode: not names for mode, names in missing.items()},
            "live_missing_settings": missing,
        }

    return app


app = create_app()
