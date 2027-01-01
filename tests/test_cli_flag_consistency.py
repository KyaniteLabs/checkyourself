"""Regression tests for GH #78: consistent --root/--out flags and honest scan_limits.

Dogfooding v1.7.1 showed `--root` accepted by `challenge` but rejected by `scan`, no
`--out` on `score`/`backlog`/`next`, and `scan_limits.incomplete=true` on clean
repositories because `.gguf`/`.csv` fixtures exceeded the size cap and in-repo CLI
symlinks were counted as skipped content.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "checkyourself.py"


def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(cwd or ROOT),
        text=True,
        capture_output=True,
        check=False,
    )


def scan_json(project: Path) -> dict:
    result = run_cli("scan", str(project), "--format", "json", "--no-write")
    assert result.returncode == 0, result.stderr or result.stdout[-800:]
    return json.loads(result.stdout)


class RootFlagConsistencyTests(unittest.TestCase):
    def test_scan_and_diagnostic_accept_root_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.py").write_text("print('ok')\n", encoding="utf-8")
            for verb in ("scan", "diagnostic"):
                with self.subTest(verb=verb):
                    by_flag = run_cli(verb, "--root", str(project), "--format", "json", "--no-write")
                    by_position = run_cli(verb, str(project), "--format", "json", "--no-write")
                    self.assertEqual(by_flag.returncode, 0, by_flag.stderr)
                    self.assertEqual(by_position.returncode, 0, by_position.stderr)
                    self.assertEqual(json.loads(by_flag.stdout)["project"], json.loads(by_position.stdout)["project"])

    def test_coverage_emit_root_labels_and_writes_inside_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "SandRunes"
            project.mkdir()
            elsewhere = Path(tmp) / "elsewhere"
            elsewhere.mkdir()
            result = run_cli("coverage", "--emit", "--root", str(project), cwd=elsewhere)
            self.assertEqual(result.returncode, 0, result.stderr)
            written = project / "CHECKYOURSELF_COVERAGE.generated.json"
            self.assertTrue(written.is_file(), result.stdout)
            self.assertEqual(json.loads(written.read_text(encoding="utf-8"))["project"], "SandRunes")
            self.assertFalse((elsewhere / "CHECKYOURSELF_COVERAGE.generated.json").exists())
            as_json = run_cli("coverage", "--emit", "--root", str(project), "--format", "json", cwd=elsewhere)
            self.assertEqual(json.loads(as_json.stdout)["project"], "SandRunes")

    def test_coverage_emit_project_label_still_wins(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            result = run_cli("coverage", "--emit", "--root", str(project), "--project", "Custom", "--format", "json")
            self.assertEqual(json.loads(result.stdout)["project"], "Custom")


class OutFlagConsistencyTests(unittest.TestCase):
    def findings_file(self, project: Path) -> Path:
        report = scan_json(project)
        path = project / "findings.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        return path

    def test_score_backlog_and_next_write_their_result_to_out(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.py").write_text("print('ok')\n", encoding="utf-8")
            findings = self.findings_file(project)
            for verb in ("score", "backlog", "next"):
                with self.subTest(verb=verb):
                    out = project / f"{verb}.json"
                    result = run_cli(verb, "--findings", str(findings), "--out", str(out), "--format", "json")
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(json.loads(out.read_text(encoding="utf-8")), json.loads(result.stdout))

    def test_out_in_text_mode_prints_the_written_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.py").write_text("print('ok')\n", encoding="utf-8")
            findings = self.findings_file(project)
            out = project / "backlog.json"
            result = run_cli("backlog", "--findings", str(findings), "--out", str(out))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(f"Wrote result:   {out}", result.stdout)
            self.assertTrue(out.is_file())

    def test_describe_manifest_lists_the_new_inputs(self) -> None:
        manifest = json.loads(run_cli("describe", "--format", "json").stdout)
        inputs = {command["name"]: command["inputs"] for command in manifest["commands"]}
        self.assertIn("root", inputs["scan"])
        self.assertIn("root", inputs["coverage --emit"])
        self.assertIn("out", inputs["coverage --emit"])
        for verb in ("score", "backlog", "next"):
            self.assertIn("out", inputs[verb], verb)


class ScanLimitsHonestyTests(unittest.TestCase):
    def test_oversized_binary_and_data_fixtures_do_not_make_the_scan_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "models").mkdir()
            (project / "data").mkdir()
            (project / "models" / "vocab.gguf").write_bytes(b"\x00" * 2_500_000)
            (project / "data" / "table.csv").write_bytes(b"0" * 2_500_000)
            (project / "app.py").write_text("print('ok')\n", encoding="utf-8")
            limits = scan_json(project)["scan_limits"]
        self.assertFalse(limits["incomplete"])
        self.assertEqual(limits["files_oversized"], 0)
        self.assertEqual(limits["files_oversized_nontext"], 2)

    def test_oversized_text_file_still_makes_the_scan_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "large.py").write_text("x" * 2_500_000, encoding="utf-8")
            limits = scan_json(project)["scan_limits"]
        self.assertTrue(limits["incomplete"])
        self.assertEqual(limits["files_oversized"], 1)
        self.assertEqual(limits["files_oversized_nontext"], 0)

    def test_in_repo_symlink_whose_target_is_scanned_is_not_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "bin").mkdir()
            (project / "sandrune").write_text("#!/bin/sh\necho sandrune\n", encoding="utf-8")
            os.symlink("../sandrune", project / "bin" / "sandrune")
            report = scan_json(project)
            limits = report["scan_limits"]
        self.assertFalse(limits["incomplete"])
        self.assertEqual(limits["symlinks_internal_skipped"], 1)
        self.assertEqual(limits["symlinks_skipped"], 0)
        self.assertIn("bin/sandrune", limits["skipped_files"])

    def test_symlink_into_ignored_or_external_targets_stays_incomplete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp) / "repo"
            project.mkdir()
            outside = Path(tmp) / "outside.py"
            outside.write_text("print('outside')\n", encoding="utf-8")
            (project / "bin").mkdir()
            (project / "node_modules" / ".bin").mkdir(parents=True)
            (project / "node_modules" / ".bin" / "tool").write_text("echo tool\n", encoding="utf-8")
            os.symlink(project / "node_modules" / ".bin" / "tool", project / "bin" / "ignored")
            os.symlink(outside, project / "bin" / "external")
            limits = scan_json(project)["scan_limits"]
        self.assertTrue(limits["incomplete"])
        self.assertEqual(limits["symlinks_skipped"], 2)
        self.assertEqual(limits["symlinks_internal_skipped"], 0)

    def test_markdown_report_notes_internal_symlinks_without_the_warning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "bin").mkdir()
            (project / "models").mkdir()
            (project / "sandrune").write_text("#!/bin/sh\necho sandrune\n", encoding="utf-8")
            os.symlink("../sandrune", project / "bin" / "sandrune")
            (project / "models" / "vocab.gguf").write_bytes(b"\x00" * 2_500_000)
            report_path = Path(tmp) / "context.md"
            result = run_cli("scan", "--root", str(project), "--out", str(report_path), "--quiet")
            self.assertEqual(result.returncode, 0, result.stderr)
            text = report_path.read_text(encoding="utf-8")
        self.assertNotIn("WARNING: scan incomplete", text)
        self.assertIn("in-repo symlink(s) were skipped", text)
        self.assertIn("oversized binary or data file(s)", text)

    def test_scan_schema_describes_the_new_counters(self) -> None:
        schema = json.loads((ROOT / "schemas" / "scan.schema.json").read_text(encoding="utf-8"))
        properties = schema["properties"]["scan_limits"]["properties"]
        self.assertIn("symlinks_internal_skipped", properties)
        self.assertIn("files_oversized_nontext", properties)


if __name__ == "__main__":
    unittest.main()
