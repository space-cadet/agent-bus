"""Pluggable CLI worker drivers for Agent Hub v3."""

from __future__ import annotations

from pathlib import Path

from agent_hub.drivers.agy import AgyDriver
from agent_hub.drivers.base import (
    AgentDriver,
    DriverError,
    DriverTurnRequest,
    DriverTurnResult,
    ExecutionCancelledError,
    SessionState,
    WorkspaceSpec,
    WorkspaceUnavailableError,
)
from agent_hub.drivers.claude import ClaudeDriver
from agent_hub.drivers.codex import CodexDriver

DRIVER_CLASSES: dict[str, type[AgentDriver]] = {
    "codex": CodexDriver,
    "claude": ClaudeDriver,
    "agy": AgyDriver,
}


def get_driver(
    name: str,
    *,
    command: list[str] | None = None,
    base_dir: Path | None = None,
) -> AgentDriver:
    key = str(name or "").strip().lower()
    cls = DRIVER_CLASSES.get(key)
    if cls is None:
        raise ValueError(f"Unsupported driver: {name!r} (expected one of {', '.join(sorted(DRIVER_CLASSES))})")
    return cls(command=command, base_dir=base_dir)


__all__ = [
    "AgentDriver",
    "AgyDriver",
    "ClaudeDriver",
    "CodexDriver",
    "DRIVER_CLASSES",
    "DriverError",
    "DriverTurnRequest",
    "DriverTurnResult",
    "ExecutionCancelledError",
    "SessionState",
    "WorkspaceSpec",
    "WorkspaceUnavailableError",
    "get_driver",
]
