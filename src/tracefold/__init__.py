"""tracefold: Zero-dependency CLI for multi-line log and stack-trace triage."""

from __future__ import annotations

__version__ = "0.1.0"

from tracefold.engine import (
    FilterOptions,
    compute_stats,
    filter_records,
    follow_file,
    parse_duration,
    resolve_time_bound,
    summarize_records,
    tail_records,
)
from tracefold.fingerprint import (
    cluster_records,
    compute_fingerprint,
    extract_exception_type,
    normalize_text,
)
from tracefold.models import (
    ErrorCluster,
    LogFormat,
    LogLevel,
    LogRecord,
    LogStats,
    TracefoldError,
)
from tracefold.parser import StreamParser, parse_file, parse_lines

__all__ = [
    "ErrorCluster",
    "FilterOptions",
    "LogFormat",
    "LogLevel",
    "LogRecord",
    "LogStats",
    "StreamParser",
    "TracefoldError",
    "__version__",
    "cluster_records",
    "compute_fingerprint",
    "compute_stats",
    "extract_exception_type",
    "filter_records",
    "follow_file",
    "normalize_text",
    "parse_duration",
    "parse_file",
    "parse_lines",
    "resolve_time_bound",
    "summarize_records",
    "tail_records",
]
