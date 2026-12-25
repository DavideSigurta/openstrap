#!/usr/bin/env python3
"""Public repository hygiene verifier for OpenStrap.

Checks:
1. Forbidden files/directories (secrets, private docs, binary captures, build outputs).
2. Generic privacy/brand/placeholder leak patterns across tracked & text files
   (intentionally contains zero personal identifiers).
3. Broken relative Markdown links and image paths across README.md, CONTRIBUTING.md,
   THIRD_PARTY_LICENSES.md, and docs/**/*.md (skips external URLs to stay deterministic).

Usage:
    python3 scripts/check_public_hygiene.py
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys

REPO_ROOT = Path(__file__).resolve().parents[1]

# Paths/names that must never exist in the public repository.
FORBIDDEN_EXACT_NAMES = {
    ".env",
    "Secrets.xcconfig",
    ".DS_Store",
}

FORBIDDEN_SUFFIXES = {
    ".ipa",
    ".xcodeproj",
    ".pem",
    ".key",
    ".p12",
    ".mobileprovision",
}

# Directories skipped during text scanning (build artifacts / vendored dependencies).
SKIP_DIRS = {
    ".git",
    "node_modules",
    ".venv",
    "venv",
    ".build",
    "__pycache__",
    ".pytest_cache",
    "dist",
    "web_dist",
}

# Binary file extensions skipped from text regex scanning.
BINARY_SUFFIXES = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".otf",
    ".ttf",
    ".woff",
    ".woff2",
    ".pdf",
    ".zip",
    ".gz",
    ".bin",
    ".sqlite",
    ".db",
}

# Allowed doc-only Tailscale placeholder hostnames.
ALLOWED_TS_PLACEHOLDERS = {
    "your-host.tailnet.ts.net",
    "your-server.tailnet.ts.net",
    "example.tailnet.ts.net",
    "host.tailnet.ts.net",
}

# Generic leak / privacy-hygiene patterns (never embed real personal data here).
LEAK_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("unreplaced_owner_placeholder", re.compile(r"<OWNER>")),
    ("local_home_path", re.compile(r"(?:/Users/|/home/)[A-Za-z0-9._-]+/")),
    ("tailscale_magicdns", re.compile(r"\b[a-z0-9-]+\.[a-z0-9-]+\.ts\.net\b", re.IGNORECASE)),
    ("tailscale_cgnat_ip", re.compile(r"\b100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d{1,3}\.\d{1,3}\b")),
    ("lan_private_ip", re.compile(r"\b(?:192\.168\.\d{1,3}\.\d{1,3}|10\.\d{1,3}\.\d{1,3}\.\d{1,3})\b")),
    ("hardware_serial_4c", re.compile(r"\b4C\d{7}\b")),
    ("private_key_header", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36}\b")),
]

MD_LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")


def _iter_repo_files() -> list[Path]:
    """Return tracked + untracked non-ignored files if in a git repo, else walk tree."""
    try:
        proc = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
            cwd=REPO_ROOT,
            capture_output=True,
            check=True,
        )
        raw_paths = [p for p in proc.stdout.decode("utf-8", errors="replace").split("\0") if p]
        return [REPO_ROOT / p for p in raw_paths if (REPO_ROOT / p).is_file()]
    except Exception:
        files: list[Path] = []
        for path in REPO_ROOT.rglob("*"):
            if any(part in SKIP_DIRS for part in path.parts):
                continue
            if path.is_file():
                files.append(path)
        return files


def check_forbidden_paths(files: list[Path]) -> list[str]:
    issues: list[str] = []
    for path in files:
        rel = path.relative_to(REPO_ROOT)
        if path.name in FORBIDDEN_EXACT_NAMES:
            issues.append(f"Forbidden file present: {rel}")
        if path.suffix in FORBIDDEN_SUFFIXES:
            issues.append(f"Forbidden artifact present: {rel}")
        if rel.parts and rel.parts[0] == "data" and path.suffix == ".bin":
            issues.append(f"Forbidden raw capture present: {rel}")
    return issues


def check_text_leaks(files: list[Path]) -> list[str]:
    issues: list[str] = []
    self_path = Path(__file__).resolve()
    for path in files:
        if path.resolve() == self_path:
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue

        rel = path.relative_to(REPO_ROOT)
        for line_no, line in enumerate(text.splitlines(), 1):
            for label, pattern in LEAK_PATTERNS:
                for match in pattern.finditer(line):
                    token = match.group(0)
                    if label == "tailscale_magicdns" and token.lower() in ALLOWED_TS_PLACEHOLDERS:
                        continue
                    issues.append(f"Leak [{label}] in {rel}:{line_no}: {token}")
    return issues


def check_markdown_links() -> list[str]:
    issues: list[str] = []
    md_files: list[Path] = []
    for top in ("README.md", "CONTRIBUTING.md", "THIRD_PARTY_LICENSES.md"):
        candidate = REPO_ROOT / top
        if candidate.is_file():
            md_files.append(candidate)
    docs_dir = REPO_ROOT / "docs"
    if docs_dir.is_dir():
        md_files.extend(sorted(docs_dir.rglob("*.md")))

    checked_links = 0
    for md_path in md_files:
        text = md_path.read_text(encoding="utf-8")
        in_fence = False
        rel_md = md_path.relative_to(REPO_ROOT)
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.lstrip()
            if stripped.startswith("```") or stripped.startswith("~~~"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for match in MD_LINK_RE.finditer(line):
                target = match.group(1).strip()
                if not target or target.startswith("#"):
                    continue
                if target.startswith(("http://", "https://", "mailto:", "tel:")):
                    continue
                # Strip optional Markdown title: `path "title"`
                target_path = target.split()[0].strip("<>")
                target_path = target_path.split("#", 1)[0].split("?", 1)[0]
                if not target_path:
                    continue
                checked_links += 1
                resolved = (md_path.parent / target_path).resolve()
                if not resolved.exists():
                    issues.append(
                        f"Broken relative link in {rel_md}:{line_no} -> {target_path}"
                    )

    print(
        f"[hygiene] Checked {len(md_files)} Markdown files, {checked_links} relative links."
    )
    return issues


def main() -> int:
    files = _iter_repo_files()
    print(f"[hygiene] Scanning {len(files)} repository files in {REPO_ROOT} ...")

    issues: list[str] = []
    issues.extend(check_forbidden_paths(files))
    issues.extend(check_text_leaks(files))
    issues.extend(check_markdown_links())

    if issues:
        print(f"[hygiene] FAILED with {len(issues)} issue(s):", file=sys.stderr)
        for item in issues:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print("[hygiene] PASS: 0 forbidden files, 0 leak hits, 0 broken relative links.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
