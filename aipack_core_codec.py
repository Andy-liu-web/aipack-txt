#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AIPack v3.8 core byte/text codec.

Core promise: archive bytes -> text container -> same archive bytes.
No archive extraction, no recompression, no model call, no network.
"""
from __future__ import annotations

import base64
import hashlib
import json
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, List, Dict, Any, Tuple

AIPACK_VERSION = "3.9"
CONTAINER_TYPE = "aipack_text_archive"
DEFAULT_PART_SIZE = 768 * 1024
DEFAULT_LINE_WIDTH = 76


class AIPackError(RuntimeError):
    """Stable user-facing AIPack error."""


@dataclass
class PartRecord:
    index: int
    raw_size: int
    raw_sha256: str
    data: str


@dataclass
class ArchiveManifest:
    aipack_version: str
    container_type: str
    archive_name: str
    archive_size: int
    archive_sha256: str
    encoding: str
    text_format: str
    part_size: int
    part_count: int
    created_utc: str
    format_scope: str = "archive_bytes_to_text_to_archive_bytes"
    lossless_scope: str = "original_archive_file_bytes_only"
    not_claimed: str = "does_not_recreate_compression_parameters_or_platform_metadata_outside_archive_bytes"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(chunk_size)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def read_file_bytes(path: Path) -> bytes:
    try:
        return path.read_bytes()
    except FileNotFoundError as exc:
        raise AIPackError(f"input not found: {path}") from exc


def split_bytes(data: bytes, part_size: int) -> List[bytes]:
    if part_size <= 0:
        raise AIPackError("part_size must be positive")
    if not data:
        return [b""]
    return [data[i:i + part_size] for i in range(0, len(data), part_size)]


def b64_encode(data: bytes, line_width: int = DEFAULT_LINE_WIDTH) -> str:
    encoded = base64.b64encode(data).decode("ascii")
    if line_width <= 0:
        return encoded
    return "\n".join(encoded[i:i + line_width] for i in range(0, len(encoded), line_width))


def b64_decode(text: str) -> bytes:
    compact = "".join(text.strip().split())
    try:
        return base64.b64decode(compact.encode("ascii"), validate=True)
    except Exception as exc:
        raise AIPackError("base64 decode failed; text container may be damaged") from exc


def build_manifest(input_path: Path, archive_bytes: bytes, text_format: str, part_size: int) -> ArchiveManifest:
    return ArchiveManifest(
        aipack_version=AIPACK_VERSION,
        container_type=CONTAINER_TYPE,
        archive_name=input_path.name,
        archive_size=len(archive_bytes),
        archive_sha256=sha256_bytes(archive_bytes),
        encoding="base64",
        text_format=text_format,
        part_size=part_size,
        part_count=len(split_bytes(archive_bytes, part_size)),
        created_utc=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    )


def build_parts(archive_bytes: bytes, part_size: int, line_width: int) -> List[PartRecord]:
    parts: List[PartRecord] = []
    for i, raw in enumerate(split_bytes(archive_bytes, part_size), 1):
        parts.append(PartRecord(index=i, raw_size=len(raw), raw_sha256=sha256_bytes(raw), data=b64_encode(raw, line_width)))
    return parts


def validate_manifest_dict(manifest: Dict[str, Any]) -> None:
    required = [
        "aipack_version", "container_type", "archive_name", "archive_size",
        "archive_sha256", "encoding", "text_format", "part_size", "part_count"
    ]
    missing = [k for k in required if k not in manifest]
    if missing:
        raise AIPackError(f"manifest missing required fields: {', '.join(missing)}")
    if manifest.get("container_type") != CONTAINER_TYPE:
        raise AIPackError("not an AIPack text archive container")
    if manifest.get("encoding") != "base64":
        raise AIPackError("unsupported encoding; only base64 is supported in v3.8")
    try:
        int(manifest["archive_size"])
        int(manifest["part_count"])
    except Exception as exc:
        raise AIPackError("manifest numeric fields are invalid") from exc


def reconstruct_bytes(manifest: Dict[str, Any], parts: Iterable[Dict[str, Any] | PartRecord]) -> Tuple[bytes, Dict[str, Any]]:
    validate_manifest_dict(manifest)
    part_list: List[Dict[str, Any]] = []
    for p in parts:
        if isinstance(p, PartRecord):
            part_list.append(asdict(p))
        else:
            part_list.append(dict(p))
    expected_count = int(manifest["part_count"])
    if len(part_list) != expected_count:
        raise AIPackError(f"part count mismatch: expected {expected_count}, got {len(part_list)}")
    part_list.sort(key=lambda p: int(p["index"]))
    raw_parts: List[bytes] = []
    part_reports: List[Dict[str, Any]] = []
    for expected_index, p in enumerate(part_list, 1):
        index = int(p.get("index", -1))
        if index != expected_index:
            raise AIPackError(f"part index mismatch: expected {expected_index}, got {index}")
        if "data" not in p:
            raise AIPackError(f"part {index} missing data")
        raw = b64_decode(str(p["data"]))
        raw_sha = sha256_bytes(raw)
        expected_sha = p.get("raw_sha256") or p.get("sha256")
        if expected_sha and raw_sha != expected_sha:
            raise AIPackError(f"part {index} sha256 mismatch")
        raw_size = int(p.get("raw_size", len(raw)))
        if raw_size != len(raw):
            raise AIPackError(f"part {index} size mismatch")
        raw_parts.append(raw)
        part_reports.append({"index": index, "raw_size": len(raw), "raw_sha256": raw_sha, "ok": True})
    archive_bytes = b"".join(raw_parts)
    archive_sha = sha256_bytes(archive_bytes)
    if len(archive_bytes) != int(manifest["archive_size"]):
        raise AIPackError("archive size mismatch after reconstruction")
    if archive_sha != manifest["archive_sha256"]:
        raise AIPackError("archive sha256 mismatch after reconstruction")
    report = {
        "ok": True,
        "archive_name": manifest.get("archive_name"),
        "archive_size": len(archive_bytes),
        "archive_sha256": archive_sha,
        "part_count": len(part_list),
        "parts": part_reports,
    }
    return archive_bytes, report


def atomic_write_bytes(path: Path, data: bytes, force: bool = False) -> None:
    """Atomically write bytes after validation.

    Production hardening rule:
    - Never overwrite an existing output unless --force is explicit.
    - Write to <name>.partial first.
    - Only rename to final output after the complete bytes have been written.
    """
    if path.exists() and not force:
        raise AIPackError(f"output exists; use --force to overwrite: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".partial")
    if tmp.exists():
        tmp.unlink()
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    except Exception as exc:
        raise AIPackError(f"atomic write failed; partial output is {tmp}") from exc


def error_report(exc: BaseException, decision: str = "VERIFY_FAIL", operation: str = "operation") -> Dict[str, Any]:
    msg = str(exc) or exc.__class__.__name__
    lower = msg.lower()
    if "part" in lower and "missing" in lower:
        code = "PART_MISSING"
        hint = "Check that all part_XXXX.txt files are present and the parts manifest is intact."
        what = "AIPack cannot find one required part file."
        need_reencode = True
    elif "sha256" in lower or "sha" in lower:
        code = "SHA256_MISMATCH"
        hint = "The text container or one of its parts was modified or truncated; recreate it from the original archive."
        what = "The reconstructed bytes do not match the expected sha256."
        need_reencode = True
    elif "base64" in lower:
        code = "BASE64_DAMAGED"
        hint = "The encoded payload is damaged; compare against the original text or re-encode."
        what = "The AIPack text payload is not valid base64 or was truncated."
        need_reencode = True
    elif "footer" in lower:
        code = "FOOTER_MISSING_OR_MISMATCH"
        hint = "The jsonl footer is required for production verification; recreate or repair the text container."
        what = "The jsonl container is missing its footer or the footer does not match the header."
        need_reencode = True
    elif "output exists" in lower:
        code = "OUTPUT_EXISTS"
        hint = "Use --force only when you intentionally want to overwrite the output."
        what = "The requested output path already exists."
        need_reencode = False
    elif "not found" in lower or "no such file" in lower:
        code = "INPUT_NOT_FOUND"
        hint = "Check the path and replace placeholders like sample.zip, base.zip, or your_file.zip with a real file path."
        what = "The input file or folder does not exist."
        need_reencode = False
    elif "unsupported text format" in lower:
        code = "UNSUPPORTED_TEXT_FORMAT"
        hint = "Use one of: txt, md, json, jsonl, parts."
        what = "The requested text container format is not supported."
        need_reencode = False
    elif "could not detect" in lower or "missing header" in lower or "parse failed" in lower:
        code = "TEXT_CONTAINER_DAMAGED"
        hint = "Run verify/inspect, compare with the original text container, or recreate it from the original archive."
        what = "AIPack could not parse the text container reliably."
        need_reencode = True
    else:
        code = "AIPACK_ERROR"
        hint = "Run verify/inspect and recreate the text container if the error persists."
        what = "AIPack stopped safely before making an unsafe or unverifiable result."
        need_reencode = False
    return {
        "ok": False,
        "operation": operation,
        "decision": decision,
        "error_code": code,
        "error_message": msg,
        "what_happened": what,
        "what_to_do_next": hint,
        "safe_to_retry": True,
        "need_reencode": need_reencode,
        "fix_hint": hint,
    }


def json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=False)
