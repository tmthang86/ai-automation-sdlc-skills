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
            self.assertIn(
                "curl -fsSL https://raw.githubusercontent.com/tmthang86/ai-automation-sdlc-skills/main/install.sh | bash",
                txt,
            )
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

    def test_preflight_detects_harnesses_git_siblings_case_mismatch_and_separate_files(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fake_home = root / "home"
            fake_home.mkdir()
            repo = root / "DemoMacApp"
            repo.mkdir()
            (repo / "Package.swift").write_text("// swift\n", encoding="utf-8")
            (repo / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            (repo / "CLAUDE.md").write_text("# Separate Claude\n", encoding="utf-8")

            # 1. Host detection with NO Claude vs WITH Claude signals (dir, file, cli, env, app)
            h_none = wam.detect_host_harnesses(
                home=fake_home,
                env={},
                which_fn=lambda _: None,
                extra_app_paths=(),
                check_gh_auth=False,
            )
            self.assertFalse(h_none["claude"]["installed"])
            self.assertFalse(h_none["codex"]["installed"])
            self.assertFalse(h_none["antigravity"]["installed"])
            self.assertFalse(h_none["gh"]["installed"])

            (fake_home / ".claude").mkdir()
            (fake_home / ".claude.json").write_text("{}", encoding="utf-8")
            fake_app = root / "Claude.app"
            fake_app.mkdir()
            h_all = wam.detect_host_harnesses(
                home=fake_home,
                env={"CLAUDECODE": "1"},
                which_fn=lambda name: f"/usr/bin/{name}" if name in ("claude", "codex", "agy", "gh") else None,
                extra_app_paths=(fake_app,),
                check_gh_auth=False,
            )
            self.assertTrue(h_all["claude"]["installed"])
            self.assertIn("cli:claude", h_all["claude"]["signals"])
            self.assertIn("dir:~/.claude", h_all["claude"]["signals"])
            self.assertIn("file:~/.claude.json", h_all["claude"]["signals"])
            self.assertIn("env:CLAUDECODE", h_all["claude"]["signals"])
            self.assertIn("app:Claude.app", h_all["claude"]["signals"])
            self.assertTrue(h_all["codex"]["installed"])
            self.assertTrue(h_all["antigravity"]["installed"])
            self.assertTrue(h_all["gh"]["installed"])

            # 2. Preflight reports separate files, stack hints, sibling skills, and non-git warning
            pf = wam.preflight_repo(
                repo,
                home=fake_home,
                env={},
                which_fn=lambda name: "/usr/bin/claude" if name == "claude" else None,
                extra_app_paths=(),
                check_gh_auth=False,
            )
            self.assertTrue(pf["harnesses"]["claude"]["installed"])
            self.assertTrue(pf["instruction_files"]["separate_files"])
            self.assertFalse(pf["instruction_files"]["symlinked_together"])
            self.assertEqual(pf["instruction_files"]["recommended_symlink_mode"], "always")
            self.assertIn("Package.swift", pf["stack_hints"])
            self.assertEqual(pf["sibling_skills"]["missing"], [])
            self.assertEqual(set(pf["sibling_skills"]["present"]), set(wam.ALL_FRAMEWORKS))
            self.assertFalse(pf["git"]["is_repo"])
            self.assertTrue(any("separate regular files" in w for w in pf["warnings"]))

            # 3. CLI --preflight succeeds cleanly and rejects mutation flags
            self.assertEqual(wam.main(["--preflight", "--repo", str(repo)]), 0)
            self.assertEqual(wam.main(["--preflight", "--repo", str(repo), "--frameworks", "all"]), 2)

            # 4. Upgrade detection: outdated managed block, outdated .sdlc/config.json, qa-engine v2.1, missing hooks
            up_repo = root / "UpgradeApp"
            up_repo.mkdir()
            (up_repo / ".sdlc").mkdir()
            (up_repo / ".sdlc" / "config.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "project": "UpgradeApp",
                        "enabled": ["lean-sdlc", "zero-touch-qa"],
                        "configs": {"qa_manifest": "qa-engine.json"},
                    }
                ),
                encoding="utf-8",
            )
            (up_repo / "AGENTS.md").write_text(
                "# Rules\n\n"
                "<!-- SDLC-SKILLS:START frameworks=lean-sdlc,zero-touch-qa -->\n"
                "old block referencing npx skills add\n"
                "<!-- SDLC-SKILLS:END -->\n",
                encoding="utf-8",
            )
            (up_repo / "CLAUDE.md").symlink_to("AGENTS.md")
            (up_repo / "qa-engine.json").write_text(
                json.dumps({"schema_version": "2.1", "project": "UpgradeApp", "platform": "macos-appkit", "layers": {}}),
                encoding="utf-8",
            )

            pf_up = wam.preflight_repo(
                up_repo,
                home=fake_home,
                env={},
                which_fn=lambda name: f"/usr/bin/{name}" if name in ("claude", "agy") else None,
                extra_app_paths=(),
                check_gh_auth=False,
            )
            self.assertEqual(pf_up["setup_mode"], "upgrade")
            self.assertTrue(pf_up["instruction_files"]["managed_block_present"])
            self.assertTrue(pf_up["instruction_files"]["managed_block_outdated"])
            self.assertGreater(pf_up["instruction_files"]["agents_md"]["bytes"], 0)
            self.assertGreater(pf_up["instruction_files"]["agents_md"]["lines"], 0)
            self.assertTrue(pf_up["existing_frameworks"]["config_outdated"])
            self.assertEqual(pf_up["existing_frameworks"]["qa_schema_version"], "2.1")
            recs = "\n".join(pf_up["upgrade_recommendations"])
            self.assertIn("Refresh outdated SDLC-SKILLS managed block", recs)
            self.assertIn("Update .sdlc/config.json", recs)
            self.assertIn("schema_version 2.1 -> 2.2", recs)
            self.assertIn(".agents/hooks.json", recs)
            self.assertIn(".claude/settings.json", recs)

            # After re-wiring, managed_block_outdated and config_outdated both become False!
            wam.wire_repo(up_repo, frameworks=["lean-sdlc", "zero-touch-qa"])
            pf_after = wam.preflight_repo(
                up_repo,
                home=fake_home,
                env={},
                which_fn=lambda _: None,
                extra_app_paths=(),
                check_gh_auth=False,
            )
            self.assertFalse(pf_after["instruction_files"]["managed_block_outdated"])
            self.assertFalse(pf_after["existing_frameworks"]["config_outdated"])

    def test_symlink_modes_wrong_case_separate_files_and_config_preservation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)

            # 1. Default (--symlink-mode always) creates CLAUDE.md -> AGENTS.md even if Claude not detected
            r_always = root / "always_repo"
            r_always.mkdir()
            res_a = wam.wire_repo(r_always, frameworks=["lean-sdlc"], claude_detected=False)
            self.assertEqual(res_a["symlink_mode"], "always")
            self.assertFalse(res_a["claude_detected"])
            self.assertTrue((r_always / "CLAUDE.md").is_symlink())
            self.assertTrue(res_a["config_file"]["changed"])

            # 2. --symlink-mode auto respects claude_detected when creating CLAUDE.md,
            #    and still creates AGENTS.md -> CLAUDE.md when repo only has CLAUDE.md
            r_auto_no = root / "auto_no_claude"
            r_auto_no.mkdir()
            res_an = wam.wire_repo(r_auto_no, frameworks=["lean-sdlc"], symlink_mode="auto", claude_detected=False)
            self.assertTrue((r_auto_no / "AGENTS.md").is_file())
            self.assertFalse((r_auto_no / "CLAUDE.md").exists())
            self.assertEqual(res_an["symlink_action"], "unchanged")

            r_auto_yes = root / "auto_with_claude"
            r_auto_yes.mkdir()
            wam.wire_repo(r_auto_yes, frameworks=["lean-sdlc"], symlink_mode="auto", claude_detected=True)
            self.assertTrue((r_auto_yes / "CLAUDE.md").is_symlink())

            r_auto_claude_only = root / "auto_claude_only"
            r_auto_claude_only.mkdir()
            (r_auto_claude_only / "CLAUDE.md").write_text("# Claude rules\n", encoding="utf-8")
            wam.wire_repo(r_auto_claude_only, frameworks=["lean-sdlc"], symlink_mode="auto", claude_detected=False)
            self.assertTrue((r_auto_claude_only / "AGENTS.md").is_symlink())

            # 3. Wrong-case filename (claude.md / agents.md) MUST fail closed with git mv hint and ZERO writes!
            r_case = root / "wrong_case"
            r_case.mkdir()
            (r_case / "AGENTS.md").write_text("# Rules\n", encoding="utf-8")
            (r_case / "claude.md").write_text("# Lowercase\n", encoding="utf-8")
            with self.assertRaises(wam.WireError) as ctx:
                wam.wire_repo(r_case, frameworks=["lean-sdlc"])
            self.assertIn("git mv -f claude.md CLAUDE.md", str(ctx.exception))
            self.assertFalse((r_case / ".sdlc" / "config.json").exists())

            # 4. Separate regular AGENTS.md & CLAUDE.md -> fail-safe updates BOTH and emits drift warning!
            r_sep = root / "separate_files"
            r_sep.mkdir()
            (r_sep / "AGENTS.md").write_text("# Agents\n", encoding="utf-8")
            (r_sep / "CLAUDE.md").write_text("# Claude\n", encoding="utf-8")
            res_sep = wam.wire_repo(r_sep, frameworks=["lean-sdlc"])
            self.assertEqual(len(res_sep["updated_files"]), 2)
            self.assertIn("SDLC-SKILLS:START", (r_sep / "AGENTS.md").read_text(encoding="utf-8"))
            self.assertIn("SDLC-SKILLS:START", (r_sep / "CLAUDE.md").read_text(encoding="utf-8"))
            self.assertTrue(any("separate regular files" in w for w in res_sep["warnings"]))

            # 5. Custom .sdlc/config.json paths & extra metadata preserved across --add / --remove-framework!
            r_cfg = root / "preserve_cfg"
            (r_cfg / ".sdlc").mkdir(parents=True)
            (r_cfg / ".sdlc" / "config.json").write_text(
                json.dumps(
                    {
                        "version": 1,
                        "project": "CustomProj",
                        "enabled": ["zero-touch-qa"],
                        "reviewer_order": ["codex", "gemini", "claude"],
                        "configs": {"qa_manifest": "qa/custom-qa.json", "custom_key": "keep-me"},
                    }
                ),
                encoding="utf-8",
            )
            wam.wire_repo(r_cfg, add_frameworks=["lean-sdlc"])
            cfg_after_add = json.loads((r_cfg / ".sdlc" / "config.json").read_text(encoding="utf-8"))
            self.assertEqual(cfg_after_add["configs"]["qa_manifest"], "qa/custom-qa.json")
            self.assertEqual(cfg_after_add["configs"]["register"], "REGISTER.md")
            self.assertEqual(cfg_after_add["configs"]["custom_key"], "keep-me")
            self.assertEqual(cfg_after_add["reviewer_order"], ["codex", "gemini", "claude"])

            wam.wire_repo(r_cfg, remove_frameworks=["zero-touch-qa"])
            cfg_after_rem = json.loads((r_cfg / ".sdlc" / "config.json").read_text(encoding="utf-8"))
            self.assertNotIn("qa_manifest", cfg_after_rem["configs"])
            self.assertEqual(cfg_after_rem["configs"]["register"], "REGISTER.md")
            self.assertEqual(cfg_after_rem["configs"]["custom_key"], "keep-me")

            # 6. Conflicting flags, missing repo, and directory AGENTS.md fail closed with WireError / exit 2!
            self.assertEqual(wam.main(["--repo", str(root / "does_not_exist"), "--frameworks", "lean-sdlc"]), 2)
            self.assertEqual(wam.main(["--repo", str(r_always), "--frameworks", "lean-sdlc", "--add", "zero-touch-qa"]), 2)
            self.assertEqual(wam.main(["--repo", str(r_always), "--remove", "--add", "lean-sdlc"]), 2)
            self.assertEqual(wam.main(["--repo", str(r_always), "--no-symlink", "--symlink-mode", "always"]), 2)

            r_dir = root / "dir_agents"
            (r_dir / "AGENTS.md").mkdir(parents=True)
            with self.assertRaises(wam.WireError):
                wam.wire_repo(r_dir, frameworks=["lean-sdlc"])

    def test_preflight_detects_universal_stacks_and_open_clis(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            repo = root / "PolyglotApp"
            repo.mkdir()
            (repo / "App.csproj").write_text("<Project />\n", encoding="utf-8")
            (repo / "composer.json").write_text("{}\n", encoding="utf-8")
            (repo / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n", encoding="utf-8")
            (repo / ".gitlab-ci.yml").write_text("stages: [test]\n", encoding="utf-8")
            fake_home = root / "home"
            fake_home.mkdir()

            def _fake_which(name: str) -> str | None:
                return f"/usr/bin/{name}" if name in ("glab", "opencode", "cursor") else None

            info = wam.preflight_repo(
                repo,
                home=fake_home,
                env={},
                which_fn=_fake_which,
                extra_app_paths=[],
                check_gh_auth=False,
            )
            for expected in ("App.csproj", "composer.json", "CMakeLists.txt", ".gitlab-ci.yml"):
                self.assertIn(expected, info["stack_hints"])
            self.assertEqual(info["harnesses"]["other_clis"], ["glab", "opencode", "cursor"])


if __name__ == "__main__":
    unittest.main()
