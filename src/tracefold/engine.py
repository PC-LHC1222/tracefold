"""Query, filtering, aggregation, and live-tailing engine for tracefold."""

from __future__ import annotations

import re
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from tracefold.fingerprint import cluster_records, extract_exception_type
from tracefold.models import ErrorCluster, LogLevel, LogRecord, LogStats, TracefoldError
from tracefold.parser import StreamParser, open_log_source, parse_lines, parse_timestamp_value

_DURATION_TOKEN_RE = re.compile(r"(?P<value>\d+(?:\.\d+)?)(?P<unit>ms|s|m|h|d|w)", re.IGNORECASE)
_DURATION_FULL_RE = re.compile(r"^(?:\d+(?:\.\d+)?(?:ms|s|m|h|d|w))+$", re.IGNORECASE)


def parse_duration(spec: str) -> timedelta:
    """Parse a relative duration string like '30m', '2h', '7d', or '1h30m'."""
    text = spec.strip()
    if not text or not _DURATION_FULL_RE.match(text):
        raise TracefoldError(
            f"Invalid duration {spec!r}. Expected formats like '30s', '30m', '2h', '7d', or '1h30m'."
        )

    total_seconds = 0.0
    for match in _DURATION_TOKEN_RE.finditer(text):
        value = float(match.group("value"))
        unit = match.group("unit").lower()
        if unit == "ms":
            total_seconds += value / 1000.0
        elif unit == "s":
            total_seconds += value
        elif unit == "m":
            total_seconds += value * 60.0
        elif unit == "h":
            total_seconds += value * 3600.0
        elif unit == "d":
            total_seconds += value * 86400.0
        elif unit == "w":
            total_seconds += value * 604800.0
    return timedelta(seconds=total_seconds)


def is_duration_spec(spec: str) -> bool:
    """Return True if spec looks like a relative duration (e.g. '30m', '2h', '7d')."""
    return bool(_DURATION_FULL_RE.match(spec.strip()))


def resolve_time_bound(spec: str, reference: datetime) -> datetime:
    """Resolve an ISO timestamp or relative duration against a reference timestamp."""
    cleaned = spec.strip()
    if is_duration_spec(cleaned):
        return reference - parse_duration(cleaned)

    parsed = parse_timestamp_value(cleaned)
    if parsed is None:
        raise TracefoldError(
            f"Invalid time specification {spec!r}. Use ISO-8601 (e.g. '2026-12-14T10:00:00Z') "
            "or a relative duration (e.g. '30m', '2h', '7d')."
        )
    return parsed


def parse_field_filters(specs: Sequence[str]) -> list[tuple[str, str]]:
    """Parse repeatable --field key=value arguments."""
    result: list[tuple[str, str]] = []
    for spec in specs:
        if "=" not in spec:
            raise TracefoldError(f"Invalid --field filter {spec!r}. Expected 'key=value'.")
        key, value = spec.split("=", 1)
        key = key.strip()
        if not key:
            raise TracefoldError(f"Invalid --field filter {spec!r}. Field key cannot be empty.")
        result.append((key, value))
    return result


def compile_regex(pattern: str | None, *, flag_name: str) -> re.Pattern[str] | None:
    """Compile a user-supplied regex pattern, raising TracefoldError on invalid syntax."""
    if pattern is None:
        return None
    try:
        return re.compile(pattern, re.MULTILINE)
    except re.error as exc:
        raise TracefoldError(f"Invalid regex for {flag_name}: {exc}") from exc


@dataclass(frozen=True)
class FilterOptions:
    """Criteria for filtering a sequence of LogRecords."""

    level: LogLevel | None = None
    exact_level: bool = False
    since: str | None = None
    until: str | None = None
    match: str | None = None
    exclude: str | None = None
    fields: tuple[tuple[str, str], ...] = field(default_factory=tuple)
    before: int = 0
    after: int = 0


def _latest_timestamp(records: Sequence[LogRecord]) -> datetime:
    timestamps = [r.timestamp for r in records if r.timestamp is not None]
    if timestamps:
        return max(timestamps)
    return datetime.now(UTC)


def _match_field(record: LogRecord, key: str, expected: str) -> bool:
    if key in record.fields:
        return record.fields[key] == expected

    lower_key = key.lower()
    for field_key, field_val in record.fields.items():
        if field_key.lower() == lower_key:
            return field_val == expected

    # Built-in pseudo-fields for convenience across structured & text logs
    if lower_key in ("logger", "service", "component"):
        return record.logger is not None and record.logger == expected
    if lower_key == "level":
        return record.level.name.lower() == expected.lower()
    if lower_key == "format":
        return record.format.value.lower() == expected.lower()
    if lower_key in ("exception", "exception_type"):
        exc = extract_exception_type(record)
        return exc is not None and exc == expected
    return False


def _record_matches(
    record: LogRecord,
    *,
    level: LogLevel | None,
    exact_level: bool,
    since_dt: datetime | None,
    until_dt: datetime | None,
    match_re: re.Pattern[str] | None,
    exclude_re: re.Pattern[str] | None,
    fields: Sequence[tuple[str, str]],
) -> bool:
    if level is not None:
        if exact_level:
            if record.level != level:
                return False
        elif record.level < level:
            return False

    if since_dt is not None and (record.timestamp is None or record.timestamp < since_dt):
        return False

    if until_dt is not None and (record.timestamp is None or record.timestamp > until_dt):
        return False

    if match_re is not None and not match_re.search(record.raw):
        return False

    if exclude_re is not None and exclude_re.search(record.raw):
        return False

    return all(_match_field(record, key, value) for key, value in fields)


def filter_records(
    records: Iterable[LogRecord],
    options: FilterOptions,
) -> list[LogRecord]:
    """Filter LogRecords with multi-line-aware record context (--before/--after)."""
    if options.before < 0 or options.after < 0:
        raise TracefoldError("--before and --after context counts must be non-negative.")

    match_re = compile_regex(options.match, flag_name="--match")
    exclude_re = compile_regex(options.exclude, flag_name="--exclude")

    record_list = list(records)
    since_dt: datetime | None = None
    until_dt: datetime | None = None

    if options.since is not None or options.until is not None:
        reference = _latest_timestamp(record_list)
        if options.since is not None:
            since_dt = resolve_time_bound(options.since, reference)
        if options.until is not None:
            until_dt = resolve_time_bound(options.until, reference)
        if since_dt is not None and until_dt is not None and since_dt > until_dt:
            raise TracefoldError("--since timestamp cannot be later than --until timestamp.")

    matched_indices: set[int] = set()
    for idx, record in enumerate(record_list):
        if _record_matches(
            record,
            level=options.level,
            exact_level=options.exact_level,
            since_dt=since_dt,
            until_dt=until_dt,
            match_re=match_re,
            exclude_re=exclude_re,
            fields=options.fields,
        ):
            start = max(0, idx - options.before)
            end = min(len(record_list) - 1, idx + options.after)
            for ctx_idx in range(start, end + 1):
                matched_indices.add(ctx_idx)

    return [record_list[idx] for idx in sorted(matched_indices)]


def summarize_records(
    records: Iterable[LogRecord],
    *,
    level: LogLevel = LogLevel.WARNING,
    exact_level: bool = False,
    since: str | None = None,
    until: str | None = None,
    min_count: int = 1,
    top: int = 10,
) -> list[ErrorCluster]:
    """Filter records by severity/time and cluster them into ranked ErrorClusters."""
    if min_count < 1:
        raise TracefoldError("--min-count must be at least 1.")
    if top < 1:
        raise TracefoldError("--top must be at least 1.")

    filtered = filter_records(
        records,
        FilterOptions(
            level=level,
            exact_level=exact_level,
            since=since,
            until=until,
        ),
    )
    return cluster_records(filtered, min_count=min_count, top=top)


def compute_stats(
    records: Iterable[LogRecord],
    *,
    since: str | None = None,
    until: str | None = None,
    top_loggers: int = 8,
) -> LogStats:
    """Compute summary health metrics for a log stream."""
    if top_loggers < 1:
        raise TracefoldError("--top-loggers must be at least 1.")

    filtered = filter_records(records, FilterOptions(since=since, until=until))
    format_counter: Counter[str] = Counter()
    level_counter: Counter[str] = Counter()
    logger_counter: Counter[str] = Counter()

    total_lines = 0
    error_count = 0
    warning_count = 0
    stack_trace_count = 0
    first_seen: datetime | None = None
    last_seen: datetime | None = None

    for record in filtered:
        total_lines += record.line_count
        format_counter[record.format.value] += 1
        level_counter[record.level.name] += 1
        if record.level.is_error:
            error_count += 1
        elif record.level is LogLevel.WARNING:
            warning_count += 1
        if record.stack_trace:
            stack_trace_count += 1
        if record.logger:
            logger_counter[record.logger] += 1
        if record.timestamp is not None:
            if first_seen is None or record.timestamp < first_seen:
                first_seen = record.timestamp
            if last_seen is None or record.timestamp > last_seen:
                last_seen = record.timestamp

    total_records = len(filtered)
    error_rate = (error_count / total_records) if total_records > 0 else 0.0

    # Order levels canonically from CRITICAL down to UNKNOWN
    ordered_levels: dict[str, int] = {}
    for member in reversed(list(LogLevel)):
        if level_counter[member.name] > 0:
            ordered_levels[member.name] = level_counter[member.name]

    ordered_formats = dict(sorted(format_counter.items(), key=lambda kv: (-kv[1], kv[0])))
    ranked_loggers = sorted(logger_counter.items(), key=lambda kv: (-kv[1], kv[0]))[:top_loggers]

    return LogStats(
        total_records=total_records,
        total_lines=total_lines,
        format_counts=ordered_formats,
        level_counts=ordered_levels,
        first_seen=first_seen,
        last_seen=last_seen,
        error_count=error_count,
        warning_count=warning_count,
        error_rate=error_rate,
        top_loggers=ranked_loggers,
        stack_trace_count=stack_trace_count,
    )


def tail_records(
    source: str | Path,
    *,
    lines: int = 20,
    level: LogLevel | None = None,
    exact_level: bool = False,
    match: str | None = None,
    exclude: str | None = None,
) -> list[LogRecord]:
    """Return the last N matching LogRecords from a log file."""
    if lines < 0:
        raise TracefoldError("--lines must be non-negative.")

    match_re = compile_regex(match, flag_name="--match")
    exclude_re = compile_regex(exclude, flag_name="--exclude")

    window: deque[LogRecord] = deque(maxlen=lines)
    with open_log_source(source) as handle:
        for record in parse_lines(handle):
            if _record_matches(
                record,
                level=level,
                exact_level=exact_level,
                since_dt=None,
                until_dt=None,
                match_re=match_re,
                exclude_re=exclude_re,
                fields=(),
            ):
                window.append(record)
    return list(window)


def follow_file(
    path: str | Path,
    *,
    on_record: Callable[[LogRecord], None],
    lines: int = 20,
    follow: bool = False,
    poll_interval: float = 0.25,
    level: LogLevel | None = None,
    exact_level: bool = False,
    match: str | None = None,
    exclude: str | None = None,
    max_polls: int | None = None,
) -> int:
    """Emit the last N matching records and optionally follow appended lines."""
    if lines < 0:
        raise TracefoldError("--lines must be non-negative.")
    if poll_interval <= 0:
        raise TracefoldError("--poll-interval must be positive.")

    target = Path(path)
    if str(path) == "-":
        raise TracefoldError("`tracefold tail` requires a file path rather than stdin ('-').")
    if not target.exists():
        raise TracefoldError(f"Log file not found: {target}")
    if target.is_dir():
        raise TracefoldError(f"Expected a log file, got a directory: {target}")

    if target.suffix.lower() == ".gz":
        if follow:
            raise TracefoldError("Cannot follow (--follow) a gzip-compressed file.")
        emitted_gz = 0
        for rec in tail_records(
            target,
            lines=lines,
            level=level,
            exact_level=exact_level,
            match=match,
            exclude=exclude,
        ):
            on_record(rec)
            emitted_gz += 1
        return emitted_gz

    match_re = compile_regex(match, flag_name="--match")
    exclude_re = compile_regex(exclude, flag_name="--exclude")

    def _matches(record: LogRecord) -> bool:
        return _record_matches(
            record,
            level=level,
            exact_level=exact_level,
            since_dt=None,
            until_dt=None,
            match_re=match_re,
            exclude_re=exclude_re,
            fields=(),
        )

    emitted = 0
    window: deque[LogRecord] = deque(maxlen=lines)
    line_number = 0
    offset = 0

    try:
        with target.open("rb") as handle:
            parser = StreamParser()
            while True:
                raw_bytes = handle.readline()
                if not raw_bytes:
                    break
                line_number += 1
                completed = parser.feed_line(
                    raw_bytes.decode("utf-8", errors="replace"), line_number
                )
                if completed is not None and _matches(completed):
                    window.append(completed)
            trailing = parser.flush()
            if trailing is not None and _matches(trailing):
                window.append(trailing)
            offset = handle.tell()
    except OSError as exc:
        raise TracefoldError(f"Failed to read {target}: {exc}") from exc

    for rec in window:
        on_record(rec)
        emitted += 1

    if not follow:
        return emitted

    live_parser = StreamParser()
    polls = 0
    try:
        while max_polls is None or polls < max_polls:
            polls += 1
            time.sleep(poll_interval)
            try:
                size = target.stat().st_size
            except OSError:
                continue

            if size < offset:
                # File truncated or rotated; flush pending and restart from beginning
                flushed = live_parser.flush()
                if flushed is not None and _matches(flushed):
                    on_record(flushed)
                    emitted += 1
                offset = 0
                line_number = 0

            if size == offset:
                flushed = live_parser.flush()
                if flushed is not None and _matches(flushed):
                    on_record(flushed)
                    emitted += 1
                continue

            try:
                with target.open("rb") as handle:
                    handle.seek(offset)
                    while True:
                        raw_bytes = handle.readline()
                        if not raw_bytes:
                            break
                        line_number += 1
                        completed = live_parser.feed_line(
                            raw_bytes.decode("utf-8", errors="replace"), line_number
                        )
                        if completed is not None and _matches(completed):
                            on_record(completed)
                            emitted += 1
                    offset = handle.tell()
            except OSError:
                continue
    except KeyboardInterrupt:
        pass

    flushed = live_parser.flush()
    if flushed is not None and _matches(flushed):
        on_record(flushed)
        emitted += 1
    return emitted
