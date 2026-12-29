from __future__ import annotations

import json
import stat
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SETUP_SCRIPTS = REPO_ROOT / "skills" / "sdlc-setup" / "scripts"
sys.path.insert(0, str(SETUP_SCRIPTS))

import wire_agents_md as wam  # noqa: E402


class WireAgentsMdTests(unittest.TestCase):
    def test_fresh_repo_budget_role_guard_and_config_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            res = wam.wire_repo(repo, frameworks=wam.parse_frameworks("all"), project_name="DemoApp")
            self.assertLessEqual(res["managed_block_bytes"], wam.MAX_MANAGED_BLOCK_BYTES)
            agents = repo / "AGENTS.md"
            claude = repo / "CLAUDE.md"
            cfg = repo / ".sdlc" / "config.json"
            self.assertTrue(agents.is_file())
            self.assertTrue(claude.is_symlink())
            self.assertTrue(cfg.is_file())
            txt = agents.read_text(encoding="utf-8")
            self.assertIn("Role Guard", txt)
            self.assertIn("npx skills add tmthang86/ai-automation-sdlc-skills -g", txt)
            self.assertEqual(json.loads(cfg.read_text())["enabled"], list(wam.ALL_FRAMEWORKS))

    def test_byte_idempotence_crlf_permissions_incremental_add_and_remove_noop(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            # --remove on an unwired repo MUST be a genuine no-op (creates zero files!)
            res_noop = wam.wire_repo(repo, remove_all=True)
            self.assertEqual(res_noop["updated_files"], [])
            self.assertFalse((repo / "AGENTS.md").exists())

            # Existing CRLF file with text AFTER managed block + custom permissions 0o640
            agents = repo / "AGENTS.md"
            agents.write_bytes(b"# Header\r\n\r\n- Keep rule 1.\r\n")
            agents.chmod(0o640)

            wam.wire_repo(repo, frameworks=["lean-sdlc"])
            # Append trailing user section AFTER managed block to test exact byte idempotence
            after_first = agents.read_bytes() + b"\r\n## Footer\r\n\r\n- Keep footer.\r\n"
            agents.write_bytes(after_first)

            wam.wire_repo(repo, add_frameworks=["product-discovery-loop"])
            snap1 = agents.read_bytes()
            self.assertIn(b"\r\n", snap1)
            self.assertEqual(stat.S_IMODE(agents.stat().st_mode), 0o640)
            self.assertIn(b"lean-sdlc,product-discovery-loop", snap1)

            # Re-running same command MUST be 100% byte-identical and report changed=False
            res_idem = wam.wire_repo(repo, add_frameworks=["product-discovery-loop"])
            self.assertEqual(agents.read_bytes(), snap1)
            self.assertFalse(res_idem["updated_files"][0]["changed"])

            # Removing one framework preserves the other and existing project name
            wam.wire_repo(repo, frameworks=["lean-sdlc"], project_name="MyCoolProj")
            wam.wire_repo(repo, add_frameworks=["product-discovery-loop"])
            self.assertIn(b"MyCoolProj", agents.read_bytes())
            wam.wire_repo(repo, remove_frameworks=["product-discovery-loop"])
            self.assertIn(b"frameworks=lean-sdlc ", agents.read_bytes().replace(b"-->", b" -->"))
            self.assertIn(b"MyCoolProj", agents.read_bytes())
            self.assertNotIn(b"product-discovery-loop", agents.read_bytes())

    def test_damaged_markers_fail_closed_without_deleting_user_rules(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)
            agents = repo / "AGENTS.md"
            cases = [
                "<!-- SDLC-SKILLS:START frameworks=lean-sdlc -->\n# USER RULE: never touch prod\n",
                "<!-- SDLC-SKILLS:END -->\n# USER RULE\n<!-- SDLC-SKILLS:START -->\n",
                "<!-- SDLC-SKILLS:START -->\n<!-- SDLC-SKILLS:START -->\n<!-- SDLC-SKILLS:END -->\n",
                # R2-F05: valid outer START/END surrounding damaged inner END + user rules + damaged inner START
                (
                    "<!-- SDLC-SKILLS:START frameworks=lean-sdlc -->\n"
                    "old block\n"
                    "<!-- SDLC-SKILLS:END damaged\n"
                    "KEEP ME: critical user rules\n"
                    "<!-- SDLC-SKILLS:START broken\n"
                    "old block 2\n"
                    "<!-- SDLC-SKILLS:END -->\n"
                ),
            ]
            for raw in cases:
                agents.write_text(raw, encoding="utf-8")
                with self.assertRaises(wam.WireError):
                    wam.wire_repo(repo, frameworks=["lean-sdlc"])
                # File MUST remain byte-identical!
                self.assertEqual(agents.read_text(encoding="utf-8"), raw)

            # R3-F10: same-line valid START + damaged END + KEEP ME + valid END MUST fail closed!
            same_line_case = (
                "<!-- SDLC-SKILLS:START --> <!-- SDLC-SKILLS:END damaged\n"
                "KEEP ME\n"
                "<!-- SDLC-SKILLS:END -->\n"
            )
            agents.write_text(same_line_case, encoding="utf-8")
            with self.assertRaises(wam.WireError):
                wam.wire_repo(repo, frameworks=["lean-sdlc"])
            self.assertEqual(agents.read_text(encoding="utf-8"), same_line_case)

            # R3-F22: initial wiring with NO --project-name MUST be 100% byte-idempotent on immediate re-run!
            repo_idem = Path(td) / "idem_fresh"
            repo_idem.mkdir()
            wam.wire_repo(repo_idem, frameworks=["lean-sdlc"])
            first_bytes = (repo_idem / "AGENTS.md").read_bytes()
            r2 = wam.wire_repo(repo_idem, frameworks=["lean-sdlc"])
            self.assertEqual((repo_idem / "AGENTS.md").read_bytes(), first_bytes)
            self.assertFalse(r2["updated_files"][0]["changed"])

    def test_corrupt_or_escaping_sdlc_config_fails_before_any_writes(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside_td:
            # 1. Corrupt .sdlc/config.json MUST raise WireError BEFORE creating AGENTS.md or CLAUDE.md (F10)
            repo1 = Path(td) / "repo1"
            (repo1 / ".sdlc").mkdir(parents=True)
            (repo1 / ".sdlc" / "config.json").write_text("{corrupt", encoding="utf-8")
            with self.assertRaises(wam.WireError):
                wam.wire_repo(repo1, frameworks=["lean-sdlc"])
            self.assertFalse((repo1 / "AGENTS.md").exists())
            self.assertFalse((repo1 / "CLAUDE.md").exists())

            # 2. Symlinked .sdlc escaping repository MUST fail closed with zero writes (R2-F06)
            ext_dir = Path(outside_td) / "ext-sdlc"
            ext_dir.mkdir()
            repo2 = Path(td) / "repo2"
            repo2.mkdir()
            (repo2 / ".sdlc").symlink_to(ext_dir)
            with self.assertRaises(wam.WireError):
                wam.wire_repo(repo2, frameworks=["lean-sdlc"])
            self.assertFalse((repo2 / "AGENTS.md").exists())
            self.assertFalse((ext_dir / "config.json").exists())

            # 3. Symlinked .sdlc/config.json escaping repository MUST fail closed (R2-F06)
            ext_cfg = Path(outside_td) / "secret.json"
            ext_cfg.write_text("{}", encoding="utf-8")
            repo3 = Path(td) / "repo3"
            (repo3 / ".sdlc").mkdir(parents=True)
            (repo3 / ".sdlc" / "config.json").symlink_to(ext_cfg)
            with self.assertRaises(wam.WireError):
                wam.wire_repo(repo3, frameworks=["lean-sdlc"])
            self.assertFalse((repo3 / "AGENTS.md").exists())
            self.assertEqual(ext_cfg.read_text(encoding="utf-8"), "{}")

    def test_third_file_symlinks_preserved_and_external_or_dangling_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td, tempfile.TemporaryDirectory() as outside_td:
            repo = Path(td)
            (repo / "docs").mkdir()
            canonical = repo / "docs" / "agents.md"
            canonical.write_text("# Shared Rules\n", encoding="utf-8")
            (repo / "AGENTS.md").symlink_to("docs/agents.md")
            (repo / "CLAUDE.md").symlink_to("docs/agents.md")

            res = wam.wire_repo(repo, frameworks=["lean-sdlc"])
            self.assertTrue((repo / "AGENTS.md").is_symlink())
            self.assertTrue((repo / "CLAUDE.md").is_symlink())
            self.assertEqual(len(res["updated_files"]), 1)
            self.assertIn("SDLC-SKILLS:START", canonical.read_text(encoding="utf-8"))

            # Symlink pointing outside repo MUST fail closed!
            ext = Path(outside_td) / "private.md"
            ext.write_text("# Secret company rules\n", encoding="utf-8")
            repo2 = Path(td) / "repo2"
            repo2.mkdir()
            (repo2 / "AGENTS.md").symlink_to(ext)
            with self.assertRaises(wam.WireError):
                wam.wire_repo(repo2, frameworks=["lean-sdlc"])
            self.assertTrue((repo2 / "AGENTS.md").is_symlink())
            self.assertEqual(ext.read_text(encoding="utf-8"), "# Secret company rules\n")

            # Dangling symlink MUST fail closed!
            repo3 = Path(td) / "repo3"
            repo3.mkdir()
            (repo3 / "AGENTS.md").symlink_to("does-not-exist.md")
            with self.assertRaises(wam.WireError):
                wam.wire_repo(repo3, frameworks=["lean-sdlc"])


if __name__ == "__main__":
    unittest.main()
