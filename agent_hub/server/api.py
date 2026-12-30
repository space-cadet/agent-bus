"""FastAPI control plane for Agent Hub v3 (/api/v2/)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Depends, FastAPI, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse, StreamingResponse

from agent_hub import __version__
from agent_hub.server.auth import (
    LEGACY_SESSION_COOKIE_NAME,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    AuthPrincipal,
    AuthService,
    require_admin,
    require_host_or_owner,
    require_owner,
    require_worker_or_owner,
    verify_session_value,
)
from agent_hub.server.chats import ChatService
from agent_hub.server.config import ServerConfig, load_or_create_server_bootstrap
from agent_hub.server.directory import DirectoryService
from agent_hub.server.errors import ApiError
from agent_hub.server.events import EventHub, list_events_after
from agent_hub.server.jobs import JobService
from agent_hub.server.models import (
    AgentPatchRequest,
    AgentUpsertRequest,
    AliasCreateRequest,
    ChatCreateRequest,
    ChatPatchRequest,
    CredentialCreateRequest,
    DeviceRegisterRequest,
    HostCommandCreateRequest,
    HostCommandResultRequest,
    HostEnrollRequest,
    HostWorkspacesSyncRequest,
    JobCancelRequest,
    JobCompleteRequest,
    JobFailRequest,
    JobHeartbeatRequest,
    LockClaimRequest,
    LoginRequest,
    MarkReadRequest,
    MessageCreateRequest,
    ProjectCreateRequest,
    ProjectPatchRequest,
    ResetContextRequest,
    WorkerEnrollRequest,
    WorkerHeartbeatRequest,
)
from agent_hub.server.projects import ProjectService
from agent_hub.server.router import RouterService
from agent_hub.server.store import HubStore
from agent_hub.server.workers import HostAppChatService, WorkerService


@dataclass
class Services:
    config: ServerConfig
    store: HubStore
    events: EventHub
    auth: AuthService
    directory: DirectoryService
    projects: ProjectService
    chats: ChatService
    router: RouterService
    jobs: JobService
    workers: WorkerService
    app_chats: HostAppChatService


_JS_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.js$")


def _resolve_hub_dir(config: ServerConfig) -> Path:
    if config.hub_dir is not None:
        return config.hub_dir.expanduser().resolve()
    return (Path(__file__).resolve().parents[2] / "hub").resolve()


def _has_valid_owner_cookie(svc: Services, request: Request) -> bool:
    cookie_val = request.cookies.get(SESSION_COOKIE_NAME, "")
    if cookie_val and verify_session_value(svc.auth.session_secret, cookie_val, legacy=False):
        return True
    legacy_val = request.cookies.get(LEGACY_SESSION_COOKIE_NAME, "")
    return bool(legacy_val and verify_session_value(svc.auth.session_secret, legacy_val, legacy=True))


def _serve_hub_asset(path: Path, media_type: str, *, no_store: bool = False) -> FileResponse:
    if not path.is_file():
        raise ApiError(404, "not_found", "Web Hub asset not found")
    cache_hdr = "no-store" if no_store else "no-cache"
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": cache_hdr})


def _is_secure_cookie(config: ServerConfig, request: Request) -> bool:
    if config.cookie_secure is not None:
        return config.cookie_secure
    proto = request.headers.get("x-forwarded-proto", "")
    if proto.lower().startswith("https"):
        return True
    return request.url.scheme == "https"


def _event_visible_to(
    svc: Services,
    principal: AuthPrincipal,
    event: dict[str, Any],
) -> bool:
    if principal.is_owner:
        return True
    vis = str(event.get("visibility") or "admin")
    if vis == "admin":
        return False
    if vis == "global":
        return True
    aid = principal.agent_id or ""
    if not aid:
        return False
    chat_id = event.get("chat_id")
    if chat_id:
        with svc.store.read_conn() as conn:
            crow = conn.execute(
                "SELECT * FROM chats WHERE chat_id = ? AND deleted = 0", (chat_id,)
            ).fetchone()
            return bool(crow and svc.chats.can_access_chat(conn, principal, crow))
    project_id = event.get("project_id")
    if project_id:
        with svc.store.read_conn() as conn:
            return svc.projects.agent_has_project_access(conn, aid, str(project_id))
    return False


def _format_sse(event: dict[str, Any]) -> str:
    eid = event.get("event_id")
    etype = str(event.get("event_type") or "message")
    data = json.dumps(event, ensure_ascii=False)
    lines = []
    if eid is not None:
        lines.append(f"id: {eid}")
    lines.append(f"event: {etype}")
    lines.append(f"data: {data}")
    return "\n".join(lines) + "\n\n"


def create_app(config: ServerConfig | None = None) -> FastAPI:
    cfg = config or ServerConfig.from_env()
    bootstrap = load_or_create_server_bootstrap(cfg)
    store = HubStore(cfg.db_path)
    events = EventHub()
    auth = AuthService(store, session_secret=str(bootstrap["session_secret"]))
    directory = DirectoryService(store, worker_online_ttl_sec=cfg.worker_online_ttl_sec)
    projects = ProjectService(store, auth, events, host_online_ttl_sec=cfg.host_online_ttl_sec)
    chats = ChatService(store, events, max_a2a_hops_default=cfg.max_a2a_hops_default)
    router = RouterService(store, cfg, directory, events)
    jobs = JobService(store, cfg, events)
    workers = WorkerService(store, auth, cfg, events)
    app_chats = HostAppChatService(store, events)
    svc = Services(
        config=cfg,
        store=store,
        events=events,
        auth=auth,
        directory=directory,
        projects=projects,
        chats=chats,
        router=router,
        jobs=jobs,
        workers=workers,
        app_chats=app_chats,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        stop_event = asyncio.Event()

        async def _sweeper_loop() -> None:
            while not stop_event.is_set():
                try:
                    await asyncio.to_thread(svc.jobs.sweep_jobs)
                except Exception:
                    pass
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=cfg.sweeper_interval_sec)
                except asyncio.TimeoutError:
                    continue

        task = asyncio.create_task(_sweeper_loop())
        try:
            yield
        finally:
            stop_event.set()
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    app = FastAPI(title="Agent Hub API", version=__version__, lifespan=lifespan)
    app.state.services = svc

    @app.exception_handler(ApiError)
    async def _api_error_handler(req: Request, exc: ApiError) -> JSONResponse:
        if req.url.path.startswith("/api/") and not req.url.path.startswith("/api/v2/"):
            content: dict[str, Any] = {"error": exc.message, "code": exc.code}
            content.update(exc.extra)
            return JSONResponse(status_code=exc.status_code, content=content)
        return JSONResponse(status_code=exc.status_code, content=exc.to_payload())

    def current_principal(request: Request) -> AuthPrincipal:
        return svc.auth.authenticate_request(request)

    # -------------------- Web Hub v3 Static Routes --------------------
    hub_dir = _resolve_hub_dir(cfg)
    js_dir = (hub_dir / "js").resolve()

    @app.get("/", include_in_schema=False)
    def web_hub_root(request: Request) -> FileResponse:
        target = "v3.html" if _has_valid_owner_cookie(svc, request) else "v3-login.html"
        return _serve_hub_asset(hub_dir / target, "text/html; charset=utf-8", no_store=True)

    @app.get("/login.html", include_in_schema=False)
    def web_hub_login() -> FileResponse:
        return _serve_hub_asset(hub_dir / "v3-login.html", "text/html; charset=utf-8", no_store=True)

    @app.get("/manifest.json", include_in_schema=False)
    def web_hub_manifest() -> FileResponse:
        return _serve_hub_asset(hub_dir / "manifest-v3.json", "application/manifest+json")

    @app.get("/hub.css", include_in_schema=False)
    def web_hub_base_css() -> FileResponse:
        return _serve_hub_asset(hub_dir / "hub.css", "text/css; charset=utf-8")

    @app.get("/v3.css", include_in_schema=False)
    def web_hub_v3_css() -> FileResponse:
        return _serve_hub_asset(hub_dir / "v3.css", "text/css; charset=utf-8")

    @app.get("/icon.svg", include_in_schema=False)
    def web_hub_icon() -> FileResponse:
        return _serve_hub_asset(hub_dir / "icon.svg", "image/svg+xml")

    @app.get("/js/{filename:path}", include_in_schema=False)
    def web_hub_js(filename: str) -> FileResponse:
        if not _JS_FILENAME_RE.match(filename):
            raise ApiError(404, "not_found", "Web Hub script not found")
        candidate = (js_dir / filename).resolve()
        if candidate.parent != js_dir or not candidate.is_relative_to(js_dir):
            raise ApiError(404, "not_found", "Web Hub script not found")
        return _serve_hub_asset(candidate, "application/javascript; charset=utf-8")

    # -------------------- Health --------------------
    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"ok": True, "service": "agent-hub", "version": __version__}

    # -------------------- Auth & Devices --------------------
    @app.post("/api/v2/auth/login")
    def login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
        principal = svc.auth.authenticate_login_token(body.token)
        cookie_val = svc.auth.issue_session_cookie_value()
        response.set_cookie(
            key=SESSION_COOKIE_NAME,
            value=cookie_val,
            max_age=SESSION_TTL_SEC,
            path="/",
            httponly=True,
            samesite="strict",
            secure=_is_secure_cookie(cfg, request),
        )
        return {"ok": True, "principal": principal.to_public()}

    @app.post("/api/v2/auth/logout")
    def logout(response: Response) -> dict[str, Any]:
        response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
        return {"ok": True}

    @app.get("/api/v2/auth/me")
    def auth_me(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        return {"principal": principal.to_public()}

    @app.post("/api/v2/auth/pairing-codes")
    def create_pairing_code(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        code, expires_at = svc.auth.pairing.create()
        public_url = cfg.public_url or str(bootstrap.get("public_url") or "")
        return {
            "code": code,
            "expires_at": expires_at,
            "pair_uri": f"agenthub://pair?url={public_url}&code={code}" if public_url else f"agenthub://pair?code={code}",
        }

    @app.post("/api/v2/auth/devices/register")
    def register_device(body: DeviceRegisterRequest) -> dict[str, Any]:
        device, token = svc.auth.register_device(
            code=body.code,
            device_id=body.device_id,
            name=body.name,
            platform=body.platform,
            version=body.version,
        )
        return {"device": device, "token": token}

    @app.get("/api/v2/auth/devices")
    def list_devices(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return {"devices": svc.auth.list_devices()}

    @app.delete("/api/v2/auth/devices/{device_id}")
    def remove_device(device_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.auth.remove_device(device_id)

    @app.get("/api/v2/auth/credentials")
    def list_credentials(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_admin(principal)
        return {"credentials": svc.auth.list_credentials()}

    @app.post("/api/v2/auth/credentials")
    def create_credential(body: CredentialCreateRequest, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_admin(principal)
        rec, raw = svc.auth.create_credential(
            role=body.role,
            display_name=body.display_name,
            agent_id=body.agent_id,
            host_id=body.host_id,
            label=body.label,
            scopes=body.scopes,
        )
        return {"credential": rec, "token": raw}

    @app.delete("/api/v2/auth/credentials/{credential_id}")
    def revoke_credential(credential_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_admin(principal)
        return svc.auth.revoke_credential(credential_id)

    # -------------------- Directory --------------------
    @app.get("/api/v2/directory")
    def get_directory(
        include_inactive: bool = False,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        agents = svc.directory.list_agents(
            include_inactive=bool(include_inactive and principal.is_owner),
            include_aliases=principal.is_owner,
        )
        return {"agents": agents}

    @app.post("/api/v2/directory/agents")
    def upsert_agent(body: AgentUpsertRequest, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        agent = svc.directory.upsert_agent(
            agent_id=body.agent_id,
            display_name=body.display_name,
            kind=body.kind,
            description=body.description,
            capabilities=body.capabilities,
            is_cloud=body.is_cloud,
            active=body.active,
        )
        return {"agent": agent}

    @app.patch("/api/v2/directory/agents/{agent_id}")
    def patch_agent(
        agent_id: str,
        body: AgentPatchRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        return {"agent": svc.directory.update_agent(agent_id, body.model_dump(exclude_unset=True))}

    @app.post("/api/v2/directory/aliases")
    def add_alias(body: AliasCreateRequest, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.directory.add_alias(body.alias, body.agent_id)

    @app.delete("/api/v2/directory/aliases/{alias}")
    def remove_alias(alias: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.directory.remove_alias(alias)

    # -------------------- Overview, Inbox & Search --------------------
    @app.get("/api/v2/overview")
    def get_overview(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        projs = svc.projects.list_projects_for(principal)
        chat_list = svc.chats.list_chats_for(principal, limit=200)
        unread_total = sum(int(c.get("unread_count") or 0) for c in chat_list)
        open_jobs = svc.jobs.list_jobs_for(principal, limit=200)
        counts: dict[str, int] = {}
        attention: list[dict[str, Any]] = []
        for j in open_jobs:
            st = j["state"]
            counts[st] = counts.get(st, 0) + 1
            if st in ("failed", "timed_out", "deferred"):
                attention.append(
                    {
                        "job_id": j["job_id"],
                        "chat_id": j["chat_id"],
                        "agent_id": j["agent_id"],
                        "state": st,
                        "error_class": j["error_class"],
                    }
                )
        return {
            "project_count": len(projs),
            "chat_count": len(chat_list),
            "unread_count": unread_total,
            "job_counts": counts,
            "attention": attention[:20],
        }

    @app.get("/api/v2/inbox")
    def get_inbox(
        limit: int = Query(default=50, ge=1, le=200),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        active_chats = [
            c for c in svc.chats.list_chats_for(principal, limit=limit)
            if int(c.get("unread_count") or 0) > 0
        ]
        pending_jobs = svc.jobs.list_jobs_for(principal, limit=limit)
        open_jobs = [j for j in pending_jobs if j["state"] in ("queued", "deferred", "claimed", "running")]
        return {"unread_chats": active_chats, "jobs": open_jobs}

    @app.get("/api/v2/search")
    def search_messages(
        q: str = Query(min_length=1),
        project_id: str | None = None,
        chat_id: str | None = None,
        limit: int = Query(default=50, ge=1, le=200),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        results = svc.chats.search_messages(
            principal, q, project_id=project_id, chat_id=chat_id, limit=limit
        )
        return {"query": q, "results": results}

    # -------------------- Projects & Locks --------------------
    @app.get("/api/v2/projects")
    def list_projects(
        include_archived: bool = False,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return {"projects": svc.projects.list_projects_for(principal, include_archived=include_archived)}

    @app.post("/api/v2/projects")
    def create_project(body: ProjectCreateRequest, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return {"project": svc.projects.register_project(body.model_dump(exclude_none=False))}

    @app.get("/api/v2/projects/{project_id}")
    def get_project(project_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        return {"project": svc.projects.get_project_for(principal, project_id)}

    @app.patch("/api/v2/projects/{project_id}")
    def patch_project(
        project_id: str,
        body: ProjectPatchRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        return {"project": svc.projects.update_project(project_id, body.model_dump(exclude_unset=True))}

    @app.delete("/api/v2/projects/{project_id}")
    def delete_project(project_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.projects.remove_project(project_id)

    @app.get("/api/v2/projects/{project_id}/locks")
    def list_locks(project_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        return {"locks": svc.chats.list_locks(principal, project_id)}

    @app.post("/api/v2/projects/{project_id}/locks")
    def claim_lock(
        project_id: str,
        body: LockClaimRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        svc.projects.get_project_for(principal, project_id)
        lock = svc.chats.claim_lock(
            principal,
            project_id,
            resource=body.resource,
            reason=body.reason,
            ttl_sec=body.ttl_sec,
        )
        return {"lock": lock}

    @app.delete("/api/v2/projects/{project_id}/locks/{resource:path}")
    def release_lock(
        project_id: str,
        resource: str,
        force: bool = False,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return svc.chats.release_lock(principal, project_id, resource, force=force)

    # -------------------- Chats & Messages --------------------
    @app.get("/api/v2/chats")
    def list_chats(
        project_id: str | None = None,
        standalone_only: bool = False,
        include_archived: bool = False,
        limit: int = Query(default=100, ge=1, le=500),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return {
            "chats": svc.chats.list_chats_for(
                principal,
                project_id=project_id,
                standalone_only=standalone_only,
                include_archived=include_archived,
                limit=limit,
            )
        }

    @app.post("/api/v2/chats")
    def create_chat(body: ChatCreateRequest, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return {"chat": svc.chats.create_chat(body.model_dump(exclude_unset=True))}

    @app.get("/api/v2/chats/{chat_id}")
    def get_chat(chat_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        return {"chat": svc.chats.get_chat_for(principal, chat_id)}

    @app.patch("/api/v2/chats/{chat_id}")
    def patch_chat(
        chat_id: str,
        body: ChatPatchRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        return {"chat": svc.chats.update_chat(chat_id, body.model_dump(exclude_unset=True))}

    @app.delete("/api/v2/chats/{chat_id}")
    def delete_chat(chat_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.chats.delete_chat(chat_id)

    @app.post("/api/v2/chats/{chat_id}/reset-context")
    def reset_context(
        chat_id: str,
        body: ResetContextRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        return svc.chats.reset_context(chat_id, body.agent_id)

    @app.get("/api/v2/chats/{chat_id}/messages")
    def list_messages(
        chat_id: str,
        after_seq: int | None = None,
        before_seq: int | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return svc.chats.list_messages(
            principal, chat_id, after_seq=after_seq, before_seq=before_seq, limit=limit
        )

    @app.post("/api/v2/chats/{chat_id}/messages")
    def post_message(
        chat_id: str,
        body: MessageCreateRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return svc.router.post_message(principal, chat_id, body.model_dump())

    @app.post("/api/v2/chats/{chat_id}/read")
    def mark_read(
        chat_id: str,
        body: MarkReadRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return svc.chats.mark_read(principal, chat_id, body.seq)

    @app.get("/api/v2/chats/{chat_id}/export")
    def export_chat(chat_id: str, principal: AuthPrincipal = Depends(current_principal)) -> PlainTextResponse:
        svc.chats.get_chat_for(principal, chat_id)
        try:
            md = svc.store.export_chat_markdown(chat_id)
        except LookupError as exc:
            raise ApiError(404, "chat_not_found", str(exc)) from exc
        return PlainTextResponse(md, media_type="text/markdown; charset=utf-8")

    # -------------------- Jobs --------------------
    @app.get("/api/v2/jobs")
    def list_jobs(
        chat_id: str | None = None,
        project_id: str | None = None,
        agent_id: str | None = None,
        state: str | None = None,
        limit: int = Query(default=100, ge=1, le=500),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return {
            "jobs": svc.jobs.list_jobs_for(
                principal,
                chat_id=chat_id,
                project_id=project_id,
                agent_id=agent_id,
                state=state,
                limit=limit,
            )
        }

    @app.get("/api/v2/jobs/{job_id}")
    def get_job(job_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        return {"job": svc.jobs.get_job_for(principal, job_id)}

    @app.post("/api/v2/jobs/{job_id}/cancel")
    def cancel_job(
        job_id: str,
        body: JobCancelRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        return {"job": svc.jobs.cancel_job(principal, job_id, reason=body.reason)}

    @app.post("/api/v2/jobs/{job_id}/retry")
    def retry_job(job_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        return {"job": svc.jobs.retry_job(principal, job_id)}

    @app.post("/api/v2/jobs/{job_id}/heartbeat")
    def heartbeat_job(
        job_id: str,
        body: JobHeartbeatRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_worker_or_owner(principal, body.worker_id)
        return svc.jobs.heartbeat_job(
            job_id,
            body.worker_id,
            body.lease_token,
            state=body.state,
            progress_note=body.progress_note,
        )

    @app.post("/api/v2/jobs/{job_id}/complete")
    def complete_job(
        job_id: str,
        body: JobCompleteRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_worker_or_owner(principal, body.worker_id)
        return {
            "job": svc.jobs.complete_job(
                job_id, body.worker_id, body.lease_token, body.result_message_id
            )
        }

    @app.post("/api/v2/jobs/{job_id}/fail")
    def fail_job(
        job_id: str,
        body: JobFailRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_worker_or_owner(principal, body.worker_id)
        return {
            "job": svc.jobs.fail_job(
                job_id,
                body.worker_id,
                body.lease_token,
                error_class=body.error_class,
                error_code=body.error_code,
                error_message=body.error_message,
                pre_execution=body.pre_execution,
                retry_after=body.retry_after,
            )
        }

    # -------------------- Workers & Telemetry --------------------
    @app.get("/api/v2/workers")
    def list_workers(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return {"workers": svc.workers.list_workers()}

    @app.post("/api/v2/workers")
    def enroll_worker(body: WorkerEnrollRequest, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.workers.enroll_worker(body.model_dump())

    @app.post("/api/v2/workers/{worker_id}/heartbeat")
    def worker_heartbeat(
        worker_id: str,
        body: WorkerHeartbeatRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_worker_or_owner(principal, worker_id)
        return svc.workers.heartbeat(worker_id, body.model_dump(exclude_unset=True))

    @app.post("/api/v2/workers/{worker_id}/claim")
    def worker_claim(worker_id: str, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_worker_or_owner(principal, worker_id)
        return {"job": svc.jobs.claim_next_job(worker_id)}

    @app.get("/api/v2/workers/{worker_id}/stream")
    async def worker_stream(
        worker_id: str,
        once: int = 0,
        timeout_sec: float = Query(default=25.0, ge=0.1, le=300.0),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> StreamingResponse:
        require_worker_or_owner(principal, worker_id)
        # Ensure worker exists before opening stream
        with svc.store.read_conn() as conn:
            wrow = conn.execute(
                "SELECT agent_id FROM workers WHERE worker_id = ?", (worker_id,)
            ).fetchone()
            if not wrow:
                raise ApiError(404, "worker_not_found", f"Worker not found: {worker_id}")
            worker_agent_id = str(wrow["agent_id"])

        async def _gen() -> AsyncIterator[str]:
            sid, q = svc.events.subscribe()
            deadline = time.monotonic() + timeout_sec
            try:
                job = await asyncio.to_thread(svc.jobs.claim_next_job, worker_id)
                if job is not None:
                    yield f"event: job\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
                    if once:
                        return
                while time.monotonic() < deadline:
                    wait = max(0.05, min(15.0, deadline - time.monotonic()))
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=wait)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    etype = str(ev.get("event_type") or "")
                    payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                    if etype == "job.cancelled":
                        ev_wid = payload.get("worker_id")
                        ev_aid = payload.get("agent_id")
                        if ev_wid == worker_id or (ev_wid is None and ev_aid in (None, worker_agent_id)):
                            yield f"event: cancel\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                    should_try_claim = (
                        (etype == "job.queued" and payload.get("agent_id") in (None, worker_agent_id))
                        or (
                            etype == "job.updated"
                            and payload.get("state") in ("queued", "succeeded", "failed", "timed_out", "cancelled")
                        )
                    )
                    if should_try_claim:
                        job = await asyncio.to_thread(svc.jobs.claim_next_job, worker_id)
                        if job is not None:
                            yield f"event: job\ndata: {json.dumps(job, ensure_ascii=False)}\n\n"
                            if once:
                                return
                if once:
                    yield ": empty\n\n"
            finally:
                svc.events.unsubscribe(sid)

        return StreamingResponse(_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    @app.get("/api/v2/telemetry")
    def get_telemetry(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.workers.get_telemetry()

    # -------------------- Hosts & Owner-Only App Chats --------------------
    @app.get("/api/v2/hosts")
    def list_hosts(principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return {"hosts": svc.projects.list_hosts()}

    @app.post("/api/v2/hosts")
    def enroll_host(body: HostEnrollRequest, principal: AuthPrincipal = Depends(current_principal)) -> dict[str, Any]:
        require_owner(principal)
        return svc.projects.enroll_host(host_id=body.host_id, label=body.label, max_mode=body.max_mode)

    @app.post("/api/v2/hosts/{host_id}/workspaces")
    def sync_host_workspaces(
        host_id: str,
        body: HostWorkspacesSyncRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_host_or_owner(principal, host_id)
        return svc.projects.sync_host_workspaces(host_id, body.model_dump())

    @app.post("/api/v2/hosts/{host_id}/app-chats")
    def sync_host_app_chats(
        host_id: str,
        payload: dict[str, Any],
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_host_or_owner(principal, host_id)
        return svc.app_chats.sync_app_chats(host_id, payload)

    @app.post("/api/v2/hosts/{host_id}/commands/poll")
    async def poll_host_command(
        host_id: str,
        timeout_sec: float = Query(default=0.0, ge=0.0, le=60.0),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_host_or_owner(principal, host_id)
        cmd = await asyncio.to_thread(svc.app_chats.poll_command, host_id)
        if cmd is not None or timeout_sec <= 0:
            return {"command": cmd}
        sid, q = svc.events.subscribe()
        deadline = time.monotonic() + timeout_sec
        try:
            # Re-check once after subscribing so queued commands cannot be missed.
            cmd = await asyncio.to_thread(svc.app_chats.poll_command, host_id)
            if cmd is not None:
                return {"command": cmd}
            while time.monotonic() < deadline:
                wait = max(0.05, min(15.0, deadline - time.monotonic()))
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=wait)
                except asyncio.TimeoutError:
                    continue
                payload = ev.get("payload") if isinstance(ev.get("payload"), dict) else {}
                if ev.get("event_type") == "host.command_queued" and payload.get("host_id") == host_id:
                    cmd = await asyncio.to_thread(svc.app_chats.poll_command, host_id)
                    if cmd is not None:
                        return {"command": cmd}
            return {"command": None}
        finally:
            svc.events.unsubscribe(sid)

    @app.post("/api/v2/hosts/{host_id}/commands/{command_id}/result")
    def complete_host_command(
        host_id: str,
        command_id: int,
        body: HostCommandResultRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_host_or_owner(principal, host_id)
        return {
            "command": svc.app_chats.complete_command(
                host_id, command_id, ok=body.ok, result=body.result, error=body.error
            )
        }

    @app.get("/api/v2/host/app-chats")
    def get_app_chats(
        host_id: str | None = None,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        return svc.app_chats.get_app_chats(host_id=host_id)

    @app.post("/api/v2/host/commands")
    def create_host_command(
        body: HostCommandCreateRequest,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        cmd = svc.app_chats.create_command(
            host_id=body.host_id,
            app=body.app,
            action=body.action,
            payload=body.payload,
            ttl_sec=body.ttl_sec,
        )
        return {"command": cmd}

    @app.get("/api/v2/host/commands/{command_id}")
    def get_host_command(
        command_id: int,
        principal: AuthPrincipal = Depends(current_principal),
    ) -> dict[str, Any]:
        require_owner(principal)
        return {"command": svc.app_chats.get_command(command_id)}

    # -------------------- SSE Events Stream --------------------
    @app.get("/api/v2/events/stream")
    async def events_stream(
        request: Request,
        last_event_id: int | None = None,
        max_events: int | None = Query(default=None, ge=1, le=500),
        timeout_sec: float = Query(default=25.0, ge=0.1, le=300.0),
        principal: AuthPrincipal = Depends(current_principal),
    ) -> StreamingResponse:
        header_eid = request.headers.get("last-event-id", "").strip()
        cursor = last_event_id
        if cursor is None and header_eid:
            try:
                cursor = int(header_eid)
            except ValueError:
                cursor = None

        async def _gen() -> AsyncIterator[str]:
            sent = 0
            last_seen = cursor or 0
            sid, q = svc.events.subscribe()
            deadline = time.monotonic() + timeout_sec
            try:
                if cursor is not None:
                    with svc.store.read_conn() as conn:
                        replay = list_events_after(conn, cursor, limit=200)
                    for ev in replay:
                        last_seen = max(last_seen, int(ev["event_id"]))
                        if not _event_visible_to(svc, principal, ev):
                            continue
                        yield _format_sse(ev)
                        sent += 1
                        if max_events is not None and sent >= max_events:
                            return
                else:
                    yield ": connected\n\n"
                while time.monotonic() < deadline:
                    wait = max(0.05, min(15.0, deadline - time.monotonic()))
                    try:
                        ev = await asyncio.wait_for(q.get(), timeout=wait)
                    except asyncio.TimeoutError:
                        yield ": keepalive\n\n"
                        continue
                    eid = int(ev.get("event_id") or 0)
                    if eid and eid <= last_seen:
                        continue
                    last_seen = max(last_seen, eid)
                    if not _event_visible_to(svc, principal, ev):
                        continue
                    yield _format_sse(ev)
                    sent += 1
                    if max_events is not None and sent >= max_events:
                        return
            finally:
                svc.events.unsubscribe(sid)

        return StreamingResponse(_gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})

    if cfg.enable_compat_v1:
        from agent_hub.server.compat_v1 import register_compat_v1_routes

        register_compat_v1_routes(app, svc, bootstrap=bootstrap)

    return app
