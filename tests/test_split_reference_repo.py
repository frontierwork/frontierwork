from __future__ import annotations

import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from frontierwork import data as data_mod
from frontierwork import spec


class TestSplitReferenceRepo(unittest.TestCase):
    def test_default_admit_repo_and_env_override(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(data_mod.ADMIT_REPO_ENV, None)
            self.assertEqual(data_mod.default_admit_repo(), "frontierwork/frontierwork-reference")
        with mock.patch.dict(os.environ, {data_mod.ADMIT_REPO_ENV: "org/custom-ref"}, clear=False):
            self.assertEqual(data_mod.default_admit_repo(), "org/custom-ref")

    def test_repo_for_archive_routes_by_tier(self) -> None:
        self.assertEqual(
            data_mod.repo_for_archive(
                data_mod.RUNTIME_ARCHIVE,
                runtime_repo="org/runtime",
                admit_repo="org/reference",
            ),
            "org/runtime",
        )
        self.assertEqual(
            data_mod.repo_for_archive(
                data_mod.ADMIT_ARCHIVE,
                runtime_repo="org/runtime",
                admit_repo="org/reference",
            ),
            "org/reference",
        )

    def test_split_manifest_isolates_parts(self) -> None:
        full = {
            "format": data_mod.FORMAT,
            "canary": spec.CANARY_STRING,
            "task_id": "demo-task",
            "archives": {
                data_mod.RUNTIME_ARCHIVE: {
                    "parts": ["environment/workspace", "tests/data"],
                    "sha256": "a" * 64,
                    "bytes": 100,
                    "files": 2,
                },
                data_mod.ADMIT_ARCHIVE: {
                    "parts": ["solution/files", "controls/alt/files"],
                    "sha256": "b" * 64,
                    "bytes": 200,
                    "files": 3,
                },
            },
            "parts": {
                "environment/workspace": {"sha256": "1" * 64},
                "tests/data": {"sha256": "2" * 64},
                "solution/files": {"sha256": "3" * 64},
                "controls/alt/files": {"sha256": "4" * 64},
            },
        }
        rt = data_mod.split_manifest(full, data_mod.RUNTIME_ARCHIVE)
        ad = data_mod.split_manifest(full, data_mod.ADMIT_ARCHIVE)
        self.assertEqual(rt["tier"], "runtime")
        self.assertEqual(sorted(rt["parts"]), ["environment/workspace", "tests/data"])
        self.assertEqual(list(rt["archives"]), [data_mod.RUNTIME_ARCHIVE])
        self.assertEqual(ad["tier"], "admit")
        self.assertEqual(sorted(ad["parts"]), ["controls/alt/files", "solution/files"])
        self.assertEqual(list(ad["archives"]), [data_mod.ADMIT_ARCHIVE])

    def test_resolve_tier_repos_preserves_staging_compat(self) -> None:
        rt, ad, split = data_mod._resolve_tier_repos("user/staging-repo", None)
        self.assertEqual((rt, ad, split), ("user/staging-repo", "user/staging-repo", False))
        rt, ad, split = data_mod._resolve_tier_repos(None, None)
        self.assertEqual(
            (rt, ad, split),
            ("frontierwork/frontierwork-data", "frontierwork/frontierwork-reference", True),
        )

    def test_restore_dual_repo_urls_runtime_only_skips_reference(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = root / "demo-task"
            for rel, content in (
                ("environment/workspace/a.txt", b"ws"),
                ("solution/files/oracle.txt", b"secret"),
            ):
                p = task / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)
            parts = data_mod.describe(task)
            pack_dir = root / "pack"
            full_manifest = data_mod.pack(task, pack_dir, parts)
            data_mod.write_manifest(task, parts)

            rt_arc = (pack_dir / "demo-task" / data_mod.RUNTIME_ARCHIVE).read_bytes()
            ad_arc = (pack_dir / "demo-task" / data_mod.ADMIT_ARCHIVE).read_bytes()
            rt_manifest = json.dumps(data_mod.split_manifest(full_manifest, data_mod.RUNTIME_ARCHIVE)).encode()
            ad_manifest = json.dumps(data_mod.split_manifest(full_manifest, data_mod.ADMIT_ARCHIVE)).encode()

            import shutil
            shutil.rmtree(task / "environment")
            shutil.rmtree(task / "solution")

            seen: list[str] = []

            def fake_opener(url: str, token: str = ""):
                seen.append(url)
                if "frontierwork-data" in url and url.endswith("manifest.json"):
                    data = rt_manifest
                elif "frontierwork-data" in url and url.endswith(data_mod.RUNTIME_ARCHIVE):
                    data = rt_arc
                elif "frontierwork-reference" in url and url.endswith("manifest.json"):
                    data = ad_manifest
                elif "frontierwork-reference" in url and url.endswith(data_mod.ADMIT_ARCHIVE):
                    data = ad_arc
                else:
                    raise AssertionError(f"unexpected URL: {url}")
                resp = io.BytesIO(data)
                resp.headers = {"Content-Length": str(len(data))}
                return resp

            with mock.patch.dict(os.environ, {data_mod.STORE_ENV: str(root / "cache")}, clear=False):
                restored_rt = data_mod.restore(task, runtime_only=True, opener=fake_opener)
                self.assertEqual(restored_rt, ["environment/workspace"])
                self.assertTrue(all("frontierwork-reference" not in u for u in seen))

                restored_ad = data_mod.restore(task, runtime_only=False, opener=fake_opener)
                self.assertEqual(restored_ad, ["solution/files"])
                self.assertTrue(any("frontierwork-reference" in u for u in seen))


if __name__ == "__main__":
    unittest.main()
