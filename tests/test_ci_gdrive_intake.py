from __future__ import annotations

import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
CI_DIR = ROOT / "scripts" / "ci"
if str(CI_DIR) not in sys.path:
    sys.path.insert(0, str(CI_DIR))


def _load_ci(name: str):
    spec = importlib.util.spec_from_file_location(name, CI_DIR / f"{name}.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


gdrive_intake = _load_ci("gdrive_intake")
proposal_handler = _load_ci("proposal_handler")
rubric_review = _load_ci("rubric_review")


class _FakeResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class GDriveIntakeTests(unittest.TestCase):
    def test_extract_author_info_standard_and_mailto(self) -> None:
        body = (
            "### Author Information\n"
            "- **Author:** Jogeashwar Singh Sidhu\n"
            "- **Email:** jogisidhu06@gmail.com\n"
            "- **GitHub:** @jsidhu06\n"
        )
        self.assertEqual(
            gdrive_intake.extract_author_info(body),
            {"author_name": "Jogeashwar Singh Sidhu", "author_email": "jogisidhu06@gmail.com"},
        )
        mailto_body = (
            "- **Author:** Alice Smith\n"
            "- **Email:** [Alice.Smith@MIT.edu](mailto:Alice.Smith@MIT.edu)\n"
        )
        self.assertEqual(
            gdrive_intake.extract_author_info(mailto_body),
            {"author_name": "Alice Smith", "author_email": "alice.smith@mit.edu"},
        )
        missing_body = "- **Author:** N/A\n- **Email:** none\n"
        self.assertEqual(
            gdrive_intake.extract_author_info(missing_body),
            {"author_name": "", "author_email": ""},
        )

    def test_slugify_proposal_title(self) -> None:
        self.assertEqual(
            gdrive_intake.slugify_proposal_title("[Proposal] American and Bermudan knock-in barrier options"),
            "american-and-bermudan-knock-in-barri",
        )
        self.assertEqual(gdrive_intake.slugify_proposal_title("[Proposal]   "), "task")
        self.assertEqual(gdrive_intake.slugify_proposal_title("MuJoCo: Lid Twist & Lift!"), "mujoco-lid-twist-lift")

    def test_disabled_when_unconfigured(self) -> None:
        with mock.patch.dict(os.environ, {"GDRIVE_BRIDGE_URL": "", "GDRIVE_BRIDGE_SECRET": ""}, clear=False):
            self.assertFalse(gdrive_intake.is_configured())
            res = gdrive_intake.provision_intake_folder(
                issue_number=81,
                title="[Proposal] Test",
                body="- **Email:** a@gmail.com\n",
                track="track-b",
            )
            self.assertEqual(res, {"ok": False, "status": "disabled"})
            rev = gdrive_intake.revoke_intake_folder(81)
            self.assertEqual(rev, {"ok": False, "status": "disabled"})

    def test_provision_payload_and_response(self) -> None:
        captured: dict = {}

        def fake_opener(req, timeout=30):
            captured["url"] = req.full_url
            captured["body"] = json.loads(req.data.decode("utf-8"))
            captured["timeout"] = timeout
            return _FakeResponse({"ok": True, "status": "shared", "folder_name": "issue-90-heston-barrier"})

        res = gdrive_intake.provision_intake_folder(
            issue_number=90,
            title="[Proposal] Heston Barrier Options",
            body="- **Author:** Alice\n- **Email:** alice@gmail.com\n",
            track="track-b",
            issue_url="https://github.com/frontierwork/frontierwork/issues/90",
            bridge_url="https://script.google.com/macros/s/fake/exec",
            bridge_secret="super-secret-value",
            opener=fake_opener,
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["status"], "shared")
        self.assertEqual(captured["url"], "https://script.google.com/macros/s/fake/exec")
        self.assertEqual(captured["body"]["action"], "provision")
        self.assertEqual(captured["body"]["secret"], "super-secret-value")
        self.assertEqual(captured["body"]["issue_number"], 90)
        self.assertEqual(captured["body"]["author_email"], "alice@gmail.com")
        self.assertEqual(captured["body"]["track"], "track-b")

    def test_error_scrubs_secret_url_and_email(self) -> None:
        def failing_opener(req, timeout=30):
            raise urllib.error.HTTPError(
                req.full_url,
                500,
                "Failed for super-secret-value and alice@private.edu",
                {},
                io.BytesIO(b""),
            )

        res = gdrive_intake.provision_intake_folder(
            issue_number=81,
            title="[Proposal] Test",
            body="- **Email:** alice@private.edu\n",
            track="track-a",
            bridge_url="https://script.google.com/macros/s/fake/exec",
            bridge_secret="super-secret-value",
            opener=failing_opener,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["status"], "error")
        self.assertNotIn("super-secret-value", res["error"])
        self.assertNotIn("alice@private.edu", res["error"])

    def test_render_intake_approval_note_never_leaks_private_fields(self) -> None:
        for status, expected_phrase in (
            ("shared", "shared privately with your registered proposal email"),
            ("already_shared", "shared privately with your registered proposal email"),
            ("waiting_gmail", "reply with your Gmail address"),
            ("no_email", "DM your Gmail / Google Account email"),
        ):
            note = gdrive_intake.render_intake_approval_note(
                {
                    "ok": True,
                    "status": status,
                    "folder_name": "issue-81-mujoco-lid",
                    "masked_email": "al***@mit.edu",
                }
            )
            self.assertIn("`issue-81-mujoco-lid`", note)
            self.assertIn(expected_phrase, note)
            self.assertNotIn("drive.google.com", note)
            self.assertNotIn("al***@mit.edu", note)
        self.assertEqual(gdrive_intake.render_intake_approval_note({"ok": False, "status": "disabled"}), "")
        self.assertEqual(gdrive_intake.render_intake_approval_note({"ok": False, "status": "error"}), "")

    def test_proposal_handler_approve_and_decline_hooks(self) -> None:
        posted_comments: list[str] = []

        def fake_gh_api(path, token, method="GET", body=None):
            if method == "POST" and path.endswith("/comments"):
                posted_comments.append(str((body or {}).get("body") or ""))
                return 201, {"id": 1}
            if method == "GET" and "/comments" in path:
                return 200, []
            return 200, {}

        issue = {
            "number": 81,
            "title": "[Proposal] MuJoCo Cap Twist",
            "body": (
                "- **Contribution Track:** Track B — Domain Expert Co-Build\n"
                "- **Author:** Alice\n"
                "- **Email:** alice@university.edu\n"
                "- **GitHub:** @alice\n"
            ),
            "html_url": "https://github.com/frontierwork/frontierwork/issues/81",
            "labels": [{"name": "task-proposal"}, {"name": "track-b"}],
            "assignees": [],
        }

        with (
            mock.patch.object(proposal_handler, "gh_api", side_effect=fake_gh_api),
            mock.patch.object(proposal_handler, "_refresh_linked_prs_proposal_gate", return_value=[]),
            mock.patch.object(proposal_handler.discord_notify, "send_or_update", return_value={}),
            mock.patch.object(
                proposal_handler.gdrive_intake,
                "provision_intake_folder",
                return_value={"ok": True, "status": "waiting_gmail", "folder_name": "issue-81-mujoco-cap-twist"},
            ) as mock_prov,
            mock.patch.object(
                proposal_handler.gdrive_intake,
                "revoke_intake_folder",
                return_value={"ok": True, "status": "revoked", "folder_name": "issue-81-mujoco-cap-twist"},
            ) as mock_rev,
        ):
            rc = proposal_handler._handle_approve("frontierwork/frontierwork", issue, [], "Jeffjeno", "tok")
            self.assertEqual(rc, 0)
            mock_prov.assert_called_once()
            self.assertEqual(len(posted_comments), 1)
            self.assertIn("`issue-81-mujoco-cap-twist`", posted_comments[0])
            self.assertIn("reply with your Gmail address", posted_comments[0])
            self.assertNotIn("alice@university.edu", posted_comments[0])
            self.assertNotIn("drive.google.com", posted_comments[0])

            rc_dec = proposal_handler._handle_decline("frontierwork/frontierwork", issue, ["out", "of", "scope"], "Jeffjeno", "tok")
            self.assertEqual(rc_dec, 0)
            mock_rev.assert_called_once_with(81, reason="out of scope")

    def test_apps_script_pure_helpers_with_node(self) -> None:
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        gs_path = ROOT / "scripts" / "gdrive_intake_bridge.gs"
        harness = (
            "const fs = require('fs');\n"
            "const vm = require('vm');\n"
            f"const code = fs.readFileSync({json.dumps(str(gs_path))}, 'utf8');\n"
            "const ctx = {};\n"
            "new vm.Script(code + '\\nthis.__FW_SUBJECT_RE = FW_SUBJECT_RE;', { filename: 'gdrive_intake_bridge.gs' }).runInNewContext(ctx);\n"
            "const results = {\n"
            "  has_entrypoints: typeof ctx.doPost === 'function' && typeof ctx.processGmailReplies === 'function' && typeof ctx.manualGrant === 'function',\n"
            "  eq_same: ctx.timingSafeEqual_('abc123', 'abc123'),\n"
            "  eq_diff: ctx.timingSafeEqual_('abc123', 'abc124'),\n"
            "  eq_empty: ctx.timingSafeEqual_('', ''),\n"
            "  mask: ctx.maskEmail_('alice.smith@mit.edu'),\n"
            "  clip: Buffer.byteLength(ctx.clipUtf8_('测试标题超长中文字符串测试标题超长中文字符串', 20), 'utf8') <= 20,\n"
            "  plain_first: ctx.extractReplyEmail_('alice.lab@gmail.com\\n\\nOn Thu, Jan 1 wrote:\\n> old@mit.edu', 'owner@gmail.com', 'old@mit.edu'),\n"
            "  cn_quote: ctx.extractReplyEmail_('  <bob99@gmail.com>\\n在 2027年1月1日 写道：\\n> old@edu.cn', 'owner@gmail.com', 'old@edu.cn'),\n"
            "  sig_strip: ctx.extractReplyEmail_('Please use carol@gmail.com\\n-- \\nCarol\\ncarol@work.edu', 'owner@gmail.com', 'carol@work.edu'),\n"
            "  ambiguous: ctx.extractReplyEmail_('try a@gmail.com or b@gmail.com', 'owner@gmail.com', 'old@mit.edu'),\n"
            "  empty_reply: ctx.extractReplyEmail_('> quoted@gmail.com', 'owner@gmail.com', 'old@mit.edu'),\n"
            "  relinked_reg: ctx.extractReplyEmail_('old@mit.edu\\n', 'owner@gmail.com', 'old@mit.edu'),\n"
            "  subj: 'Re: [FrontierWork #81 · K9M2P7Q4X2] Private Upload'.match(ctx.__FW_SUBJECT_RE).slice(1, 3),\n"
            "};\n"
            "console.log(JSON.stringify(results));\n"
        )
        run = subprocess.run([node, "-e", harness], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        data = json.loads(run.stdout)
        self.assertTrue(data["has_entrypoints"])
        self.assertTrue(data["eq_same"])
        self.assertFalse(data["eq_diff"])
        self.assertFalse(data["eq_empty"])
        self.assertEqual(data["mask"], "al***@mit.edu")
        self.assertTrue(data["clip"])
        self.assertEqual(data["plain_first"], {"ok": True, "email": "alice.lab@gmail.com", "reason": "first_line"})
        self.assertEqual(data["cn_quote"], {"ok": True, "email": "bob99@gmail.com", "reason": "first_line"})
        self.assertEqual(data["sig_strip"], {"ok": True, "email": "carol@gmail.com", "reason": "single_match"})
        self.assertEqual(data["ambiguous"]["ok"], False)
        self.assertEqual(data["ambiguous"]["reason"], "multiple_emails")
        self.assertEqual(data["empty_reply"]["ok"], False)
        self.assertEqual(data["relinked_reg"], {"ok": True, "email": "old@mit.edu", "reason": "first_line"})
        self.assertEqual(data["subj"], ["81", "K9M2P7Q4X2"])


if __name__ == "__main__":
    unittest.main()
