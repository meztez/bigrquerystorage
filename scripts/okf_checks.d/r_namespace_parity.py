# blueprint:managed source=traits/r-pkg/plugins/r_namespace_parity.py version=1.0.0 sha256=7a946ef163ea92b6623dcb001cc98fb0a79987f948987a9abfe32e9ffb2fb31a
"""Boostao Blueprint plugin (r-pkg): verify NAMESPACE export count and <pkg>_* symbol parity."""

from __future__ import annotations

import fnmatch
import os
from pathlib import Path, PurePosixPath
import re
from typing import Any

EXPORT_CALL_RE = re.compile(r"\bexport\s*\(([^)]*)\)", re.DOTALL)
S3METHOD_RE = re.compile(r"\bS3method\s*\(([^)]*)\)", re.DOTALL)
EXPORT_EXTRA_RE = re.compile(r"\bexport(?:Classes|Methods)\s*\(([^)]*)\)", re.DOTALL)
PACKAGE_FIELD_RE = re.compile(r"^\s*Package\s*:\s*([A-Za-z][A-Za-z0-9._]*)\s*$", re.MULTILINE)
CLAIM_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\b(\d+)\s+exported\s+(?:R\s+)?(?:functions?|symbols?|APIs?|exports?)\b", re.IGNORECASE),
    re.compile(r"\bexports?\s+(\d+)\s+(?:R\s+)?(?:functions?|symbols?|APIs?)\b", re.IGNORECASE),
    re.compile(r"\bNAMESPACE\s+(?:has|contains|declares|exports)\s+(\d+)\b", re.IGNORECASE),
    re.compile(r"\bexported\s+(?:R\s+)?(?:functions?|symbols?)\s*[:=]\s*(\d+)\b", re.IGNORECASE),
    re.compile(r"\bexport\s+count\s*[:=]\s*(\d+)\b", re.IGNORECASE),
)
EXEMPT_FILENAMES = frozenset({
    "decisions.md",
    "decisions_and_gaps.md",
    "log.md",
    "changelog.md",
})
DEFAULT_PRUNE_DIRS = frozenset({
    ".git",
    "node_modules",
    "dist",
    "build",
    "bin",
    "__pycache__",
    ".venv",
    "venv",
    ".svelte-kit",
    ".blueprint-harvest",
    "site",
    "vendor",
    "renv",
    "revdep",
    "*.Rcheck",
})


def _matches_prune(cand_rel: str, dir_name: str, prune_entries: set[str]) -> bool:
    for pat in prune_entries:
        if dir_name == pat or cand_rel == pat:
            return True
        if fnmatch.fnmatchcase(dir_name, pat) or fnmatch.fnmatchcase(cand_rel, pat):
            return True
    return False


def _discover_namespace_files(
    repo_root: Path,
    repo_files: list[str] | None,
    prune_entries: set[str],
) -> list[Path]:
    found: list[Path] = []
    if repo_files:
        for rel in sorted(repo_files):
            if PurePosixPath(rel).name == "NAMESPACE":
                cand = repo_root / rel
                if cand.is_file():
                    found.append(cand)
        return found

    for dirpath, dirnames, filenames in os.walk(repo_root):
        rel_dir = Path(dirpath).relative_to(repo_root)
        kept: list[str] = []
        for d in sorted(dirnames):
            cand_rel = (rel_dir / d).as_posix() if rel_dir != Path(".") else d
            if _matches_prune(cand_rel, d, prune_entries):
                continue
            kept.append(d)
        dirnames[:] = kept
        if "NAMESPACE" in filenames:
            found.append(Path(dirpath) / "NAMESPACE")
    return sorted(found)


def _strip_ns_comments(ns_text: str) -> str:
    return "\n".join(line.split("#", 1)[0] for line in ns_text.splitlines())


def _clean_ns_token(raw: str) -> str:
    return raw.strip().strip('"').strip("'")


def _parse_namespace(ns_text: str) -> tuple[set[str], set[str]]:
    """Return (export_symbols, s3_and_extra_symbols) parsed from an R NAMESPACE file."""
    cleaned = _strip_ns_comments(ns_text)
    export_symbols: set[str] = set()
    extra_symbols: set[str] = set()

    for match in EXPORT_CALL_RE.finditer(cleaned):
        for raw_arg in match.group(1).split(","):
            sym = _clean_ns_token(raw_arg)
            if sym:
                export_symbols.add(sym)

    for match in S3METHOD_RE.finditer(cleaned):
        args = [_clean_ns_token(a) for a in match.group(1).split(",") if _clean_ns_token(a)]
        if len(args) >= 2:
            generic, cls = args[0], args[1]
            extra_symbols.add(generic)
            extra_symbols.add(cls)
            extra_symbols.add(f"{generic}.{cls}")
            if len(args) >= 3:
                extra_symbols.add(args[2])

    for match in EXPORT_EXTRA_RE.finditer(cleaned):
        for raw_arg in match.group(1).split(","):
            sym = _clean_ns_token(raw_arg)
            if sym:
                extra_symbols.add(sym)

    return export_symbols, extra_symbols


def _detect_package_prefix(
    ns_path: Path,
    known_symbols: set[str],
    cfg: dict[str, Any],
    *,
    allow_project_fallback: bool,
) -> str | None:
    candidates: list[str] = []
    desc_path = ns_path.parent / "DESCRIPTION"
    if desc_path.is_file():
        desc_text = desc_path.read_text(encoding="utf-8", errors="replace")
        m = PACKAGE_FIELD_RE.search(desc_text)
        if m:
            pkg = m.group(1).strip()
            candidates.append(pkg)
            candidates.append(pkg.lower())
    elif allow_project_fallback:
        proj_name = str(cfg.get("project", {}).get("name", "")).strip()
        if proj_name:
            norm = re.sub(r"[^A-Za-z0-9_]+", "_", proj_name).strip("_")
            if norm:
                candidates.append(norm)
                candidates.append(norm.lower())

    seen: set[str] = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        prefix = f"{cand}_"
        if any(sym.startswith(prefix) for sym in known_symbols):
            return cand
    return None


def _is_exempt_doc(rel_posix: str, historical_prefixes: list[str]) -> bool:
    name = PurePosixPath(rel_posix).name.lower()
    if name in EXEMPT_FILENAMES:
        return True
    for pref in historical_prefixes:
        norm = pref.strip("/") + "/"
        if rel_posix.startswith(norm):
            return True
    return False


def _strip_fenced_lines(text: str) -> list[str]:
    out: list[str] = []
    fence_char: str | None = None
    fence_len = 0
    for line in text.splitlines():
        stripped = line.lstrip(" ")
        if fence_char is None:
            if stripped.startswith("```") or stripped.startswith("~~~"):
                ch = stripped[0]
                run = 0
                while run < len(stripped) and stripped[run] == ch:
                    run += 1
                if ch == "`" and "`" in stripped[run:]:
                    out.append(line)
                    continue
                fence_char = ch
                fence_len = run
                out.append("")
                continue
            out.append(line)
        else:
            if stripped.startswith(fence_char * fence_len) and not stripped.lstrip(fence_char).strip():
                fence_char = None
                fence_len = 0
            out.append("")
    return out


def check(context: dict[str, Any]) -> list[dict[str, Any]]:
    """Verify NAMESPACE export counts and <pkg>_* call/namespace-qualified symbols in active OKF docs."""
    repo_root = Path(context["repo_root"])
    cfg = context.get("config", {})
    paths_cfg = cfg.get("paths", {})

    prune_entries = set(DEFAULT_PRUNE_DIRS)
    for entry in paths_cfg.get("prune_dirs", []):
        prune_entries.add(str(entry).strip("/"))

    repo_files = context.get("repo_files")
    ns_files = _discover_namespace_files(
        repo_root,
        repo_files if isinstance(repo_files, list) and repo_files else None,
        prune_entries,
    )
    if not ns_files:
        return []

    plugin_cfg = cfg.get("plugins", {}).get("r_namespace_parity", {})
    raw_allow = plugin_cfg.get("allow_symbols", []) if isinstance(plugin_cfg, dict) else []
    allow_symbols = {str(s).strip() for s in raw_allow if str(s).strip()}

    okf_rel = str(paths_cfg.get("okf_dir", "okf")).strip("/")
    okf_prefix = f"{okf_rel}/"
    historical_prefixes = list(paths_cfg.get("historical_prefixes", ["archive/", "okf/history/", "okf/01_history/"]))

    active_md: dict[str, str] = context.get("active_md_files", {})
    findings: list[dict[str, Any]] = []

    parsed_packages: list[tuple[str, set[str], set[str], str | None]] = []
    for ns_path in ns_files:
        ns_rel = ns_path.relative_to(repo_root).as_posix()
        export_syms, extra_syms = _parse_namespace(ns_path.read_text(encoding="utf-8", errors="replace"))
        known_syms = export_syms | extra_syms | allow_symbols
        pkg_prefix = _detect_package_prefix(
            ns_path,
            known_syms,
            cfg,
            allow_project_fallback=(len(ns_files) == 1),
        )
        parsed_packages.append((ns_rel, export_syms, known_syms, pkg_prefix))

    # Precompile symbol regexes per package with detected <pkg>_ prefix
    symbol_checkers: list[tuple[str, set[str], re.Pattern[str], re.Pattern[str]]] = []
    for ns_rel, _export_syms, known_syms, pkg_prefix in parsed_packages:
        if not pkg_prefix:
            continue
        esc = re.escape(pkg_prefix)
        call_re = re.compile(rf"(?<!:::)\b({esc}_[a-zA-Z0-9_]+)\s*\(")
        qual_re = re.compile(rf"(?<!:)\b{esc}::(?!:)({esc}_[a-zA-Z0-9_]+)\b")
        symbol_checkers.append((ns_rel, known_syms, call_re, qual_re))

    single_ns = parsed_packages[0] if len(parsed_packages) == 1 else None

    for rel_posix, text in sorted(active_md.items()):
        if not rel_posix.startswith(okf_prefix):
            continue
        if _is_exempt_doc(rel_posix, historical_prefixes):
            continue

        for lineno, line in enumerate(_strip_fenced_lines(text), start=1):
            if not line.strip():
                continue

            # 1. Explicit export count claims (unambiguous when single NAMESPACE exists)
            if single_ns is not None:
                ns_rel, export_syms, _known_syms, _pkg_prefix = single_ns
                actual_count = len(export_syms)
                reported_counts: set[int] = set()
                for pat in CLAIM_PATTERNS:
                    for match in pat.finditer(line):
                        claimed = int(match.group(1))
                        if claimed != actual_count and claimed not in reported_counts:
                            reported_counts.add(claimed)
                            findings.append(
                                {
                                    "severity": "error",
                                    "code": "r-namespace-parity",
                                    "message": (
                                        f"Document claims {claimed} exported symbol(s), but {ns_rel} "
                                        f"declares {actual_count} export(...) symbol(s)."
                                    ),
                                    "path": rel_posix,
                                    "line": lineno,
                                }
                            )

            # 2. Call expressions `<pkg>_foo(...)` and explicit `<pkg>::<pkg>_foo` references
            for ns_rel, known_syms, call_re, qual_re in symbol_checkers:
                reported_syms: set[str] = set()
                for rx in (call_re, qual_re):
                    for match in rx.finditer(line):
                        sym = match.group(1)
                        if sym not in known_syms and sym not in reported_syms:
                            reported_syms.add(sym)
                            findings.append(
                                {
                                    "severity": "error",
                                    "code": "r-namespace-symbol",
                                    "message": (
                                        f"Symbol `{sym}` is not declared in {ns_rel} "
                                        f"(update doc, export via roxygen2, or add to [plugins.r_namespace_parity].allow_symbols)."
                                    ),
                                    "path": rel_posix,
                                    "line": lineno,
                                }
                            )
    return findings
