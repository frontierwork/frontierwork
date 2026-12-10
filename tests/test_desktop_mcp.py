from __future__ import annotations

import importlib.machinery
import importlib.util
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
MCP_NORM_CFG = spec.REPO_ROOT / agents.DESKTOP_MCP_NORMALIZED_CONFIG


def _load_mcp_module():
    loader = importlib.machinery.SourceFileLoader("fw_desktop_mcp_mod", str(MCP_BIN))
    module_spec = importlib.util.spec_from_loader(loader.name, loader)
    assert module_spec is not None
    module = importlib.util.module_from_spec(module_spec)
    loader.exec_module(module)
    return module


def _rpc_session(messages: list[dict], extra_args: list[str] | None = None, env: dict[str, str] | None = None) -> list[dict]:
    payload = "".join(json.dumps(m) + "\n" for m in messages)
    proc = subprocess.run(
        [sys.executable, str(MCP_BIN), *(extra_args or [])],
        input=payload,
        capture_output=True,
        text=True,
        env=env,
        timeout=10,
    )
    if proc.returncode != 0:
        raise AssertionError(f"fw-desktop-mcp exited {proc.returncode}: {proc.stderr}")
    return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]


def _walk_schemas(node: dict):
    yield node
    for prop in (node.get("properties") or {}).values():
        if isinstance(prop, dict):
            yield from _walk_schemas(prop)
    if isinstance(node.get("items"), dict):
        yield from _walk_schemas(node["items"])


class DesktopMcpProtocolTests(unittest.TestCase):
    def test_mcp_json_configs_are_valid_claude_stdio_configs(self):
        data = json.loads(MCP_CFG.read_text(encoding="utf-8"))
        desktop = data["mcpServers"]["desktop"]
        self.assertEqual(desktop["type"], "stdio")
        self.assertEqual(desktop["command"], agents.DESKTOP_MCP_TARGET)
        self.assertEqual(desktop["args"], [])

        norm_data = json.loads(MCP_NORM_CFG.read_text(encoding="utf-8"))
        norm_desktop = norm_data["mcpServers"]["desktop"]
        self.assertEqual(norm_desktop["type"], "stdio")
        self.assertEqual(norm_desktop["command"], agents.DESKTOP_MCP_TARGET)
        self.assertEqual(norm_desktop["args"], ["--coords", "normalized"])

    def test_initialize_instructions_ping_and_cross_model_safe_schemas(self):
        replies = _rpc_session([
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "ping"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 4, "method": "resources/list"},
            {"jsonrpc": "2.0", "id": 5, "method": "prompts/list"},
        ])
        self.assertEqual(len(replies), 5)
        init_result = replies[0]["result"]
        self.assertEqual(init_result["protocolVersion"], "2025-03-26")
        self.assertEqual(init_result["serverInfo"]["name"], "fw-desktop-mcp")
        self.assertIn("desktop_batch", init_result["instructions"])
        self.assertLessEqual(len(init_result["instructions"].split()), 160)
        self.assertEqual(replies[1]["result"], {})
        tools = replies[2]["result"]["tools"]
        tool_names = [t["name"] for t in tools]
        self.assertEqual(
            tool_names,
            [
                "desktop_screenshot",
                "desktop_click",
                "desktop_move",
                "desktop_drag",
                "desktop_mouse_down",
                "desktop_mouse_up",
                "desktop_scroll",
                "desktop_type",
                "desktop_key",
                "desktop_clipboard_read",
                "desktop_clipboard_write",
                "desktop_windows",
                "desktop_focus",
                "desktop_batch",
                "desktop_wait",
            ],
        )
        for tool in tools:
            schema = tool["inputSchema"]
            self.assertEqual(schema.get("type"), "object")
            for sub in _walk_schemas(schema):
                self.assertNotIn("additionalProperties", sub)
                self.assertNotIn("oneOf", sub)
                self.assertNotIn("anyOf", sub)
                self.assertNotIn("allOf", sub)
                self.assertNotIn("const", sub)
                self.assertNotIn("$schema", sub)
                self.assertIsInstance(sub.get("type"), str)
                if "enum" in sub:
                    self.assertTrue(all(isinstance(v, str) for v in sub["enum"]))
                for prop_name, prop in (sub.get("properties") or {}).items():
                    self.assertTrue(prop.get("description"), f"missing description on {tool['name']}.{prop_name}")
                    if prop.get("type") == "object":
                        self.assertTrue(
                            prop.get("properties"),
                            f"nested object {tool['name']}.{prop_name} must declare non-empty properties",
                        )
        self.assertEqual(replies[3]["result"]["resources"], [])
        self.assertEqual(replies[4]["result"]["prompts"], [])

    def test_minimal_and_normalized_cli_modes(self):
        replies = _rpc_session(
            [
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            ],
            extra_args=["--coords", "normalized", "--format", "jpeg", "--minimal"],
        )
        self.assertIn("[0, 1000]", replies[0]["result"]["instructions"])
        tools = replies[1]["result"]["tools"]
        self.assertEqual(len(tools), 12)
        shot = next(t for t in tools if t["name"] == "desktop_screenshot")
        self.assertEqual(shot["inputSchema"]["properties"]["format"]["default"], "jpeg")
        self.assertIn("[0, 1000]", shot["description"])

    def test_unknown_tool_vs_missing_arg_error_codes(self):
        replies = _rpc_session([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "no_such_tool", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 2, "method": "no_such_method"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "desktop_move", "arguments": {}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "desktop_click", "arguments": {"bogus": 1}}},
        ])
        self.assertEqual(replies[0]["error"]["code"], -32601)
        self.assertEqual(replies[1]["error"]["code"], -32601)
        self.assertTrue(replies[2]["result"]["isError"])
        self.assertIn("missing required argument", replies[2]["result"]["content"][0]["text"])
        self.assertTrue(replies[3]["result"]["isError"])
        self.assertIn("unknown argument", replies[3]["result"]["content"][0]["text"])

    def test_coercion_aliases_key_parser_and_xml_sanitizer(self):
        mod = _load_mcp_module()
        self.assertEqual(mod._normalize_key("ctrl+shift+ArrowUp"), "ctrl+shift+Up")
        self.assertEqual(mod._normalize_key("cmd+PageDown"), "Super_L+Page_Down")
        self.assertEqual(mod._normalize_key("alt+f4"), "alt+F4")
        self.assertEqual(mod._normalize_key("f16"), "F16")
        self.assertEqual(mod._normalize_key("spacebar"), "space")
        self.assertEqual(mod._normalize_key("+"), "plus")
        self.assertEqual(mod._normalize_key("ctrl++"), "ctrl+plus")
        self.assertEqual(mod._normalize_key(["ctrl", "shift", "v"]), "ctrl+shift+v")

        self.assertFalse(mod._coerce_bool("false", "return_screenshot"))
        self.assertTrue(mod._coerce_bool("true", "return_screenshot"))
        self.assertEqual(mod._coerce_int("120.4", "x"), 120)
        with self.assertRaises(ValueError):
            mod._coerce_bool("maybe", "flag")

        norm_click = mod._normalize_aliases("desktop_click", {"coordinate": [10, 20], "count": "2", "toolSummary": "click"})
        self.assertEqual(norm_click, {"x": 10, "y": 20, "clicks": "2"})

        norm_drag = mod._normalize_aliases("desktop_drag", {"from_x": 1, "from_y": 2, "to_x": 3, "to_y": 4, "intent": "drag"})
        self.assertEqual(norm_drag, {"x1": 1, "y1": 2, "x2": 3, "y2": 4})

        norm_scroll = mod._normalize_aliases("desktop_scroll", {"dy": 300})
        self.assertEqual(norm_scroll, {"direction": "down", "clicks": 3})

        self.assertEqual(mod._normalize_aliases("desktop_wait", {"duration_ms": 300}), {"ms": 300})
        self.assertEqual(mod._normalize_aliases("desktop_wait", {"duration": 0.5}), {"ms": 500})

        self.assertEqual(mod._sanitize_typed_text("hello</text></invoke>"), "hello")
        self.assertEqual(mod._sanitize_typed_text("<text>hello</text>"), "<text>hello</text>")

        mod.CONFIG["coords"] = "pixel"
        mod.LAST_CAPTURE_SCALE = (2.0, 2.0)
        self.assertEqual(mod._to_pixel_xy(500, 450, (2048, 1800)), (1000, 900))
        mod.LAST_CAPTURE_SCALE = (1.0, 1.0)

        mod.CONFIG["coords"] = "normalized"
        self.assertEqual(mod._to_pixel_xy(0, 0, (1024, 900)), (0, 0))
        self.assertEqual(mod._to_pixel_xy(1000, 1000, (1024, 900)), (1023, 899))
        self.assertEqual(mod._to_pixel_xy(500, 500, (1024, 900)), (512, 450))
        self.assertEqual(mod._from_pixel_xy(1023, 899, (1024, 900)), (1000, 1000))

    def test_batch_shorthand_validation_inside_loop_and_nested_rejection(self):
        mod = _load_mcp_module()
        calls: list[tuple[str, dict]] = []
        orig_handle = mod._handle_tool

        def fake_handle(name: str, args: dict):
            if name == "desktop_batch":
                return orig_handle(name, args)
            calls.append((name, dict(args)))
            return [{"type": "text", "text": json.dumps({"ok": name})}]

        with (
            mock.patch.object(mod, "_ensure_wm", return_value=True),
            mock.patch.object(mod, "_handle_tool", side_effect=fake_handle),
        ):
            out = orig_handle(
                "desktop_batch",
                {
                    "actions": [
                        {"click": {"x": 10, "y": 20}},
                        {"type": "type", "text": "hi", "return_screenshot": True},
                    ],
                    "return_screenshot": False,
                },
            )
            bad = orig_handle(
                "desktop_batch",
                {
                    "steps": [
                        {"tool": "click", "x": 1, "y": 2},
                        {"tool": "desktop_batch", "args": {"steps": []}},
                    ],
                    "return_screenshot": False,
                },
            )
        payload = json.loads(out[0]["text"])
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["completed"], 2)
        self.assertEqual(calls[0], ("desktop_click", {"x": 10, "y": 20, "return_screenshot": False}))
        self.assertEqual(calls[1], ("desktop_type", {"text": "hi", "return_screenshot": False}))

        bad_payload = json.loads(bad[0]["text"])
        self.assertFalse(bad_payload["ok"])
        self.assertEqual(bad_payload["failed_step"], 1)
        self.assertEqual(bad_payload["completed"], 2)


class DesktopMcpAgentWiringTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        (self.tmp / "images" / "desktop").mkdir(parents=True)
        (self.tmp / agents.DESKTOP_MCP_BIN).write_text("#!/usr/bin/env python3\n", encoding="utf-8")
        (self.tmp / agents.DESKTOP_MCP_CONFIG).write_text(MCP_CFG.read_text(encoding="utf-8"), encoding="utf-8")
        (self.tmp / agents.DESKTOP_MCP_NORMALIZED_CONFIG).write_text(
            MCP_NORM_CFG.read_text(encoding="utf-8"), encoding="utf-8"
        )
        (self.tmp / agents.SOURCES).write_text(
            '[codex]\nversion = "0.171.0"\ncommand = "codex"\ntarget = "/usr/local/bin"\n'
            'latest = "https://example.invalid/latest"\n'
            '[codex.platforms."linux/amd64".codex]\nurl = "https://example.invalid/{version}/amd64/codex"\n'
            '[codex.platforms."linux/arm64".codex]\nurl = "https://example.invalid/{version}/arm64/codex"\n'
            '[antigravity-cli]\nversion = "1.5.12"\ncommand = "agy"\ntarget = "/usr/local/bin"\n'
            'latest = "https://example.invalid/latest"\n'
            '[antigravity-cli.platforms."linux/amd64".agy]\nurl = "https://example.invalid/{version}/amd64/agy"\n'
            '[antigravity-cli.platforms."linux/arm64".agy]\nurl = "https://example.invalid/{version}/arm64/agy"\n',
            encoding="utf-8",
        )
        for agent, ver, exe in (("codex", "0.171.0", "codex"), ("antigravity-cli", "1.5.12", "agy")):
            bin_dir = self.tmp / agents.CACHE / agent / ver / "linux-amd64"
            bin_dir.mkdir(parents=True)
            (bin_dir / exe).write_bytes(b"bin")
            (bin_dir / f"{exe}.sha256").write_text("0" * 64 + "\n", encoding="utf-8")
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
            "codex", ["-m", "gpt-6.2-sol", "-p", "tasks/desktop-task"], self.tmp, lambda: "linux/amd64"
        )
        self.assertIn("--mcp-config", cmd)
        self.assertIn(str((self.tmp / agents.DESKTOP_MCP_CONFIG).resolve()), cmd)
        self.assertIn("DISPLAY=:1", cmd)
        mounts = json.loads(cmd[cmd.index("--mounts") + 1])
        targets = [m["target"] for m in mounts]
        self.assertIn("/usr/local/bin/codex", targets)
        self.assertIn(agents.DESKTOP_MCP_TARGET, targets)
        self.assertIn("desktop MCP mounted", note)

    def test_gemini_model_auto_selects_normalized_coords_config(self):
        cmd, note = agents.harbor_arguments(
            "antigravity-cli",
            ["-m", "gemini/gemini-3.1-pro", "-p", "tasks/desktop-task"],
            self.tmp,
            lambda: "linux/amd64",
        )
        self.assertIn(str((self.tmp / agents.DESKTOP_MCP_NORMALIZED_CONFIG).resolve()), cmd)
        self.assertIn("normalized [0, 1000]", note)

        with mock.patch.dict(os.environ, {"FW_DESKTOP_COORDS": "pixel"}):
            cmd_px, _ = agents.harbor_arguments(
                "antigravity-cli",
                ["-m", "gemini/gemini-3.1-pro", "-p", "tasks/desktop-task"],
                self.tmp,
                lambda: "linux/amd64",
            )
        self.assertIn(str((self.tmp / agents.DESKTOP_MCP_CONFIG).resolve()), cmd_px)

    def test_forwards_optional_desktop_mcp_env_vars(self):
        with mock.patch.dict(os.environ, {"FW_DESKTOP_COORDS": "normalized", "FW_DESKTOP_SCREENSHOT_FORMAT": "jpeg"}):
            cmd, _ = agents.harbor_arguments(
                "codex", ["-p", "tasks/desktop-task"], self.tmp, lambda: "linux/amd64"
            )
        self.assertIn("FW_DESKTOP_COORDS=normalized", cmd)
        self.assertIn("FW_DESKTOP_SCREENSHOT_FORMAT=jpeg", cmd)
        self.assertIn(str((self.tmp / agents.DESKTOP_MCP_NORMALIZED_CONFIG).resolve()), cmd)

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
