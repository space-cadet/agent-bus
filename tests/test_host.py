import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import agent_bus_host as host
import agent_bus_mcp as bus


class HostDiscoveryTests(unittest.TestCase):
    def test_discovery_indicators_collisions_and_unmounted_preservation(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root_code = base / "code"
            root_research = base / "articles"
            root_code.mkdir()
            root_research.mkdir()

            # Valid projects with various indicators
            (root_code / "agent-bus" / ".git").mkdir(parents=True)
            (root_code / "notes" / "package.json").parent.mkdir(parents=True)
            (root_code / "notes" / "package.json").write_text("{}\n")
            (root_code / "plain-dir").mkdir()  # no indicator -> ignored

            (root_research / "TimesArrow" / "memory-bank").mkdir(parents=True)
            (root_research / "TimesArrow" / "manuscript").mkdir(parents=True)
            (root_research / "TimesArrow" / "manuscript" / "main.tex").write_text("\\documentclass{article}\n")
            # Intentional basename collision with root_code/notes
            (root_research / "notes" / "pyproject.toml").parent.mkdir(parents=True)
            (root_research / "notes" / "pyproject.toml").write_text("[project]\n")

            pinned_dir = base / "standalone-paper"
            pinned_dir.mkdir()

            cfg = {
                "host_id": "mac1",
                "label": "Mac",
                "scan_roots": [str(root_code), str(root_research)],
                "pinned_projects": [{"path": str(pinned_dir), "name": "Standalone Paper"}],
                "max_mode": "read_only",
            }
            reg1 = host.scan_projects(cfg, now=1000.0)
            projs = reg1["projects"]
            self.assertIn("agent-bus", projs)
            self.assertIn("timesarrow", projs)
            self.assertIn("standalone-paper", projs)
            self.assertNotIn("plain-dir", projs)

            # Both `notes` folders discovered with collision-free distinct slugs
            notes_entries = [p for p in projs.values() if p["name"] == "notes"]
            self.assertEqual(len(notes_entries), 2)
            self.assertEqual(len({p["slug"] for p in notes_entries}), 2)

            ta = projs["timesarrow"]
            self.assertTrue(ta["available"])
            self.assertTrue(ta["indicators"]["has_memory_bank"])
            self.assertTrue(ta["indicators"]["has_latex"])
            self.assertFalse(ta["indicators"]["has_git"])

            # Sanitized VPS payload strips all raw filesystem paths
            vps_payload = host.build_vps_catalog_payload(reg1)
            encoded = json.dumps(vps_payload)
            self.assertNotIn(str(base), encoded)
            self.assertNotIn("scan_root", encoded)
            self.assertEqual(vps_payload["host_id"], "mac1")
            self.assertEqual(len(vps_payload["projects"]), 5)

            # Simulate disconnecting external drive (root_research disappears)
            root_research_moved = base / "articles-unmounted"
            root_research.rename(root_research_moved)
            reg2 = host.scan_projects(cfg, prior_registry=reg1, now=2000.0)
            self.assertIn("timesarrow", reg2["projects"])
            self.assertFalse(reg2["projects"]["timesarrow"]["available"])
            self.assertTrue(reg2["projects"]["agent-bus"]["available"])

            # Remount -> available becomes True again with identical slug
            root_research_moved.rename(root_research)
            reg3 = host.scan_projects(cfg, prior_registry=reg2, now=3000.0)
            self.assertTrue(reg3["projects"]["timesarrow"]["available"])

    def test_existing_slug_preserved_when_earlier_root_adds_collision(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root_a = base / "root-a"
            root_b = base / "root-b"
            root_a.mkdir()
            (root_b / "notes" / ".git").mkdir(parents=True)

            cfg = {
                "host_id": "mac1",
                "label": "Mac",
                "scan_roots": [str(root_a), str(root_b)],
                "max_mode": "read_only",
            }
            reg1 = host.scan_projects(cfg, now=1000.0)
            self.assertEqual(reg1["projects"]["notes"]["path"], str((root_b / "notes").resolve()))

            # Add a colliding project in root-a (scanned earlier than root-b)
            (root_a / "notes" / ".git").mkdir(parents=True)
            reg2 = host.scan_projects(cfg, prior_registry=reg1, now=2000.0)
            # Existing registration `notes` MUST remain bound to root-b/notes!
            self.assertEqual(reg2["projects"]["notes"]["path"], str((root_b / "notes").resolve()))
            self.assertIn("notes-root-a", reg2["projects"])
            self.assertEqual(reg2["projects"]["notes-root-a"]["path"], str((root_a / "notes").resolve()))

    def test_discovery_skips_symlinks_outside_configured_roots(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root_a = base / "code"
            outside = base / "private" / "secret-repo"
            root_a.mkdir()
            (outside / ".git").mkdir(parents=True)
            (root_a / "legit" / ".git").mkdir(parents=True)
            (root_a / "escape-link").symlink_to(outside)

            cfg = {
                "host_id": "mac1",
                "label": "Mac",
                "scan_roots": [str(root_a)],
                "max_mode": "read_only",
            }
            reg = host.scan_projects(cfg, now=1000.0)
            self.assertEqual(list(reg["projects"].keys()), ["legit"])

    def test_renamed_or_missing_project_slug_not_reassigned_and_can_reappear_or_be_forgotten(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root_a = base / "root-a"
            root_b = base / "root-b"
            root_a.mkdir()
            (root_b / "notes" / ".git").mkdir(parents=True)

            cfg = {
                "host_id": "mac1",
                "label": "Mac",
                "scan_roots": [str(root_a), str(root_b)],
                "max_mode": "read_only",
            }
            reg1 = host.scan_projects(cfg, now=1000.0)
            orig_path = str((root_b / "notes").resolve())
            self.assertEqual(reg1["projects"]["notes"]["path"], orig_path)

            # Rename root-b/notes -> root-b/renamed AND create unrelated root-a/notes
            (root_b / "notes").rename(root_b / "renamed")
            (root_a / "notes" / ".git").mkdir(parents=True)
            reg2 = host.scan_projects(cfg, prior_registry=reg1, now=2000.0)

            # Original slug `notes` stays reserved for orig_path (unavailable); new root-a/notes gets disambiguated!
            self.assertEqual(reg2["projects"]["notes"]["path"], orig_path)
            self.assertFalse(reg2["projects"]["notes"]["available"])
            self.assertIn("renamed", reg2["projects"])
            self.assertIn("notes-root-a", reg2["projects"])
            self.assertEqual(reg2["projects"]["notes-root-a"]["path"], str((root_a / "notes").resolve()))

            # Original reappears at original path -> recovers `notes` with available=True
            (root_b / "renamed").rename(root_b / "notes")
            reg3 = host.scan_projects(cfg, prior_registry=reg2, now=3000.0)
            self.assertTrue(reg3["projects"]["notes"]["available"])
            self.assertEqual(reg3["projects"]["notes"]["path"], orig_path)

            # Explicit forget-project releases retired slug once directory is removed
            cfg_path = base / "host.json"
            ws_path = base / "workspaces.json"
            cfg_full = dict(cfg, workspaces_file=str(ws_path), server_url="")
            cfg_path.write_text(json.dumps(cfg_full))
            ws_path.write_text(json.dumps(reg2))
            (root_b / "notes").rename(root_b / "gone")
            self.assertEqual(host.main(["--config", str(cfg_path), "forget-project", "notes", "--no-push"]), 0)
            reg4 = json.loads(ws_path.read_text())
            self.assertNotIn("notes", reg4["projects"])

    def test_cli_add_remove_roots_and_projects_and_vps_sync(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            srv_dir = base / "srv"
            root_a = base / "repos"
            (root_a / "TimesArrow" / ".git").mkdir(parents=True)
            extra_proj = base / "extra"
            extra_proj.mkdir()

            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            srv_url = f"http://127.0.0.1:{port}"
            p = subprocess.Popen(
                [sys.executable, bus.__file__, "--serve", "--port", str(port), "--token", "admintok"],
                env=dict(os.environ, AGENT_BUS_BASE_DIR=str(srv_dir), AGENT_BUS_URL=""),
                stderr=subprocess.DEVNULL,
            )
            self.addCleanup(p.wait, 5)
            self.addCleanup(p.terminate)
            for _ in range(60):
                try:
                    urllib.request.urlopen(f"{srv_url}/api/server-info", timeout=2)
                    break
                except urllib.error.URLError:
                    time.sleep(0.05)

            cfg_path = base / "host.json"
            ws_path = base / "workspaces.json"
            state_path = base / "host-state.json"

            self.assertEqual(
                host.main([
                    "--config", str(cfg_path),
                    "init", "--host-id", "mac1", "--label", "Deepak Mac",
                    "--server-url", srv_url, "--root", str(root_a),
                ]),
                0,
            )
            # Point workspaces & state inside temp dir
            cfg = json.loads(cfg_path.read_text())
            cfg["workspaces_file"] = str(ws_path)
            cfg["state_file"] = str(state_path)
            cfg_path.write_text(json.dumps(cfg))

            old_env = os.environ.get("AGENT_BUS_ADMIN_TOKEN")
            os.environ["AGENT_BUS_ADMIN_TOKEN"] = "admintok"
            try:
                self.assertEqual(host.main(["--config", str(cfg_path), "scan", "--once"]), 0)
                self.assertTrue(ws_path.is_file())
                self.assertTrue(state_path.is_file())

                # Subsequent add-project uses saved host credential (no admin token needed)
                os.environ.pop("AGENT_BUS_ADMIN_TOKEN", None)
                self.assertEqual(
                    host.main(["--config", str(cfg_path), "add-project", str(extra_proj), "--name", "Extra Lab"]),
                    0,
                )
            finally:
                if old_env is not None:
                    os.environ["AGENT_BUS_ADMIN_TOKEN"] = old_env
                else:
                    os.environ.pop("AGENT_BUS_ADMIN_TOKEN", None)

            req = urllib.request.Request(
                f"{srv_url}/api/catalog",
                headers={"Authorization": "Bearer admintok"},
            )
            with urllib.request.urlopen(req, timeout=4) as resp:
                cat = json.load(resp)
            slugs = {d["slug"] for d in cat["discovered"]}
            self.assertEqual(slugs, {"timesarrow", "extra-lab"})
            self.assertNotIn(str(base), json.dumps(cat))
            self.assertEqual(cat["hosts"][0]["host_id"], "mac1")
            self.assertTrue(cat["hosts"][0]["online"])


if __name__ == "__main__":
    unittest.main()
