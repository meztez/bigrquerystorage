#!/usr/bin/env python3
# blueprint:managed source=check_okf.py version=1.0.0 sha256=ad7c3b5e5b63057e938f9b8aee5c3b04d926df7cf1ab218c947eabe6d4922d61
"""Boostao Blueprint — Zero-dependency OKF v0.3 hygiene, anti-drift, and staleness checker.

Standalone Python 3.11+ stdlib module. Used directly via `blueprint check` and vendored
verbatim into target repositories as `scripts/check-okf.py`.
"""

from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
import fnmatch
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tomllib
from typing import Any
from urllib.parse import unquote

if sys.version_info < (3, 11):  # pragma: no cover
    sys.stderr.write("check-okf.py requires Python 3.11+ (stdlib tomllib).\n")
    raise SystemExit(2)

EXTERNAL_SCHEMES = ("http://", "https://", "mailto:", "tel:", "file://", "conversation://", "sidecar://", "data:")

CANONICAL_OKF_STATUSES = frozenset({"active", "proposed", "frozen"})
LEGACY_OKF_STATUSES = frozenset({"stable", "draft", "archived", "deprecated", "living"})
ALLOWED_OKF_STATUSES = CANONICAL_OKF_STATUSES | LEGACY_OKF_STATUSES

ALWAYS_IGNORED_MD_NAMES = frozenset({".agents.local.md", "CLAUDE.local.md"})
SUBDIR_ALLOWED_MD_NAMES = frozenset({"README.md", "NEWS.md", "ORIGIN.md"})
BANNED_TOKEN_EXEMPT_NAMES = frozenset({"decisions.md", "decisions_and_gaps.md", "log.md"})
SAFE_ENV_SUFFIXES = (".example", ".sample", ".template", ".dist", ".schema")
SECRET_FIXTURE_DIRS = frozenset({"tests", "testdata"})
ADDITIVE_PATH_LIST_KEYS = ("allowed_exact_md", "allowed_md_dirs", "prune_dirs", "historical_prefixes")

PLACEHOLDER_USERS = frozenset({
    "user", "username", "youruser", "your-user", "your_user",
    "yourname", "your-name", "name", "me", "dev", "developer",
    "alice", "bob", "example", "runner", "vscode", "codespace",
    "root", "ubuntu", "app",
})

LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
INLINE_CODE_RE = re.compile(r"(`+)([^`]*?)\1")
TITLE_SUFFIX_RE = re.compile(r"""\s+(?:"[^"]*"|'[^']*')\s*$""")
DECISION_HEADING_RE = re.compile(r"^#{2,4}\s+(D-\d+)\b")
DURATION_RE = re.compile(r"^(\d+)\s*([dwmy])$", re.IGNORECASE)
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
YAML_MAP_ITEM_RE = re.compile(r"^[A-Za-z0-9_.-]+\s*:(?:\s|$)")
YOUR_ORG_RE = re.compile(r"\byour-org/", re.IGNORECASE)
PERSONAL_PATH_RES: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?<![A-Za-z0-9_.-])/(?:home|Users)/([A-Za-z0-9._-]+)/"),
    re.compile(r"(?<![A-Za-z0-9_.-])[A-Za-z]:[\\/]Users[\\/]([A-Za-z0-9._-]+)[\\/]"),
)
TEMPLATE_PLACEHOLDER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("<!-- Replace with", re.compile(r"<!--\s*Replace with\b", re.IGNORECASE)),
    ("your-org/", YOUR_ORG_RE),
    ("Pending Population", re.compile(r"\bPending Population\b", re.IGNORECASE)),
)

DEFAULT_CONFIG: dict[str, Any] = {
    "project": {"name": "", "title": "", "tier": "core", "traits": []},
    "hygiene": {
        "max_rule_bytes": 24000,
        "max_index_bytes": 10240,
        "max_now_lines": 120,
        "forbid_personal_paths": True,
        "forbid_tracked_secrets": True,
        "filename_spaces_mode": "warn",
        "allow_scoped_agents_md": True,
        "allow_subdir_readmes": True,
        "covers_mode": "warn",
        "freshness_mode": "warn",
        "require_frontmatter": True,
        "check_decision_ids": True,
        "banned_tokens": [],
    },
    "paths": {
        "okf_dir": "okf",
        "plugins_dir": "scripts/okf_checks.d",
        "rule_files": ["AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md"],
        "allowed_exact_md": [
            "README.md", "CONTRIBUTING.md", "SECURITY.md", "ROADMAP.md",
            "CHANGELOG.md", "AGENTS.md", "CLAUDE.md", "GEMINI.md",
        ],
        "allowed_md_dirs": ["okf", "archive", ".github", ".agents/skills", ".cursor/rules", ".claude"],
        "prune_dirs": [
            ".git", "node_modules", "dist", "build", "bin", "__pycache__",
            ".venv", "venv", ".svelte-kit", ".blueprint-harvest", "site/okf",
        ],
        "historical_prefixes": [
            "archive/", "okf/history/", "okf/01_history/", "okf/01_history_and_evolution/",
        ],
    },
}


@dataclass
class Finding:
    severity: str  # "error" | "warning"
    code: str
    message: str
    path: str | None = None
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"severity": self.severity, "code": self.code, "message": self.message}
        if self.path:
            out["path"] = self.path
        if self.line is not None:
            out["line"] = self.line
        return out

    def format_human(self) -> str:
        loc = f"{self.path}:{self.line} — " if self.path and self.line else (f"{self.path} — " if self.path else "")
        return f"[{self.code}] {loc}{self.message}"

    def format_github(self) -> str:
        level = "error" if self.severity == "error" else "warning"
        meta = ([f"file={self.path}"] if self.path else []) + ([f"line={self.line}"] if self.line is not None else [])
        meta.append(f"title=OKF {self.code}")
        msg = self.message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
        return f"::{level} {','.join(meta)}::{msg}"


@dataclass
class ParsedDoc:
    rel_path: str
    abs_path: Path
    raw: str
    frontmatter: dict[str, Any] | None
    body: str
    frontmatter_error: str | None = None


@dataclass
class CheckResult:
    findings: list[Finding] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def errors(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "error"]

    @property
    def warnings(self) -> list[Finding]:
        return [f for f in self.findings if f.severity == "warning"]


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        k: (list(v) if isinstance(v, list) else (dict(v) if isinstance(v, dict) else v))
        for k, v in base.items()
    }
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], val)
        elif isinstance(val, list):
            out[key] = list(val)
        else:
            out[key] = val
    return out


def _merge_unique_list(base_items: list[Any], extra_items: list[Any]) -> list[Any]:
    seen: set[Any] = set()
    out: list[Any] = []
    for item in (*base_items, *extra_items):
        if item not in seen:
            seen.add(item)
            out.append(item)
    return out


def load_config(repo_root: Path, config_path: Path | None = None) -> dict[str, Any]:
    cfg_file = config_path or (repo_root / "okf.toml")
    if not cfg_file.is_file():
        return _deep_merge(DEFAULT_CONFIG, {})
    with cfg_file.open("rb") as fh:
        raw = tomllib.load(fh)
    merged = _deep_merge(DEFAULT_CONFIG, raw)
    # Union user [paths] list keys onto defaults unless [paths] replace_defaults = true.
    raw_paths = raw.get("paths")
    if isinstance(raw_paths, dict) and not bool(raw_paths.get("replace_defaults", False)):
        for list_key in ADDITIVE_PATH_LIST_KEYS:
            if isinstance(raw_paths.get(list_key), list):
                merged["paths"][list_key] = _merge_unique_list(DEFAULT_CONFIG["paths"][list_key], raw_paths[list_key])
    # Backward compat: honor legacy `forbid_filename_spaces = false` when `filename_spaces_mode` is unset.
    raw_hyg = raw.get("hygiene")
    if isinstance(raw_hyg, dict) and "filename_spaces_mode" not in raw_hyg and raw_hyg.get("forbid_filename_spaces") is False:
        merged["hygiene"]["filename_spaces_mode"] = "off"
    return merged


def _strip_quotes(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
        inner = s[1:-1]
        return inner.replace('\\"', '"').replace("\\\\", "\\") if s[0] == '"' else inner
    return s


def _split_inline_items(inner: str) -> list[str]:
    items, cur, quote, depth, escaped = [], [], None, 0, False
    for ch in inner:
        if escaped:
            cur.append(ch)
            escaped = False
        elif ch == "\\" and quote == '"':
            cur.append(ch)
            escaped = True
        elif quote:
            cur.append(ch)
            if ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
            cur.append(ch)
        elif ch in ("[", "{"):
            depth += 1
            cur.append(ch)
        elif ch in ("]", "}"):
            depth = max(0, depth - 1)
            cur.append(ch)
        elif ch == "," and depth == 0:
            if part := "".join(cur).strip():
                items.append(part)
            cur = []
        else:
            cur.append(ch)
    if tail := "".join(cur).strip():
        items.append(tail)
    return items


def _strip_yaml_comment(val: str) -> str:
    quote, escaped = None, False
    for idx, ch in enumerate(val):
        if escaped:
            escaped = False
        elif ch == "\\" and quote == '"':
            escaped = True
        elif quote:
            if ch == quote:
                quote = None
        elif ch in ('"', "'"):
            quote = ch
        elif ch == "#" and (idx == 0 or val[idx - 1].isspace()):
            return val[:idx].rstrip()
    return val.strip()


def _parse_yaml_scalar(raw: str) -> Any:
    val = _strip_yaml_comment(raw)
    if not val:
        return ""
    if val.startswith("[") and val.endswith("]"):
        return [_parse_yaml_scalar(item) for item in _split_inline_items(val[1:-1])]
    if val.startswith("{") and val.endswith("}"):
        obj: dict[str, Any] = {}
        for item in _split_inline_items(val[1:-1]):
            if ":" in item:
                k, v = item.split(":", 1)
                obj[_strip_quotes(k)] = _parse_yaml_scalar(v)
        return obj
    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
        return _strip_quotes(val)
    low = val.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "~"):
        return None
    if re.fullmatch(r"-?\d+", val):
        return int(val)
    return val


def parse_yaml_frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """Parse a standard OKF v0.3 YAML frontmatter block using Python stdlib only."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None, text, None

    end_idx = next((idx for idx in range(1, len(lines)) if lines[idx].strip() in ("---", "...")), None)
    if end_idx is None:
        return None, text, "Unclosed YAML frontmatter block (missing closing '---')"

    fm_lines, body, data = lines[1:end_idx], "\n".join(lines[end_idx + 1 :]), {}
    i = 0
    while i < len(fm_lines):
        raw_line = fm_lines[i]
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or raw_line.startswith((" ", "\t")):
            i += 1
            continue
        if ":" not in stripped:
            return None, body, f"Malformed YAML frontmatter line {i + 2}: {stripped!r}"
        key, rest = stripped.split(":", 1)
        key, rest_clean = _strip_quotes(key.strip()), _strip_yaml_comment(rest.strip())

        if rest_clean in ("|", ">", "|-", ">-"):
            block_lines: list[str] = []
            i += 1
            while i < len(fm_lines) and (not fm_lines[i].strip() or fm_lines[i].startswith((" ", "\t"))):
                block_lines.append(fm_lines[i].strip())
                i += 1
            data[key] = ("\n" if rest_clean.startswith("|") else " ").join(block_lines).strip()
            continue

        if rest_clean != "":
            data[key] = _parse_yaml_scalar(rest_clean)
            i += 1
            continue

        i += 1
        nested: list[str] = []
        zero_indent_list = False
        while i < len(fm_lines):
            nxt = fm_lines[i]
            nxt_s = nxt.strip()
            if not nxt_s or nxt_s.startswith("#"):
                i += 1
                continue
            if nxt.startswith((" ", "\t")):
                nested.append(nxt)
                i += 1
            elif (not nested or zero_indent_list) and (nxt.startswith("- ") or nxt_s == "-"):
                zero_indent_list = True
                nested.append(nxt)
                i += 1
            else:
                break

        if not nested:
            data[key] = []
        elif nested[0].strip().startswith("- ") or nested[0].strip() == "-":
            items: list[Any] = []
            j = 0
            while j < len(nested):
                nl_indent = len(nested[j]) - len(nested[j].lstrip(" "))
                nl_s = nested[j].strip()
                if nl_s.startswith("- "):
                    after = nl_s[2:].strip()
                    if not after.startswith(('"', "'")) and YAML_MAP_ITEM_RE.match(after):
                        k2, v2 = after.split(":", 1)
                        entry: dict[str, Any] = {_strip_quotes(k2): _parse_yaml_scalar(v2)}
                        j += 1
                        while j < len(nested):
                            sub_s = nested[j].strip()
                            if (len(nested[j]) - len(nested[j].lstrip(" "))) <= nl_indent and sub_s.startswith("-"):
                                break
                            if ":" in sub_s:
                                sk, sv = sub_s.split(":", 1)
                                entry[_strip_quotes(sk)] = _parse_yaml_scalar(sv)
                            j += 1
                        items.append(entry)
                    else:
                        items.append(_parse_yaml_scalar(after))
                        j += 1
                else:
                    j += 1
            data[key] = items
        else:
            data[key] = {
                _strip_quotes(mk): _parse_yaml_scalar(mv)
                for nl in nested
                if ":" in nl.strip()
                for mk, mv in [nl.strip().split(":", 1)]
            }

    return data, body, None


def strip_fenced_code_blocks(text: str) -> str:
    """Remove CommonMark fenced code blocks (``` or ~~~) while preserving line numbers."""
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        if fence_char is None:
            if stripped.startswith(("```", "~~~")):
                ch = stripped[0]
                run = len(stripped) - len(stripped.lstrip(ch))
                if ch == "`" and "`" in stripped[run:]:
                    out.append(line)
                    continue
                fence_char, fence_len = ch, run
                out.append("")
                continue
            out.append(line)
        else:
            if stripped.startswith(fence_char * fence_len) and not stripped.lstrip(fence_char).strip():
                fence_char, fence_len = None, 0
            out.append("")
    return "\n".join(out)


def _strip_html_comments_preserve_lines(text: str) -> str:
    return HTML_COMMENT_RE.sub(lambda m: "\n" * m.group(0).count("\n"), text)


def _frontmatter_line_count(raw: str) -> int:
    lines = raw.splitlines()
    if not lines or lines[0].strip() != "---":
        return 0
    for idx in range(1, len(lines)):
        if lines[idx].strip() in ("---", "..."):
            return idx + 1
    return 0


def extract_relative_link_targets(text: str) -> list[tuple[int, str]]:
    """Return (1-based line number, relative target path) outside fenced and inline code."""
    targets: list[tuple[int, str]] = []
    for lineno, line in enumerate(strip_fenced_code_blocks(text).splitlines(), start=1):
        for match in LINK_RE.finditer(INLINE_CODE_RE.sub("", line)):
            raw = match.group(1).strip()
            if not raw:
                continue
            if raw.startswith("<"):
                end = raw.find(">")
                target = raw[1:end].strip() if end != -1 else raw[1:].strip()
            else:
                target = TITLE_SUFFIX_RE.sub("", raw).strip()
            if not target or target.startswith("#") or target.lower().startswith(EXTERNAL_SCHEMES):
                continue
            path_part = unquote(target.split("#", 1)[0].split("?", 1)[0].strip())
            if path_part:
                targets.append((lineno, path_part))
    return targets


def _should_prune_dir(rel_posix: str, dir_name: str, prune_entries: Iterable[str]) -> bool:
    norm = rel_posix.strip("/")
    for raw in prune_entries:
        pat = raw.strip("/")
        if not pat:
            continue
        if dir_name == pat or norm == pat:
            return True
        if any(ch in pat for ch in "*?[") and fnmatch.fnmatchcase(norm if "/" in pat else dir_name, pat):
            return True
    return False


def _is_pruned_rel_path(rel_posix: str, prune_entries: list[str]) -> bool:
    parts = rel_posix.split("/")[:-1]
    return any(_should_prune_dir("/".join(parts[: idx + 1]), name, prune_entries) for idx, name in enumerate(parts))


def _discover_pkgdown_docs_dirs(repo_root: Path, repo_files: list[str]) -> list[str]:
    docs_dirs: list[str] = []
    seen: set[str] = set()

    def record(path_str: str) -> None:
        if path_str not in seen:
            seen.add(path_str)
            docs_dirs.append(path_str)

    for cand in ("_pkgdown.yml", "_pkgdown.yaml", "pkgdown/_pkgdown.yml", "pkgdown/_pkgdown.yaml"):
        if (repo_root / cand).is_file():
            record("docs")
            break
    for rel_posix in repo_files:
        p = PurePosixPath(rel_posix)
        if p.name not in ("_pkgdown.yml", "_pkgdown.yaml"):
            continue
        parent = p.parent
        if parent == PurePosixPath(".") or parent == PurePosixPath("pkgdown"):
            record("docs")
        elif parent.name == "pkgdown":
            record((parent.parent / "docs").as_posix())
        else:
            record((parent / "docs").as_posix())
    return docs_dirs


def _git_ls_files(repo_root: Path, *extra_args: str) -> list[str] | None:
    if not (repo_root / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "-z", *extra_args],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
        )
    except OSError:
        return None
    return [entry for entry in proc.stdout.split("\0") if entry] if proc.returncode == 0 else None


def _walk_repo_files(repo_root: Path, prune_entries: list[str]) -> list[str]:
    paths: list[str] = []
    for dirpath, dirnames, filenames in os.walk(repo_root):
        rel_dir = Path(dirpath).relative_to(repo_root)
        dirnames[:] = [
            d for d in sorted(dirnames)
            if not _should_prune_dir((rel_dir / d).as_posix() if rel_dir != Path(".") else d, d, prune_entries)
        ]
        for fname in sorted(filenames):
            paths.append((Path(dirpath) / fname).relative_to(repo_root).as_posix())
    return sorted(paths)


def collect_repo_relative_files(
    repo_root: Path,
    prune_dirs: list[str],
    *,
    include_untracked: bool = False,
) -> list[str]:
    prune_entries = [p.strip("/") for p in prune_dirs if p.strip("/")]
    git_args = ("--cached", "--others", "--exclude-standard") if include_untracked else ()
    git_files = _git_ls_files(repo_root, *git_args)
    if git_files is not None:
        out: list[str] = []
        seen: set[str] = set()
        for rel_posix in git_files:
            if rel_posix in seen or _is_pruned_rel_path(rel_posix, prune_entries):
                continue
            if include_untracked and not (repo_root / rel_posix).is_file():
                continue
            seen.add(rel_posix)
            out.append(rel_posix)
        return sorted(out)
    return _walk_repo_files(repo_root, prune_entries)


def collect_markdown_files(repo_root: Path, prune_dirs: list[str]) -> list[Path]:
    return [
        repo_root / rel_posix
        for rel_posix in collect_repo_relative_files(repo_root, prune_dirs, include_untracked=True)
        if rel_posix.endswith(".md") and PurePosixPath(rel_posix).name not in ALWAYS_IGNORED_MD_NAMES
    ]


def is_allowed_markdown_path(
    rel_posix: str,
    allowed_exact: set[str],
    allowed_dirs: list[str],
    allow_scoped_agents_md: bool,
    allow_subdir_readmes: bool = True,
) -> bool:
    if rel_posix in allowed_exact:
        return True
    name = PurePosixPath(rel_posix).name
    if (allow_scoped_agents_md and name == "AGENTS.md") or (allow_subdir_readmes and name in SUBDIR_ALLOWED_MD_NAMES):
        return True
    return any(
        (prefix := raw_dir.strip("/")) and (rel_posix == prefix or rel_posix.startswith(prefix + "/"))
        for raw_dir in allowed_dirs
    )


def is_historical_path(rel_posix: str, historical_prefixes: list[str]) -> bool:
    return any(rel_posix.startswith(pref.strip("/") + "/") for pref in historical_prefixes if pref.strip("/"))


def _is_tracked_secret_file(rel_posix: str) -> bool:
    parts = PurePosixPath(rel_posix).parts
    if any(part.lower() in SECRET_FIXTURE_DIRS for part in parts[:-1]):
        return False
    name = parts[-1].lower() if parts else ""
    if name == ".env":
        return True
    if name.startswith(".env."):
        return not any(name.endswith(suf) for suf in SAFE_ENV_SUFFIXES)
    return name.endswith((".pem", ".key"))


def parse_duration_days(raw: str) -> int | None:
    m = DURATION_RE.match(str(raw).strip())
    return int(m.group(1)) * {"d": 1, "w": 7, "m": 30, "y": 365}[m.group(2).lower()] if m else None


def _glob_matches(rel_posix: str, pattern: str) -> bool:
    pat = pattern.strip().lstrip("./")
    if not pat:
        return False
    if pat.endswith("/"):
        return rel_posix.startswith(pat)
    if "**" in pat:
        regex_parts, i = ["^"], 0
        while i < len(pat):
            if pat[i : i + 3] == "**/":
                regex_parts.append("(?:.*/)?")
                i += 3
            elif pat[i : i + 2] == "**":
                regex_parts.append(".*")
                i += 2
            elif pat[i] == "*":
                regex_parts.append("[^/]*")
                i += 1
            elif pat[i] == "?":
                regex_parts.append("[^/]")
                i += 1
            else:
                regex_parts.append(re.escape(pat[i]))
                i += 1
        regex_parts.append("$")
        return bool(re.match("".join(regex_parts), rel_posix))
    return fnmatch.fnmatchcase(rel_posix, pat)


def get_changed_files(repo_root: Path, diff_base: str | None) -> list[str]:
    if not diff_base or not (repo_root / ".git").exists():
        return []
    for ref_arg in (f"{diff_base}...HEAD", diff_base):
        try:
            proc = subprocess.run(
                ["git", "-C", str(repo_root), "diff", "--name-only", ref_arg],
                capture_output=True, text=True, check=False,
            )
        except OSError:
            return []
        if proc.returncode == 0:
            return sorted({line.strip() for line in proc.stdout.splitlines() if line.strip()})
    return []


def run_plugins(repo_root: Path, plugins_dir: Path, context: dict[str, Any]) -> list[Finding]:
    findings: list[Finding] = []
    if not plugins_dir.is_dir():
        return findings

    for plugin_path in sorted(plugins_dir.glob("*.py")):
        if plugin_path.name.startswith("_"):
            continue
        rel_plugin = plugin_path.relative_to(repo_root).as_posix()
        try:
            spec = importlib.util.spec_from_file_location(f"okf_plugin_{plugin_path.stem}", plugin_path)
            if spec is None or spec.loader is None:
                findings.append(Finding("error", "plugin-load", f"Cannot load plugin {plugin_path.name}", path=rel_plugin))
                continue
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            check_fn = getattr(mod, "check", None)
            if not callable(check_fn):
                findings.append(Finding("error", "plugin-api", f"Plugin {plugin_path.name} missing callable check(context)", path=rel_plugin))
                continue
            raw_result = check_fn(context)
        except Exception as exc:  # pragma: no cover - defensive
            findings.append(Finding("error", "plugin-crash", f"Plugin {plugin_path.name} raised {type(exc).__name__}: {exc}", path=rel_plugin))
            continue

        if raw_result is None:
            continue
        if isinstance(raw_result, tuple) and len(raw_result) == 2:
            errs, warns = raw_result
            findings.extend(Finding("error", f"plugin:{plugin_path.stem}", str(msg)) for msg in (errs or []))
            findings.extend(Finding("warning", f"plugin:{plugin_path.stem}", str(msg)) for msg in (warns or []))
        elif isinstance(raw_result, list):
            for item in raw_result:
                if isinstance(item, Finding):
                    findings.append(item)
                elif isinstance(item, dict):
                    findings.append(Finding(
                        severity=str(item.get("severity", "error")),
                        code=str(item.get("code", f"plugin:{plugin_path.stem}")),
                        message=str(item.get("message", "")),
                        path=item.get("path"),
                        line=item.get("line"),
                    ))
                else:
                    findings.append(Finding("error", f"plugin:{plugin_path.stem}", str(item)))
    return findings


def _validate_frontmatter(okf_docs: dict[str, ParsedDoc], okf_dir: Path, okf_rel: str, findings: list[Finding]) -> None:
    def add(sev: str, code: str, msg: str, path: str) -> None:
        findings.append(Finding(sev, code, msg, path=path, line=1))

    for rel_posix, doc in okf_docs.items():
        if doc.abs_path.name == "AGENTS.md":
            continue
        if doc.frontmatter_error:
            add("error", "frontmatter-syntax", doc.frontmatter_error, rel_posix)
            continue
        if doc.frontmatter is None:
            add("error", "missing-frontmatter", "Missing OKF v0.3 YAML frontmatter block", rel_posix)
            continue

        fm = doc.frontmatter
        rel_from_okf = doc.abs_path.relative_to(okf_dir).as_posix()
        if doc.abs_path.name == "index.md":
            is_root = rel_from_okf == "index.md"
            if is_root:
                okf_ver = str(fm.get("okf_version", "")).strip()
                if not okf_ver.startswith("0.3"):
                    add("error", "okf-version", f"Root {okf_rel}/index.md must declare okf_version: \"0.3\" (found {okf_ver!r})", rel_posix)
            prefix = "Missing" if is_root else "Sub-index missing"
            if not str(fm.get("title", "")).strip():
                add("error", "frontmatter-field", f"{prefix} required frontmatter field 'title'", rel_posix)
            if not str(fm.get("description", "")).strip():
                add("warning", "frontmatter-field", f"{prefix} recommended frontmatter field 'description'", rel_posix)
        else:
            if not str(fm.get("title", "")).strip():
                add("error", "frontmatter-field", "Missing required OKF v0.3 frontmatter field 'title'", rel_posix)
            status = str(fm.get("status", "")).strip().lower()
            if not status:
                add("warning", "frontmatter-field", "Missing recommended frontmatter field 'status' (canonical: active | proposed | frozen)", rel_posix)
            elif status not in ALLOWED_OKF_STATUSES:
                add("error", "frontmatter-status", f"Invalid status {status!r}; expected canonical {sorted(CANONICAL_OKF_STATUSES)} (legacy accepted: {sorted(LEGACY_OKF_STATUSES)})", rel_posix)

        # Syntax/type validation for optional fields when present
        for str_key in ("type", "description"):
            val = fm.get(str_key)
            if val is not None and not isinstance(val, str):
                add("error", "frontmatter-field", f"Frontmatter field '{str_key}' must be a string", rel_posix)

        if (verified_raw := fm.get("verified_at")) is not None and str(verified_raw).strip():
            try:
                date.fromisoformat(str(verified_raw).strip())
            except ValueError:
                add("error", "frontmatter-date", f"Invalid verified_at ISO date {verified_raw!r} (expected YYYY-MM-DD)", rel_posix)

        if (stale_raw := fm.get("stale_after")) is not None and str(stale_raw).strip():
            if parse_duration_days(str(stale_raw)) is None:
                add("error", "frontmatter-duration", f"Invalid stale_after duration {stale_raw!r} (expected e.g. 30d, 12w, 3m, 1y)", rel_posix)

        if (covers_raw := fm.get("covers")) is not None:
            if not isinstance(covers_raw, list) or not all(isinstance(item, str) and item.strip() for item in covers_raw):
                add("error", "frontmatter-field", "Frontmatter field 'covers' must be a list of path globs", rel_posix)

        if (tags_raw := fm.get("tags")) is not None:
            if not isinstance(tags_raw, list) or any(isinstance(item, (list, dict)) for item in tags_raw):
                add("error", "frontmatter-field", "Frontmatter field 'tags' must be a list of tag values", rel_posix)


def check_hygiene(
    repo_root: Path,
    *,
    config_path: Path | None = None,
    diff_base: str | None = None,
    strict_freshness: bool = False,
    today: date | None = None,
) -> CheckResult:
    """Execute all OKF v0.3 structural, anti-drift, freshness, security, and plugin checks."""
    repo_root = repo_root.resolve()
    cfg = load_config(repo_root, config_path)
    hyg, paths_cfg = cfg["hygiene"], cfg["paths"]

    result = CheckResult()
    findings = result.findings

    def add(sev: str, code: str, msg: str, path: str | None = None, line: int | None = None) -> None:
        findings.append(Finding(sev, code, msg, path=path, line=line))

    prune_dirs: list[str] = list(paths_cfg.get("prune_dirs", []))
    repo_files = collect_repo_relative_files(repo_root, prune_dirs, include_untracked=True)
    extra_pkgdown_docs = [
        d for d in _discover_pkgdown_docs_dirs(repo_root, repo_files)
        if not any(p.strip("/") == d for p in prune_dirs)
    ]
    if extra_pkgdown_docs:
        prune_dirs.extend(extra_pkgdown_docs)
        paths_cfg["prune_dirs"] = list(prune_dirs)
    prune_entries = [p.strip("/") for p in prune_dirs if p.strip("/")]
    if extra_pkgdown_docs:
        repo_files = [r for r in repo_files if not _is_pruned_rel_path(r, prune_entries)]

    allowed_exact = set(paths_cfg.get("allowed_exact_md", []))
    allowed_dirs: list[str] = list(paths_cfg.get("allowed_md_dirs", []))
    historical_prefixes: list[str] = list(paths_cfg.get("historical_prefixes", []))
    allow_scoped_agents = bool(hyg.get("allow_scoped_agents_md", True))
    allow_subdir_readmes = bool(hyg.get("allow_subdir_readmes", True))

    all_md_files = [
        repo_root / r for r in repo_files
        if r.endswith(".md") and PurePosixPath(r).name not in ALWAYS_IGNORED_MD_NAMES
    ]
    okf_rel = str(paths_cfg.get("okf_dir", "okf")).strip("/")
    okf_dir = repo_root / okf_rel

    # 1. Markdown allowlist
    for md_path in all_md_files:
        rel_posix = md_path.relative_to(repo_root).as_posix()
        if not is_allowed_markdown_path(rel_posix, allowed_exact, allowed_dirs, allow_scoped_agents, allow_subdir_readmes):
            add("error", "stray-markdown", "Markdown file outside okf.toml allowlist (consolidate into okf/ or allowlist it)", rel_posix)

    # 2. Rule byte budgets (explicit rule_files + scoped */AGENTS.md)
    max_rule_bytes = int(hyg.get("max_rule_bytes", 24000))
    rule_files_checked: set[str] = set()
    for rel_rule in paths_cfg.get("rule_files", []):
        rule_files_checked.add(rel_rule)
        rp = repo_root / rel_rule
        if not rp.is_file():
            add("error", "missing-rule", f"Missing required rule file: {rel_rule}", rel_rule)
            continue
        if (size := len(rp.read_bytes())) >= max_rule_bytes:
            add("error", "rule-budget", f"Rule file is {size} bytes (must be < {max_rule_bytes} bytes)", rel_rule)

    if allow_scoped_agents:
        for md_path in all_md_files:
            rel_posix = md_path.relative_to(repo_root).as_posix()
            if PurePosixPath(rel_posix).name == "AGENTS.md" and rel_posix not in rule_files_checked:
                if (size := len(md_path.read_bytes())) >= max_rule_bytes:
                    add("error", "rule-budget", f"Scoped AGENTS.md is {size} bytes (must be < {max_rule_bytes} bytes)", rel_posix)

    # 3. OKF index manifest existence, byte budget & completeness (BFS across linked sub-indexes)
    index_path, legacy_index_path = okf_dir / "index.md", okf_dir / "00_index.md"
    okf_md_files = [p for p in all_md_files if p.is_relative_to(okf_dir)] if okf_dir.is_dir() else []
    okf_docs: dict[str, ParsedDoc] = {}
    for p in okf_md_files:
        rel_posix = p.relative_to(repo_root).as_posix()
        raw = p.read_text(encoding="utf-8")
        fm, body, fm_err = parse_yaml_frontmatter(raw)
        okf_docs[rel_posix] = ParsedDoc(rel_posix, p, raw, fm, body, fm_err)

    max_index_bytes = int(hyg.get("max_index_bytes", 10240))
    if not index_path.is_file():
        if legacy_index_path.is_file():
            add("error", "legacy-index", f"Found legacy {okf_rel}/00_index.md; rename to OKF v0.3 {okf_rel}/index.md with okf_version frontmatter", f"{okf_rel}/00_index.md")
        else:
            add("error", "missing-index", f"Missing required OKF v0.3 manifest: {okf_rel}/index.md", f"{okf_rel}/index.md")
    else:
        if (idx_size := len(index_path.read_bytes())) > max_index_bytes:
            add("error", "index-budget", f"{okf_rel}/index.md is {idx_size} bytes (must be <= {max_index_bytes} bytes; move detail to leaf docs)", f"{okf_rel}/index.md")

        okf_dir_resolved, index_resolved = okf_dir.resolve(), index_path.resolve()
        reachable: set[str] = {index_resolved.relative_to(okf_dir_resolved).as_posix()}
        queue: deque[Path] = deque([index_resolved])
        visited_indexes: set[Path] = {index_resolved}
        while queue:
            cur_idx = queue.popleft()
            for _lineno, target in extract_relative_link_targets(cur_idx.read_text(encoding="utf-8")):
                resolved = (cur_idx.parent / target).resolve()
                try:
                    rel_from_okf = resolved.relative_to(okf_dir_resolved).as_posix()
                except ValueError:
                    continue
                if resolved.is_file():
                    reachable.add(rel_from_okf)
                    if resolved.name == "index.md" and resolved not in visited_indexes:
                        visited_indexes.add(resolved)
                        queue.append(resolved)

        for doc_path in okf_md_files:
            rel_from_okf = doc_path.relative_to(okf_dir).as_posix()
            if rel_from_okf in ("index.md", "AGENTS.md") or doc_path.name == "AGENTS.md":
                continue
            if rel_from_okf not in reachable:
                add("error", "unindexed-okf-doc", f"OKF document is not linked from {okf_rel}/index.md (or a linked sub-index)", f"{okf_rel}/{rel_from_okf}")

    # 4. Bounded okf/now.md rolling active-work cap (enforced whenever opt-in now.md exists)
    now_path = okf_dir / "now.md"
    max_now_lines = int(hyg.get("max_now_lines", 120))
    if now_path.is_file():
        now_lines = len(now_path.read_text(encoding="utf-8").splitlines())
        if now_lines > max_now_lines:
            add("error", "now-budget", f"{okf_rel}/now.md has {now_lines} lines (must be <= {max_now_lines} lines; archive completed items)", f"{okf_rel}/now.md")

    # 5. High-signal OKF v0.3 YAML frontmatter validation
    if bool(hyg.get("require_frontmatter", True)):
        _validate_frontmatter(okf_docs, okf_dir, okf_rel, findings)

    # 6. Active non-historical allowlisted markdown for link, leak & banned-token checks
    active_md_files: dict[str, str] = {}
    for md_path in all_md_files:
        rel_posix = md_path.relative_to(repo_root).as_posix()
        if not is_allowed_markdown_path(rel_posix, allowed_exact, allowed_dirs, allow_scoped_agents, allow_subdir_readmes):
            continue
        if not is_historical_path(rel_posix, historical_prefixes):
            active_md_files[rel_posix] = md_path.read_text(encoding="utf-8")

    # 6a. Broken relative links
    for rel_posix, text in active_md_files.items():
        md_parent = (repo_root / rel_posix).parent
        for lineno, target in extract_relative_link_targets(text):
            if not (md_parent / target).resolve().exists():
                add("error", "broken-link", f"Broken relative link target: {target}", rel_posix, lineno)

    # 6b. Personal machine path leak check
    if bool(hyg.get("forbid_personal_paths", True)):
        for rel_posix, text in active_md_files.items():
            for lineno, line in enumerate(text.splitlines(), start=1):
                for pat in PERSONAL_PATH_RES:
                    for match in pat.finditer(line):
                        if match.group(1).lower() not in PLACEHOLDER_USERS:
                            add("error", "personal-path-leak", f"Hardcoded personal path '{match.group(0)}' found (move local paths to gitignored .agents.local.md)", rel_posix, lineno)

    # 6c. Banned stale tokens (decisions.md, decisions_and_gaps.md, log.md, and historical_prefixes exempt)
    compiled_banned = [
        (re.compile(str(entry["pattern"]), re.IGNORECASE if entry.get("ignore_case", False) else 0),
         str(entry.get("message", f"Banned token matching {entry['pattern']!r}")))
        for entry in hyg.get("banned_tokens", [])
        if str(entry.get("pattern", ""))
    ]
    if compiled_banned:
        for rel_posix, text in active_md_files.items():
            if PurePosixPath(rel_posix).name in BANNED_TOKEN_EXEMPT_NAMES:
                continue
            for lineno, line in enumerate(text.splitlines(), start=1):
                for pat, msg in compiled_banned:
                    if pat.search(line):
                        add("error", "banned-token", msg, rel_posix, lineno)

    # 6d. Template placeholder residue warnings in active OKF docs and okf.toml
    for rel_posix, doc in okf_docs.items():
        if is_historical_path(rel_posix, historical_prefixes) or doc.abs_path.name == "AGENTS.md":
            continue
        for lineno, line in enumerate(strip_fenced_code_blocks(doc.raw).splitlines(), start=1):
            no_inline = INLINE_CODE_RE.sub("", line)
            for label, pat in TEMPLATE_PLACEHOLDER_PATTERNS:
                if pat.search(no_inline):
                    add("warning", "template-placeholder", f"Unedited template placeholder '{label}' found; populate with real project details", rel_posix, lineno)
                    break

    cfg_file = config_path or (repo_root / "okf.toml")
    if cfg_file.is_file():
        try:
            cfg_rel = cfg_file.resolve().relative_to(repo_root).as_posix()
        except ValueError:
            cfg_rel = cfg_file.name
        for lineno, line in enumerate(cfg_file.read_text(encoding="utf-8").splitlines(), start=1):
            if YOUR_ORG_RE.search(_strip_yaml_comment(line)):
                add("warning", "template-placeholder", f"Unedited template placeholder 'your-org/' found in {cfg_rel}; set a real repository slug or omit 'repo'", cfg_rel, lineno)

    # 7. Global decision ID uniqueness check (D-XX across ALL decisions files)
    if bool(hyg.get("check_decision_ids", True)):
        seen_ids: dict[str, tuple[str, int]] = {}
        for rel_posix in sorted(okf_docs):
            doc = okf_docs[rel_posix]
            if doc.abs_path.name not in ("decisions.md", "decisions_and_gaps.md"):
                continue
            body_offset = _frontmatter_line_count(doc.raw)
            clean_body = _strip_html_comments_preserve_lines(strip_fenced_code_blocks(doc.body))
            for idx, line in enumerate(clean_body.splitlines(), start=1):
                if not (m := DECISION_HEADING_RE.match(line)):
                    continue
                did, lineno = m.group(1), body_offset + idx
                if did in seen_ids:
                    prev_path, prev_line = seen_ids[did]
                    prev_loc = f"line {prev_line}" if prev_path == rel_posix else f"{prev_path}:{prev_line}"
                    add("error", "duplicate-decision-id", f"Duplicate decision ID {did} (previously declared at {prev_loc})", rel_posix, lineno)
                else:
                    seen_ids[did] = (rel_posix, lineno)

    # 8. Tracked secret files & filename whitespace checks
    forbid_secrets = bool(hyg.get("forbid_tracked_secrets", True))
    spaces_mode = str(hyg.get("filename_spaces_mode", "warn")).strip().lower()
    if forbid_secrets or spaces_mode in ("warn", "error"):
        tracked_raw = _git_ls_files(repo_root)
        tracked_files = sorted(set(tracked_raw)) if tracked_raw is not None else repo_files
        if forbid_secrets:
            for rel_file in tracked_files:
                if _is_tracked_secret_file(rel_file):
                    add("error", "tracked-env-secret", f"Secret or key file '{rel_file}' must not be tracked in git (run `git rm --cached {rel_file}`, rotate credentials, and use '.env.example' for templates)", rel_file)
        if spaces_mode in ("warn", "error"):
            space_sev = "error" if spaces_mode == "error" else "warning"
            for rel_file in tracked_files:
                if not _is_pruned_rel_path(rel_file, prune_entries) and " " in rel_file:
                    add(space_sev, "filename-space", f"Tracked file path contains spaces: {rel_file}", rel_file)

    # 9. Freshness check (verified_at + stale_after)
    freshness_mode = "error" if strict_freshness else str(hyg.get("freshness_mode", "warn")).lower()
    if freshness_mode in ("warn", "error"):
        ref_today = today or datetime.now(timezone.utc).date()
        sev = "error" if freshness_mode == "error" else "warning"
        for rel_posix, doc in okf_docs.items():
            if is_historical_path(rel_posix, historical_prefixes) or not doc.frontmatter:
                continue
            verified_raw, stale_raw = doc.frontmatter.get("verified_at"), doc.frontmatter.get("stale_after")
            if not verified_raw or not stale_raw or (days_limit := parse_duration_days(str(stale_raw))) is None:
                continue
            try:
                verified_dt = date.fromisoformat(str(verified_raw).strip())
            except ValueError:
                continue
            if (age := (ref_today - verified_dt).days) > days_limit:
                add(sev, "stale-doc", f"Document verified_at={verified_dt.isoformat()} is {age}d old (exceeds stale_after={stale_raw}); re-verify against HEAD", rel_posix, 1)

    # 10. Code-to-doc staleness (`covers:` vs git diff)
    effective_base = diff_base or (f"origin/{os.environ['GITHUB_BASE_REF']}" if os.environ.get("GITHUB_BASE_REF") else None)
    changed_files = get_changed_files(repo_root, effective_base)
    covers_mode = "error" if strict_freshness else str(hyg.get("covers_mode", "warn")).lower()
    if covers_mode in ("warn", "error") and changed_files:
        sev = "error" if covers_mode == "error" else "warning"
        changed_set = set(changed_files)
        for rel_posix, doc in okf_docs.items():
            if is_historical_path(rel_posix, historical_prefixes) or not doc.frontmatter:
                continue
            covers = doc.frontmatter.get("covers")
            if not isinstance(covers, list) or not covers or rel_posix in changed_set:
                continue
            if matched := [cf for cf in changed_files if any(_glob_matches(cf, str(pat)) for pat in covers)]:
                sample = ", ".join(matched[:3])
                more = f" (+{len(matched) - 3} more)" if len(matched) > 3 else ""
                add(sev, "covers-drift", f"Covered paths changed ({sample}{more}) without updating or re-verifying this OKF doc", rel_posix, 1)

    # 11. Custom repo-specific plugins (`scripts/okf_checks.d/*.py`)
    plugins_rel = str(paths_cfg.get("plugins_dir", "scripts/okf_checks.d"))
    findings.extend(run_plugins(repo_root, repo_root / plugins_rel, {
        "repo_root": repo_root,
        "config": cfg,
        "okf_dir": okf_dir,
        "all_md_files": all_md_files,
        "active_md_files": active_md_files,
        "okf_docs": okf_docs,
        "changed_files": changed_files,
        "repo_files": repo_files,
    }))

    result.stats = {
        "markdown_files": len(all_md_files),
        "okf_docs": len(okf_docs),
        "errors": len(result.errors),
        "warnings": len(result.warnings),
    }
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify Boostao Blueprint OKF v0.3 hygiene, allowlist, frontmatter, links, budgets, and staleness."
    )
    parser.add_argument("--root", type=Path, default=None, help="Repository root directory (defaults to parent of scripts/ or cwd)")
    parser.add_argument("--config", type=Path, default=None, help="Explicit path to okf.toml")
    parser.add_argument("--diff-base", type=str, default=None, help="Git ref for covers: PR-diff staleness checks (e.g. origin/main)")
    parser.add_argument("--strict-freshness", action="store_true", help="Promote covers: and stale_after warnings to hard errors")
    parser.add_argument("--json", dest="as_json", action="store_true", help="Emit JSON output")
    parser.add_argument("--github-annotations", action="store_true", help="Emit GitHub Actions ::error/::warning annotations")
    args = parser.parse_args(argv)

    if args.root is not None:
        repo_root = args.root
    else:
        script_path = Path(__file__).resolve()
        repo_root = script_path.parents[1] if script_path.parent.name == "scripts" and (script_path.parents[1] / "okf.toml").is_file() else Path.cwd()

    res = check_hygiene(repo_root, config_path=args.config, diff_base=args.diff_base, strict_freshness=args.strict_freshness)

    if args.as_json:
        print(json.dumps({
            "ok": len(res.errors) == 0,
            "stats": res.stats,
            "errors": [f.to_dict() for f in res.errors],
            "warnings": [f.to_dict() for f in res.warnings],
        }, indent=2))
        return 1 if res.errors else 0

    gh_mode = args.github_annotations or os.environ.get("GITHUB_ACTIONS", "").lower() == "true"

    if res.warnings:
        print(f"OKF hygiene WARNINGS ({len(res.warnings)}):", file=sys.stderr)
        for w in res.warnings:
            print(f"  ! {w.format_human()}", file=sys.stderr)
            if gh_mode:
                print(w.format_github())

    if res.errors:
        print(f"OKF hygiene FAILED ({len(res.errors)} error(s)):", file=sys.stderr)
        for e in res.errors:
            print(f"  - {e.format_human()}", file=sys.stderr)
            if gh_mode:
                print(e.format_github())
        return 1

    print(
        f"OK: OKF v0.3 hygiene passed ({res.stats['okf_docs']} OKF docs, "
        f"{res.stats['markdown_files']} total markdown files, {res.stats['warnings']} warning(s))."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
