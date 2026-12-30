"""Mac host daemon: workspace discovery, native app chats, and owner commands."""

from agent_hub.host.daemon import HostDaemon, sync_workspaces_once
from agent_hub.host.scanner import scan_projects

__all__ = ["HostDaemon", "scan_projects", "sync_workspaces_once"]
