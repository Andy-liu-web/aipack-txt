#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Security boundary helpers for AIPack OSS Clean.

AIPack TXT parts are restorable containers, not encrypted packages.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List

SECURITY_README_NAME = "SECURITY_README_重要安全说明.txt"
UPLOAD_SECURITY_NAME = "00_SECURITY_README_重要安全说明.txt"

SECRET_PATTERNS = [
    ("private_key", re.compile(r"-----BEGIN (?:RSA |DSA |EC |OPENSSH |PGP )?PRIVATE KEY-----")),
    ("generic_secret_assignment", re.compile(r"(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token|password)\b\s*[:=]\s*['\"][^'\"]{8,}['\"]")),
    ("github_token", re.compile(r"gh[pousr]_[A-Za-z0-9_]{20,}")),
    ("openai_like_key", re.compile(r"sk-[A-Za-z0-9_\-]{20,}")),
    ("aws_access_key_id", re.compile(r"AKIA[0-9A-Z]{16}")),
]
TEXT_SUFFIXES = {".py", ".js", ".ts", ".json", ".yaml", ".yml", ".toml", ".ini", ".cfg", ".env", ".txt", ".md", ".bat", ".cmd", ".ps1", ".sh", ".java", ".cs", ".cpp", ".c", ".h", ".go", ".rs", ".php", ".rb", ".sql", ".xml", ".html", ".css"}
SKIP_DIRS = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
MAX_SCAN_BYTES_PER_FILE = 256_000
MAX_FINDINGS = 80


def security_readme_text(*, for_upload: bool = False) -> str:
    title = "Upload security note" if for_upload else "AIPack security note"
    return f"""# {title}

AIPack TXT is not encrypted. It is a lossless restorable text container.

Anyone with all complete AIPack TXT parts can restore the original package.

Do not upload private source code, secrets, credentials, customer data, or proprietary files to an untrusted model or public service.

AIPack runs locally and does not use the network or call models.
"""


def _iter_candidate_files(source: Path) -> Iterable[Path]:
    source = Path(source)
    if source.is_file():
        yield source
        return
    if not source.is_dir():
        return
    for p in source.rglob("*"):
        if p.is_dir():
            continue
        try:
            parts = set(p.relative_to(source).parts[:-1])
        except ValueError:
            parts = set()
        if parts & SKIP_DIRS:
            continue
        yield p


def quick_source_risk_scan(source: Path) -> Dict[str, Any]:
    findings: List[Dict[str, Any]] = []
    scanned = 0
    skipped = 0
    for p in _iter_candidate_files(Path(source)):
        if len(findings) >= MAX_FINDINGS:
            break
        try:
            if p.suffix.lower() not in TEXT_SUFFIXES and p.name.lower() not in {".env", "dockerfile"}:
                skipped += 1
                continue
            if p.stat().st_size > MAX_SCAN_BYTES_PER_FILE:
                skipped += 1
                continue
            raw = p.read_bytes()
            if b"\x00" in raw[:4096]:
                skipped += 1
                continue
            text = raw.decode("utf-8", errors="replace")
            scanned += 1
            for label, pattern in SECRET_PATTERNS:
                if pattern.search(text):
                    findings.append({"kind": label, "path": str(p), "size": p.stat().st_size})
                    break
        except Exception:
            skipped += 1
    return {
        "ok": True,
        "scan_type": "best_effort_warning_only",
        "scanned_files": scanned,
        "skipped_files": skipped,
        "finding_count": len(findings),
        "findings": findings,
        "risk_level": "REVIEW_REQUIRED" if findings else "NO_OBVIOUS_SECRET_PATTERN_FOUND_NOT_A_GUARANTEE",
        "not_a_security_audit": True,
        "not_encrypted": True,
        "complete_txt_parts_are_restoreable_by_holder": True,
    }


def write_security_readmes(base_dir: Path, upload_dir: Path | None = None) -> Dict[str, str]:
    base_dir = Path(base_dir)
    base_dir.mkdir(parents=True, exist_ok=True)
    main = base_dir / SECURITY_README_NAME
    main.write_text(security_readme_text(for_upload=False), encoding="utf-8")
    paths = {"security_readme": str(main)}
    if upload_dir is not None:
        upload_dir = Path(upload_dir)
        upload_dir.mkdir(parents=True, exist_ok=True)
        up = upload_dir / UPLOAD_SECURITY_NAME
        up.write_text(security_readme_text(for_upload=True), encoding="utf-8")
        paths["upload_security_readme"] = str(up)
    return paths
