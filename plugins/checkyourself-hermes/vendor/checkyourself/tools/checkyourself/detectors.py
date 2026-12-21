"""Content detectors: secrets, debug flags, CORS, sinks, and deep CI checks."""

from __future__ import annotations

import io
from pathlib import Path
import json
import re
import tokenize
from typing import Any, Dict, List, Optional, Sequence
from .constants import (
    CODE_EXTENSIONS,
    CONFIG_EXTENSIONS,
    CONTEXT_ONLY_PATH_MARKERS,
    CORS_WILDCARD_RES,
    DANGEROUS_SINK_RES,
    DEBUG_FLAG_RES,
    DEFAULT_CRED_RE,
    DEFAULT_CRED_URL_RE,
    EXTENSIONLESS_CONFIG_NAMES,
    PRIVATE_KEY_SHAPE_RE,
    SECRET_NAME_RE,
    SECRET_SHAPE_RES,
    SECRET_VALUE_RE,
    SOURCEMAP_RES,
    TEXT_EXTENSIONS,
)
from .models import Finding
from .scanning import classify_env_file, gitignore_ignores_path, is_placeholder_secret_value
from .util import compact_context, looks_binary, read_confined, read_text_with_status, rel, secret_evidence


def context_path_reason(path: str) -> Optional[str]:
    """Return a review-context reason for low-confidence heuristic matches."""
    for segment in (part.lower() for part in Path(path).parts):
        segment_tokens = set(re.split(r"[._-]+", segment))
        if any(
            segment == marker
            or marker in segment_tokens
            or segment.startswith((marker + ".", marker + "-", marker + "_"))
            for marker in CONTEXT_ONLY_PATH_MARKERS
        ):
            return "documentation, test, fixture, example, audit, or snapshot path; heuristic match is review context"
    return None


def detector_or_guard_context_reason(lines: Sequence[str], index: int) -> Optional[str]:
    """Suppress quoted detector patterns and explicitly guarded eval calls only."""
    line = lines[index]
    lower = line.lower()
    window = "\n".join(lines[max(0, index - 14) : index + 1]).lower()
    if re.search(r"\b(?:pattern|patterns|regex|regexp|risky_patterns?|re\.compile|new\s+regexp)\b", lower):
        return "detector source string, not an executable sink"
    if any(marker in lower for marker in ("never use eval", "no eval", "dangerous eval() detected")):
        return "quoted detector or guard guidance, not an executable sink"
    if "eval" not in lower:
        return None
    if (
        "blockedpatterns" in window
        and re.search(r"if\s*\([^\n)]*blockedpatterns[^\n)]*(?:length|includes)", window)
        and re.search(r"eval\s*\(\s*(?:wrapped|compiled|safe|validated|isolated|sandbox)", lower)
    ):
        return "intentional guarded eval follows a nearby blocked-pattern check"
    if "page!.evaluate" in window and "sourcesfnsource" in window:
        return "intentional eval rebuilds a function inside an isolated page.evaluate callback"
    return None


# Credential-name fragments that are ML token identifiers, not secrets (GH #76). Matched
# against the whole identifier around the name, so `kvBytesPerToken` is judged as a name
# rather than by the `Token` fragment it contains; a bare `token` never matches. Plural and
# `_id` forms (`max_tokens`, `eos_token_id`) never reach this check: the name regex's
# `(?![a-z])` rejects them before a value is even considered.
_BENIGN_CREDENTIAL_NAME_RE = re.compile(r"(?i)(?:bytespertoken$|^(?:eos|bos|pad|unk|cls|sep|mask|max|min)_?tokens?$)")
_IDENTIFIER_CHAR_RE = re.compile(r"[A-Za-z0-9_]")
# `Self.defaultKVBytesPerToken`, `input_ids.encode`, `tokenizer.pad_token_id`: identifier
# segments are letters only (optionally digits at the end), so a JWT or base64 key with
# digits inside a segment never reads as a reference.
_DOTTED_REFERENCE_RE = re.compile(r"^[A-Za-z_][A-Za-z_]*\d*(?:\.[A-Za-z_][A-Za-z_]*\d*)+$")
_FSTRING_PREFIX_RE = re.compile(r"^[A-Za-z]{0,2}[fF][A-Za-z]{0,2}['\"]")
_FSTRING_MIDDLE = getattr(tokenize, "FSTRING_MIDDLE", None)


def _identifier_around(line: str, position: int) -> str:
    start = position
    end = position
    while start > 0 and _IDENTIFIER_CHAR_RE.match(line[start - 1]):
        start -= 1
    while end < len(line) and _IDENTIFIER_CHAR_RE.match(line[end]):
        end += 1
    return line[start:end]


def benign_secret_assignment_reason(line: str, match: "re.Match[str]") -> Optional[str]:
    """Explain why a secret-name assignment is not a hardcoded credential, else None.

    Numeric and ML token identifiers (`kvBytesPerToken`, `eos_token_id`, `max_tokens`) carry
    the `token` fragment; dynamic lookups (`resolved_peer.get(...)`, `os.environ[...]`) and
    dotted attribute references (`Self.defaultKVBytesPerToken`) are values the program
    resolves at run time. None of them is a literal the developer typed in.
    """
    if _BENIGN_CREDENTIAL_NAME_RE.search(_identifier_around(line, match.start(1))):
        return "name is a numeric or ML token identifier, not a credential"
    after = line[match.end(2) : match.end(2) + 1]
    if after in ("(", "["):
        return "value is a dynamic lookup or call, not a literal"
    quoted = match.start(2) > 0 and line[match.start(2) - 1] in "'\""
    if not quoted and _DOTTED_REFERENCE_RE.match(match.group(2)):
        return "value is a dotted attribute reference, not a literal"
    return None


def python_quoted_view(text: str) -> Optional[Dict[str, Any]]:
    """Tokenize Python source into what the sink regexes cannot see (GH #76).

    Returns `quoted` spans (string literals and comments, as (first_row, first_col, last_row,
    last_col)) and `explicit_loader_rows` (rows of `yaml.load(...)` calls that name a Loader or
    pass a second argument, even when nested parentheses or line breaks hid it from the regex),
    or None when the text does not tokenize; the caller then keeps the regex-only verdict.
    F-strings are not treated as quoted before 3.12, where their tokens are not split.
    """
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError, SyntaxError, ValueError):
        return None
    quoted: List[tuple] = []
    explicit_loader_rows: set = set()
    for index, token in enumerate(tokens):
        is_string = token.type == tokenize.STRING and not _FSTRING_PREFIX_RE.match(token.string)
        is_middle = _FSTRING_MIDDLE is not None and token.type == _FSTRING_MIDDLE
        if token.type == tokenize.COMMENT or is_string or is_middle:
            quoted.append((*token.start, *token.end))
        is_loader_call = (
            index >= 2
            and index + 1 < len(tokens)
            and token.string == "load"
            and tokens[index - 1].string == "."
            and tokens[index - 2].string == "yaml"
            and tokens[index + 1].string == "("
        )
        if is_loader_call:
            depth, commas, names, cursor = 1, 0, [], index + 2
            while cursor < len(tokens) and depth > 0:
                other = tokens[cursor].string
                if other == "(":
                    depth += 1
                elif other == ")":
                    depth -= 1
                elif depth == 1:
                    commas += other == ","
                    names += [other] if tokens[cursor].type == tokenize.NAME else []
                cursor += 1
            if commas >= 1 or any(name.endswith("Loader") for name in names):
                explicit_loader_rows.add(token.start[0])
    return {"quoted": quoted, "explicit_loader_rows": explicit_loader_rows}


def sink_is_quoted(view: Dict[str, Any], row: int, start: int, end: int) -> bool:
    """True when the regex match at (row, start:end) sits inside a string literal or comment."""
    for first_row, first_col, last_row, last_col in view["quoted"]:
        if first_row < row < last_row:
            return True
        if first_row == row == last_row and first_col <= start and end <= last_col:
            return True
        if first_row == row < last_row and first_col <= start:
            return True
        if last_row == row > first_row and end <= last_col:
            return True
    return False


SOURCEMAP_CONFIG_NAMES = {
    "next.config.js",
    "next.config.mjs",
    "next.config.ts",
    "webpack.config.js",
    "webpack.config.ts",
}

# Placeholder vocabulary that real keys never carry (GH #75). Marker words are
# matched case-insensitively anywhere in the credential-shaped value.
_SYNTHETIC_CREDENTIAL_MARKER_RE = re.compile(
    r"(?i)(?:test|exampl|sample|dummy|fake|placehold|redact|changeme|change_me|notreal|not_real|abcdef|123456|654321|xxxx|aaaa|0000)"
)
_REPEATED_CHARACTER_RUN_RE = re.compile(r"(.)\1{3,}")
_SEQUENTIAL_RUN_LENGTH = 6


def has_sequential_run(value: str, length: int = _SEQUENTIAL_RUN_LENGTH) -> bool:
    """True when `value` holds `length` consecutive alphanumerics stepping by +1 or -1."""
    for start in range(0, len(value) - length + 1):
        first = value[start]
        if not first.isalnum():
            continue
        step = ord(value[start + 1]) - ord(first)
        if step not in (1, -1):
            continue
        if all(
            value[i].isalnum() and ord(value[i + 1]) - ord(value[i]) == step for i in range(start, start + length - 1)
        ):
            return True
    return False


def has_periodic_run(value: str, repeats: int = 4) -> bool:
    """True when a 2- or 3-character unit repeats `repeats` times in a row (abababab, abcabcabc)."""
    for period in (2, 3):
        span = period * repeats
        for start in range(0, len(value) - span + 1):
            unit = value[start : start + period]
            if value[start : start + span] == unit * repeats:
                return True
    return False


def synthetic_credential_reason(value: str) -> Optional[str]:
    """Explain why a credential-shaped value reads as a hand-written placeholder, else None.

    Real keys are random. Fixtures carry marker words (test, example, dummy), repeated,
    periodic or low-diversity characters, or keyboard and documentation sequences such as
    1234567890. Callers apply this only in test, fixture and example paths, so a
    real-looking key stays a P0 wherever it sits and even a synthetic one stays a P0 in
    production code. A private-key block header is a structure marker rather than a
    token and is never a placeholder: a committed key under tests/ is the leak this
    detector exists for.
    """
    if not value:
        return "empty credential fixture"
    if PRIVATE_KEY_SHAPE_RE.search(value):
        return None
    if _SYNTHETIC_CREDENTIAL_MARKER_RE.search(value):
        return "credential fixture carries a test, example or placeholder marker"
    if (
        _REPEATED_CHARACTER_RUN_RE.search(value)
        or len(set(value)) <= max(4, len(value) // 4)
        or has_periodic_run(value)
    ):
        return "credential fixture is a repeated or low-diversity placeholder"
    if has_sequential_run(value):
        return "credential fixture contains a sequential run"
    return None


def scan_file_contents(root: Path, files: List[Path], scan_limits: Optional[dict] = None) -> Dict[str, Any]:
    """Single content pass over every scannable file, feeding all detectors.

    High-confidence secrets are scanned everywhere, including tests and docs,
    because real credentials get committed in both; in test, fixture and example
    paths a value that reads as a hand-written placeholder is recorded as review
    context instead of a P0 (GH #75). Low-confidence secret assignments and
    heuristic sink matches record context suppression reasons for docs/tests/audits
    and detector or explicitly guarded eval text; in Python files a sink pattern
    inside a string literal or comment, or a yaml.load call with an explicit
    Loader, is quoted text rather than an executable call (GH #76).
    """
    results: Dict[str, List[str]] = {
        "env_files": [],
        "real_env_files": [],
        "suspicious_high": [],
        "suspicious_low": [],
        "debug_flags": [],
        "cors_wildcards": [],
        "dangerous_sinks": [],
        "default_credentials": [],
        "sourcemap_configs": [],
        "context_suppressions": [],
        "context_suppression_count": 0,
    }

    def suppress_context(rp: str, line_no: int, detector: str, reason: str) -> None:
        results["context_suppression_count"] += 1
        results["context_suppressions"].append(
            {
                "path": rp,
                "line": line_no,
                "detector": detector,
                "reason": reason,
            }
        )

    for p in files:
        rp = rel(root, p)
        name = p.name.lower()
        suffix = p.suffix.lower()
        kind = classify_env_file(name)
        is_example = kind == "example"
        if kind == "real":
            results["real_env_files"].append(rp)
            results["env_files"].append(rp)
        elif kind == "example":
            results["env_files"].append(rp)

        if kind == "real":
            # Real env files are reported by name only; their values are live secrets.
            continue
        is_known_config = name in EXTENSIONLESS_CONFIG_NAMES
        if suffix not in TEXT_EXTENSIONS and not name.startswith(".env") and kind is None and not is_known_config:
            continue
        text, was_truncated, unreadable = read_text_with_status(p, max_chars=2_000_000)
        if scan_limits is not None:
            if was_truncated:
                scan_limits["content_truncated"] += 1
                scan_limits["truncated_files"].append(rp)
            if unreadable:
                scan_limits["files_unreadable"] += 1
                scan_limits["unreadable_files"].append(rp)
        if unreadable:
            continue
        if not text or looks_binary(text):
            continue

        # Match markers against whole path segments (and segment stems like
        # `app.test.ts`) so `docker-compose.yml` is not mistaken for a doc path.
        path_reason = context_path_reason(rp)
        in_test_path = path_reason is not None
        is_code = suffix in CODE_EXTENSIONS
        is_config = suffix in CONFIG_EXTENSIONS or kind is not None or is_known_config

        lines = text.splitlines()
        python_views: List[Optional[Dict[str, Any]]] = []
        for line_no, line in enumerate(lines, start=1):
            stripped = line.strip()
            shape_values = [m.group(0) for r in SECRET_SHAPE_RES for m in r.finditer(line)]
            if shape_values:
                placeholder = None
                if in_test_path:
                    reasons = [synthetic_credential_reason(value) for value in shape_values]
                    if all(reasons):
                        placeholder = reasons[0]
                if placeholder:
                    suppress_context(
                        rp, line_no, "credential_shape", f"{placeholder} in a test/fixture path; review context"
                    )
                else:
                    results["suspicious_high"].append(
                        secret_evidence(
                            rp,
                            line_no,
                            "high-confidence credential shape",
                            "credential_shape",
                            "high",
                            line,
                        )
                    )
            else:
                value_match = SECRET_VALUE_RE.search(line)
                if (
                    value_match
                    and SECRET_NAME_RE.search(line)
                    and not stripped.startswith(("#", "//", "*"))
                    and not is_placeholder_secret_value(value_match.group(2))
                ):
                    reason = path_reason or benign_secret_assignment_reason(line, value_match)
                    if reason:
                        suppress_context(rp, line_no, "secret_name_and_assignment", reason)
                    else:
                        results["suspicious_low"].append(
                            secret_evidence(
                                rp,
                                line_no,
                                "possible secret-like assignment",
                                "secret_name_and_assignment",
                                "low",
                                line,
                            )
                        )

            if in_test_path:
                for sink_re, label in DANGEROUS_SINK_RES:
                    if sink_re.search(line):
                        suppress_context(
                            rp, line_no, label, path_reason or "heuristic detector skipped in review context"
                        )
                continue
            if (is_config or suffix == ".py") and any(r.search(line) for r in DEBUG_FLAG_RES):
                results["debug_flags"].append(f"{rp}:{line_no} ({compact_context(line)})")
            if is_code or is_config:
                if any(r.search(line) for r in CORS_WILDCARD_RES):
                    results["cors_wildcards"].append(f"{rp}:{line_no} ({compact_context(line)})")
                if not is_example and (DEFAULT_CRED_RE.search(line) or DEFAULT_CRED_URL_RE.search(line)):
                    results["default_credentials"].append(f"{rp}:{line_no} ({compact_context(line)})")
            if is_code:
                for sink_re, label in DANGEROUS_SINK_RES:
                    sink_match = sink_re.search(line)
                    if not sink_match:
                        continue
                    reason = detector_or_guard_context_reason(lines, line_no - 1)
                    if reason is None and suffix == ".py":
                        if not python_views:
                            python_views.append(python_quoted_view(text))
                        view = python_views[0]
                        if view is not None:
                            if "yaml.load" in label and line_no in view["explicit_loader_rows"]:
                                reason = "yaml.load names an explicit Loader, not the unsafe default"
                            elif sink_is_quoted(view, line_no, sink_match.start(), sink_match.end()):
                                reason = "sink pattern sits inside a string literal or comment, not an executable call"
                    if reason:
                        suppress_context(rp, line_no, label, reason)
                    else:
                        results["dangerous_sinks"].append(f"{rp}:{line_no} ({label}; {compact_context(line)})")
                    break
            if name in SOURCEMAP_CONFIG_NAMES and any(r.search(line) for r in SOURCEMAP_RES):
                results["sourcemap_configs"].append(f"{rp}:{line_no} ({compact_context(line)})")

    output: Dict[str, Any] = {}
    for key, values in results.items():
        if key == "context_suppression_count":
            output[key] = values
            continue
        if key == "context_suppressions":
            unique = {json.dumps(value, sort_keys=True): value for value in values}
            output[key] = [unique[item] for item in sorted(unique)[:100]]
        else:
            output[key] = sorted(set(values))[:50]
    return output


def run_deep_checks(root: Path, ci: List[str], gitignore: List[str]) -> List[Finding]:
    findings: List[Finding] = []
    mutable_actions: List[str] = []
    npm_install_in_ci: List[str] = []
    action_re = re.compile(r"uses:\s*['\"]?([^@\s'\"]+)@([^@\s'\"]+)", re.I)
    pinned_sha_re = re.compile(r"^[0-9a-f]{40}$", re.I)
    npm_install_re = re.compile(r"\bnpm\s+install\b(?!\s+-g)")

    for workflow in ci:
        if not workflow.startswith(".github/workflows/"):
            continue
        path = root / workflow
        for line_no, line in enumerate(read_confined(root, path).splitlines(), start=1):
            match = action_re.search(line)
            if match:
                action, ref = match.groups()
                if not pinned_sha_re.match(ref):
                    mutable_actions.append(f"{workflow}:{line_no} (uses {action}@{ref}; pin to a full commit SHA)")
            if npm_install_re.search(line):
                npm_install_in_ci.append(f"{workflow}:{line_no} (use `npm ci` for reproducible installs)")

    if mutable_actions:
        findings.append(
            Finding(
                "CY-SUPPLY-001",
                "P2",
                "Mutable GitHub Action references",
                "One or more workflow steps use a version tag instead of an immutable commit SHA. "
                "A compromised or moved tag can change your CI behavior without a code diff.",
                mutable_actions[:50],
                category="C6",
                recommended_fix="Pin each third-party action to a full commit SHA and leave a version comment for reada"
                "bility.",
            )
        )

    if ci and not any(
        (root / path).exists() for path in (".github/dependabot.yml", ".github/dependabot.yaml", "renovate.json")
    ):
        findings.append(
            Finding(
                "CY-SUPPLY-003",
                "P3",
                "No dependency update automation detected",
                "CI exists, but no Dependabot or Renovate configuration was found. Dependency risk can silently age.",
                [".github/dependabot.yml or renovate.json not found"],
                category="C6",
                recommended_fix="Add Dependabot or Renovate for the detected package ecosystems.",
            )
        )

    if npm_install_in_ci:
        findings.append(
            Finding(
                "CY-SUPPLY-004",
                "P3",
                "CI installs dependencies without the lockfile contract",
                "A workflow runs `npm install` instead of `npm ci`. Installs can drift from the lockfile, "
                "so CI may pass with different dependency versions than production.",
                npm_install_in_ci[:50],
                category="C6",
                recommended_fix="Use `npm ci` (or the pnpm/yarn frozen-lockfile equivalent) in CI.",
            )
        )

    gitignore_targets = {".env": ".env", "*.pem": "secret.pem", "*.key": "secret.key"}
    missing_gitignore = [
        pattern for pattern, target in gitignore_targets.items() if not gitignore_ignores_path(gitignore, target)
    ]
    if missing_gitignore:
        findings.append(
            Finding(
                "CY-SECRET-003",
                "P3",
                "Sensitive file patterns missing from .gitignore",
                "Common local secret file patterns are not explicitly ignored.",
                [f"missing gitignore pattern: {pattern}" for pattern in missing_gitignore],
                category="C3",
                recommended_fix="Add local secret file patterns to `.gitignore` and verify no matching files were previ"
                "ously committed.",
            )
        )

    return findings
