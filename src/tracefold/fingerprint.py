"""Deterministic error fingerprinting and clustering."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime

from tracefold.models import ErrorCluster, LogLevel, LogRecord
from tracefold.parser import extract_exception_from_text

_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_ISO_TS_RE = re.compile(
    r"\b\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_IPV6_RE = re.compile(
    r"(?<![:\w])(?:(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,7}:"
    r"|:(?::[0-9a-fA-F]{1,4}){1,7}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,6}:[0-9a-fA-F]{1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,5}(?::[0-9a-fA-F]{1,4}){1,2}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,4}(?::[0-9a-fA-F]{1,4}){1,3}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,3}(?::[0-9a-fA-F]{1,4}){1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,2}(?::[0-9a-fA-F]{1,4}){1,5}"
    r"|[0-9a-fA-F]{1,4}:(?::[0-9a-fA-F]{1,4}){1,6})(?![:\w])"
)
_IPV4_RE = re.compile(r"\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b")
_HEX_PTR_RE = re.compile(r"\b0x[0-9a-fA-F]+\b")
_LONG_HEX_RE = re.compile(r"\b(?=[0-9a-fA-F]*[a-fA-F])(?=[0-9a-fA-F]*\d)[0-9a-fA-F]{16,}\b")
_LINE_WORD_RE = re.compile(r"\bline\s+\d+\b", re.IGNORECASE)
_FILE_LINE_RE = re.compile(
    r"(\.(?:py|pyw|java|kt|go|js|mjs|cjs|ts|tsx|jsx|rs|rb|c|cc|cpp|h|hpp|cs|php|scala|swift)):\d+(?::\d+)?"
)
_SINGLE_QUOTED_RE = re.compile(r"'(?!<[A-Z]+>')[^'\n]{1,120}'")
_DOUBLE_QUOTED_RE = re.compile(r'"(?!<[A-Z]+>")[^"\n]{1,120}"')
_SUFFIX_NUM_RE = re.compile(r"(?<=[_\-/])\d{2,}\b")
_STANDALONE_NUM_RE = re.compile(
    r"\b\d+(?:\.\d+)?(?=(?:ns|us|ms|s|m|h|b|kb|mb|gb|tb)?\b)", re.IGNORECASE
)
_WHITESPACE_RE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """Replace dynamic tokens (UUIDs, timestamps, IPs, hex, numbers, quoted values) with placeholders."""
    result = text
    result = _UUID_RE.sub("<UUID>", result)
    result = _ISO_TS_RE.sub("<TIMESTAMP>", result)
    result = _IPV6_RE.sub("<IP>", result)
    result = _IPV4_RE.sub("<IP>", result)
    result = _HEX_PTR_RE.sub("<HEX>", result)
    result = _LONG_HEX_RE.sub("<HEX>", result)
    result = _LINE_WORD_RE.sub("line <NUM>", result)
    result = _FILE_LINE_RE.sub(r"\1:<NUM>", result)
    result = _SINGLE_QUOTED_RE.sub("'<STR>'", result)
    result = _DOUBLE_QUOTED_RE.sub('"<STR>"', result)
    result = _SUFFIX_NUM_RE.sub("<NUM>", result)
    result = _STANDALONE_NUM_RE.sub("<NUM>", result)
    result = _WHITESPACE_RE.sub(" ", result)
    return result.strip()


def extract_exception_type(record: LogRecord) -> str | None:
    """Return the exception class name associated with a record, if any."""
    if record.exception_type:
        return record.exception_type
    return extract_exception_from_text(record.stack_trace) or extract_exception_from_text(
        record.message
    )


def _core_message(record: LogRecord) -> str:
    first_line = ""
    for line in record.message.splitlines():
        stripped = line.strip()
        if stripped:
            first_line = stripped
            break

    if (
        not first_line or first_line == "Traceback (most recent call last):"
    ) and record.stack_trace:
        for line in reversed(record.stack_trace.splitlines()):
            stripped = line.strip()
            if stripped and not stripped.startswith(("File ", "^", "~")):
                return stripped

    return first_line or record.raw.splitlines()[0].strip()


def compute_fingerprint(record: LogRecord) -> tuple[str, str]:
    """Compute a deterministic (fingerprint_id, normalized_signature) pair for a LogRecord."""
    exc_type = extract_exception_type(record)
    core = _core_message(record)
    normalized_core = normalize_text(core)

    if exc_type and exc_type not in normalized_core:
        signature = f"{exc_type}: {normalized_core}" if normalized_core else exc_type
    else:
        signature = normalized_core or (exc_type or "<EMPTY>")

    payload = f"{exc_type or ''}|{signature}".encode()
    digest = hashlib.sha256(payload).hexdigest()[:12]
    return digest, signature


@dataclass
class _ClusterAccumulator:
    fingerprint: str
    signature: str
    sample: LogRecord
    level: LogLevel
    exception_type: str | None
    count: int = 0
    first_seen: datetime | None = None
    last_seen: datetime | None = None
    loggers: set[str] = field(default_factory=set)

    def add(self, record: LogRecord, exc_type: str | None) -> None:
        self.count += 1
        if record.level > self.level:
            self.level = record.level
        if self.exception_type is None and exc_type is not None:
            self.exception_type = exc_type
        if record.logger:
            self.loggers.add(record.logger)
        if record.timestamp is not None:
            if self.first_seen is None or record.timestamp < self.first_seen:
                self.first_seen = record.timestamp
            if self.last_seen is None or record.timestamp > self.last_seen:
                self.last_seen = record.timestamp

    def freeze(self) -> ErrorCluster:
        return ErrorCluster(
            fingerprint=self.fingerprint,
            signature=self.signature,
            count=self.count,
            level=self.level,
            exception_type=self.exception_type,
            first_seen=self.first_seen,
            last_seen=self.last_seen,
            sample=self.sample,
            loggers=tuple(sorted(self.loggers)),
        )


def cluster_records(
    records: Iterable[LogRecord],
    *,
    min_count: int = 1,
    top: int | None = None,
) -> list[ErrorCluster]:
    """Cluster log records by normalized fingerprint, ranked by frequency then severity."""
    buckets: dict[str, _ClusterAccumulator] = {}
    for record in records:
        fp, signature = compute_fingerprint(record)
        exc_type = extract_exception_type(record)
        acc = buckets.get(fp)
        if acc is None:
            acc = _ClusterAccumulator(
                fingerprint=fp,
                signature=signature,
                sample=record,
                level=record.level,
                exception_type=exc_type,
            )
            buckets[fp] = acc
        acc.add(record, exc_type)

    clusters = [acc.freeze() for acc in buckets.values() if acc.count >= min_count]
    clusters.sort(key=lambda c: (-c.count, -int(c.level), c.fingerprint))
    if top is not None and top >= 0:
        return clusters[:top]
    return clusters
