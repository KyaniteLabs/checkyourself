"""Regression tests for GH #75: secret-redaction fixtures in tests must not become P0s.

Dogfooding v1.7.1 against SandRunes and fl4write showed synthetic placeholders inside
secret-redaction unit tests firing CY-SECRET-001, which capped clean repositories at
score 49 and failed `scan --ci`. The detector keeps high-confidence shapes as P0
everywhere; in test, fixture and example paths a value that reads as a hand-written
placeholder is recorded as review context instead.

Every credential-shaped value below is built by concatenation so the committed source
never contains one (keeps gitleaks clean).
"""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tools.checkyourself import detectors

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "tools" / "checkyourself.py"

# tools/sandrune/test_trace_harvester.py:227: four letters, ten digits, six letters.
SANDRUNES_FIXTURE = "sk-" + "test" + "1234567890" + "abcdef"
# The AWS documentation example key used by fl4write's test corpus.
AWS_DOC_EXAMPLE = "AKIA" + "IOSFODNN7" + "EXAMPLE"
# Realistic values: mixed case and digits, no runs, no marker words.
REALISTIC_SK = "sk-" + "Q7m2Zx9bLp4Rt8WdYh6N"
REALISTIC_AWS = "AKIA" + "Q7M2ZX9BLP4RT8WD"
# Private-key block headers (review finding SEC-R1-1 on GH #75): the shape of a committed
# key, which must stay a P0 under tests/ and under src/ alike.
PEM_DASHES = "-" * 5
PRIVATE_KEY_HEADERS = [
    PEM_DASHES + "BEGIN " + name + PEM_DASHES
    for name in ("RSA PRIVATE KEY", "EC PRIVATE KEY", "OPENSSH PRIVATE KEY", "PRIVATE KEY")
]


def realistic_pem_block() -> str:
    """A real-format PEM RSA key: header, 64-column base64 body, footer.

    The body is base64 of sha512 digests, mixed case and digits with no runs, built at run
    time so the committed source holds no key-shaped literal.
    """
    body = "".join(
        base64.b64encode(hashlib.sha512(f"checkyourself GH #75 key {n}".encode()).digest()).decode("ascii")
        for n in (1, 2, 3)
    )
    lines = [body[i : i + 64] for i in range(0, len(body), 64)]
    return "\n".join([PRIVATE_KEY_HEADERS[0], *lines, PEM_DASHES + "END RSA PRIVATE KEY" + PEM_DASHES, ""])


def run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        cwd=str(ROOT),
        text=True,
        capture_output=True,
        check=False,
    )


class SyntheticCredentialReasonTests(unittest.TestCase):
    """Unit level: the classifier explains placeholders and passes realistic keys through."""

    def test_marker_words_mark_a_placeholder(self) -> None:
        values = (SANDRUNES_FIXTURE, AWS_DOC_EXAMPLE, "sk-" + "example" + "Q7m2Zx9b", "ghp_" + "SAMPLE" + "Q7m2Zx9bLp")
        for value in values:
            with self.subTest(value_kind="marker"):
                self.assertIn("placeholder marker", detectors.synthetic_credential_reason(value))

    def test_repeated_periodic_and_low_diversity_values_are_placeholders(self) -> None:
        # No marker words here, so the structural rules have to carry the decision.
        periodic = "AKIA" + "ab" * 8
        low_diversity = "AKIA" + "abababab" + "cdcdcdcd"
        for value in (periodic, low_diversity):
            with self.subTest(value_kind="repetition"):
                self.assertIn("low-diversity", detectors.synthetic_credential_reason(value))
        self.assertIsNotNone(detectors.synthetic_credential_reason("sk-" + "x" * 32))

    def test_sequences_in_both_directions_are_placeholders(self) -> None:
        ascending = "AKIA" + "234567" + "QRSTUV"
        descending = "AKIA" + "ZYXWVU" + "987654"
        for value in (ascending, descending):
            with self.subTest(value_kind="sequence"):
                self.assertIn("sequential run", detectors.synthetic_credential_reason(value))

    def test_realistic_keys_are_not_placeholders(self) -> None:
        for value in (REALISTIC_SK, REALISTIC_AWS, "sk-ant-" + "Q7m2Zx9bLp4Rt8WdYh6N"):
            with self.subTest(value_kind="realistic"):
                self.assertIsNone(detectors.synthetic_credential_reason(value))

    def test_empty_value_is_explained(self) -> None:
        self.assertEqual(detectors.synthetic_credential_reason(""), "empty credential fixture")

    def test_private_key_headers_are_never_placeholders(self) -> None:
        # The dash run alone would read as a repeated-character placeholder; the header is
        # the shape of a committed key, so the classifier must pass it through (SEC-R1-1).
        for header in PRIVATE_KEY_HEADERS:
            with self.subTest(header=header):
                self.assertIsNone(detectors.synthetic_credential_reason(header))


class SecretFixturePathTests(unittest.TestCase):
    """CLI level: the path decides whether a synthetic shape is a P0 or review context."""

    def scan(self, project: Path) -> dict:
        result = run_cli("scan", str(project), "--format", "json", "--no-write")
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout[-800:])
        return json.loads(result.stdout)

    @staticmethod
    def shape_suppressions(report: dict) -> list[dict]:
        return [s for s in report["context_suppressions"] if s["detector"] == "credential_shape"]

    def test_sandrune_token_scrub_fixture_is_review_context_not_a_p0(self) -> None:
        fixture = SANDRUNES_FIXTURE
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            test = project / "tools" / "sandrune" / "test_trace_harvester.py"
            test.parent.mkdir(parents=True)
            test.write_text(
                "import unittest\n\n\nclass T(unittest.TestCase):\n"
                "    def test_tokens_scrubbed(self) -> None:\n"
                f'        self.assertNotIn("{fixture}", th.sanitize_text("key {fixture} end"))\n',
                encoding="utf-8",
            )
            report = self.scan(project)
        ids = {f["id"] for f in report["findings"]}
        self.assertNotIn("CY-SECRET-001", ids)
        self.assertEqual(report["counts"].get("P0", 0), 0)
        suppressed = self.shape_suppressions(report)
        self.assertEqual([(s["path"], s["line"]) for s in suppressed], [("tools/sandrune/test_trace_harvester.py", 6)])
        self.assertIn("test/fixture path", suppressed[0]["reason"])

    def test_fl4write_aws_doc_example_in_test_corpus_is_not_a_p0(self) -> None:
        aws_doc_example = AWS_DOC_EXAMPLE
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "tests").mkdir()
            (project / "tests" / "test_lane_a_coverage_secrets.py").write_text(
                "import unittest\n\n\nclass S(unittest.TestCase):\n"
                "    cases = [\n"
                f'        ("KEY = \'{aws_doc_example}\'", "this leaks the AWS key"),\n'
                "    ]\n",
                encoding="utf-8",
            )
            report = self.scan(project)
        ids = {f["id"] for f in report["findings"]}
        self.assertNotIn("CY-SECRET-001", ids)
        self.assertTrue(any(s["detector"] == "credential_shape" for s in report["context_suppressions"]))

    def test_clean_repo_with_secret_redaction_tests_passes_ci_gate(self) -> None:
        fixture = SANDRUNES_FIXTURE
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "tests").mkdir()
            (project / "tests" / "test_redaction.py").write_text(
                "import unittest\n\n\nclass R(unittest.TestCase):\n"
                "    def test_redacts(self):\n"
                f'        self.assertEqual(redact("{fixture}"), "<redacted>")\n',
                encoding="utf-8",
            )
            (project / "app.py").write_text("def redact(value):\n    return '<redacted>'\n", encoding="utf-8")
            result = run_cli("scan", str(project), "--ci", "--no-write")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_realistic_key_in_test_file_is_still_a_p0(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "tests").mkdir()
            (project / "tests" / "test_live.py").write_text(f"KEY = '{REALISTIC_AWS}'\n", encoding="utf-8")
            report = self.scan(project)
        self.assertIn("CY-SECRET-001", {f["id"] for f in report["findings"]})
        self.assertFalse(self.shape_suppressions(report))

    def test_real_format_private_key_is_a_p0_under_tests_and_under_src(self) -> None:
        # Security review finding SEC-R1-1: a real key committed under tests/fixtures/ must
        # not drop out of the P0 list just because the path is a fixture path.
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "tests" / "fixtures").mkdir(parents=True)
            (project / "src" / "config").mkdir(parents=True)
            for rel in ("tests/fixtures/client_key.txt", "src/config/client_key.txt"):
                (project / rel).write_text(realistic_pem_block(), encoding="utf-8")
            report = self.scan(project)
        shapes = [f for f in report["findings"] if f["id"] == "CY-SECRET-001"]
        self.assertEqual(len(shapes), 1, [f["evidence"] for f in shapes])
        self.assertEqual(
            sorted(e.split(" (")[0] for e in shapes[0]["evidence"]),
            ["src/config/client_key.txt:1", "tests/fixtures/client_key.txt:1"],
        )
        self.assertEqual(self.shape_suppressions(report), [])

    def test_mixed_file_with_a_realistic_key_keeps_only_that_p0(self) -> None:
        placeholder = "sk-" + "x" * 32
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "tests").mkdir()
            (project / "tests" / "test_live.py").write_text(
                f"OLD = '{placeholder}'\nNEW = '{REALISTIC_AWS}'\n", encoding="utf-8"
            )
            report = self.scan(project)
        shapes = [f for f in report["findings"] if f["id"] == "CY-SECRET-001"]
        self.assertEqual(len(shapes), 1)
        self.assertEqual(len(shapes[0]["evidence"]), 1)
        self.assertTrue(all("tests/test_live.py:2" in e for e in shapes[0]["evidence"]))

    def test_synthetic_placeholder_in_production_code_is_still_a_p0(self) -> None:
        placeholder = "sk-" + "x" * 32
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / "app.py").write_text(f'API_KEY = "{placeholder}"\n', encoding="utf-8")
            report = self.scan(project)
        self.assertIn("CY-SECRET-001", {f["id"] for f in report["findings"]})

    def test_env_example_placeholder_is_review_context(self) -> None:
        placeholder = "sk-" + "x" * 32
        with tempfile.TemporaryDirectory() as tmp:
            project = Path(tmp)
            (project / ".env.example").write_text(f"API_KEY={placeholder}\n", encoding="utf-8")
            report = self.scan(project)
        self.assertNotIn("CY-SECRET-001", {f["id"] for f in report["findings"]})
        self.assertTrue(self.shape_suppressions(report))


if __name__ == "__main__":
    unittest.main()
