"""Dispatch only: launch independent job execution, never wait for the pipeline in HTTP."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import threading
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal, Protocol
from uuid import UUID

from pydantic import SecretStr

from backend.core.config import Settings, StudioMode
from backend.workflows.contracts import EpisodeState

LaunchOutcome = Literal["accepted", "rejected", "unknown"]


@dataclass(frozen=True)
class LaunchReceipt:
    outcome: LaunchOutcome
    execution_ref: str | None = None
    operation_ref: str | None = None

    def __post_init__(self) -> None:
        if self.outcome == "accepted" and not self.execution_ref:
            raise ValueError("Accepted execution requires a reference")
        if self.outcome != "accepted" and self.execution_ref is not None:
            raise ValueError("Only accepted dispatch has an execution reference")
        if self.operation_ref and self.outcome != "unknown":
            raise ValueError("Pending operation only accompanies uncertain execution identity")


class JobStarter(Protocol):
    async def start(self, state: EpisodeState) -> LaunchReceipt: ...

    async def resolve_execution(self, state: EpisodeState) -> str | None:
        """Read-only exact external execution resolution after an accepted operation."""
        ...

    async def observed_exit_code(self, state: EpisodeState) -> int | None:
        """Read-only, exact execution observation; None means no confirmed exit."""
        ...


class LocalJobStarter:
    """Local development only: a separate process, not a thread executing M0–M7.

    Popen does not wait for the pipeline. On API restart claims/state are durable;
    we never guess that a PID still denotes the same process. An existing launch log
    is an additional process-independent guard against re-dispatching the same run.
    """

    def __init__(self, settings: Settings, *, project_root: Path | None = None) -> None:
        self.settings = settings
        self.root = settings.studio_data_dir.resolve()
        self.project_root = project_root or Path(__file__).resolve().parents[2]
        self._processes: dict[tuple[UUID, UUID], subprocess.Popen] = {}
        self._lock = threading.Lock()

    def _env(self) -> dict[str, str]:
        allowed = {
            "PATH",
            "HOME",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "TAO_CHROMIUM",
            "LD_LIBRARY_PATH",
            "HTTP_PROXY",
            "HTTPS_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
        }
        env = {key: value for key, value in os.environ.items() if key.upper() in allowed}
        env["PYTHONUNBUFFERED"] = "1"
        for key, value in self.settings.model_dump(mode="python").items():
            field = key.upper()
            # Explicit child configuration (including blank optional values) prevents
            # ambient or .env values from switching the chosen mode/configuration.
            if isinstance(value, SecretStr):
                env[field] = (
                    "" if self.settings.studio_mode == StudioMode.DEMO else value.get_secret_value()
                )
            elif value is None:
                env[field] = ""
            elif isinstance(value, Enum):
                env[field] = str(value.value)
            elif isinstance(value, bool):
                env[field] = str(value).lower()
            else:
                env[field] = str(value)
        env["STUDIO_DATA_DIR"] = str(self.root)
        return env

    async def start(self, state: EpisodeState) -> LaunchReceipt:
        return await asyncio.to_thread(self._start, state)

    def _start(self, state: EpisodeState) -> LaunchReceipt:
        run = state.active_run
        key = (state.episode_id, run.run_id)
        if state.input.mode != self.settings.studio_mode.value:
            return LaunchReceipt("rejected")
        args = [
            sys.executable,
            "-m",
            "backend.job",
            "--episode-id",
            str(state.episode_id),
            "--revision",
            str(state.revision),
            "--run-id",
            str(run.run_id),
            "--mode",
            run.mode.value,
        ]
        if self.settings.studio_mode == StudioMode.DEMO:
            args.append("--demo-replay")
        with self._lock:
            if key in self._processes:
                process = self._processes[key]
                return LaunchReceipt("accepted", f"local:{process.pid}")
            logdir = self.root / "jobs" / str(state.episode_id)
            logpath = logdir / f"{run.run_id}.log"
            try:
                logdir.mkdir(parents=True, exist_ok=True)
                with logpath.open("xb") as log:
                    # A known failed Popen means no accepted child. If the dispatcher
                    # disappears around launch, the create-only log makes retry uncertain.
                    process = subprocess.Popen(
                        args,
                        cwd=str(self.project_root),
                        env=self._env(),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=subprocess.STDOUT,
                        start_new_session=os.name != "nt",
                        creationflags=(
                            subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
                        ),
                    )
            except FileExistsError:
                return LaunchReceipt("unknown")
            except OSError:
                return LaunchReceipt("rejected")
            self._processes[key] = process
            return LaunchReceipt("accepted", f"local:{process.pid}")

    async def resolve_execution(self, state: EpisodeState) -> str | None:
        return None

    async def observed_exit_code(self, state: EpisodeState) -> int | None:
        def check() -> int | None:
            with self._lock:
                process = self._processes.get((state.episode_id, state.active_run_id))
                return process.poll() if process is not None else None

        return await asyncio.to_thread(check)
