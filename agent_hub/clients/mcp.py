"""Strictly stateless, zero-dependency stdlib MCP stdio server for Agent Hub v3.

Never imports agent_hub.server, never reads AGENT_BUS_BRIDGE_CONFIG, never spawns
background workers, and never holds singleton worker locks.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.parse
from typing import Any, Callable

from agent_hub import __version__
from agent_hub.clients.http import HubClient, HubHttpError, default_base_dir, resolve_token

SUPPORTED_PROTOCOLS = {"2024-11-05", "2025-03-26", "2025-06-18", "2025-11-25"}
MCP_USER_AGENT = "agent-hub-mcp/3.0"


def _tool_spec(name: str, description: str, properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required or [],
        },
    }


TOOLS_SPEC: list[dict[str, Any]] = [
    _tool_spec(
        "list_agents",
        "List canonical agents in the directory with online status and capabilities.",
        {"include_inactive": {"type": "boolean", "description": "Include inactive agents (owner only)."}},
    ),
    _tool_spec(
        "list_projects",
        "List projects visible to this principal.",
        {"include_archived": {"type": "boolean", "description": "Include archived projects."}},
    ),
    _tool_spec(
        "list_chats",
        "List chats visible to this principal, optionally filtered by project or standalone.",
        {
            "project_id": {"type": "string", "description": "Optional project ID/slug."},
            "standalone_only": {"type": "boolean", "description": "Return only standalone chats."},
            "include_archived": {"type": "boolean", "description": "Include archived chats."},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
    ),
    _tool_spec(
        "get_chat",
        "Get metadata, effective members, autonomy, and unread counts for a chat.",
        {"chat_id": {"type": "string", "description": "Chat ULID."}},
        required=["chat_id"],
    ),
    _tool_spec(
        "read_chat",
        "Read ordered messages from a chat thread.",
        {
            "chat_id": {"type": "string", "description": "Chat ULID."},
            "after_seq": {"type": "integer", "minimum": 0},
            "before_seq": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": 500},
        },
        required=["chat_id"],
    ),
    _tool_spec(
        "post_message",
        "Post a message to a chat using canonical recipient IDs (or 'all').",
        {
            "chat_id": {"type": "string", "description": "Chat ULID."},
            "body": {"type": "string", "description": "Message body (Markdown supported)."},
            "to": {
                "description": "Canonical recipient ID(s) or 'all'.",
                "oneOf": [
                    {"type": "string"},
                    {"type": "array", "items": {"type": "string"}},
                ],
            },
            "kind": {
                "type": "string",
                "enum": ["chat", "handoff", "question", "result", "proposal", "critique", "instruction", "note"],
            },
            "subject": {"type": "string"},
            "reply_to_message_id": {"type": "string"},
            "refs": {"type": "array", "items": {"type": "string"}},
        },
        required=["chat_id", "body"],
    ),
    _tool_spec(
        "check_inbox",
        "Return unread chats and open jobs visible to this principal.",
        {"limit": {"type": "integer", "minimum": 1, "maximum": 200}},
    ),
    _tool_spec(
        "search_messages",
        "Full-text search across messages visible to this principal.",
        {
            "q": {"type": "string", "description": "Search query."},
            "project_id": {"type": "string"},
            "chat_id": {"type": "string"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 200},
        },
        required=["q"],
    ),
    _tool_spec(
        "get_job",
        "Inspect status, lease, attempts, and error class for a job.",
        {"job_id": {"type": "string", "description": "Job ULID."}},
        required=["job_id"],
    ),
    _tool_spec(
        "cancel_job",
        "Cancel an open job.",
        {
            "job_id": {"type": "string", "description": "Job ULID."},
            "reason": {"type": "string"},
        },
        required=["job_id"],
    ),
    _tool_spec(
        "claim_lock",
        "Acquire or refresh an advisory lock on a project resource.",
        {
            "project_id": {"type": "string"},
            "resource": {"type": "string"},
            "reason": {"type": "string"},
            "ttl_sec": {"type": "integer", "minimum": 30, "maximum": 86400},
        },
        required=["project_id", "resource"],
    ),
    _tool_spec(
        "release_lock",
        "Release an advisory lock on a project resource.",
        {
            "project_id": {"type": "string"},
            "resource": {"type": "string"},
            "force": {"type": "boolean", "description": "Force unlock (owner only)."},
        },
        required=["project_id", "resource"],
    ),
    _tool_spec(
        "get_overview",
        "Return compact project/chat/unread/job counts and attention items.",
        {},
    ),
    _tool_spec(
        "get_help",
        "Return Agent Hub v3 MCP usage guidance and canonical addressing rules.",
        {},
    ),
]

TOOL_NAMES = {t["name"] for t in TOOLS_SPEC}


def _help_payload(agent_name: str) -> dict[str, Any]:
    return {
        "service": "agent-hub-mcp",
        "version": __version__,
        "agent": agent_name or "unknown",
        "stateless": True,
        "rules": [
            "Call list_agents() to discover canonical recipient IDs before addressing someone.",
            "post_message rejects unknown names and raw aliases with 400 invalid_recipients and room-scoped allowed_recipients hints.",
            "Agents only see projects, chats, search results, and jobs they are authorized to access.",
            "Use get_job() / cancel_job() to inspect or stop queued/running jobs.",
            "This MCP server is strictly stateless and never embeds or spawns background workers.",
        ],
        "tools": sorted(TOOL_NAMES),
    }


def _build_default_client() -> HubClient:
    url = os.environ.get("AGENT_HUB_URL", "").strip()
    if not url:
        raise RuntimeError("Set AGENT_HUB_URL to the Agent Hub v3 server URL")
    base_dir = default_base_dir()
    agent = os.environ.get("AGENT_NAME", "").strip().lower() or None
    return HubClient(
        url,
        lambda: resolve_token(agent=agent, base_dir=base_dir),
        user_agent=MCP_USER_AGENT,
        timeout=30.0,
    )


class McpServer:
    """Stateless JSON-RPC 2.0 MCP dispatcher backed by HubClient (/api/v2/)."""

    def __init__(self, client: HubClient | None = None, *, agent_name: str | None = None) -> None:
        self._client = client
        self.agent_name = (agent_name or os.environ.get("AGENT_NAME") or "").strip().lower()
        self._dispatch: dict[str, Callable[[dict[str, Any]], Any]] = {
            "list_agents": self._list_agents,
            "list_projects": self._list_projects,
            "list_chats": self._list_chats,
            "get_chat": self._get_chat,
            "read_chat": self._read_chat,
            "post_message": self._post_message,
            "check_inbox": self._check_inbox,
            "search_messages": self._search_messages,
            "get_job": self._get_job,
            "cancel_job": self._cancel_job,
            "claim_lock": self._claim_lock,
            "release_lock": self._release_lock,
            "get_overview": self._get_overview,
            "get_help": lambda _args: _help_payload(self.agent_name),
        }

    def _get_client(self) -> HubClient:
        if self._client is None:
            self._client = _build_default_client()
        return self._client

    def _list_agents(self, args: dict[str, Any]) -> Any:
        return self._get_client().get(
            "/api/v2/directory",
            params={"include_inactive": bool(args["include_inactive"])} if "include_inactive" in args else None,
        )

    def _list_projects(self, args: dict[str, Any]) -> Any:
        return self._get_client().get(
            "/api/v2/projects",
            params={"include_archived": bool(args["include_archived"])} if "include_archived" in args else None,
        )

    def _list_chats(self, args: dict[str, Any]) -> Any:
        params: dict[str, Any] = {}
        for k in ("project_id", "standalone_only", "include_archived", "limit"):
            if k in args and args[k] is not None:
                params[k] = args[k]
        return self._get_client().get("/api/v2/chats", params=params or None)

    def _get_chat(self, args: dict[str, Any]) -> Any:
        cid = urllib.parse.quote(str(args["chat_id"]), safe="")
        return self._get_client().get(f"/api/v2/chats/{cid}")

    def _read_chat(self, args: dict[str, Any]) -> Any:
        cid = urllib.parse.quote(str(args["chat_id"]), safe="")
        params = {k: args[k] for k in ("after_seq", "before_seq", "limit") if k in args and args[k] is not None}
        return self._get_client().get(f"/api/v2/chats/{cid}/messages", params=params or None)

    def _post_message(self, args: dict[str, Any]) -> Any:
        cid = urllib.parse.quote(str(args["chat_id"]), safe="")
        body: dict[str, Any] = {"body": args["body"]}
        for k in ("to", "kind", "subject", "reply_to_message_id", "refs"):
            if k in args and args[k] is not None:
                body[k] = args[k]
        return self._get_client().post(f"/api/v2/chats/{cid}/messages", body)

    def _check_inbox(self, args: dict[str, Any]) -> Any:
        params = {"limit": args["limit"]} if args.get("limit") is not None else None
        return self._get_client().get("/api/v2/inbox", params=params)

    def _search_messages(self, args: dict[str, Any]) -> Any:
        params: dict[str, Any] = {"q": args["q"]}
        for k in ("project_id", "chat_id", "limit"):
            if k in args and args[k] is not None:
                params[k] = args[k]
        return self._get_client().get("/api/v2/search", params=params)

    def _get_job(self, args: dict[str, Any]) -> Any:
        jid = urllib.parse.quote(str(args["job_id"]), safe="")
        return self._get_client().get(f"/api/v2/jobs/{jid}")

    def _cancel_job(self, args: dict[str, Any]) -> Any:
        jid = urllib.parse.quote(str(args["job_id"]), safe="")
        return self._get_client().post(f"/api/v2/jobs/{jid}/cancel", {"reason": str(args.get("reason") or "")})

    def _claim_lock(self, args: dict[str, Any]) -> Any:
        pid = urllib.parse.quote(str(args["project_id"]), safe="")
        body: dict[str, Any] = {"resource": args["resource"]}
        if args.get("reason") is not None:
            body["reason"] = str(args["reason"])
        if args.get("ttl_sec") is not None:
            body["ttl_sec"] = int(args["ttl_sec"])
        return self._get_client().post(f"/api/v2/projects/{pid}/locks", body)

    def _release_lock(self, args: dict[str, Any]) -> Any:
        pid = urllib.parse.quote(str(args["project_id"]), safe="")
        res = urllib.parse.quote(str(args["resource"]).lstrip("./"), safe="/")
        params = {"force": True} if args.get("force") else None
        return self._get_client().delete(f"/api/v2/projects/{pid}/locks/{res}", params=params)

    def _get_overview(self, _args: dict[str, Any]) -> Any:
        return self._get_client().get("/api/v2/overview")

    def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        fn = self._dispatch.get(name)
        if fn is None:
            raise KeyError(name)
        return fn(arguments or {})

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        req_id = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if req_id is None:
            return None

        if method == "initialize":
            req_ver = str(params.get("protocolVersion") or "2025-03-26")
            ver = req_ver if req_ver in SUPPORTED_PROTOCOLS else "2025-03-26"
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": ver,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "agent-hub", "version": __version__},
                    "instructions": (
                        f"Stateless Agent Hub v{__version__} MCP client"
                        f"{f' as {self.agent_name}' if self.agent_name else ''}. "
                        "Call list_agents() for canonical recipient IDs and get_help() for usage."
                    ),
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS_SPEC}}

        if method == "tools/call":
            name = str(params.get("name") or "")
            arguments = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            if name not in self._dispatch:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            try:
                data = self.call_tool(name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(data, indent=2, ensure_ascii=False)}],
                        "isError": False,
                    },
                }
            except HubHttpError as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(exc.to_dict(), indent=2, ensure_ascii=False)}],
                        "isError": True,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": f"Error: {exc}"}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }


def run_stdio(server: McpServer | None = None) -> int:
    srv = server or McpServer()
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            sys.stdout.write(
                json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}) + "\n"
            )
            sys.stdout.flush()
            continue
        if not isinstance(req, dict):
            continue
        resp = srv.handle_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0


def main() -> int:
    return run_stdio()


if __name__ == "__main__":
    raise SystemExit(main())
