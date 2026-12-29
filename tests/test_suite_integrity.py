from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SKILLS_ROOT = REPO_ROOT / "skills"
INSTALL_SH = REPO_ROOT / "install.sh"

EXPECTED_SKILLS = (
    "sdlc-setup",
    "lean-sdlc",
    "zero-touch-qa",
    "product-discovery-loop",
    "virtual-customer-lab",
)

_LINK_RE = re.compile(r"\[[^\]]+\]\((\.{1,2}/[^)#]+)\)")


def _assert_codex_strict_schema(testcase: unittest.TestCase, schema: dict, path: str = "$") -> None:
    """Verify OpenAI/Codex strict structured output constraints recursively."""
    if schema.get("type") == "object":
        testcase.assertIs(schema.get("additionalProperties"), False, f"{path} must set additionalProperties=false")
        props = schema.get("properties") or {}
        req = set(schema.get("required") or [])
        testcase.assertEqual(req, set(props.keys()), f"{path} required keys must match all properties")
        for k, v in props.items():
            if isinstance(v, dict):
                _assert_codex_strict_schema(testcase, v, f"{path}.{k}")
    elif schema.get("type") == "array" and isinstance(schema.get("items"), dict):
        _assert_codex_strict_schema(testcase, schema["items"], f"{path}[]")


class SuiteIntegrityTests(unittest.TestCase):
    def test_all_five_skills_frontmatter_budget_links_and_strict_schemas(self) -> None:
        for name in EXPECTED_SKILLS:
            sdir = SKILLS_ROOT / name
            skill_md = sdir / "SKILL.md"
            self.assertTrue(skill_md.is_file(), f"Missing {skill_md}")
            text = skill_md.read_text(encoding="utf-8")
            self.assertLessEqual(len(text.splitlines()), 180, f"{name}/SKILL.md > 180 lines")
            self.assertLessEqual(len(text.encode("utf-8")), 12000, f"{name}/SKILL.md > 12KB")
            self.assertTrue(text.startswith("---\n"))
            self.assertIn(f"name: {name}", text)
            self.assertIn("description:", text)

            for md in [skill_md, *sorted((sdir / "references").glob("*.md"))]:
                content = md.read_text(encoding="utf-8")
                self.assertNotIn("/Users/", content, f"Personal path in {md}")
                for rel in _LINK_RE.findall(content):
                    self.assertTrue((md.parent / rel).resolve().exists(), f"Broken link {rel} in {md}")

        # Validate all JSON schemas parse cleanly; enforce Codex strict-output on report schemas
        for schema_path in sorted(SKILLS_ROOT.glob("*/schemas/*.json")):
            raw = schema_path.read_text(encoding="utf-8")
            self.assertNotIn("/Users/", raw)
            parsed = json.loads(raw)
            if schema_path.name in ("bug-report.schema.json", "persona-report.schema.json"):
                _assert_codex_strict_schema(self, parsed)

        for py in [*sorted((REPO_ROOT / "shared").glob("*.py")), *sorted(SKILLS_ROOT.glob("*/scripts/*.py"))]:
            self.assertNotIn("/Users/", py.read_text(encoding="utf-8"), f"Personal path in {py}")

    def test_shared_modules_byte_identical_across_all_skills(self) -> None:
        cs_canon = (REPO_ROOT / "shared" / "contact_sheet.py").read_bytes()
        for name in ("zero-touch-qa", "product-discovery-loop", "virtual-customer-lab"):
            self.assertEqual(cs_canon, (SKILLS_ROOT / name / "scripts" / "contact_sheet.py").read_bytes())

        env_canon = (REPO_ROOT / "shared" / "run_envelope.py").read_bytes()
        for name in ("zero-touch-qa", "product-discovery-loop", "virtual-customer-lab"):
            self.assertEqual(env_canon, (SKILLS_ROOT / name / "scripts" / "run_envelope.py").read_bytes())

    def test_install_sh_safety_ownership_validation_and_modes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            fake_home = Path(td)
            env = {**os.environ, "HOME": str(fake_home)}

            # 1. Invalid target in list MUST fail BEFORE mutating earlier targets!
            r_bad = subprocess.run(
                ["bash", str(INSTALL_SH), "--targets", "agents,bogus"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_bad.returncode, 0)
            self.assertFalse((fake_home / ".agents").exists())

            # 2. Stdin pipe (curl | bash) dry-run works under set -u
            r_pipe = subprocess.run(
                ["bash", "-s", "--", "--dry-run"],
                input=INSTALL_SH.read_text(encoding="utf-8"),
                text=True,
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertIn("Would clone/update", r_pipe.stdout)

            # 3. Ownership protection: foreign existing directory MUST NOT be overwritten or deleted without --force!
            foreign = fake_home / ".agents" / "skills" / "lean-sdlc"
            foreign.mkdir(parents=True)
            (foreign / "CUSTOM.md").write_text("my custom skill", encoding="utf-8")

            r_for = subprocess.run(["bash", str(INSTALL_SH)], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_for.returncode, 0)
            self.assertTrue((foreign / "CUSTOM.md").is_file())
            # Also nothing else should have been installed because preflight failed first!
            self.assertFalse((fake_home / ".agents/skills/sdlc-setup").exists())

            r_un_for = subprocess.run(["bash", str(INSTALL_SH), "--uninstall"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_un_for.returncode, 0)
            self.assertTrue((foreign / "CUSTOM.md").is_file())

            # 3b. Forged empty/mismatched/symlinked/extra-newline ownership marker & foreign symlink MUST be refused (R2-F07, R3-F11)!
            (foreign / ".ai-automation-sdlc-skills-owner").write_text("owner=other\nskill=lean-sdlc\n", encoding="utf-8")
            r_forged = subprocess.run(["bash", str(INSTALL_SH), "--uninstall", "--only", "lean-sdlc"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_forged.returncode, 0)
            self.assertTrue((foreign / "CUSTOM.md").is_file())

            # Extra trailing newline in ownership marker MUST fail exact byte check (R3-F11)
            (foreign / ".ai-automation-sdlc-skills-owner").write_text("owner=ai-automation-sdlc-skills\nskill=lean-sdlc\n\n", encoding="utf-8")
            r_nl = subprocess.run(["bash", str(INSTALL_SH), "--uninstall", "--only", "lean-sdlc"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_nl.returncode, 0)
            self.assertTrue((foreign / "CUSTOM.md").is_file())

            # Symlinked ownership marker MUST be refused (R3-F11)
            real_marker = fake_home / "real_marker.txt"
            real_marker.write_text("owner=ai-automation-sdlc-skills\nskill=lean-sdlc\n", encoding="utf-8")
            (foreign / ".ai-automation-sdlc-skills-owner").unlink()
            (foreign / ".ai-automation-sdlc-skills-owner").symlink_to(real_marker)
            r_symm = subprocess.run(["bash", str(INSTALL_SH), "--uninstall", "--only", "lean-sdlc"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_symm.returncode, 0)
            self.assertTrue((foreign / "CUSTOM.md").is_file())

            decoy_root = fake_home / "fake-ai-automation-sdlc-skills" / "skills" / "zero-touch-qa"
            decoy_root.mkdir(parents=True)
            (decoy_root / "DECOY.md").write_text("do not delete", encoding="utf-8")
            (fake_home / ".agents" / "skills" / "zero-touch-qa").symlink_to(decoy_root)
            r_decoy = subprocess.run(["bash", str(INSTALL_SH), "--uninstall", "--only", "zero-touch-qa"], env=env, capture_output=True, text=True)
            self.assertNotEqual(r_decoy.returncode, 0)
            self.assertTrue((fake_home / ".agents" / "skills" / "zero-touch-qa").is_symlink())
            (fake_home / ".agents" / "skills" / "zero-touch-qa").unlink()

            # 4. With --force, install succeeds across all 5 skills
            subprocess.run(["bash", str(INSTALL_SH), "--force"], env=env, check=True, capture_output=True)
            for name in EXPECTED_SKILLS:
                self.assertTrue((fake_home / ".agents/skills" / name).is_symlink())
                self.assertTrue((fake_home / ".claude/skills" / name / "SKILL.md").is_file())

            # 5. Owned symlink uninstall succeeds cleanly WITHOUT --force
            subprocess.run(["bash", str(INSTALL_SH), "--uninstall"], env=env, check=True, capture_output=True)
            for name in EXPECTED_SKILLS:
                self.assertFalse((fake_home / ".agents/skills" / name).exists())

            # 6. Staged --copy writes ownership marker and supports clean uninstall
            subprocess.run(
                ["bash", str(INSTALL_SH), "--copy", "--only", "sdlc-setup,lean-sdlc", "--targets", "agents,claude,codex,gemini"],
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertTrue((fake_home / ".agents/skills/sdlc-setup/.ai-automation-sdlc-skills-owner").is_file())
            subprocess.run(
                ["bash", str(INSTALL_SH), "--uninstall", "--only", "sdlc-setup,lean-sdlc", "--targets", "agents,claude,codex,gemini"],
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertFalse((fake_home / ".agents/skills/sdlc-setup").exists())

            # 7. Vendor-neutral `--target-dir` installs ONLY into custom path, refuses '/', and supports clean uninstall!
            r_root = subprocess.run(
                ["bash", str(INSTALL_SH), "--target-dir", "/"],
                env=env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(r_root.returncode, 0)

            custom_dir = fake_home / ".cursor" / "skills"
            subprocess.run(
                ["bash", str(INSTALL_SH), "--copy", "--only", "lean-sdlc,virtual-customer-lab", "--target-dir", str(custom_dir)],
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertTrue((custom_dir / "lean-sdlc" / "SKILL.md").is_file())
            self.assertTrue((custom_dir / "virtual-customer-lab" / ".ai-automation-sdlc-skills-owner").is_file())
            # Must NOT touch default ~/.agents or ~/.claude when only --target-dir was passed!
            self.assertFalse((fake_home / ".agents/skills/virtual-customer-lab").exists())
            subprocess.run(
                ["bash", str(INSTALL_SH), "--uninstall", "--only", "lean-sdlc,virtual-customer-lab", "--target-dir", str(custom_dir)],
                env=env,
                check=True,
                capture_output=True,
            )
            self.assertFalse((custom_dir / "lean-sdlc").exists())
            self.assertFalse((custom_dir / "virtual-customer-lab").exists())


if __name__ == "__main__":
    unittest.main()
