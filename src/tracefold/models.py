"""Core data models for tracefold."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import IntEnum, StrEnum


class TracefoldError(Exception):
    """Raised on user-facing CLI, I/O, or filter expression errors."""


class LogLevel(IntEnum):
    """Normalized severity levels ordered from lowest to highest."""

    UNKNOWN = 0
    TRACE = 5
    DEBUG = 10
    INFO = 20
    WARNING = 30
    ERROR = 40
    CRITICAL = 50

    @classmethod
    def parse(cls, value: str | int | float | None) -> LogLevel:
        """Parse a raw severity string or numeric level into a LogLevel."""
        if value is None:
            return cls.UNKNOWN
        if isinstance(value, bool):
            return cls.UNKNOWN
        if isinstance(value, (int, float)):
            num = int(value)
            if num >= 50:
                return cls.CRITICAL
            if num >= 40:
                return cls.ERROR
            if num >= 30:
                return cls.WARNING
            if num >= 20:
                return cls.INFO
            if num >= 10:
                return cls.DEBUG
            if num > 0:
                return cls.TRACE
            return cls.UNKNOWN

        cleaned = value.strip().upper().strip("[]():")
        return _LEVEL_ALIASES.get(cleaned, cls.UNKNOWN)

    @classmethod
    def from_cli(cls, spec: str) -> tuple[LogLevel, bool]:
        """Parse a CLI level argument, supporting optional '=' prefix for exact matching."""
        raw = spec.strip()
        exact = False
        if raw.startswith("="):
            exact = True
            raw = raw[1:].strip()
        level = cls.parse(raw)
        if level is cls.UNKNOWN and raw.upper() != "UNKNOWN":
            valid = ", ".join(member.name for member in cls if member is not cls.UNKNOWN)
            raise TracefoldError(f"Invalid log level {spec!r}. Expected one of: {valid}.")
        return level, exact

    @property
    def is_error(self) -> bool:
        """Return True if this severity is ERROR or CRITICAL."""
        return self >= LogLevel.ERROR


_LEVEL_ALIASES: dict[str, LogLevel] = {
    "TRACE": LogLevel.TRACE,
    "FINEST": LogLevel.TRACE,
    "FINER": LogLevel.TRACE,
    "VERBOSE": LogLevel.TRACE,
    "DEBUG": LogLevel.DEBUG,
    "DBG": LogLevel.DEBUG,
    "FINE": LogLevel.DEBUG,
    "INFO": LogLevel.INFO,
    "INF": LogLevel.INFO,
    "INFORMATION": LogLevel.INFO,
    "NOTICE": LogLevel.INFO,
    "WARN": LogLevel.WARNING,
    "WRN": LogLevel.WARNING,
    "WARNING": LogLevel.WARNING,
    "ERROR": LogLevel.ERROR,
    "ERR": LogLevel.ERROR,
    "SEVERE": LogLevel.ERROR,
    "CRITICAL": LogLevel.CRITICAL,
    "CRIT": LogLevel.CRITICAL,
    "FATAL": LogLevel.CRITICAL,
    "PANIC": LogLevel.CRITICAL,
    "ALERT": LogLevel.CRITICAL,
    "EMERG": LogLevel.CRITICAL,
    "EMERGENCY": LogLevel.CRITICAL,
    "UNKNOWN": LogLevel.UNKNOWN,
}


class LogFormat(StrEnum):
    """Detected log line format."""

    JSONL = "jsonl"
    LOGFMT = "logfmt"
    TEXT = "text"
    UNKNOWN = "unknown"


def _format_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.isoformat()


@dataclass
class LogRecord:
    """A single logical log entry, potentially spanning multiple lines."""

    line_number: int
    end_line_number: int
    raw: str
    message: str
    level: LogLevel = LogLevel.UNKNOWN
    timestamp: datetime | None = None
    logger: str | None = None
    format: LogFormat = LogFormat.UNKNOWN
    fields: dict[str, str] = field(default_factory=dict)
    stack_trace: str | None = None
    exception_type: str | None = None

    @property
    def line_count(self) -> int:
        """Return number of source lines spanned by this record."""
        return max(1, self.end_line_number - self.line_number + 1)

    def to_dict(self) -> dict[str, object]:
        """Serialize this record to a JSON-compatible dictionary."""
        return {
            "line_number": self.line_number,
            "end_line_number": self.end_line_number,
            "timestamp": _format_iso(self.timestamp),
            "level": self.level.name,
            "logger": self.logger,
            "format": self.format.value,
            "message": self.message,
            "exception_type": self.exception_type,
            "stack_trace": self.stack_trace,
            "fields": dict(self.fields),
            "raw": self.raw,
        }


@dataclass(frozen=True)
class ErrorCluster:
    """A group of log records sharing the same normalized error fingerprint."""

    fingerprint: str
    signature: str
    count: int
    level: LogLevel
    exception_type: str | None
    first_seen: datetime | None
    last_seen: datetime | None
    sample: LogRecord
    loggers: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, object]:
        """Serialize this cluster to a JSON-compatible dictionary."""
        return {
            "fingerprint": self.fingerprint,
            "signature": self.signature,
            "count": self.count,
            "level": self.level.name,
            "exception_type": self.exception_type,
            "first_seen": _format_iso(self.first_seen),
            "last_seen": _format_iso(self.last_seen),
            "loggers": list(self.loggers),
            "sample": {
                "line_number": self.sample.line_number,
                "end_line_number": self.sample.end_line_number,
                "message": self.sample.message,
                "stack_trace": self.sample.stack_trace,
            },
        }


@dataclass(frozen=True)
class LogStats:
    """Aggregated health metrics for a stream of log records."""

    total_records: int
    total_lines: int
    format_counts: dict[str, int]
    level_counts: dict[str, int]
    first_seen: datetime | None
    last_seen: datetime | None
    error_count: int
    warning_count: int
    error_rate: float
    top_loggers: list[tuple[str, int]]
    stack_trace_count: int

    def to_dict(self) -> dict[str, object]:
        """Serialize stats to a JSON-compatible dictionary."""
        duration_seconds: float | None = None
        if self.first_seen is not None and self.last_seen is not None:
            duration_seconds = max(0.0, (self.last_seen - self.first_seen).total_seconds())
        return {
            "total_records": self.total_records,
            "total_lines": self.total_lines,
            "format_counts": dict(self.format_counts),
            "level_counts": dict(self.level_counts),
            "first_seen": _format_iso(self.first_seen),
            "last_seen": _format_iso(self.last_seen),
            "duration_seconds": duration_seconds,
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "error_rate": round(self.error_rate, 6),
            "stack_trace_count": self.stack_trace_count,
            "top_loggers": [{"logger": name, "count": count} for name, count in self.top_loggers],
        }
