"""Regression tests for GH #76: high-noise false positives in CY-SECRET-002 and CY-CODE-001.

Dogfooding v1.7.1 against SandRunes and fl4write flagged ML token counters
(`kvBytesPerToken: Self.defaultKVBytesPerToken`), dynamic lookups
(`bearer_token=resolved_peer.get("token")`), code strings held as test corpora, and a
`yaml.load(..., Loader=_UniqueKeyLoader)` call whose Loader sat behind a nested call.
The detector now judges the whole identifier and the value shape, and reads Python files
with the tokenizer so quoted text is not mistaken for an executable call.

Secret-shaped values in the "still fires" cases are built by concatenation so the
committed source never contains one (keeps gitleaks clean).
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.checkyourself import constants, detectors

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "checkyourself.py"

REALISTIC_SECRET = "Q7m2" + "Zx9b" + "Lp4R" + "t8Wd" + "Yh6N"
# A JWT-shaped value carries digits inside its segments, so it never reads as a dotted
# reference; built by concatenation so the committed source holds no token-shaped literal.
JWT_LIKE = (
    "eyJhbGciOi"
    + "JIUzI1NiJ9"
    + "eyJzdWIiOiIxM"
    + "jM0NTY3ODkwIn0"
    + "dozjgNryP4J3jVmNHl0w5"
    + "N-XgL0n3I9PlFUP0THsR8U"
)


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
    )


def assignment_verdict(line: str) -> str | None:
    match = constants.SECRET_VALUE_RE.search(line)
    assert match is not None, "fixture line must match the secret-name assignment pattern"
    return detectors.benign_secret_assignment_reason(line, match)


class BenignSecretAssignmentTests(unittest.TestCase):
    """Unit level: the lines reported in GH #76 read as references, not literals."""

    def test_ml_and_numeric_token_identifiers_are_not_credentials(self) -> None:
        # mobile/ios/Sources/SandruneKit/SandruneEngine.swift:643
        self.assertIn("ML token identifier", assignment_verdict("kvBytesPerToken: Self.defaultKVBytesPerToken"))
        self.assertIn("ML token identifier", assignment_verdict("eos_token = tokenizer.eos_token_id"))
        self.assertIn("ML token identifier", assignment_verdict("padToken: tokenizer.pad_token_id_or_eos"))

    def test_plural_and_id_forms_never_reach_the_value_check(self) -> None:
        # `max_tokens`, `eos_token_id`, `tokens_used`: the name regex rejects the continuation,
        # so these cannot be flagged regardless of the value that follows.
        for line in (
            "max_tokens = config.generation_max_tokens",
            "eos_token_id = config.eos_token_id",
            "tokens_used = response.usage.total_tokens",
        ):
            with self.subTest(line=line[:20]):
                self.assertIsNone(constants.SECRET_VALUE_RE.search(line))

    def test_dynamic_lookups_and_dotted_references_are_not_literals(self) -> None:
        # tools/sandrune/code_mode.py:1880 and conversion/base.py:2203/2963/3203
        self.assertIn(
            "dynamic lookup", assignment_verdict('allow_private_peer=True, bearer_token=resolved_peer.get("token"),')
        )
        self.assertIn("dynamic lookup", assignment_verdict("token = tokenizer.encode(token, add_special_tokens=False)"))
        self.assertIn("dynamic lookup", assignment_verdict("token = settings.resolve_token()"))
        self.assertIn("dotted attribute reference", assignment_verdict('"last_token": tokenizer.pad_token_id_or_eos'))
        self.assertIn("dotted attribute reference", assignment_verdict("token=input_ids.encode"))

    def test_literal_credentials_still_have_no_excuse(self) -> None:
        for line in (
            f'API_KEY = "{REALISTIC_SECRET}"',
            f"password = '{REALISTIC_SECRET}'",
            f"client_secret={REALISTIC_SECRET}",
            "token = " + repr(JWT_LIKE),
        ):
            with self.subTest(line=line[:24]):
                self.assertIsNone(assignment_verdict(line))

    def test_bare_token_name_is_not_benign(self) -> None:
        self.assertIsNone(assignment_verdict("token=abcdefghijklmnopqrstuvwxyz"))
        self.assertIsNone(assignment_verdict("feedbackToken = '" + REALISTIC_SECRET + "'"))


class PythonQuotedViewTests(unittest.TestCase):
    """Unit level: the tokenizer view knows quoted spans and explicit Loader calls."""

    def test_quoted_spans_cover_strings_and_comments_but_not_code(self) -> None:
        source = (
            "import pickle\n"
            'CORPUS = ["    return pickle.loads(base64.b64decode(body))\\n"]\n'
            "# never call eval(x) here\n"
            "value = eval(user_input)\n"
        )
        view = detectors.python_quoted_view(source)
        self.assertIsNotNone(view)
        self.assertTrue(detectors.sink_is_quoted(view, 2, 12, 25))
        self.assertTrue(detectors.sink_is_quoted(view, 3, 12, 18))
        self.assertFalse(detectors.sink_is_quoted(view, 4, 9, 15))

    def test_multi_line_and_adjacent_strings_are_quoted(self) -> None:
        source = 'PROMPT = """\nUse eval(expr) to compute.\n"""\ndoc = ("pickle.loads(x)" "and eval(y)")\n'
        view = detectors.python_quoted_view(source)
        self.assertTrue(detectors.sink_is_quoted(view, 2, 4, 10))
        self.assertTrue(detectors.sink_is_quoted(view, 4, 8, 22))
        self.assertTrue(detectors.sink_is_quoted(view, 4, 30, 35))

    def test_f_string_expressions_are_not_quoted_on_any_python(self) -> None:
        view = detectors.python_quoted_view('message = f"result: {eval(user_input)}"\n')
        self.assertFalse(detectors.sink_is_quoted(view, 1, 20, 25))

    def test_explicit_loader_rows_survive_nested_calls_and_line_breaks(self) -> None:
        source = (
            "raw = yaml.load(Path(path).read_text(encoding='utf-8'), Loader=_UniqueKeyLoader)\n"
            "cfg = yaml.load(\n"
            "    text,\n"
            "    Loader=yaml.SafeLoader,\n"
            ")\n"
            "unsafe = yaml.load(text)\n"
            "positional = yaml.load(text, _UniqueKeyLoader)\n"
        )
        view = detectors.python_quoted_view(source)
        self.assertEqual(view["explicit_loader_rows"], {1, 2, 7})

    def test_untokenizable_source_returns_none(self) -> None:
        self.assertIsNone(detectors.python_quoted_view("def broken(:\n    eval(x)\n"))


class DetectorNoiseCliTests(unittest.TestCase):
    """CLI level: the reported lines stop producing findings while real ones keep firing."""

    def scan(self, project: Path) -> dict:
        result = run_cli("scan", str(project), "--format", "json", "--no-write")
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout[-800:])
        return json.loads(result.stdout)

    def test_sandrune_and_fl4write_noise_produces_no_secret_or_code_findings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            engine = project / "Sources" / "SandruneEngine.swift"
            engine.parent.mkdir(parents=True)
            engine.write_text(
                "            self.init(\n            kvBytesPerToken: Self.defaultKVBytesPerToken\n", encoding="utf-8"
            )
            (project / "code_mode.py").write_text(
                'allow_private_peer=True, bearer_token=resolved_peer.get("token"),\n', encoding="utf-8"
            )
            (project / "reliability_corpus.py").write_text(
                'CORPUS = ["    return pickle.loads(base64.b64decode(body))\\n"]\n', encoding="utf-8"
            )
            report = self.scan(project)
        ids = {f["id"] for f in report["findings"]}
        self.assertNotIn("CY-SECRET-002", ids)
        self.assertNotIn("CY-CODE-001", ids)
        reasons = " | ".join(s["reason"] for s in report["context_suppressions"])
        self.assertIn("ML token identifier", reasons)
        self.assertIn("dynamic lookup", reasons)
        self.assertIn("inside a string literal", reasons)

    def test_hardcoded_secret_assignment_still_fires(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.py").write_text(f'API_KEY = "{REALISTIC_SECRET}"\n', encoding="utf-8")
            report = self.scan(project)
        self.assertIn("CY-SECRET-002", {f["id"] for f in report["findings"]})

    def test_yaml_load_with_safe_loader_subclass_behind_nested_call_is_not_a_sink(self) -> None:
        # fl4write/config.py:709 and :849 — the regex could not see Loader= past read_text(...).
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "config.py").write_text(
                "import yaml\n\n\nclass _UniqueKeyLoader(yaml.SafeLoader):\n    pass\n\n\n"
                "def load(path):\n"
                "    raw = yaml.load(Path(path).read_text(encoding='utf-8'), Loader=_UniqueKeyLoader)\n"
                "    return yaml.load(raw, Loader=_UniqueKeyLoader)\n",
                encoding="utf-8",
            )
            report = self.scan(project)
        self.assertNotIn("CY-CODE-001", {f["id"] for f in report["findings"]})
        self.assertTrue(any("explicit Loader" in s["reason"] for s in report["context_suppressions"]))

    def test_string_corpus_lines_are_not_sinks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "reliability_corpus.py").write_text(
                "CORPUS = {\n"
                '    "calc.py": "def compute(expr: str) -> float:\\n    return float(eval(expr))\\n",\n'
                '    "loader.py": "    return pickle.loads(base64.b64decode(body))\\n",\n'
                "}\n",
                encoding="utf-8",
            )
            report = self.scan(project)
        self.assertNotIn("CY-CODE-001", {f["id"] for f in report["findings"]})
        self.assertGreaterEqual(
            sum("inside a string literal" in s["reason"] for s in report["context_suppressions"]), 2
        )

    def test_executable_sinks_still_fire(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.py").write_text(
                "import pickle\nimport yaml\n\n\ndef run(user_input, blob, text):\n"
                "    value = eval(user_input)\n"
                "    data = pickle.loads(blob)\n"
                "    cfg = yaml.load(text)\n",
                encoding="utf-8",
            )
            report = self.scan(project)
        sinks = [f for f in report["findings"] if f["id"] == "CY-CODE-001"]
        self.assertEqual(len(sinks), 1)
        self.assertEqual(len(sinks[0]["evidence"]), 3)
        for line in (6, 7, 8):
            self.assertTrue(any(f"app.py:{line} " in e for e in sinks[0]["evidence"]), sinks[0]["evidence"])

    def test_f_string_and_comment_and_docstring_edges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.py").write_text(
                '"""Rules: never use eval(user_input) on raw text."""\n'
                "# eval(x) is blocked by policy\n"
                'summary = f"computed {eval(user_input)}"\n',
                encoding="utf-8",
            )
            report = self.scan(project)
        sinks = [f for f in report["findings"] if f["id"] == "CY-CODE-001"]
        self.assertEqual(len(sinks), 1)
        self.assertTrue(any("app.py:3 " in e for e in sinks[0]["evidence"]))

    def test_untokenizable_python_keeps_the_regex_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "broken.py").write_text("def broken(:\n    value = eval(user_input)\n", encoding="utf-8")
            report = self.scan(project)
        self.assertIn("CY-CODE-001", {f["id"] for f in report["findings"]})

    def test_non_python_code_is_judged_by_the_regex_alone(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.js").write_text("const r = eval(userInput);\n", encoding="utf-8")
            report = self.scan(project)
        self.assertIn("CY-CODE-001", {f["id"] for f in report["findings"]})


if __name__ == "__main__":
    unittest.main()
