"""Regression tests for GH #77: challenge output hygiene and the UNCONFIGURED status.

Dogfooding v1.7.1: `challenge <repo> --out /tmp/result.json` on a repository without a
`.checkyourself/challenges.json` silently created `.checkyourself/` inside the repository
(dirtying a clean checkout and breaking downstream gates such as fl4write.exhaustive) and
reported all 20 surfaces as `FAIL`, as if each had run and failed.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "checkyourself.py"
PASSING_COMMAND = [sys.executable, "-c", "import unittest; print('1 passed in 0.01s')"]
HAVE_GIT = shutil.which("git") is not None


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
    )


def write_challenges(project: Path, definitions: dict) -> None:
    path = project / ".checkyourself" / "challenges.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": "checkyourself-challenges/1", "challenges": definitions}), encoding="utf-8")


def passing_s11(command: list[str] | None = None) -> dict:
    return {
        "S11": {
            "command": command or PASSING_COMMAND,
            "timeout_s": 120,
            "success": {"exit_zero": True, "regex_match": r"\b\d+\s+passed\b"},
            "output_kind": "text",
        }
    }


def git_commit_all(project: Path) -> None:
    """Commit the working tree so `git status` can prove later that nothing was written."""
    git = ["git", "-C", str(project)]
    subprocess.run(git + ["init", "-q"], check=True)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["-c", "user.name=t", "-c", "user.email=t@x", "commit", "-qm", "init"], check=True)


def git_is_clean(project: Path) -> bool:
    status = subprocess.run(
        ["git", "-C", str(project), "status", "--porcelain", "--untracked-files=all"],
        text=True,
        capture_output=True,
        check=True,
    )
    return status.stdout == ""


class UnconfiguredProjectTests(unittest.TestCase):
    def test_unconfigured_surfaces_are_unconfigured_not_fail_and_nothing_is_written(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            (project / "app.py").write_text("print('ok')\n", encoding="utf-8")
            if HAVE_GIT:
                git_commit_all(project)
            out = Path(tmp) / "external" / "result.json"
            out.parent.mkdir()
            result = run_cli("challenge", str(project), "--out", str(out), "--format", "json")
            self.assertEqual(result.returncode, 1, result.stderr)
            data = json.loads(result.stdout)
            self.assertFalse((project / ".checkyourself").exists())
            if HAVE_GIT:
                self.assertTrue(git_is_clean(project), "a read-only challenge must leave the checkout clean")
            self.assertTrue(out.is_file())
        statuses = {item["status"] for item in data["surfaces"]}
        self.assertEqual(statuses, {"UNCONFIGURED"})
        self.assertEqual(len(data["surfaces"]), 20)
        self.assertEqual(data["receipts"], [])
        self.assertEqual(data["findings"], [])
        self.assertFalse(data["complete"])
        self.assertTrue(all(item["receipt"] is None for item in data["surfaces"]))
        self.assertTrue(all("challenges.json" in item["reasons"][0] for item in data["surfaces"]))
        self.assertTrue(all("checkyourself init" in item["reasons"][0] for item in data["surfaces"]))

    def test_single_unconfigured_surface_with_text_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            result = run_cli("challenge", str(project), "--surface", "S07")
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("Challenges incomplete", result.stdout)
        self.assertIn("- S07: UNCONFIGURED", result.stdout)
        self.assertIn("Receipts: 0", result.stdout)
        self.assertNotIn("FAIL", result.stdout)


class ConfiguredChallengeTests(unittest.TestCase):
    def test_receipts_are_written_and_every_path_is_printed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            write_challenges(project, passing_s11())
            result = run_cli("challenge", str(project), "--surface", "S11")
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            for relative in (
                ".checkyourself/local-integrity-binding.key",
                ".checkyourself/challenge-runs/S11.capture.json",
                ".checkyourself/challenge-runs/S11.receipt.json",
            ):
                self.assertTrue((project / relative).is_file(), relative)
                self.assertIn(f"Wrote: {relative}", result.stdout)
            self.assertIn("Challenges passed", result.stdout)

    def test_json_mode_keeps_stdout_parseable_and_prints_paths_on_stderr(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            write_challenges(project, passing_s11())
            result = run_cli("challenge", str(project), "--surface", "S11", "--format", "json")
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["surfaces"][0]["status"], "PASS")
            self.assertIn("Wrote: .checkyourself/challenge-runs/S11.capture.json", result.stderr)
            self.assertIn("Wrote: .checkyourself/challenge-runs/S11.receipt.json", result.stderr)
            self.assertNotIn("Wrote:", result.stdout)

    def test_no_write_executes_but_writes_nothing_inside_the_project(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            write_challenges(project, passing_s11())
            if HAVE_GIT:
                git_commit_all(project)
            out = Path(tmp) / "external.json"
            result = run_cli("challenge", str(project), "--surface", "S11", "--no-write", "--out", str(out))
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertFalse((project / ".checkyourself" / "challenge-runs").exists())
            self.assertFalse((project / ".checkyourself" / "local-integrity-binding.key").exists())
            if HAVE_GIT:
                self.assertTrue(git_is_clean(project))
            self.assertIn("Wrote nothing inside the project (--no-write).", result.stdout)
            self.assertIn(f"Wrote: {out}", result.stdout)
            data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual(data["surfaces"][0]["status"], "PASS")
        self.assertIsNone(data["surfaces"][0]["receipt"])
        self.assertEqual(data["receipts"], [])
        self.assertTrue(data["complete"])

    def test_no_write_failure_is_reported_without_a_receipt(self) -> None:
        failing = [sys.executable, "-c", "import unittest; print('0 passed in 0.01s'); raise SystemExit(3)"]
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            write_challenges(project, passing_s11(failing))
            result = run_cli("challenge", str(project), "--surface", "S11", "--no-write", "--format", "json")
            self.assertEqual(result.returncode, 1, result.stderr)
            data = json.loads(result.stdout)
            self.assertFalse((project / ".checkyourself" / "challenge-runs").exists())
        self.assertEqual(data["surfaces"][0]["status"], "FAIL")
        self.assertEqual(len(data["findings"]), 1)
        self.assertEqual(data["receipts"], [])
        self.assertFalse(data["complete"])

    def test_describe_lists_no_write_and_out(self) -> None:
        manifest = json.loads(run_cli("describe", "--format", "json").stdout)
        challenge = next(command for command in manifest["commands"] if command["name"] == "challenge")
        self.assertIn("no_write", challenge["inputs"])
        self.assertIn("out", challenge["inputs"])


if __name__ == "__main__":
    unittest.main()
