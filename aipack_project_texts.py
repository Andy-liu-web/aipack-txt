#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AIPack project-to-TXT product layer.

Goal: hundreds/thousands of project files -> a few TXT files -> exact clean restore.

Product rules:
- GUI-first product path; CLI remains as developer/test backend.
- Default output has three clear areas:
  01_UPLOAD_THESE_TXT_ONLY / 02_RESTORE_TOOLS / 03_EVIDENCE
- Local only: no network, no model call.
- Source folder is snapshotted into one zip archive.
- Zip archive bytes are split into numbered TXT files.
- Restore verifies every part sha256 + whole archive sha256 before extracting.
- Restored project folder is clean by default: no internal manifest/receipt left inside.
- Cache/build noise is excluded by default because the user explicitly does not need it.

Lossless scope:
- Preserves file paths and file bytes inside the project snapshot.
- Records empty folders and basic mode metadata.
- Does not claim perfect preservation of every OS-specific metadata feature.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from aipack_core_codec import AIPackError, json_dumps, sha256_file

VERSION = "3.12 OSS"
CONTAINER_TYPE = "aipack_project_few_texts"
TEXT_BEGIN = "-----BEGIN AIPACK PROJECT TEXT PART-----"
TEXT_END = "-----END AIPACK PROJECT TEXT PART-----"
HEADER_BEGIN = "-----BEGIN AIPACK PROJECT TEXT HEADER-----"
HEADER_END = "-----END AIPACK PROJECT TEXT HEADER-----"
DATA_BEGIN = "-----BEGIN AIPACK PROJECT TEXT DATA-----"
DATA_END = "-----END AIPACK PROJECT TEXT DATA-----"
SNAPSHOT_MANIFEST_NAME = "AIPACK_PROJECT_SNAPSHOT_MANIFEST.json"
PACK_RECEIPT = "AIPACK_PROJECT_TEXTS_RECEIPT.json"
PACK_RECEIPT_MD = "AIPACK_PACKAGE_RECEIPT.md"
CHECK_RECEIPT = "AIPACK_PROJECT_TEXTS_CHECK.json"
RESTORE_RECEIPT = "AIPACK_PROJECT_TEXTS_RESTORE.json"
ROUNDTRIP_RECEIPT = "AIPACK_PROJECT_TEXTS_ROUNDTRIP.json"
README_NAME = "README_FIRST_先看我.txt"
PROMPT_NAME = "PROMPT_FOR_MODEL.txt"
AI_PROJECT_INDEX_MD = "AI_PROJECT_INDEX.md"
AI_PROJECT_INDEX_TXT = "00_AI_PROJECT_INDEX_先读我.txt"
SECURITY_README_NAME = "SECURITY_README_重要安全说明.txt"
UPLOAD_SECURITY_README_NAME = "00_SECURITY_README_重要安全说明.txt"
RESTORE_SIDE_RECEIPT_SUFFIX = "_AIPACK_RESTORE_RECEIPT.json"
MAX_REASONABLE_TEXTS = 200
FIXED_ZIP_DT = (1980, 1, 1, 0, 0, 0)

UPLOAD_DIR_NAME = "01_UPLOAD_THESE_TXT_ONLY"
TOOLS_DIR_NAME = "02_RESTORE_TOOLS"
EVIDENCE_DIR_NAME = "03_EVIDENCE"
INTERNAL_DIR_NAME = "_internal_do_not_upload"

DEFAULT_EXCLUDE_DIRS = {
    ".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    "node_modules", "dist", "build", ".venv", "venv", "env", ".idea", ".vscode",
}
DEFAULT_EXCLUDE_FILES = {".DS_Store", "Thumbs.db"}


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write bytes atomically in the destination directory.

    Rule: package parts, receipts, prompts and restored files must not leave
    half-written final files when interrupted. This is not a new workflow; it is
    a preservation guard around the existing text/restore workflow.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp_{os.getpid()}")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _write_json(path: Path, data: Dict[str, Any]) -> None:
    _atomic_write_bytes(path, (json_dumps(data) + "\n").encode("utf-8"))


def _write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, (text.rstrip() + "\n").encode("utf-8"))


def _b64(data: bytes, line_width: int = 76) -> str:
    s = base64.b64encode(data).decode("ascii")
    if line_width <= 0:
        return s
    return "\n".join(s[i:i + line_width] for i in range(0, len(s), line_width))


def _unb64(text: str) -> bytes:
    compact = "".join(text.strip().split())
    try:
        return base64.b64decode(compact.encode("ascii"), validate=True)
    except Exception as exc:
        raise AIPackError("project text base64 payload damaged") from exc


def _safe_rel(path: Path, root: Path) -> str:
    rel = path.relative_to(root).as_posix()
    if rel.startswith("../") or rel == ".." or Path(rel).is_absolute() or "\x00" in rel:
        raise AIPackError(f"unsafe path in project: {rel}")
    return rel


def _target_inside_source(target: Path, source: Path) -> bool:
    try:
        target.resolve().relative_to(source.resolve())
        return True
    except ValueError:
        return False


def _is_default_excluded(rel: str, *, include_build_noise: bool) -> bool:
    if include_build_noise:
        return False
    parts = rel.split("/")
    if any(p in DEFAULT_EXCLUDE_DIRS for p in parts):
        return True
    if parts and parts[-1] in DEFAULT_EXCLUDE_FILES:
        return True
    return False


def _check_case_insensitive_collisions(paths: Iterable[str]) -> List[Dict[str, Any]]:
    buckets: Dict[str, List[str]] = {}
    for p in paths:
        key = p.replace("\\", "/").lower()
        buckets.setdefault(key, []).append(p)
    return [
        {"casefold_path": key, "paths": sorted(vals)}
        for key, vals in sorted(buckets.items())
        if len(set(vals)) > 1
    ]


def _iter_project_entries(source: Path, *, include_build_noise: bool) -> Tuple[List[Path], List[Path], List[Dict[str, str]]]:
    """Return packable project files and empty folders without walking ignored cache/build trees."""
    files: List[Path] = []
    dirs: List[Path] = []
    skipped: List[Dict[str, str]] = []
    source = source.resolve()
    for dirpath, dirnames, filenames in os.walk(source):
        cur = Path(dirpath)
        kept_dirnames: List[str] = []
        for dname in sorted(dirnames):
            child = cur / dname
            rel = _safe_rel(child, source)
            if child.is_symlink():
                raise AIPackError(f"symlink is not supported by foolproof lossless pack yet: {rel}")
            if _is_default_excluded(rel, include_build_noise=include_build_noise):
                skipped.append({"path": rel + "/", "reason": "default_cache_or_build_dir_excluded", "restore_impact": "not_included"})
                continue
            kept_dirnames.append(dname)
            dirs.append(child)
        dirnames[:] = kept_dirnames
        for fname in sorted(filenames):
            p = cur / fname
            rel = _safe_rel(p, source)
            if p.is_symlink():
                raise AIPackError(f"symlink is not supported by foolproof lossless pack yet: {rel}")
            if _is_default_excluded(rel, include_build_noise=include_build_noise):
                skipped.append({"path": rel, "reason": "default_cache_or_build_file_excluded", "restore_impact": "not_included"})
                continue
            if p.is_file():
                files.append(p)

    rels = [_safe_rel(p, source) for p in files]
    collisions = _check_case_insensitive_collisions(rels)
    if collisions:
        sample = "; ".join(" | ".join(c["paths"][:4]) for c in collisions[:3])
        raise AIPackError("Windows path case collision detected; rename one side before packing: " + sample)

    file_parent_rels = {parent.as_posix() for f in files for parent in f.relative_to(source).parents}
    empty_dirs: List[Path] = []
    for d in sorted(dirs, key=lambda x: x.relative_to(source).as_posix()):
        rel = d.relative_to(source).as_posix()
        if rel in file_parent_rels:
            continue
        has_kept_child = False
        for child in d.rglob("*"):
            child_rel = _safe_rel(child, source)
            if not _is_default_excluded(child_rel, include_build_noise=include_build_noise):
                has_kept_child = True
                break
        if not has_kept_child:
            empty_dirs.append(d)
    return files, empty_dirs, skipped


def build_project_snapshot_zip(source: Path, zip_path: Path, *, include_build_noise: bool = False) -> Dict[str, Any]:
    source = source.resolve()
    if not source.is_dir():
        raise AIPackError(f"source is not a project folder: {source}")
    files, empty_dirs, skipped = _iter_project_entries(source, include_build_noise=include_build_noise)
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_files: List[Dict[str, Any]] = []
    manifest_dirs: List[Dict[str, Any]] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for d in empty_dirs:
            rel = _safe_rel(d, source).rstrip("/") + "/"
            info = zipfile.ZipInfo(rel, FIXED_ZIP_DT)
            info.external_attr = 0o755 << 16
            zf.writestr(info, b"")
            manifest_dirs.append({"path": rel})
        for p in files:
            rel = _safe_rel(p, source)
            data = p.read_bytes()
            st = p.stat()
            mode = st.st_mode & 0o777
            info = zipfile.ZipInfo(rel, FIXED_ZIP_DT)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = (mode or 0o644) << 16
            zf.writestr(info, data)
            manifest_files.append({
                "path": rel,
                "size": len(data),
                "sha256": _sha256_bytes(data),
                "mode_octal": oct(mode or 0o644),
                "mtime_ns": int(st.st_mtime_ns),
            })
        snapshot_manifest = {
            "manifest_type": "aipack_project_snapshot_manifest",
            "version": VERSION,
            "source_name": source.name,
            "created_utc": _utc_now(),
            "file_count": len(manifest_files),
            "empty_dir_count": len(manifest_dirs),
            "files": manifest_files,
            "empty_dirs": manifest_dirs,
            "skipped": skipped,
            "include_build_noise": include_build_noise,
            "default_cache_excluded": not include_build_noise,
            "lossless_scope": "project file paths and file bytes inside this snapshot; skipped entries are listed explicitly",
            "os_metadata_scope": "not a full filesystem clone; ACL/owner/extended attributes are not claimed",
        }
        info = zipfile.ZipInfo(SNAPSHOT_MANIFEST_NAME, FIXED_ZIP_DT)
        info.compress_type = zipfile.ZIP_DEFLATED
        info.external_attr = 0o644 << 16
        zf.writestr(info, json_dumps(snapshot_manifest).encode("utf-8"))
    zip_sha = sha256_file(zip_path)
    snapshot_manifest["zip_sha256"] = zip_sha
    snapshot_manifest_path = zip_path.with_suffix(zip_path.suffix + ".manifest.json")
    _write_json(snapshot_manifest_path, snapshot_manifest)
    return {
        "ok": True,
        "source": str(source),
        "zip_path": str(zip_path),
        "zip_sha256": zip_sha,
        "zip_size": zip_path.stat().st_size,
        "file_count": len(manifest_files),
        "empty_dir_count": len(manifest_dirs),
        "skipped_count": len(skipped),
        "skipped": skipped,
        "snapshot_manifest": str(snapshot_manifest_path),
        "include_build_noise": include_build_noise,
        "case_insensitive_collision_check": "PASS",
    }


def _split_exact(data: bytes, part_count: int) -> List[bytes]:
    if part_count <= 0:
        raise AIPackError("part_count must be positive")
    if not data:
        return [b""]
    part_count = min(part_count, len(data))
    q, r = divmod(len(data), part_count)
    parts: List[bytes] = []
    start = 0
    for i in range(part_count):
        size = q + (1 if i < r else 0)
        parts.append(data[start:start + size])
        start += size
    return parts


def _calculate_part_count(data_size: int, *, max_texts: int = 3, max_mb_per_text: float | None = None) -> Tuple[int, str | None]:
    if max_texts < 1 or max_texts > MAX_REASONABLE_TEXTS:
        raise AIPackError(f"max_texts must be between 1 and {MAX_REASONABLE_TEXTS}")
    if max_mb_per_text is None or max_mb_per_text <= 0:
        return min(max_texts, max(1, data_size)), None
    max_text_bytes = int(max_mb_per_text * 1024 * 1024)
    # Base64 expands by 4/3 plus line breaks and headers. Use a safe 68% raw payload budget.
    raw_budget = max(1024, int(max_text_bytes * 0.68))
    needed = max(1, math.ceil(data_size / raw_budget))
    if needed > MAX_REASONABLE_TEXTS:
        raise AIPackError(f"project too large for max_mb_per_text={max_mb_per_text}; needs {needed} text files, limit {MAX_REASONABLE_TEXTS}")
    note = None
    if needed > max_texts:
        note = f"auto increased TXT count from {max_texts} to {needed} to fit about {max_mb_per_text} MB per TXT"
    return min(max(needed, max_texts), max(1, data_size)), note


def _write_part(path: Path, header: Dict[str, Any], raw: bytes) -> None:
    text = (
        f"{TEXT_BEGIN}\n"
        f"{HEADER_BEGIN}\n"
        f"{json_dumps(header)}\n"
        f"{HEADER_END}\n"
        f"{DATA_BEGIN}\n"
        f"{_b64(raw)}\n"
        f"{DATA_END}\n"
        f"{TEXT_END}\n"
    )
    _write_text(path, text)


def _read_part(path: Path) -> Tuple[Dict[str, Any], bytes]:
    text = path.read_text(encoding="utf-8", errors="strict")
    if TEXT_BEGIN not in text or TEXT_END not in text:
        raise AIPackError(f"not an AIPack project text part: {path}")
    try:
        h0 = text.index(HEADER_BEGIN) + len(HEADER_BEGIN)
        h1 = text.index(HEADER_END, h0)
        d0 = text.index(DATA_BEGIN, h1) + len(DATA_BEGIN)
        d1 = text.index(DATA_END, d0)
    except ValueError as exc:
        raise AIPackError(f"project text part is missing required sections: {path}") from exc
    header = json.loads(text[h0:h1].strip())
    raw = _unb64(text[d0:d1])
    return header, raw


def _collect_part_files(src: Path) -> List[Path]:
    src = Path(src)
    if src.is_file():
        return [src]
    if not src.is_dir():
        raise AIPackError(f"text set path not found: {src}")
    preferred = src / UPLOAD_DIR_NAME
    search_roots = [preferred] if preferred.exists() else [src]
    files: List[Path] = []
    for root in search_roots:
        files.extend(sorted(root.rglob("*_AIPACK_TEXT_*_OF_*.txt")))
        files.extend(sorted(root.rglob("*_TEXT_*.txt")))
    # Deduplicate and verify marker without scanning huge non-parts.
    unique: List[Path] = []
    seen: set[str] = set()
    for p in files:
        key = str(p.resolve())
        if key not in seen and p.is_file():
            seen.add(key)
            unique.append(p)
    if not unique:
        for p in sorted(src.rglob("*.txt")):
            if not p.is_file():
                continue
            try:
                if TEXT_BEGIN in p.read_text(encoding="utf-8", errors="ignore")[:512]:
                    unique.append(p)
            except OSError:
                pass
    if not unique:
        raise AIPackError(f"no AIPack project text parts found in: {src}")
    return unique



def inspect_project_texts(src: Path) -> Dict[str, Any]:
    """Read TXT part headers only enough to decide restore mode.

    Returns source_kind so GUI can avoid fake buttons: ZIP/file sets restore to a file;
    project folder snapshots restore to a clean folder.
    """
    files = _collect_part_files(Path(src))
    header, raw = _read_part(files[0])
    if header.get("container_type") != CONTAINER_TYPE:
        raise AIPackError(f"wrong container type in {files[0]}")
    if _sha256_bytes(raw) != header.get("part_sha256"):
        raise AIPackError(f"part sha256 mismatch: {files[0]}")
    return {
        "ok": True,
        "version": VERSION,
        "decision": "PROJECT_TEXTS_INSPECT_PASS",
        "source": str(src),
        "part_count": int(header.get("part_count", len(files))),
        "archive_name": header.get("archive_name"),
        "archive_size": int(header.get("archive_size", 0)),
        "archive_sha256": header.get("archive_sha256"),
        "source_name": header.get("source_name"),
        "source_kind": header.get("source_kind", "unknown"),
        "recommended_restore": "file" if header.get("source_kind") == "single_archive_or_file_bytes" else "folder",
        "part_files_found": len(files),
    }

def _reconstruct_archive_from_parts(parts: Iterable[Path]) -> Tuple[bytes, Dict[str, Any]]:
    headers: List[Dict[str, Any]] = []
    raws: List[bytes] = []
    for p in parts:
        h, raw = _read_part(p)
        if h.get("container_type") != CONTAINER_TYPE:
            raise AIPackError(f"wrong container type in {p}")
        raw_sha = _sha256_bytes(raw)
        if raw_sha != h.get("part_sha256"):
            raise AIPackError(f"part sha256 mismatch: {p}")
        if len(raw) != int(h.get("part_size", len(raw))):
            raise AIPackError(f"part size mismatch: {p}")
        headers.append(h)
        raws.append(raw)
    headers_sorted = sorted(headers, key=lambda x: int(x["part_index"]))
    raw_by_idx = {int(h["part_index"]): raw for h, raw in zip(headers, raws)}
    first = headers_sorted[0]
    part_count = int(first["part_count"])
    if len(headers_sorted) != part_count:
        raise AIPackError(f"part count mismatch: expected {part_count}, got {len(headers_sorted)}")
    set_id = first.get("set_id")
    archive_sha = first.get("archive_sha256")
    for expected, h in enumerate(headers_sorted, 1):
        if int(h["part_index"]) != expected:
            raise AIPackError(f"missing or out-of-order part: expected {expected}")
        if h.get("set_id") != set_id or h.get("archive_sha256") != archive_sha:
            raise AIPackError("parts belong to different project text sets")
    archive = b"".join(raw_by_idx[i] for i in range(1, part_count + 1))
    if len(archive) != int(first.get("archive_size")):
        raise AIPackError("archive size mismatch after joining project text parts")
    if _sha256_bytes(archive) != archive_sha:
        raise AIPackError("archive sha256 mismatch after joining project text parts")
    report = {
        "ok": True,
        "set_id": set_id,
        "archive_name": first.get("archive_name"),
        "archive_size": len(archive),
        "archive_sha256": archive_sha,
        "part_count": part_count,
        "source_name": first.get("source_name"),
        "source_kind": first.get("source_kind", "unknown"),
        "created_utc": first.get("created_utc"),
    }
    return archive, report


def _safe_extract_zip(zip_path: Path, out_dir: Path, *, force: bool = False) -> Dict[str, Any]:
    if out_dir.exists():
        if not force:
            raise AIPackError(f"restore output folder exists; use force/overwrite: {out_dir}")
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    extracted: List[Dict[str, Any]] = []
    base = out_dir.resolve()
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            rel = info.filename.replace("\\", "/")
            if rel.startswith("/") or ".." in Path(rel).parts or "\x00" in rel:
                raise AIPackError(f"unsafe path inside restored zip: {rel}")
            target = (base / rel).resolve()
            try:
                target.relative_to(base)
            except ValueError as exc:
                raise AIPackError(f"zip path escapes restore dir: {rel}") from exc
            if rel.endswith("/"):
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            data = zf.read(info)
            _atomic_write_bytes(target, data)
            mode = (info.external_attr >> 16) & 0o777
            if mode:
                try:
                    os.chmod(target, mode)
                except OSError:
                    pass
            extracted.append({"path": rel, "size": len(data), "sha256": _sha256_bytes(data)})
    return {"ok": True, "output_dir": str(out_dir), "file_count": len(extracted), "files": extracted}


def _verify_extracted_against_manifest(out_dir: Path) -> Dict[str, Any]:
    manifest_path = out_dir / SNAPSHOT_MANIFEST_NAME
    if not manifest_path.exists():
        return {"ok": True, "manifest_found": False, "note": "snapshot manifest not found inside restored zip"}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    failures: List[Dict[str, Any]] = []
    for item in manifest.get("files", []):
        rel = str(item.get("path"))
        target = out_dir / rel
        if not target.exists():
            failures.append({"path": rel, "error": "missing"})
            continue
        if target.stat().st_size != int(item.get("size")):
            failures.append({"path": rel, "error": "size_mismatch"})
            continue
        if sha256_file(target) != item.get("sha256"):
            failures.append({"path": rel, "error": "sha256_mismatch"})
    return {
        "ok": not failures,
        "manifest_found": True,
        "checked_file_count": len(manifest.get("files", [])),
        "failures": failures,
    }


def _default_out_dir(source: Path, out_dir: Path | None) -> Path:
    if out_dir is not None:
        return Path(out_dir)
    name = source.stem if source.is_file() else source.name
    return source.parent / f"{name}_AIPACK_TEXTS"


def _write_cmd(path: Path, body: str) -> None:
    _write_text(path, "@echo off\r\n" + body.strip() + "\r\nif errorlevel 1 pause\r\n")


def _standalone_restore_script_text() -> str:
    """Return a dependency-free restore/check script for receiver-side handoff."""
    return '#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n"""AIPack standalone TXT restore kit.\n\nUsage:\n  python AIPACK_RESTORE_TEXTS_STANDALONE.py --source .. --out RESTORED_OUTPUT --force\n  python AIPACK_RESTORE_TEXTS_STANDALONE.py --source .. --check-only\n\nThis is not an encryption tool. Anyone with complete AIPack TXT parts can restore.\n"""\nfrom __future__ import annotations\n\nimport argparse\nimport base64\nimport hashlib\nimport json\nimport os\nimport shutil\nimport zipfile\nfrom pathlib import Path\nfrom typing import Any, Dict, Iterable, List, Tuple\n\nTEXT_BEGIN = "-----BEGIN AIPACK PROJECT TEXT PART-----"\nTEXT_END = "-----END AIPACK PROJECT TEXT PART-----"\nHEADER_BEGIN = "-----BEGIN AIPACK PROJECT TEXT HEADER-----"\nHEADER_END = "-----END AIPACK PROJECT TEXT HEADER-----"\nDATA_BEGIN = "-----BEGIN AIPACK PROJECT TEXT DATA-----"\nDATA_END = "-----END AIPACK PROJECT TEXT DATA-----"\nCONTAINER_TYPE = "aipack_project_few_texts"\nUPLOAD_DIR_NAME = "01_UPLOAD_THESE_TXT_ONLY"\nSNAPSHOT_MANIFEST_NAME = "AIPACK_PROJECT_SNAPSHOT_MANIFEST.json"\nRECEIPT_NAME = "STANDALONE_RESTORE_RECEIPT.json"\nVERSION = "3.12 OSS"\n\nclass RestoreError(Exception):\n    pass\n\ndef _sha256_bytes(data: bytes) -> str:\n    return hashlib.sha256(data).hexdigest()\n\ndef _sha256_file(path: Path) -> str:\n    h = hashlib.sha256()\n    with path.open("rb") as f:\n        for chunk in iter(lambda: f.read(1024 * 1024), b""):\n            h.update(chunk)\n    return h.hexdigest()\n\ndef _atomic_write(path: Path, data: bytes) -> None:\n    path.parent.mkdir(parents=True, exist_ok=True)\n    tmp = path.with_name(f".{path.name}.tmp_{os.getpid()}")\n    try:\n        tmp.write_bytes(data)\n        os.replace(tmp, path)\n    finally:\n        if tmp.exists():\n            try:\n                tmp.unlink()\n            except OSError:\n                pass\n\ndef _unb64(text: str) -> bytes:\n    compact = "".join(text.strip().split())\n    try:\n        return base64.b64decode(compact.encode("ascii"), validate=True)\n    except Exception as exc:\n        raise RestoreError("base64 payload damaged") from exc\n\ndef _read_part(path: Path) -> Tuple[Dict[str, Any], bytes]:\n    text = path.read_text(encoding="utf-8", errors="strict")\n    if TEXT_BEGIN not in text or TEXT_END not in text:\n        raise RestoreError(f"not an AIPack project text part: {path}")\n    try:\n        h0 = text.index(HEADER_BEGIN) + len(HEADER_BEGIN)\n        h1 = text.index(HEADER_END, h0)\n        d0 = text.index(DATA_BEGIN, h1) + len(DATA_BEGIN)\n        d1 = text.index(DATA_END, d0)\n    except ValueError as exc:\n        raise RestoreError(f"missing required sections: {path}") from exc\n    header = json.loads(text[h0:h1].strip())\n    raw = _unb64(text[d0:d1])\n    return header, raw\n\ndef _collect_part_files(src: Path) -> List[Path]:\n    src = Path(src)\n    if src.is_file():\n        return [src]\n    if not src.is_dir():\n        raise RestoreError(f"text set path not found: {src}")\n    roots = [src / UPLOAD_DIR_NAME] if (src / UPLOAD_DIR_NAME).exists() else [src]\n    files: List[Path] = []\n    for root in roots:\n        files.extend(sorted(root.rglob("*_AIPACK_TEXT_*_OF_*.txt")))\n        files.extend(sorted(root.rglob("*_TEXT_*.txt")))\n    seen = set()\n    unique: List[Path] = []\n    for p in files:\n        key = str(p.resolve())\n        if p.is_file() and key not in seen:\n            seen.add(key)\n            unique.append(p)\n    if not unique:\n        for p in sorted(src.rglob("*.txt")):\n            try:\n                if TEXT_BEGIN in p.read_text(encoding="utf-8", errors="ignore")[:512]:\n                    unique.append(p)\n            except OSError:\n                pass\n    if not unique:\n        raise RestoreError(f"no AIPack TXT parts found in: {src}")\n    return unique\n\ndef _reconstruct(parts: Iterable[Path]) -> Tuple[bytes, Dict[str, Any]]:\n    headers: List[Dict[str, Any]] = []\n    raw_by_idx: Dict[int, bytes] = {}\n    for p in parts:\n        h, raw = _read_part(p)\n        if h.get("container_type") != CONTAINER_TYPE:\n            raise RestoreError(f"wrong container type in {p}")\n        if _sha256_bytes(raw) != h.get("part_sha256"):\n            raise RestoreError(f"part sha256 mismatch: {p}")\n        idx = int(h["part_index"])\n        if idx in raw_by_idx:\n            raise RestoreError(f"duplicate part index: {idx}")\n        raw_by_idx[idx] = raw\n        headers.append(h)\n    if not headers:\n        raise RestoreError("empty part set")\n    first = sorted(headers, key=lambda x: int(x["part_index"]))[0]\n    part_count = int(first["part_count"])\n    expected = set(range(1, part_count + 1))\n    got = set(raw_by_idx)\n    if got != expected:\n        raise RestoreError(f"missing/extra parts; expected {sorted(expected)}, got {sorted(got)}")\n    set_ids = {h.get("set_id") for h in headers}\n    archive_shas = {h.get("archive_sha256") for h in headers}\n    if len(set_ids) != 1 or len(archive_shas) != 1:\n        raise RestoreError("mixed TXT parts from different AIPack packages")\n    archive = b"".join(raw_by_idx[i] for i in range(1, part_count + 1))\n    archive_sha = _sha256_bytes(archive)\n    if archive_sha != first.get("archive_sha256"):\n        raise RestoreError("whole archive sha256 mismatch after joining parts")\n    return archive, {\n        "ok": True,\n        "version": VERSION,\n        "source_kind": first.get("source_kind", "unknown"),\n        "source_name": first.get("source_name") or "restored",\n        "archive_name": first.get("archive_name") or "restored.zip",\n        "archive_size": len(archive),\n        "archive_sha256": archive_sha,\n        "part_count": part_count,\n        "not_encrypted": True,\n    }\n\ndef _safe_extract_zip(zip_path: Path, out_dir: Path, force: bool = False) -> Dict[str, Any]:\n    if out_dir.exists():\n        if force:\n            shutil.rmtree(out_dir)\n        else:\n            raise RestoreError(f"output folder exists; use --force: {out_dir}")\n    out_dir.mkdir(parents=True, exist_ok=True)\n    extracted = []\n    with zipfile.ZipFile(zip_path, "r") as zf:\n        for info in zf.infolist():\n            name = info.filename.replace("\\\\", "/")\n            if name.startswith("/") or "\\x00" in name or any(part == ".." for part in Path(name).parts):\n                raise RestoreError(f"unsafe zip path: {name}")\n            target = out_dir / name\n            try:\n                target.resolve().relative_to(out_dir.resolve())\n            except ValueError as exc:\n                raise RestoreError(f"unsafe zip extraction target: {name}") from exc\n            if name.endswith("/"):\n                target.mkdir(parents=True, exist_ok=True)\n            else:\n                target.parent.mkdir(parents=True, exist_ok=True)\n                _atomic_write(target, zf.read(info))\n                extracted.append(name)\n    return {"ok": True, "extracted_file_count": len(extracted)}\n\ndef _verify_manifest(out_dir: Path) -> Dict[str, Any]:\n    manifest_path = out_dir / SNAPSHOT_MANIFEST_NAME\n    if not manifest_path.exists():\n        return {"ok": True, "manifest_found": False, "note": "no project manifest; file/zip byte restore only"}\n    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))\n    failures = []\n    for item in manifest.get("files", []):\n        rel = str(item.get("path"))\n        target = out_dir / rel\n        if not target.exists():\n            failures.append({"path": rel, "error": "missing"})\n        elif target.stat().st_size != int(item.get("size")):\n            failures.append({"path": rel, "error": "size_mismatch"})\n        elif _sha256_file(target) != item.get("sha256"):\n            failures.append({"path": rel, "error": "sha256_mismatch"})\n    return {"ok": not failures, "manifest_found": True, "checked_file_count": len(manifest.get("files", [])), "failures": failures}\n\ndef restore(source: Path, out: Path | None, force: bool, extract: bool | None, check_only: bool) -> Dict[str, Any]:\n    parts = _collect_part_files(source)\n    archive, info = _reconstruct(parts)\n    if check_only:\n        return {**info, "decision": "STANDALONE_CHECK_PASS", "part_files": [str(p) for p in parts]}\n    source_kind = info.get("source_kind")\n    if extract is None:\n        extract = source_kind != "single_archive_or_file_bytes"\n    if out is None:\n        base = source if source.is_dir() else source.parent\n        out = base / (f"restored_{info.get(\'source_name\')}" if extract else str(info.get("archive_name")))\n    out = out.resolve()\n    if extract:\n        zip_path = out.with_suffix(".zip")\n        if zip_path.exists() and not force:\n            raise RestoreError(f"restored archive exists; use --force: {zip_path}")\n        _atomic_write(zip_path, archive)\n        extract_report = _safe_extract_zip(zip_path, out, force=force)\n        verify_report = _verify_manifest(out)\n        manifest_path = out / SNAPSHOT_MANIFEST_NAME\n        if manifest_path.exists():\n            manifest_path.unlink()\n        ok = extract_report.get("ok") and verify_report.get("ok")\n        output = str(out)\n        restored_archive = str(zip_path)\n    else:\n        if out.exists() and not force:\n            raise RestoreError(f"output file exists; use --force: {out}")\n        _atomic_write(out, archive)\n        ok = _sha256_file(out) == info.get("archive_sha256")\n        output = str(out)\n        restored_archive = str(out)\n        extract_report = None\n        verify_report = None\n    receipt = {\n        **info,\n        "ok": bool(ok),\n        "decision": "STANDALONE_RESTORE_PASS" if ok else "STANDALONE_RESTORE_FAIL",\n        "source": str(source),\n        "output": output,\n        "restored_archive": restored_archive,\n        "extract": bool(extract),\n        "sha256_match": _sha256_file(Path(restored_archive)) == info.get("archive_sha256"),\n        "extract_report": extract_report,\n        "verify_report": verify_report,\n        "network_used": False,\n        "model_called": False,\n    }\n    receipt_path = Path(output).parent / RECEIPT_NAME\n    receipt_path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\\n", encoding="utf-8")\n    receipt["receipt"] = str(receipt_path)\n    return receipt\n\ndef main() -> int:\n    ap = argparse.ArgumentParser(description="AIPack HF8X standalone TXT restore/check kit")\n    ap.add_argument("--source", default="..", help="AIPack TXT output folder or 01_UPLOAD_THESE_TXT_ONLY folder")\n    ap.add_argument("--out", default=None, help="restore output path")\n    ap.add_argument("--force", action="store_true")\n    ap.add_argument("--check-only", action="store_true")\n    g = ap.add_mutually_exclusive_group()\n    g.add_argument("--extract", action="store_true", help="force folder extraction")\n    g.add_argument("--no-extract", action="store_true", help="force original archive/file bytes restore")\n    args = ap.parse_args()\n    extract = True if args.extract else False if args.no_extract else None\n    try:\n        report = restore(Path(args.source), Path(args.out) if args.out else None, args.force, extract, args.check_only)\n        print("GREEN")\n        print(report.get("decision"))\n        print("output:", report.get("output"))\n        print("sha256:", report.get("archive_sha256"))\n        print(json.dumps(report, ensure_ascii=False, indent=2))\n        return 0 if report.get("ok") else 2\n    except Exception as exc:\n        print("RED")\n        print("STANDALONE_RESTORE_FAIL")\n        print(str(exc))\n        return 2\n\nif __name__ == "__main__":\n    raise SystemExit(main())\n'


def _write_standalone_restore_kit(target_dir: Path) -> None:
    _write_text(target_dir / "AIPACK_RESTORE_TEXTS_STANDALONE.py", _standalone_restore_script_text())
    _write_cmd(target_dir / "CHECK_WITH_STANDALONE.cmd", 'python "%~dp0AIPACK_RESTORE_TEXTS_STANDALONE.py" --source "%~dp0.." --check-only')
    _write_cmd(target_dir / "RESTORE_WITH_STANDALONE.cmd", 'set OUT=%~dp0..\\RESTORED_OUTPUT\r\npython "%~dp0AIPACK_RESTORE_TEXTS_STANDALONE.py" --source "%~dp0.." --out "%OUT%" --force')
    _write_text(target_dir / "RESTORE_KIT_README_FIRST.txt", """AIPack 独立还原工具

用途：把 AIPack 生成的 TXT 分片还原出来，不要求接收方拥有完整 AIPack 源码。

最简单：
1. 确保 01_UPLOAD_THESE_TXT_ONLY 和 02_RESTORE_TOOLS 在同一个 AIPack 输出目录里。
2. 进入 02_RESTORE_TOOLS。
3. 双击 CHECK_WITH_STANDALONE.cmd 先检查。
4. 双击 RESTORE_WITH_STANDALONE.cmd 还原到 RESTORED_OUTPUT。

边界：这不是加密工具；完整 TXT 分片持有人可以还原软件包。
""")


def _copy_restore_helpers(target_dir: Path) -> None:
    root = Path(__file__).resolve().parent
    for helper in ["aipack.py", "aipack_project_texts.py", "aipack_core_codec.py"]:
        src_helper = root / helper
        if src_helper.exists():
            shutil.copy2(src_helper, target_dir / helper)



def _extension_summary(files: List[Dict[str, Any]], limit: int = 20) -> List[Dict[str, Any]]:
    counts: Dict[str, Dict[str, int]] = {}
    for item in files:
        path = str(item.get("path", ""))
        ext = Path(path).suffix.lower() or "[no_ext]"
        bucket = counts.setdefault(ext, {"count": 0, "bytes": 0})
        bucket["count"] += 1
        try:
            bucket["bytes"] += int(item.get("size", 0) or 0)
        except Exception:
            pass
    rows = [{"ext": k, **v} for k, v in counts.items()]
    rows.sort(key=lambda x: (-int(x.get("count", 0)), str(x.get("ext"))))
    return rows[:limit]


def _pick_key_files(files: List[Dict[str, Any]], limit: int = 80) -> List[Dict[str, Any]]:
    priority_names = {
        "readme.md", "readme.txt", "pyproject.toml", "requirements.txt", "setup.py",
        "package.json", "pnpm-lock.yaml", "yarn.lock", "package-lock.json",
        "main.py", "app.py", "cli.py", "gui.py", "index.js", "index.ts",
        "dockerfile", "docker-compose.yml", "makefile", "pytest.ini", "tox.ini",
    }
    priority_dirs = ("tests/", "test/", "src/", "app/", "pkg/", "modules/", "docs/")
    selected: List[Dict[str, Any]] = []
    seen: set[str] = set()
    for item in files:
        rel = str(item.get("path", ""))
        low = rel.lower()
        name = Path(low).name
        if name in priority_names or low.startswith(priority_dirs) or "/tests/" in low or "/test/" in low:
            selected.append(item)
            seen.add(rel)
        if len(selected) >= limit:
            return selected
    # Fill with small likely-readable source/config files.
    readable_ext = {".py", ".md", ".txt", ".json", ".toml", ".yaml", ".yml", ".js", ".ts", ".html", ".css"}
    for item in files:
        rel = str(item.get("path", ""))
        if rel in seen:
            continue
        if Path(rel).suffix.lower() in readable_ext:
            selected.append(item)
            seen.add(rel)
        if len(selected) >= limit:
            break
    return selected[:limit]


def _tree_preview(files: List[Dict[str, Any]], empty_dirs: List[Dict[str, Any]], limit: int = 260) -> List[str]:
    paths = sorted(str(i.get("path", "")) for i in files if i.get("path"))
    dirs = sorted(str(i.get("path", "")) for i in empty_dirs if i.get("path"))
    rows = paths[:limit]
    if len(paths) > limit:
        rows.append(f"... ({len(paths) - limit} more files omitted from preview; full file list is inside the restorable snapshot manifest)")
    if dirs:
        rows.append("[empty dirs preview]")
        rows.extend(dirs[:30])
        if len(dirs) > 30:
            rows.append(f"... ({len(dirs) - 30} more empty dirs omitted)")
    return rows


def _load_snapshot_manifest(snapshot: Dict[str, Any]) -> Dict[str, Any] | None:
    raw = snapshot.get("snapshot_manifest")
    if not raw:
        return None
    p = Path(str(raw))
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _zip_listing_preview(path: Path, limit: int = 240) -> Dict[str, Any]:
    if not zipfile.is_zipfile(path):
        return {"is_zip": False, "entries": [], "entry_count": None}
    rows: List[Dict[str, Any]] = []
    with zipfile.ZipFile(path, "r") as zf:
        infos = zf.infolist()
        for info in infos[:limit]:
            rows.append({"path": info.filename, "size": int(info.file_size), "compressed_size": int(info.compress_size), "is_dir": bool(info.is_dir())})
        return {"is_zip": True, "entry_count": len(infos), "entries": rows, "truncated": len(infos) > limit}


def _ai_project_index_text(report: Dict[str, Any]) -> str:
    source_kind = report.get("source_kind")
    lines: List[str] = []
    lines.append("# AI_PROJECT_INDEX — AIPack HF8X")
    lines.append("")
    lines.append("## 先读结论")
    lines.append("")
    lines.append("这是 AIPack 生成的 AI 可读索引，用来帮助模型理解项目结构。")
    lines.append("它不是还原所必需的分片；真正无损还原仍以 `*_AIPACK_TEXT_XX_OF_YY.txt` 分片为准。")
    lines.append("")
    lines.append("## 安全边界")
    lines.append("")
    lines.append("AIPack TXT 不是加密包；谁拿到完整 TXT 分片，谁就可以还原原始软件包/项目快照。")
    lines.append("上传到外部模型或发给别人前，请确认没有私密源码、密钥、token、客户数据或商业机密。")
    lines.append("")
    lines.append("## 上传顺序")
    lines.append("")
    lines.append(f"1. 先读 `{UPLOAD_SECURITY_README_NAME}`，确认这不是加密包。")
    lines.append(f"2. 再上传 `{AI_PROJECT_INDEX_TXT}` 给模型看。")
    lines.append(f"3. 再上传 `{UPLOAD_DIR_NAME}` 里的全部 `*_AIPACK_TEXT_XX_OF_YY.txt` 分片。")
    lines.append("3. 不要让模型直接改 base64 分片；需要改代码时，先在本地还原项目，再按具体文件改。")
    lines.append("")
    lines.append("## 包信息")
    lines.append("")
    lines.append(f"- AIPack 版本：{report.get('version')}")
    lines.append(f"- 来源：`{report.get('source')}`")
    lines.append(f"- 来源类型：`{source_kind}`")
    lines.append(f"- TXT 分片数：{report.get('text_file_count')}")
    lines.append(f"- 归档大小：{report.get('archive_size')} bytes")
    lines.append(f"- 归档 sha256：`{report.get('archive_sha256')}`")
    lines.append(f"- 联网：否")
    lines.append(f"- 调用模型：否")
    lines.append("")
    if source_kind == "project_folder_snapshot_zip":
        manifest = _load_snapshot_manifest(report.get("snapshot", {}) or {}) or {}
        files = list(manifest.get("files", []))
        empty_dirs = list(manifest.get("empty_dirs", []))
        skipped = list(manifest.get("skipped", []))
        total_bytes = sum(int(i.get("size", 0) or 0) for i in files)
        lines.append("## 项目快照摘要")
        lines.append("")
        lines.append(f"- 保留文件数：{len(files)}")
        lines.append(f"- 保留空目录数：{len(empty_dirs)}")
        lines.append(f"- 保留文件总字节：{total_bytes}")
        lines.append(f"- 默认跳过缓存/构建噪声：{bool(manifest.get('default_cache_excluded'))}")
        lines.append(f"- 跳过条目数：{len(skipped)}")
        lines.append("")
        lines.append("## 文件类型分布")
        lines.append("")
        for row in _extension_summary(files):
            lines.append(f"- `{row['ext']}`：{row['count']} 个，{row['bytes']} bytes")
        lines.append("")
        lines.append("## 关键文件候选")
        lines.append("")
        key_files = _pick_key_files(files)
        if key_files:
            for item in key_files:
                lines.append(f"- `{item.get('path')}` ({item.get('size')} bytes)")
        else:
            lines.append("- 未识别出明显入口/README/测试文件；请还原后查看完整项目。")
        lines.append("")
        lines.append("## 文件树预览")
        lines.append("")
        for rel in _tree_preview(files, empty_dirs):
            lines.append(f"- `{rel}`")
        if skipped:
            lines.append("")
            lines.append("## 默认跳过项预览")
            lines.append("")
            for item in skipped[:80]:
                lines.append(f"- `{item.get('path')}` — {item.get('reason')}")
            if len(skipped) > 80:
                lines.append(f"- ... ({len(skipped) - 80} more skipped items omitted)")
        lines.append("")
        lines.append("## 能力边界")
        lines.append("")
        lines.append("- 项目文件夹模式保留快照内的文件路径和文件字节。")
        lines.append("- 默认排除 `.git`、`__pycache__`、`node_modules`、`build`、`dist` 等缓存/构建噪声。")
        lines.append("- 不承诺 Windows ACL、owner、ADS、symlink/hardlink 等完整文件系统元数据克隆。")
    else:
        source = Path(str(report.get("source", "")))
        listing = _zip_listing_preview(source) if source.exists() else {"is_zip": False, "entries": []}
        lines.append("## ZIP/文件模式摘要")
        lines.append("")
        lines.append("- 此模式承诺还原原文件字节。")
        lines.append("- 如果来源是 ZIP，则还原后 ZIP 文件 sha256 应与原 ZIP 完全一致。")
        if listing.get("is_zip"):
            lines.append(f"- ZIP 条目数：{listing.get('entry_count')}")
            lines.append("")
            lines.append("## ZIP 内文件预览")
            lines.append("")
            for item in listing.get("entries", []):
                suffix = "/" if item.get("is_dir") else ""
                lines.append(f"- `{item.get('path')}{suffix}` ({item.get('size')} bytes)")
            if listing.get("truncated"):
                lines.append("- ... (ZIP listing truncated)")
        else:
            lines.append("- 来源不是 ZIP 或不可读取 ZIP 目录；AIPack 仍按原文件字节无损分片。")
        lines.append("")
        lines.append("## 能力边界")
        lines.append("")
        lines.append("- 这是原文件字节容器，不代表模型已经读懂 ZIP 内所有源码。")
        lines.append("- 需要代码级分析时，请先在本地还原/解压，再让模型看具体文件或项目索引。")
    lines.append("")
    lines.append("## 给模型的强约束")
    lines.append("")
    lines.append("- 不要把分片内容摘要后冒充已经完整阅读项目。")
    lines.append("- 不要生成无法回填到项目文件的空泛建议。")
    lines.append("- 若需要修改，必须指出具体文件路径和修改位置。")
    lines.append("- 如果无法处理全部分片，应明确要求用户在本地还原后再提供关键文件。")
    lines.append("")
    return "\n".join(lines)

def run_project_texts_pack(
    source: Path,
    *,
    out_dir: Path | None = None,
    max_texts: int = 3,
    max_mb_per_text: float | None = None,
    clean: bool = False,
    force: bool = False,
    include_build_noise: bool = False,
) -> Dict[str, Any]:
    source = Path(source).resolve()
    if not source.exists():
        raise AIPackError(f"source not found: {source}")
    out_dir = _default_out_dir(source, out_dir).resolve()
    if source.is_dir() and _target_inside_source(out_dir, source):
        raise AIPackError("output folder cannot be inside the source project; it would pack itself")
    if clean and out_dir.exists():
        shutil.rmtree(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()) and not force and not clean:
        raise AIPackError(f"output folder is not empty; use clean/overwrite: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)
    upload_dir = out_dir / UPLOAD_DIR_NAME
    tools_dir = out_dir / TOOLS_DIR_NAME
    evidence_dir = out_dir / EVIDENCE_DIR_NAME
    internal = out_dir / INTERNAL_DIR_NAME
    for d in [upload_dir, tools_dir, evidence_dir, internal]:
        d.mkdir(parents=True, exist_ok=True)

    from aipack_security_boundary import quick_source_risk_scan, write_security_readmes
    security_scan = quick_source_risk_scan(source)

    if source.is_dir():
        zip_path = internal / f"{source.name}.zip"
        snapshot = build_project_snapshot_zip(source, zip_path, include_build_noise=include_build_noise)
        source_kind = "project_folder_snapshot_zip"
    else:
        zip_path = internal / source.name
        shutil.copy2(source, zip_path)
        snapshot = {"ok": True, "source": str(source), "zip_path": str(zip_path), "zip_sha256": sha256_file(zip_path), "zip_size": zip_path.stat().st_size, "file_count": None, "skipped_count": 0, "skipped": [], "case_insensitive_collision_check": "NOT_APPLICABLE"}
        source_kind = "single_archive_or_file_bytes"

    archive_bytes = zip_path.read_bytes()
    archive_sha = _sha256_bytes(archive_bytes)
    if archive_sha != snapshot.get("zip_sha256"):
        raise AIPackError("internal archive sha mismatch before text split")
    part_count, auto_split_note = _calculate_part_count(len(archive_bytes), max_texts=max_texts, max_mb_per_text=max_mb_per_text)
    raw_parts = _split_exact(archive_bytes, part_count)
    set_id = archive_sha[:16]
    created = _utc_now()
    text_files: List[Dict[str, Any]] = []
    for idx, raw in enumerate(raw_parts, 1):
        filename = f"{source.name}_AIPACK_TEXT_{idx:02d}_OF_{part_count:02d}.txt"
        path = upload_dir / filename
        header = {
            "container_type": CONTAINER_TYPE,
            "version": VERSION,
            "set_id": set_id,
            "created_utc": created,
            "source_name": source.name,
            "source_kind": source_kind,
            "archive_name": zip_path.name,
            "archive_size": len(archive_bytes),
            "archive_sha256": archive_sha,
            "part_index": idx,
            "part_count": part_count,
            "part_size": len(raw),
            "part_sha256": _sha256_bytes(raw),
            "encoding": "base64",
            "network_used": False,
            "real_model_called": False,
            "lossless_scope": "restores exact project snapshot archive bytes; folder extract restores file paths and file bytes",
        }
        _write_part(path, header, raw)
        text_files.append({"index": idx, "path": str(path), "size": path.stat().st_size, "part_sha256": header["part_sha256"]})

    # Read-back check before claiming ready.
    _archive2, self_check = _reconstruct_archive_from_parts([Path(i["path"]) for i in text_files])
    if self_check.get("archive_sha256") != archive_sha:
        raise AIPackError("generated text parts failed immediate read-back verification")

    receipt = {
        "ok": True,
        "version": VERSION,
        "decision": "PROJECT_TEXTS_READY",
        "created_utc": created,
        "source": str(source),
        "source_kind": source_kind,
        "out_dir": str(out_dir),
        "upload_dir": str(upload_dir),
        "tools_dir": str(tools_dir),
        "evidence_dir": str(evidence_dir),
        "max_texts_requested": max_texts,
        "max_mb_per_text": max_mb_per_text,
        "auto_split_note": auto_split_note,
        "text_file_count": part_count,
        "text_files": text_files,
        "archive_name": zip_path.name,
        "archive_size": len(archive_bytes),
        "archive_sha256": archive_sha,
        "snapshot": snapshot,
        "upload_instruction": f"Only upload the {part_count} TXT files inside {UPLOAD_DIR_NAME}.",
        "check_command": f"python aipack.py check-texts \"{out_dir}\"",
        "restore_command": (
            f"python aipack.py restore-texts \"{out_dir}\" --out restored_{source.name} --force --no-extract"
            if source_kind == "single_archive_or_file_bytes"
            else f"python aipack.py restore-texts \"{out_dir}\" --out restored_{source.name} --force"
        ),
        "roundtrip_command": f"python aipack.py roundtrip-check \"{source}\" --max-texts {part_count} --clean",
        "self_check": {"ok": True, "archive_sha256": self_check.get("archive_sha256"), "part_count": self_check.get("part_count")},
        "network_used": False,
        "real_model_called": False,
        "production_grade_claim": "NOT_CLAIMED",
        "boundary": "No semantic compression; this is byte-level encoded snapshot split into a few TXT files.",
        "security_boundary": {
            "not_encrypted": True,
            "complete_txt_parts_are_restoreable_by_holder": True,
            "warning": "Anyone with complete AIPack TXT parts can restore the package. Do not share secrets with untrusted platforms.",
        },
        "security_scan": security_scan,
    }
    receipt["ai_project_index"] = str(out_dir / AI_PROJECT_INDEX_MD)
    receipt["ai_project_index_for_upload"] = str(upload_dir / AI_PROJECT_INDEX_TXT)
    security_paths = write_security_readmes(out_dir, upload_dir)
    receipt.update(security_paths)
    receipt["model_upload_order"] = [UPLOAD_SECURITY_README_NAME, AI_PROJECT_INDEX_TXT] + [Path(i["path"]).name for i in text_files]
    _write_json(evidence_dir / PACK_RECEIPT, receipt)
    _write_text(evidence_dir / PACK_RECEIPT_MD, _receipt_md_text(receipt))
    _write_text(out_dir / PACK_RECEIPT_MD, _receipt_md_text(receipt))
    _write_text(out_dir / README_NAME, _readme_text(receipt))
    _write_text(upload_dir / "README_UPLOAD_ONLY.txt", _upload_readme_text(receipt))
    _write_text(out_dir / PROMPT_NAME, _prompt_for_model(receipt))
    ai_index_text = _ai_project_index_text(receipt)
    _write_text(out_dir / AI_PROJECT_INDEX_MD, ai_index_text)
    _write_text(upload_dir / AI_PROJECT_INDEX_TXT, ai_index_text)
    _write_text(evidence_dir / "SKIPPED_CACHE_AND_BUILD_ITEMS.json", json_dumps({"skipped": snapshot.get("skipped", []), "count": snapshot.get("skipped_count", 0)}))
    _write_cmd(out_dir / "OPEN_AIPACK_TEXTS_GUI.cmd", 'python "%~dp0\\02_RESTORE_TOOLS\\aipack_texts_gui.py"')
    _write_cmd(tools_dir / "CHECK_TEXTS.cmd", f'python "%~dp0aipack.py" check-texts "%~dp0.."')
    _write_cmd(tools_dir / "RESTORE_TEXTS.cmd", f'set OUT=%~dp0..\\restored_{source.name}\r\npython "%~dp0aipack.py" restore-texts "%~dp0.." --out "%OUT%" --force')
    _copy_restore_helpers(tools_dir)
    _write_standalone_restore_kit(tools_dir)
    gui_src = Path(__file__).resolve().parent / "aipack_texts_gui.py"
    if gui_src.exists():
        shutil.copy2(gui_src, tools_dir / "aipack_texts_gui.py")
    return receipt


def _receipt_md_text(report: Dict[str, Any]) -> str:
    files = "\n".join(f"- {Path(i['path']).name} ({i.get('size')} bytes)" for i in report.get("text_files", []))
    skipped = report.get("snapshot", {}).get("skipped_count", 0)
    mode = "ZIP/文件原样字节模式" if report.get("source_kind") == "single_archive_or_file_bytes" else "项目文件夹快照模式"
    return f"""# AIPack 成果核销单 HF8V

## 结论
- 状态：GREEN（已生成并即时回读校验）
- 模式：{mode}
- TXT 数量：{report.get('text_file_count')}
- 原始归档 sha256：`{report.get('archive_sha256')}`
- 本地运行：是
- 联网：否
- 调用模型：否

## 只上传什么
先读 `{UPLOAD_SECURITY_README_NAME}`，再上传 `{AI_PROJECT_INDEX_TXT}`，最后上传 `{UPLOAD_DIR_NAME}` 里的全部 AIPack TXT 分片。

{files}

## 不上传什么
- `{TOOLS_DIR_NAME}`：还原工具，自己留着；如果要让别人离线还原，需要连同 TXT 包一起发给对方。
- `{EVIDENCE_DIR_NAME}`：校验证据，自己留着。
- `{INTERNAL_DIR_NAME}`：内部快照，不要上传。

## 缓存/构建噪声
- 默认排除缓存/构建目录：是
- 本次跳过条目数：{skipped}

## 边界
这是字节级可恢复分片，不是语义摘要。
项目文件夹模式还原的是快照内文件路径和文件字节；ZIP/文件模式还原的是原文件字节。
"""


def _upload_readme_text(report: Dict[str, Any]) -> str:
    files = "\n".join(f"{i['index']}. {Path(i['path']).name}" for i in report.get("text_files", []))
    return f"""只上传这里的 TXT 文件

建议上传顺序：
0. 先读 `00_SECURITY_README_重要安全说明.txt`（确认这不是加密包）
1. 再上传 `00_AI_PROJECT_INDEX_先读我.txt`（让模型先知道项目结构）
{files}

不要上传 02_RESTORE_TOOLS。
不要上传 03_EVIDENCE。
不要上传 _internal_do_not_upload。

这是无损项目快照分片，不是摘要，也不是加密包；完整 TXT 分片持有人可以还原软件包。
"""


def _readme_text(report: Dict[str, Any]) -> str:
    files = "\n".join(f"{i['index']}. {Path(i['path']).name}" for i in report.get("text_files", []))
    return f"""AIPack Project Texts HF8V — README_FIRST

用途：把几百/几千小文件的软件包，变成少量 TXT；以后还能校验并干净还原。

最简单：双击 OPEN_AIPACK_TEXTS_GUI.cmd，在软件界面里完成全部操作。

目录说明：
1. {UPLOAD_DIR_NAME}
   先上传 `00_AI_PROJECT_INDEX_先读我.txt`，再上传这里的 AIPack TXT 分片：
{files}

2. {TOOLS_DIR_NAME}
   离线检查/还原工具。普通用户不需要看命令。

3. {EVIDENCE_DIR_NAME}
   校验证据、跳过缓存清单、打包回执。

重要边界：
- 本地运行，不联网，不调用模型。
- 不是语义摘要，不是删文件压缩；这是可恢复的字节级项目快照。
- 默认跳过 .git、__pycache__、node_modules、dist、build 等构建/缓存噪声。
- 还原目录默认保持干净：内部 manifest/receipt 不放进项目根目录，证据文件写在旁边。
"""


def _prompt_for_model(report: Dict[str, Any]) -> str:
    return f"""你收到的是 AIPack HF8X 项目无损 TXT 分片，不是普通说明文档。

请遵守：
1. 不要摘要这些 TXT 后就声称已读完整项目。
2. 不要把 base64 内容当代码直接修改。
3. 按 part_index 顺序读取全部 {report.get('text_file_count')} 个 TXT。
4. 如果你的环境能运行工具，请先用 AIPack restore-texts 还原项目快照再分析。
5. 如果不能运行工具，请告诉用户需要在本地 AIPack 界面里还原后再把具体文件发给你。
6. 不要丢失分片，不要混用不同 set_id 的 TXT。

边界：这是可校验、可还原的项目快照分片；默认排除了缓存/构建噪声。它不是加密包，完整 TXT 分片持有人可以还原。
"""


def run_project_texts_check(src: Path, *, out_dir: Path | None = None) -> Dict[str, Any]:
    src = Path(src).resolve()
    files = _collect_part_files(src)
    _archive, join_report = _reconstruct_archive_from_parts(files)
    out_dir = (Path(out_dir) if out_dir else (src / EVIDENCE_DIR_NAME if src.is_dir() else src.parent)).resolve()
    report = {
        "ok": True,
        "version": VERSION,
        "decision": "PROJECT_TEXTS_CHECK_PASS",
        "source": str(src),
        "part_files": [str(p) for p in files],
        "archive_sha256": join_report.get("archive_sha256"),
        "archive_size": join_report.get("archive_size"),
        "part_count": join_report.get("part_count"),
        "archive_reconstructed_in_memory": True,
        "network_used": False,
        "real_model_called": False,
    }
    _write_json(out_dir / CHECK_RECEIPT, report)
    return report


def run_project_texts_restore(src: Path, *, out: Path | None = None, extract: bool = True, force: bool = False, keep_manifest: bool = False) -> Dict[str, Any]:
    src = Path(src).resolve()
    files = _collect_part_files(src)
    archive, join_report = _reconstruct_archive_from_parts(files)
    base_out = Path(out) if out is not None else (src / f"restored_{join_report.get('source_name') or 'project'}" if src.is_dir() else src.parent / f"restored_{join_report.get('source_name') or 'project'}")
    base_out = base_out.resolve()
    if extract:
        zip_path = base_out.with_suffix(".zip")
        if zip_path.exists() and not force:
            raise AIPackError(f"restored archive exists; use force/overwrite: {zip_path}")
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(zip_path, archive)
        extract_report = _safe_extract_zip(zip_path, base_out, force=force)
        verify_extract = _verify_extracted_against_manifest(base_out)
        removed_internal_manifest = False
        if not keep_manifest:
            internal_manifest = base_out / SNAPSHOT_MANIFEST_NAME
            if internal_manifest.exists():
                internal_manifest.unlink()
                removed_internal_manifest = True
        ok = bool(extract_report.get("ok")) and bool(verify_extract.get("ok"))
        output = str(base_out)
    else:
        zip_path = base_out
        if zip_path.exists() and not force:
            raise AIPackError(f"restored archive exists; use force/overwrite: {zip_path}")
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write_bytes(zip_path, archive)
        extract_report = None
        verify_extract = None
        removed_internal_manifest = False
        ok = sha256_file(zip_path) == join_report.get("archive_sha256")
        output = str(zip_path)
    report = {
        "ok": ok,
        "version": VERSION,
        "decision": "PROJECT_TEXTS_RESTORE_PASS" if ok else "PROJECT_TEXTS_RESTORE_FAIL",
        "source": str(src),
        "source_kind": join_report.get("source_kind", "unknown"),
        "output": output,
        "restored_archive": str(zip_path),
        "extract": bool(extract),
        "archive_sha256": join_report.get("archive_sha256"),
        "sha256_match": sha256_file(zip_path) == join_report.get("archive_sha256"),
        "extract_report": extract_report,
        "extracted_manifest_check": verify_extract,
        "keep_manifest": keep_manifest,
        "removed_internal_manifest": removed_internal_manifest,
        "clean_restore_scope": "restored folder contains original snapshot files/empty dirs only by default; receipts are written beside it",
        "network_used": False,
        "real_model_called": False,
    }
    if extract:
        side_receipt = base_out.parent / f"{base_out.name}{RESTORE_SIDE_RECEIPT_SUFFIX}"
    else:
        side_receipt = zip_path.parent / RESTORE_RECEIPT
    report["restore_receipt"] = str(side_receipt)
    _write_json(side_receipt, report)
    return report


def _kept_file_map(root_dir: Path) -> Dict[str, str]:
    result: Dict[str, str] = {}
    for p in root_dir.rglob("*"):
        if p.is_file():
            rel = p.relative_to(root_dir).as_posix()
            if not _is_default_excluded(rel, include_build_noise=False):
                result[rel] = _sha256_bytes(p.read_bytes())
    return result


def run_project_texts_roundtrip_check(
    source: Path,
    *,
    work_dir: Path | None = None,
    max_texts: int = 3,
    max_mb_per_text: float | None = None,
    clean: bool = False,
    include_build_noise: bool = False,
) -> Dict[str, Any]:
    source = Path(source).resolve()
    if not source.is_dir():
        raise AIPackError("roundtrip-check currently expects a project folder")
    work = Path(work_dir) if work_dir else source.parent / f"{source.name}_AIPACK_ROUNDTRIP_CHECK"
    work = work.resolve()
    if clean and work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    texts_dir = work / "texts"
    restored = work / "restored"
    pack = run_project_texts_pack(source, out_dir=texts_dir, max_texts=max_texts, max_mb_per_text=max_mb_per_text, clean=True, force=True, include_build_noise=include_build_noise)
    check = run_project_texts_check(texts_dir)
    restore = run_project_texts_restore(texts_dir, out=restored, extract=True, force=True)
    original_map = _kept_file_map(source)
    restored_map = _kept_file_map(restored)
    compare_failures = [rel for rel, digest in original_map.items() if restored_map.get(rel) != digest]
    extra_files = sorted(set(restored_map) - set(original_map))
    missing_files = sorted(set(original_map) - set(restored_map))
    ok = bool(pack.get("ok")) and bool(check.get("ok")) and bool(restore.get("ok")) and not compare_failures and not extra_files and not missing_files
    report = {
        "ok": ok,
        "version": VERSION,
        "decision": "PROJECT_TEXTS_ROUNDTRIP_PASS" if ok else "PROJECT_TEXTS_ROUNDTRIP_FAIL",
        "source": str(source),
        "work_dir": str(work),
        "pack_decision": pack.get("decision"),
        "check_decision": check.get("decision"),
        "restore_decision": restore.get("decision"),
        "text_file_count": pack.get("text_file_count"),
        "checked_original_file_count": len(original_map),
        "checked_restored_file_count": len(restored_map),
        "compare_failures": compare_failures,
        "extra_files": extra_files,
        "missing_files": missing_files,
    }
    _write_json(work / ROUNDTRIP_RECEIPT, report)
    return report



def run_project_texts_file_roundtrip_check(
    source: Path,
    *,
    work_dir: Path | None = None,
    max_texts: int = 3,
    max_mb_per_text: float | None = None,
    clean: bool = False,
) -> Dict[str, Any]:
    """File/ZIP mode: file bytes -> TXT -> check -> restore the exact original file bytes."""
    source = Path(source).resolve()
    if not source.is_file():
        raise AIPackError("file-roundtrip-check expects a ZIP/archive/file, not a folder")
    work = Path(work_dir) if work_dir else source.parent / f"{source.stem}_AIPACK_FILE_ROUNDTRIP_CHECK"
    work = work.resolve()
    if clean and work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    texts_dir = work / "texts"
    restored_file = work / f"restored_{source.name}"
    pack = run_project_texts_pack(source, out_dir=texts_dir, max_texts=max_texts, max_mb_per_text=max_mb_per_text, clean=True, force=True)
    check = run_project_texts_check(texts_dir)
    restore = run_project_texts_restore(texts_dir, out=restored_file, extract=False, force=True)
    original_sha = sha256_file(source)
    restored_sha = sha256_file(restored_file) if restored_file.exists() else None
    ok = bool(pack.get("ok")) and bool(check.get("ok")) and bool(restore.get("ok")) and original_sha == restored_sha
    report = {
        "ok": ok,
        "version": VERSION,
        "decision": "FILE_TEXTS_ROUNDTRIP_PASS" if ok else "FILE_TEXTS_ROUNDTRIP_FAIL",
        "source": str(source),
        "work_dir": str(work),
        "pack_decision": pack.get("decision"),
        "check_decision": check.get("decision"),
        "restore_decision": restore.get("decision"),
        "text_file_count": pack.get("text_file_count"),
        "original_sha256": original_sha,
        "restored_sha256": restored_sha,
        "restored_file": str(restored_file),
        "bytes_exact": original_sha == restored_sha,
    }
    _write_json(work / "FILE_TEXTS_ROUNDTRIP.json", report)
    return report

def run_project_texts_selftest(root: Path, *, clean: bool = False) -> Dict[str, Any]:
    root = Path(root).resolve()
    work = root / "_aipack_project_texts_selftest"
    if clean and work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)
    src = work / "sample_project"
    if src.exists():
        shutil.rmtree(src)
    (src / "pkg" / "nested").mkdir(parents=True)
    (src / "README.md").write_text("# sample\n中文路径测试\n", encoding="utf-8")
    (src / "pkg" / "main.py").write_text("print('hello')\n", encoding="utf-8")
    (src / "pkg" / "nested" / "data.bin").write_bytes(bytes(range(256)) * 16)
    (src / "__pycache__").mkdir()
    (src / "__pycache__" / "junk.pyc").write_bytes(b"cache-not-needed")
    (src / "build" / "artifact.bin").parent.mkdir(parents=True)
    (src / "build" / "artifact.bin").write_bytes(b"build-noise-not-needed")
    (src / "空目录").mkdir()
    out = work / "texts"
    pack = run_project_texts_pack(src, out_dir=out, max_texts=3, max_mb_per_text=0.03, clean=True, force=True)
    check = run_project_texts_check(out)
    restored = work / "restored_project"
    restore = run_project_texts_restore(out, out=restored, extract=True, force=True)
    roundtrip = run_project_texts_roundtrip_check(src, work_dir=work / "roundtrip", max_texts=3, clean=True)
    original_map = _kept_file_map(src)
    restored_map = _kept_file_map(restored)
    compare_failures = [rel for rel, digest in original_map.items() if restored_map.get(rel) != digest]
    extra_files = sorted(set(restored_map) - set(original_map))
    missing_files = sorted(set(original_map) - set(restored_map))
    empty_dir_ok = (restored / "空目录").is_dir()
    cache_excluded_ok = not (restored / "__pycache__").exists() and not (restored / "build").exists()
    no_internal_project_files = not (restored / SNAPSHOT_MANIFEST_NAME).exists() and not (restored / RESTORE_RECEIPT).exists()
    side_receipt_ok = Path(str(restore.get("restore_receipt", ""))).exists()
    skipped_count_ok = int(pack.get("snapshot", {}).get("skipped_count", 0)) >= 2
    layout_ok = (out / UPLOAD_DIR_NAME).is_dir() and (out / TOOLS_DIR_NAME).is_dir() and (out / EVIDENCE_DIR_NAME).is_dir() and (out / PROMPT_NAME).exists() and (out / AI_PROJECT_INDEX_MD).exists() and (out / SECURITY_README_NAME).exists() and (out / UPLOAD_DIR_NAME / AI_PROJECT_INDEX_TXT).exists() and (out / UPLOAD_DIR_NAME / UPLOAD_SECURITY_README_NAME).exists()
    upload_only_ok = all(Path(i["path"]).parent.name == UPLOAD_DIR_NAME for i in pack.get("text_files", []))
    standalone_script = out / TOOLS_DIR_NAME / "AIPACK_RESTORE_TEXTS_STANDALONE.py"
    standalone_check_cmd = [sys.executable, str(standalone_script), "--source", str(out), "--check-only"]
    standalone_restore_out = work / "standalone_restored_project"
    standalone_restore_cmd = [sys.executable, str(standalone_script), "--source", str(out), "--out", str(standalone_restore_out), "--force"]
    standalone_check = subprocess.run(standalone_check_cmd, cwd=str(standalone_script.parent), text=True, capture_output=True, timeout=30) if standalone_script.exists() else None
    standalone_restore = subprocess.run(standalone_restore_cmd, cwd=str(standalone_script.parent), text=True, capture_output=True, timeout=30) if standalone_script.exists() else None
    standalone_restored_map = _kept_file_map(standalone_restore_out) if standalone_restore_out.exists() else {}
    standalone_compare_failures = [rel for rel, digest in original_map.items() if standalone_restored_map.get(rel) != digest]
    standalone_extra_files = sorted(set(standalone_restored_map) - set(original_map))
    standalone_missing_files = sorted(set(original_map) - set(standalone_restored_map))
    standalone_restore_kit_ok = bool(standalone_script.exists()) and standalone_check is not None and standalone_restore is not None and standalone_check.returncode == 0 and standalone_restore.returncode == 0 and not standalone_compare_failures and not standalone_extra_files and not standalone_missing_files
    zip_sample = work / "sample_zip_input.zip"
    with zipfile.ZipFile(zip_sample, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("inner/readme.txt", "zip mode exact bytes\n")
    zip_roundtrip = run_project_texts_file_roundtrip_check(zip_sample, work_dir=work / "zip_roundtrip", max_texts=2, clean=True)
    zip_mode_ok = bool(zip_roundtrip.get("ok"))
    ok = bool(pack.get("ok")) and bool(check.get("ok")) and bool(restore.get("ok")) and bool(roundtrip.get("ok")) and zip_mode_ok and standalone_restore_kit_ok and not compare_failures and not extra_files and not missing_files and empty_dir_ok and cache_excluded_ok and no_internal_project_files and side_receipt_ok and skipped_count_ok and layout_ok and upload_only_ok
    report = {
        "ok": ok,
        "version": VERSION,
        "decision": "PROJECT_TEXTS_SELFTEST_PASS" if ok else "PROJECT_TEXTS_SELFTEST_FAIL",
        "pack_decision": pack.get("decision"),
        "check_decision": check.get("decision"),
        "restore_decision": restore.get("decision"),
        "roundtrip_decision": roundtrip.get("decision"),
        "text_file_count": len(pack.get("text_files", [])),
        "compare_failures": compare_failures,
        "extra_files": extra_files,
        "missing_files": missing_files,
        "empty_dir_ok": empty_dir_ok,
        "no_internal_project_files": no_internal_project_files,
        "side_receipt_ok": side_receipt_ok,
        "cache_excluded_ok": cache_excluded_ok,
        "skipped_count_ok": skipped_count_ok,
        "layout_ok": layout_ok,
        "upload_only_ok": upload_only_ok,
        "ai_project_index_ok": (out / AI_PROJECT_INDEX_MD).exists() and (out / UPLOAD_DIR_NAME / AI_PROJECT_INDEX_TXT).exists(),
        "security_readme_ok": (out / SECURITY_README_NAME).exists() and (out / UPLOAD_DIR_NAME / UPLOAD_SECURITY_README_NAME).exists(),
        "not_encrypted_boundary_ok": pack.get("security_boundary", {}).get("not_encrypted") is True,
        "zip_mode_ok": zip_mode_ok,
        "zip_roundtrip_decision": zip_roundtrip.get("decision"),
        "standalone_restore_kit_ok": standalone_restore_kit_ok,
        "standalone_check_returncode": None if standalone_check is None else standalone_check.returncode,
        "standalone_restore_returncode": None if standalone_restore is None else standalone_restore.returncode,
        "standalone_compare_failures": standalone_compare_failures,
        "standalone_extra_files": standalone_extra_files,
        "standalone_missing_files": standalone_missing_files,
        "skipped_count": pack.get("snapshot", {}).get("skipped_count", 0),
        "work_dir": str(work),
    }
    _write_json(work / "PROJECT_TEXTS_SELFTEST.json", report)
    return report
