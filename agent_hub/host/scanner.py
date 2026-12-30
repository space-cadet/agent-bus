"""Host-local workspace discovery with two-pass slug reservation and path stripping."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

DEFAULT_SCAN_ROOTS = [
    "~/code",
    "/Volumes/Data/owncloud/root/research/articles",
]
ALLOWED_HOST_MODES = ("chat_only", "read_only", "read_write")
_SKIP_DIR_NAMES = {
    ".git",
    ".cache",
    ".venv",
    "venv",
    "__pycache__",
    "node_modules",
    "build",
    "dist",
    ".Trash",
    ".Spotlight-V100",
    ".fseventsd",
}
_LATEX_SUBDIRS = ("manuscript", "paper", "tex", "draft")


def slugify(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "-", str(raw or "").strip().lower()).strip("-")
    if not cleaned:
        return "project"
    if not cleaned[0].isalnum():
        cleaned = "p-" + cleaned
    return cleaned[:120]


def normalize_scan_root(entry: Any) -> dict[str, Any]:
    if isinstance(entry, str):
        raw_path, depth = entry, 1
    elif isinstance(entry, dict):
        raw_path = entry.get("path", "")
        depth = int(entry.get("depth", 1))
    else:
        raise ValueError(f"Invalid scan_roots entry: {entry!r}")
    if not isinstance(raw_path, str) or not raw_path.strip():
        raise ValueError("Scan root path must be a non-empty string")
    return {"path": str(Path(raw_path).expanduser()), "depth": max(1, min(3, depth))}


def normalize_pinned_project(entry: Any) -> dict[str, str]:
    if isinstance(entry, str):
        p = Path(entry).expanduser()
        return {"path": str(p), "name": p.name, "slug": slugify(p.name)}
    if isinstance(entry, dict):
        raw_path = entry.get("path", "")
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("Pinned project path must be a non-empty string")
        p = Path(raw_path).expanduser()
        display = str(entry.get("name") or p.name).strip() or p.name
        slug = slugify(str(entry.get("slug") or display))
        return {"path": str(p), "name": display, "slug": slug}
    raise ValueError(f"Invalid pinned_projects entry: {entry!r}")


def detect_indicators(directory: Path) -> dict[str, bool]:
    has_git = (directory / ".git").exists()
    has_memory_bank = (directory / "memory-bank").is_dir() or (directory / "memory-bank-events").is_dir()
    has_package_json = (directory / "package.json").is_file()
    has_pyproject = (directory / "pyproject.toml").is_file()
    has_latex = False
    try:
        for child in directory.iterdir():
            if child.is_file() and child.suffix.lower() == ".tex":
                has_latex = True
                break
        if not has_latex:
            for sub in _LATEX_SUBDIRS:
                sub_dir = directory / sub
                if sub_dir.is_dir():
                    for child in sub_dir.iterdir():
                        if child.is_file() and child.suffix.lower() == ".tex":
                            has_latex = True
                            break
                if has_latex:
                    break
    except OSError:
        pass
    return {
        "has_git": has_git,
        "has_memory_bank": has_memory_bank,
        "has_package_json": has_package_json,
        "has_pyproject": has_pyproject,
        "has_latex": has_latex,
    }


def _scan_dir_candidates(root: Path, depth: int) -> list[tuple[Path, dict[str, bool]]]:
    found: list[tuple[Path, dict[str, bool]]] = []
    resolved_root = root.resolve()

    def walk(cur: Path, remaining: int) -> None:
        try:
            children = sorted(
                (c for c in cur.iterdir() if not c.is_symlink() and c.is_dir()),
                key=lambda p: p.name.lower(),
            )
        except OSError:
            return
        for child in children:
            if child.name.startswith(".") or child.name in _SKIP_DIR_NAMES:
                continue
            try:
                resolved = child.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(resolved_root):
                continue
            indicators = detect_indicators(resolved)
            if any(indicators.values()):
                found.append((resolved, indicators))
            elif remaining > 1:
                walk(resolved, remaining - 1)

    walk(resolved_root, depth)
    return found


def load_existing_registry(workspaces_path: Path) -> dict[str, Any]:
    if not workspaces_path.is_file():
        return {}
    try:
        data = json.loads(workspaces_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def scan_projects(
    cfg: dict[str, Any],
    prior_registry: dict[str, Any] | None = None,
    *,
    now: float | None = None,
) -> dict[str, Any]:
    now_ts = float(time.time() if now is None else now)
    host_id = str(cfg.get("host_id") or "mac1").strip()
    label = str(cfg.get("label") or host_id).strip()
    max_mode = str(cfg.get("max_mode") or "read_only").strip()
    if max_mode not in ALLOWED_HOST_MODES:
        raise ValueError(f"Unsupported host max_mode: {max_mode}")

    prior_projects = (
        prior_registry.get("projects", {})
        if isinstance(prior_registry, dict) and isinstance(prior_registry.get("projects"), dict)
        else {}
    )
    prior_by_path: dict[str, dict[str, Any]] = {}
    for slug, entry in prior_projects.items():
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            prior_by_path[entry["path"]] = dict(entry, slug=slug)

    discovered_records: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    # 1. Pinned projects stay in the registry reflecting live availability.
    for raw_pin in cfg.get("pinned_projects") or []:
        pin = normalize_pinned_project(raw_pin)
        p = Path(pin["path"])
        available = p.is_dir()
        resolved = str(p.resolve()) if available else pin["path"]
        prior = prior_by_path.get(resolved) or prior_by_path.get(pin["path"])
        indicators = detect_indicators(Path(resolved)) if available else dict((prior or {}).get("indicators") or {})
        seen_paths.add(resolved)
        discovered_records.append(
            {
                "preferred_slug": pin["slug"],
                "prior_slug": (prior or {}).get("slug") or "",
                "name": pin["name"],
                "path": resolved,
                "scan_root": "",
                "pinned": True,
                "available": available,
                "max_mode": max_mode,
                "indicators": indicators,
                "last_seen_at": now_ts if available else float((prior or {}).get("last_seen_at") or now_ts),
            }
        )

    # 2. Scan configured roots; retain prior entries marked unavailable when unmounted.
    for raw_root in cfg.get("scan_roots") or []:
        root_spec = normalize_scan_root(raw_root)
        root_path = Path(root_spec["path"])
        root_str = str(root_path)
        if not root_path.is_dir():
            for p_str, prior in sorted(prior_by_path.items()):
                if prior.get("scan_root") == root_str and p_str not in seen_paths:
                    seen_paths.add(p_str)
                    prior_slug = prior.get("slug") or slugify(prior.get("name") or Path(p_str).name)
                    discovered_records.append(
                        {
                            "preferred_slug": prior_slug,
                            "prior_slug": prior_slug,
                            "name": prior.get("name") or Path(p_str).name,
                            "path": p_str,
                            "scan_root": root_str,
                            "pinned": False,
                            "available": False,
                            "max_mode": max_mode,
                            "indicators": dict(prior.get("indicators") or {}),
                            "last_seen_at": float(prior.get("last_seen_at") or now_ts),
                        }
                    )
            continue

        resolved_root = str(root_path.resolve())
        for proj_path, indicators in _scan_dir_candidates(root_path.resolve(), root_spec["depth"]):
            p_str = str(proj_path)
            if p_str in seen_paths:
                continue
            seen_paths.add(p_str)
            prior = prior_by_path.get(p_str)
            prior_slug = (prior or {}).get("slug") or ""
            discovered_records.append(
                {
                    "preferred_slug": prior_slug or slugify(proj_path.name),
                    "prior_slug": prior_slug,
                    "name": proj_path.name,
                    "path": p_str,
                    "scan_root": root_str,
                    "resolved_root": resolved_root,
                    "pinned": False,
                    "available": True,
                    "max_mode": max_mode,
                    "indicators": indicators,
                    "last_seen_at": now_ts,
                }
            )

    # 3. Two-pass slug reservation so new folders can never steal existing slugs.
    projects_out: dict[str, dict[str, Any]] = {}
    used_slugs: set[str] = set()

    def _record_entry(slug: str, rec: dict[str, Any]) -> dict[str, Any]:
        return {
            "slug": slug,
            "name": rec["name"],
            "path": rec["path"],
            "scan_root": rec["scan_root"],
            "pinned": bool(rec["pinned"]),
            "available": bool(rec["available"]),
            "max_mode": rec["max_mode"],
            "indicators": rec["indicators"],
            "last_seen_at": rec["last_seen_at"],
        }

    new_records: list[dict[str, Any]] = []
    for rec in discovered_records:
        pslug = slugify(rec["prior_slug"]) if rec.get("prior_slug") else ""
        if pslug and pslug not in used_slugs:
            used_slugs.add(pslug)
            projects_out[pslug] = _record_entry(pslug, rec)
        else:
            new_records.append(rec)

    for prior_slug, entry in sorted(prior_projects.items()):
        if not isinstance(entry, dict):
            continue
        p_str = entry.get("path")
        if not isinstance(p_str, str) or p_str in seen_paths:
            continue
        norm_slug = slugify(prior_slug)
        if norm_slug in used_slugs:
            continue
        used_slugs.add(norm_slug)
        projects_out[norm_slug] = {
            "slug": norm_slug,
            "name": str(entry.get("name") or norm_slug),
            "path": p_str,
            "scan_root": str(entry.get("scan_root") or ""),
            "pinned": bool(entry.get("pinned", False)),
            "available": False,
            "max_mode": max_mode,
            "indicators": dict(entry.get("indicators") or {}),
            "last_seen_at": float(entry.get("last_seen_at") or now_ts),
        }

    for rec in new_records:
        base_slug = slugify(rec["preferred_slug"])
        slug = base_slug
        if slug in used_slugs:
            parent_hint = slugify(Path(rec["path"]).parent.name)
            candidate = f"{base_slug}-{parent_hint}"[:120]
            if candidate not in used_slugs:
                slug = candidate
            else:
                idx = 2
                while f"{base_slug}-{idx}" in used_slugs:
                    idx += 1
                slug = f"{base_slug}-{idx}"
        used_slugs.add(slug)
        projects_out[slug] = _record_entry(slug, rec)

    return {
        "version": 1,
        "host_id": host_id,
        "label": label,
        "max_mode": max_mode,
        "updated_at": now_ts,
        "projects": projects_out,
    }


def build_vps_workspaces_payload(registry: dict[str, Any]) -> dict[str, Any]:
    """Strip all raw host filesystem paths before sending workspace catalog to /api/v2/."""
    workspaces: list[dict[str, Any]] = []
    for slug, entry in sorted((registry.get("projects") or {}).items()):
        scan_root = str(entry.get("scan_root") or "")
        root_label = Path(scan_root).name if scan_root else ("pinned" if entry.get("pinned") else "")
        raw_ind = entry.get("indicators") or {}
        if isinstance(raw_ind, dict):
            ind_list = [str(k) for k, v in raw_ind.items() if v]
        elif isinstance(raw_ind, list):
            ind_list = [str(x) for x in raw_ind]
        else:
            ind_list = []
        workspaces.append(
            {
                "slug": slug,
                "name": str(entry.get("name") or slug),
                "root_label": root_label,
                "available": bool(entry.get("available")),
                "max_mode": str(entry.get("max_mode") or registry.get("max_mode") or "read_only"),
                "indicators": ind_list,
            }
        )
    return {
        "label": registry.get("label") or registry["host_id"],
        "max_mode": registry.get("max_mode") or "read_only",
        "workspaces": workspaces,
    }
