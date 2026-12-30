"""Pydantic v2 request models for Agent Hub v3 /api/v2/ endpoints."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

WorkspaceMode = Literal["chat_only", "read_only", "read_write"]
ProjectKind = Literal["workspace", "discussion"]
MembershipMode = Literal["inherit", "custom", "all"]
AutonomyMode = Literal["auto", "ask", "manual"]
ChatStatus = Literal["open", "resolved", "parked"]
MessageKind = Literal[
    "chat",
    "handoff",
    "question",
    "result",
    "system_event",
    "proposal",
    "critique",
    "instruction",
    "note",
]
ErrorClass = Literal[
    "transient",
    "rate_limited",
    "auth_required",
    "workspace_unavailable",
    "revoked",
    "timeout",
    "cancelled",
    "skipped",
    "internal",
]
RoleKind = Literal["admin", "device", "agent", "worker", "host"]
WorkerState = Literal["idle", "busy", "offline", "auth_required", "error"]
AppChatApp = Literal["codex", "agy-cli", "agy-desktop", "claude"]
AppChatAction = Literal["refresh", "read", "start", "send", "stop", "archive", "rename"]


class LoginRequest(BaseModel):
    token: str = Field(min_length=1)


class DeviceRegisterRequest(BaseModel):
    code: str = Field(min_length=4)
    device_id: str = Field(min_length=3, max_length=80)
    name: str = ""
    platform: str = "unknown"
    version: str = ""


class CredentialCreateRequest(BaseModel):
    role: RoleKind
    display_name: str = ""
    agent_id: str | None = None
    host_id: str | None = None
    label: str = ""
    scopes: list[str] = Field(default_factory=list)


class AgentUpsertRequest(BaseModel):
    agent_id: str = Field(min_length=1, max_length=80)
    display_name: str = Field(min_length=1, max_length=80)
    kind: Literal["human", "agent"] = "agent"
    description: str = ""
    capabilities: dict[str, Any] = Field(default_factory=dict)
    is_cloud: bool = False
    active: bool = True


class AgentPatchRequest(BaseModel):
    display_name: str | None = None
    description: str | None = None
    capabilities: dict[str, Any] | None = None
    is_cloud: bool | None = None
    active: bool | None = None


class AliasCreateRequest(BaseModel):
    alias: str = Field(min_length=1, max_length=80)
    agent_id: str = Field(min_length=1, max_length=80)


class HostEnrollRequest(BaseModel):
    host_id: str = Field(min_length=1, max_length=120)
    label: str = ""
    max_mode: WorkspaceMode = "read_only"


class HostWorkspacesSyncRequest(BaseModel):
    label: str | None = None
    max_mode: WorkspaceMode = "read_only"
    workspaces: list[dict[str, Any]] = Field(default_factory=list)


class ProjectCreateRequest(BaseModel):
    project_id: str | None = None
    slug: str | None = None
    title: str = ""
    host_id: str | None = None
    host: str | None = None
    kind: ProjectKind = "workspace"
    default_team: list[str] = Field(default_factory=list)
    workspace_auth: dict[str, WorkspaceMode] | None = None


class ProjectPatchRequest(BaseModel):
    title: str | None = None
    archived: bool | None = None
    default_team: list[str] | None = None
    workspace_auth: dict[str, WorkspaceMode] | None = None


class ChatCreateRequest(BaseModel):
    project_id: str | None = None
    slug: str | None = None
    title: str = ""
    membership_mode: MembershipMode | None = None
    participants: list[str] | None = None
    autonomy: AutonomyMode = "auto"
    human_broadcast: bool = True
    max_a2a_hops: int = Field(default=6, ge=0, le=50)


class ChatPatchRequest(BaseModel):
    project_id: str | None = None
    title: str | None = None
    membership_mode: MembershipMode | None = None
    participants: list[str] | None = None
    autonomy: AutonomyMode | None = None
    human_broadcast: bool | None = None
    max_a2a_hops: int | None = Field(default=None, ge=0, le=50)
    status: ChatStatus | None = None
    pinned: bool | None = None
    archived: bool | None = None


class ResetContextRequest(BaseModel):
    agent_id: str | None = None


class MessageCreateRequest(BaseModel):
    body: str = Field(min_length=1)
    to: str | list[str] | None = None
    kind: MessageKind = "chat"
    subject: str = ""
    reply_to_message_id: str | None = None
    refs: list[str] = Field(default_factory=list)


class MarkReadRequest(BaseModel):
    seq: int = Field(ge=0)


class LockClaimRequest(BaseModel):
    resource: str = Field(min_length=1)
    reason: str = ""
    ttl_sec: int = Field(default=1800, ge=30, le=86400)


class JobCancelRequest(BaseModel):
    reason: str = ""


class JobHeartbeatRequest(BaseModel):
    worker_id: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)
    state: Literal["claimed", "running"] | None = None
    progress_note: str | None = None


class JobCompleteRequest(BaseModel):
    worker_id: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)
    result_message_id: str = Field(min_length=1)


class JobFailRequest(BaseModel):
    worker_id: str = Field(min_length=1)
    lease_token: str = Field(min_length=1)
    error_class: ErrorClass
    error_code: str = ""
    error_message: str = ""
    pre_execution: bool = False
    retry_after: float | None = None


class WorkerEnrollRequest(BaseModel):
    worker_id: str = Field(min_length=1, max_length=120)
    agent_id: str = Field(min_length=1, max_length=80)
    host_id: str | None = None
    location: str = "local"
    projects: list[str] = Field(default_factory=lambda: ["*"])
    capabilities: dict[str, Any] = Field(default_factory=dict)


class WorkerHeartbeatRequest(BaseModel):
    state: WorkerState | None = None
    auth_required: bool | None = None
    auth_error: str | None = None
    capabilities: dict[str, Any] | None = None
    projects: list[str] | None = None
    telemetry: dict[str, Any] | None = None


class HostCommandCreateRequest(BaseModel):
    host_id: str = Field(min_length=1, max_length=120)
    app: AppChatApp
    action: AppChatAction
    payload: dict[str, Any] = Field(default_factory=dict)
    ttl_sec: float = Field(default=120.0, ge=10.0, le=600.0)


class HostCommandResultRequest(BaseModel):
    ok: bool = True
    result: Any = None
    error: str = ""
