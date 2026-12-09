from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from frontierwork import agents, spec

MCP_BIN = spec.REPO_ROOT / agents.DESKTOP_MCP_BIN
MCP_CFG = spec.REPO_ROOT / agents.DESKTOP_MCP_CONFIG


def _rpc_session(messages: list[dict]) -> list[dict]:
    payload = "".join(json.dumps(m) + "\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, str(MCP_BIN)],
        input=payload,
        capture_output=True,
        text=True,
        timeout=10,
    )
    if proc.returncode != 0:
        raise AssertionError(f"fw-desktop-mcp exited {proc.returncode}: {proc.stderr}")
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


class DesktopMcpProtocolTests(unittest.TestCase):
    def test_mcp_json_is_valid_claude_stdio_config(self):
        data = json.loads(MCP_CFG.read_text(encoding="utf-8"))
        desktop = data["mcpServers"]["desktop"]
        self.assertEqual(desktop["type"], "stdio")
        self.assertEqual(desktop["command"], agents.DESKTOP_MCP_TARGET)
        self.assertEqual(desktop["args"], [])

    def test_initialize_ping_and_tools_list(self):
        replies = _rpc_session([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "prompts/list"},
        ])
        self.assertEqual(len(replies), 5)
        self.assertEqual(replies[0]["result"]["protocolVersion"], "2025-03-26")
        self.assertEqual(replies[0]["result"]["serverInfo"]["name"], "fw-desktop-mcp")
        self.assertEqual(replies[1]["result"], {})
        tool_names = [t["name"] for t in replies[2]["result"]["tools"]]
        self.assertEqual(
            tool_names,
            [
                "desktop_screenshot",
                "desktop_click",
                "desktop_move",
                "desktop_drag",
                "desktop_scroll",
                "desktop_type",
                "desktop_key",
                "desktop_windows",
                "desktop_focus",
                "desktop_wait",
            ],
        )
        self.assertEqual(replies[3]["result"]["resources"], [])
        self.assertEqual(replies[4]["result"]["prompts"], [])

    def test_unknown_tool_and_invalid_json_return_jsonrpc_errors(self):
        replies = _rpc_session([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "no_such_method"},
        ])
        self.assertEqual(replies[0]["error"]["code"], -32601)
        self.assertEqual(replies[1]["error"]["code"], -32601)


class DesktopMcpAgentWiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "images" / "desktop").mkdir(parents=True)
        (self.tmp / agents.DESKTOP_MCP_BIN).write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        (self.tmp / agents.DESKTOP_MCP_CONFIG).write_text(MCP_CFG.read_text(encoding="utf-8"), encoding="utf-8")
        (self.tmp / agents.SOURCES).write_text(
            '[codex]\nversion = "0.171.0"\ncommand = "codex"\ntarget = "/usr/local/bin"\n'
            'latest = "https://example.invalid/latest"\n'
            '[codex.platforms."linux/amd64".codex]\nurl = "https://example.invalid/{version}/amd64/codex"\n'
            '[codex.platforms."linux/arm64".codex]\nurl = "https://example.invalid/{version}/arm64/codex"\n',
            encoding="utf-8",
        )
        bin_dir = self.tmp / agents.CACHE / "codex" / "0.171.0" / "linux-amd64"
        bin_dir.mkdir(parents=True)
        (bin_dir / "codex").write_bytes(b"bin")
        (bin_dir / "codex.sha256").write_text("0" * 64 + "\n", encoding="utf-8")
        self._make_task("desktop-task", "desktop")
        self._make_task("shell-task", "shell")

    def _make_task(self, name: str, interface: str) -> Path:
        task_dir = self.tmp / "tasks" / name
        task_dir.mkdir(parents=True)
        (task_dir / "task.toml").write_text(
            f'[task]\nname = "frontierwork/{name}"\n\n[metadata]\ninterface = "{interface}"\n',
            encoding="utf-8",
        )
        return task_dir

    def test_desktop_task_attaches_mcp_config_mount_and_display(self):
        cmd, note = agents.harbor_arguments(
            "codex", ["-p", "tasks/desktop-task"], self.tmp, lambda: "linux/amd64"
        )
        self.assertIn("--mcp-config", cmd)
        self.assertIn(str((self.tmp / agents.DESKTOP_MCP_CONFIG).resolve()), cmd)
        self.assertIn("DISPLAY=:1", cmd)
        mounts = json.loads(cmd[cmd.index("--mounts") + 1])
        targets = [m["target"] for m in mounts]
        self.assertIn("/usr/local/bin/codex", targets)
        self.assertIn(agents.DESKTOP_MCP_TARGET, targets)
        self.assertIn("desktop MCP mounted", note)

    def test_preserves_custom_display_and_merges_existing_mounts(self):
        custom_mount = json.dumps([{"type": "bind", "source": "/tmp/a", "target": "/mnt/a", "read_only": True}])
        cmd, _ = agents.harbor_arguments(
            "codex",
            ["-p", "tasks/desktop-task", "--ae", "DISPLAY=:2", "--mounts", custom_mount],
            self.tmp,
            lambda: "linux/amd64",
        )
        self.assertNotIn("DISPLAY=:1", cmd)
        self.assertIn("DISPLAY=:2", cmd)
        mounts = json.loads(cmd[cmd.index("--mounts") + 1])
        targets = [m["target"] for m in mounts]
        self.assertEqual(targets, ["/mnt/a", "/usr/local/bin/codex", agents.DESKTOP_MCP_TARGET])

    def test_shell_task_does_not_attach_desktop_mcp(self):
        cmd, note = agents.harbor_arguments(
            "codex", ["-p", "tasks/shell-task"], self.tmp, lambda: "linux/amd64"
        )
        self.assertNotIn("--mcp-config", cmd)
        self.assertNotIn("DISPLAY=:1", cmd)
        self.assertNotIn("desktop MCP", note)

    def test_computer_1_and_oracle_never_receive_mcp_config(self):
        for agent in ("computer-1", "oracle"):
            cmd, _ = agents.harbor_arguments(
                agent, ["-p", "tasks/desktop-task"], self.tmp, lambda: "linux/amd64"
            )
            self.assertNotIn("--mcp-config", cmd)
            self.assertNotIn("--mounts", cmd)

    def test_explicit_mcp_config_or_env_opt_out_skips_auto_wiring(self):
        cmd, _ = agents.harbor_arguments(
            "codex", ["-p", "tasks/desktop-task", "--mcp-config", "/custom/mcp.json"], self.tmp, lambda: "linux/amd64"
        )
        self.assertEqual(cmd.count("--mcp-config"), 1)
        with mock.patch.dict(os.environ, {agents.NO_DESKTOP_MCP_ENV: "1"}):
            cmd2, _ = agents.harbor_arguments(
                "codex", ["-p", "tasks/desktop-task"], self.tmp, lambda: "linux/amd64"
            )
            self.assertNotIn("--mcp-config", cmd2)

    def test_non_docker_env_skips_desktop_mcp(self):
        cmd, _ = agents.harbor_arguments(
            "codex", ["-e", "daytona", "-p", "tasks/desktop-task"], self.tmp, lambda: "linux/amd64"
        )
        self.assertNotIn("--mcp-config", cmd)
        self.assertNotIn("--mounts", cmd)
