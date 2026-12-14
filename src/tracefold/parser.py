"""Multi-line streaming log parser supporting JSONL, logfmt, tracebacks, and text logs."""

from __future__ import annotations

import gzip
import json
import re
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from tracefold.models import LogFormat, LogLevel, LogRecord, TracefoldError

# Field alias priorities for JSONL and logfmt
_TS_KEYS = ("timestamp", "ts", "time", "@timestamp", "datetime", "date", "created_at")
_LEVEL_KEYS = ("level", "lvl", "severity", "loglevel", "log.level")
_MSG_KEYS = ("message", "msg", "error", "err", "text", "body")
_LOGGER_KEYS = ("logger", "service", "component", "name", "module", "app", "source")
_STACK_KEYS = ("stack_trace", "stacktrace", "traceback", "stack", "exc_info", "exception")

# Timestamped plain-text log pattern:
# Examples:
#   2026-12-14 10:00:00,123 ERROR [auth.service] Failed login
#   2026-12-14T10:00:00.123456Z INFO api: Request completed
#   2026/12/14 10:00:00 WARN - Disk space low
#   [2026-12-14 10:00:00] [ERROR] worker: Crash
_ISO_LOG_RE = re.compile(
    r"^\[?"
    r"(?P<ts>\d{4}[-/]\d{2}[-/]\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,6})?(?:Z|[+-]\d{2}:?\d{2})?)"
    r"\]?"
    r"[\s\-|:]*"
    r"(?P<rest>.*)$"
)

# Syslog-like pattern:
#   Dec 14 10:00:00 host-01 myservice[1234]: ERROR Connection failed
_SYSLOG_RE = re.compile(
    r"^(?P<ts>(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+\d{1,2}\s+\d{2}:\d{2}:\d{2})"
    r"\s+(?P<host>[^\s]+)"
    r"\s+(?P<logger>[\w./-]+)(?:\[\d+\])?:\s*"
    r"(?P<rest>.*)$"
)

# Level token at the start of the remainder of a plain-text log line
_LEADING_LEVEL_RE = re.compile(
    r"^\[?(?P<level>TRACE|DEBUG|DBG|INFO|INF|NOTICE|WARNING|WARN|WRN|ERROR|ERR|SEVERE|CRITICAL|CRIT|FATAL|PANIC|ALERT|EMERG|EMERGENCY)\]?"
    r"(?:[\s:\-|]+(?P<rest>.*))?$",
    re.IGNORECASE,
)

# Optional logger/component right after level: "[auth.service] msg" or "auth.service - msg" or "auth.service: msg"
_BRACKET_LOGGER_RE = re.compile(r"^\[(?P<logger>[^\]\s]{1,80})\]\s*(?:[-:]\s*)?(?P<msg>.*)$")
_COLON_LOGGER_RE = re.compile(r"^(?P<logger>[A-Za-z_][\w.-]{0,63})(?:\s+-\s+|:\s+)(?P<msg>.*)$")

# Logfmt tokenization
_LOGFMT_PAIR_RE = re.compile(
    r"(?:^|\s)(?P<key>[A-Za-z_@][A-Za-z0-9_.\-/]*)"
    r'=(?:"(?P<qval>(?:[^"\\]|\\.)*)"|(?P<uval>[^\s"]+))'
)

# Python traceback markers
_PY_TB_START_RE = re.compile(r"^Traceback \(most recent call last\):$")
_PY_TB_CHAIN_RE = re.compile(
    r"^(?:During handling of the above exception, another exception occurred:"
    r"|The above exception was the direct cause of the following exception:)$"
)
_PY_TB_FRAME_RE = re.compile(r'^\s+File ".*", line \d+')
_PY_TB_GROUP_RE = re.compile(r"^\s*[|+]\s*")
_PY_EXC_LINE_RE = re.compile(
    r"^(?P<exc>(?:[A-Za-z_]\w*\.)*(?:[A-Z][A-Za-z0-9_]*(?:Error|Exception|Warning|Interrupt|Exit|Fault|Failure))|[A-Z][A-Za-z0-9_]+Error)"
    r"(?::\s*.*)?$"
)

# Cross-language stack frame / continuation patterns (Java, Go, Node, Python)
_STACK_CONT_RE = re.compile(
    r"^(?:"
    r"\s+at\s+\S+"  # Java / Node / .NET
    r"|Caused by:\s+"  # Java chained exception
    r"|\s*\.\.\.\s+\d+\s+more\b"  # Java elided frames
    r"|goroutine\s+\d+\s+\["  # Go panic goroutine header
    r"|\t\S+\.(?:go|py|js|ts|java|rs|rb):\d+"  # Tab-indented file:line frame
    r"|\s+File\s+\".*\",\s+line\s+\d+"  # Python frame
    r")"
)

# Exception extraction from arbitrary message or stack line
_EXCEPTION_NAME_RE = re.compile(
    r"\b(?P<exc>(?:[a-z_]\w*\.)*[A-Z][A-Za-z0-9_]*(?:Error|Exception|Warning|Interrupt|Exit|Fault|Timeout))\b"
)


def parse_timestamp_value(value: object) -> datetime | None:
    """Parse an ISO-8601 string, syslog date, or epoch timestamp into UTC-aware datetime."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        ts = float(value)
        # Heuristic: values above 1e12 are milliseconds since epoch
        if abs(ts) > 1e12:
            ts /= 1000.0
        try:
            return datetime.fromtimestamp(ts, tz=UTC)
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None

    text = value.strip()
    if not text:
        return None

    # Normalize slash dates and comma milliseconds
    normalized = text.replace(",", ".")
    if len(normalized) >= 10 and normalized[4] == "/" and normalized[7] == "/":
        normalized = f"{normalized[:4]}-{normalized[5:7]}-{normalized[8:]}"
    if normalized.endswith("Z"):
        normalized = f"{normalized[:-1]}+00:00"

    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        # Try syslog format: "Dec 14 10:00:00"
        try:
            year = datetime.now(UTC).year
            parsed = datetime.strptime(f"{year} {text}", "%Y %b %d %H:%M:%S")
            return parsed.replace(tzinfo=UTC)
        except ValueError:
            return None

    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def extract_exception_from_text(text: str | None) -> str | None:
    """Extract the most relevant exception class name from a stack trace or message."""
    if not text:
        return None

    lines = [line.strip() for line in text.splitlines() if line.strip()]
    # Scan from the bottom up for Python/Java exception lines
    for line in reversed(lines):
        if line.startswith("Caused by:"):
            candidate = line[len("Caused by:") :].strip()
            match = _EXCEPTION_NAME_RE.search(candidate)
            if match:
                return match.group("exc")
        py_match = _PY_EXC_LINE_RE.match(line)
        if py_match:
            return py_match.group("exc")

    # Fallback: search the full text for a recognizable exception type name
    match = _EXCEPTION_NAME_RE.search(text)
    if match:
        return match.group("exc")
    return None


def _stringify_field(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "true" if value else "false"
    if value is None:
        return "null"
    if isinstance(value, (int, float)):
        return str(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _lookup_first(mapping: dict[str, object], keys: tuple[str, ...]) -> tuple[str | None, object]:
    lower_map = {k.lower(): (k, v) for k, v in mapping.items()}
    for key in keys:
        if key in lower_map:
            return lower_map[key]
    return None, None


def _try_parse_jsonl(line: str, line_number: int) -> LogRecord | None:
    stripped = line.strip()
    if not (stripped.startswith("{") and stripped.endswith("}")):
        return None
    try:
        data = json.loads(stripped)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None

    raw_dict: dict[str, object] = {str(k): v for k, v in data.items()}

    _, ts_val = _lookup_first(raw_dict, _TS_KEYS)
    _, lvl_val = _lookup_first(raw_dict, _LEVEL_KEYS)
    _, msg_val = _lookup_first(raw_dict, _MSG_KEYS)
    _, logger_val = _lookup_first(raw_dict, _LOGGER_KEYS)
    _, stack_val = _lookup_first(raw_dict, _STACK_KEYS)

    timestamp = parse_timestamp_value(ts_val)
    level = LogLevel.parse(lvl_val if isinstance(lvl_val, (str, int, float)) else None)
    logger = _stringify_field(logger_val) if logger_val is not None else None
    stack_trace = _stringify_field(stack_val) if stack_val is not None else None

    if msg_val is not None:
        message = _stringify_field(msg_val)
    elif stack_trace is not None:
        message = stack_trace.splitlines()[-1] if stack_trace.splitlines() else stack_trace
    else:
        message = stripped

    fields: dict[str, str] = {}
    for k, v in raw_dict.items():
        fields[k] = _stringify_field(v)

    exc_type = extract_exception_from_text(stack_trace) or extract_exception_from_text(message)
    if level is LogLevel.UNKNOWN and (exc_type is not None or "error" in raw_dict):
        level = LogLevel.ERROR

    return LogRecord(
        line_number=line_number,
        end_line_number=line_number,
        raw=line,
        message=message,
        level=level,
        timestamp=timestamp,
        logger=logger,
        format=LogFormat.JSONL,
        fields=fields,
        stack_trace=stack_trace,
        exception_type=exc_type,
    )


def _unescape_logfmt(value: str) -> str:
    return value.replace(r"\"", '"').replace(r"\n", "\n").replace(r"\t", "\t").replace(r"\\", "\\")


def _try_parse_logfmt(line: str, line_number: int) -> LogRecord | None:
    stripped = line.strip()
    if "=" not in stripped or stripped.startswith("{"):
        return None

    matches = list(_LOGFMT_PAIR_RE.finditer(stripped))
    if len(matches) < 2:
        return None

    # Ensure matched key=value tokens cover the entire line cleanly
    covered = "".join(m.group(0) for m in matches)
    if covered.strip() != stripped:
        return None

    pairs: dict[str, object] = {}
    fields: dict[str, str] = {}
    for match in matches:
        key = match.group("key")
        qval = match.group("qval")
        val = _unescape_logfmt(qval) if qval is not None else match.group("uval")
        pairs[key] = val
        fields[key] = val

    _, ts_val = _lookup_first(pairs, _TS_KEYS)
    _, lvl_val = _lookup_first(pairs, _LEVEL_KEYS)
    _, msg_val = _lookup_first(pairs, _MSG_KEYS)
    _, logger_val = _lookup_first(pairs, _LOGGER_KEYS)
    _, stack_val = _lookup_first(pairs, _STACK_KEYS)

    # Require at least one recognized log key so arbitrary "a=1 b=2" text isn't misparsed
    if all(v is None for v in (ts_val, lvl_val, msg_val, logger_val)):
        return None

    timestamp = parse_timestamp_value(ts_val)
    level = LogLevel.parse(lvl_val if isinstance(lvl_val, str) else None)
    logger = str(logger_val) if logger_val is not None else None
    stack_trace = str(stack_val) if stack_val is not None else None
    message = str(msg_val) if msg_val is not None else stripped
    exc_type = extract_exception_from_text(stack_trace) or extract_exception_from_text(message)

    return LogRecord(
        line_number=line_number,
        end_line_number=line_number,
        raw=line,
        message=message,
        level=level,
        timestamp=timestamp,
        logger=logger,
        format=LogFormat.LOGFMT,
        fields=fields,
        stack_trace=stack_trace,
        exception_type=exc_type,
    )


def _extract_logger_and_message(rest: str) -> tuple[str | None, str]:
    text = rest.strip()
    bracket = _BRACKET_LOGGER_RE.match(text)
    if bracket:
        return bracket.group("logger"), bracket.group("msg").strip()

    colon = _COLON_LOGGER_RE.match(text)
    if colon:
        candidate = colon.group("logger")
        # Avoid treating an exception class name like "ValueError: bad input" as a logger
        if not _EXCEPTION_NAME_RE.fullmatch(candidate):
            return candidate, colon.group("msg").strip()

    return None, text


def _try_parse_timestamped_text(line: str, line_number: int) -> LogRecord | None:
    iso_match = _ISO_LOG_RE.match(line)
    if iso_match:
        timestamp = parse_timestamp_value(iso_match.group("ts"))
        rest = iso_match.group("rest").strip()
        level = LogLevel.UNKNOWN
        logger: str | None = None

        lvl_match = _LEADING_LEVEL_RE.match(rest)
        if lvl_match:
            level = LogLevel.parse(lvl_match.group("level"))
            rest = (lvl_match.group("rest") or "").strip()
            logger, message = _extract_logger_and_message(rest)
        else:
            # Handle "[logger] LEVEL message" ordering
            bracket = _BRACKET_LOGGER_RE.match(rest)
            if bracket:
                possible_after = bracket.group("msg").strip()
                lvl_after = _LEADING_LEVEL_RE.match(possible_after)
                if lvl_after:
                    logger = bracket.group("logger")
                    level = LogLevel.parse(lvl_after.group("level"))
                    message = (lvl_after.group("rest") or "").strip()
                else:
                    logger = bracket.group("logger")
                    message = possible_after
            else:
                logger, message = _extract_logger_and_message(rest)

        exc_type = extract_exception_from_text(message)
        return LogRecord(
            line_number=line_number,
            end_line_number=line_number,
            raw=line,
            message=message,
            level=level,
            timestamp=timestamp,
            logger=logger,
            format=LogFormat.TEXT,
            exception_type=exc_type,
        )

    syslog_match = _SYSLOG_RE.match(line)
    if syslog_match:
        timestamp = parse_timestamp_value(syslog_match.group("ts"))
        logger = syslog_match.group("logger")
        rest = syslog_match.group("rest").strip()
        level = LogLevel.UNKNOWN
        message = rest

        lvl_match = _LEADING_LEVEL_RE.match(rest)
        if lvl_match:
            level = LogLevel.parse(lvl_match.group("level"))
            message = (lvl_match.group("rest") or "").strip()

        fields = {"host": syslog_match.group("host")}
        exc_type = extract_exception_from_text(message)
        return LogRecord(
            line_number=line_number,
            end_line_number=line_number,
            raw=line,
            message=message,
            level=level,
            timestamp=timestamp,
            logger=logger,
            format=LogFormat.TEXT,
            fields=fields,
            exception_type=exc_type,
        )

    return None


def _try_parse_level_prefixed_text(line: str, line_number: int) -> LogRecord | None:
    if line[:1].isspace():
        return None
    lvl_match = _LEADING_LEVEL_RE.match(line.strip())
    if not lvl_match:
        return None
    level = LogLevel.parse(lvl_match.group("level"))
    rest = (lvl_match.group("rest") or "").strip()
    if not rest:
        return None
    logger, message = _extract_logger_and_message(rest)
    exc_type = extract_exception_from_text(message)
    return LogRecord(
        line_number=line_number,
        end_line_number=line_number,
        raw=line,
        message=message,
        level=level,
        timestamp=None,
        logger=logger,
        format=LogFormat.TEXT,
        exception_type=exc_type,
    )


def _try_parse_new_record(line: str, line_number: int) -> LogRecord | None:
    return (
        _try_parse_jsonl(line, line_number)
        or _try_parse_logfmt(line, line_number)
        or _try_parse_timestamped_text(line, line_number)
    )


class StreamParser:
    """Incremental multi-line log parser that folds stack traces into LogRecords."""

    def __init__(self) -> None:
        self._current: LogRecord | None = None
        self._in_py_traceback: bool = False
        self._py_tb_has_exception: bool = False
        self._py_tb_awaiting_chain_tb: bool = False
        self._stack_lines: list[str] = []
        self._raw_lines: list[str] = []

    def _finalize_current(self) -> LogRecord | None:
        if self._current is None:
            return None
        record = self._current
        record.raw = "\n".join(self._raw_lines)
        if self._stack_lines:
            stack_text = "\n".join(self._stack_lines)
            if record.stack_trace:
                record.stack_trace = f"{record.stack_trace}\n{stack_text}"
            else:
                record.stack_trace = stack_text
        if record.exception_type is None:
            record.exception_type = extract_exception_from_text(
                record.stack_trace
            ) or extract_exception_from_text(record.message)
        if record.message == "Traceback (most recent call last):" and self._stack_lines:
            # Promote the final exception line as the primary message for standalone tracebacks
            for stack_line in reversed(self._stack_lines):
                stripped = stack_line.strip()
                if stripped and not stripped.startswith(("File ", "^", "~")):
                    record.message = stripped
                    break

        self._current = None
        self._in_py_traceback = False
        self._py_tb_has_exception = False
        self._py_tb_awaiting_chain_tb = False
        self._stack_lines = []
        self._raw_lines = []
        return record

    def _start_record(self, record: LogRecord, *, in_py_tb: bool = False) -> None:
        self._current = record
        self._in_py_traceback = in_py_tb
        self._py_tb_has_exception = False
        self._py_tb_awaiting_chain_tb = False
        self._raw_lines = [record.raw]
        self._stack_lines = [record.raw] if in_py_tb else []

    def _append_continuation(self, line: str, line_number: int, *, is_stack: bool) -> None:
        assert self._current is not None
        self._current.end_line_number = line_number
        self._raw_lines.append(line)
        if is_stack:
            self._stack_lines.append(line)
        else:
            self._current.message = f"{self._current.message}\n{line.strip()}"

    def feed_line(self, raw_line: str, line_number: int) -> LogRecord | None:
        """Feed one line and return a completed LogRecord if the previous record closed."""
        line = raw_line.rstrip("\r\n")

        # Blank lines inside a Python traceback may precede a chained exception banner
        if not line.strip():
            if self._current is not None and self._in_py_traceback:
                return None
            return self._finalize_current()

        # Detect start of a Python traceback
        if _PY_TB_START_RE.match(line):
            if self._current is not None and self._py_tb_awaiting_chain_tb:
                self._py_tb_awaiting_chain_tb = False
                self._py_tb_has_exception = False
                self._append_continuation(line, line_number, is_stack=True)
                return None

            if self._current is not None and not self._in_py_traceback and not self._stack_lines:
                # Attach traceback to the preceding log entry (e.g., logging.exception)
                self._in_py_traceback = True
                self._py_tb_has_exception = False
                self._append_continuation(line, line_number, is_stack=True)
                if self._current.level is LogLevel.UNKNOWN:
                    self._current.level = LogLevel.ERROR
                return None

            completed = self._finalize_current()
            tb_record = LogRecord(
                line_number=line_number,
                end_line_number=line_number,
                raw=line,
                message=line,
                level=LogLevel.ERROR,
                format=LogFormat.TEXT,
            )
            self._start_record(tb_record, in_py_tb=True)
            return completed

        # Check if this line clearly starts a brand-new structured or timestamped log record
        new_record = _try_parse_new_record(line, line_number)
        if new_record is not None:
            completed = self._finalize_current()
            self._start_record(new_record)
            return completed

        # Handle active Python traceback continuation
        if self._current is not None and self._in_py_traceback:
            if _PY_TB_CHAIN_RE.match(line):
                self._py_tb_has_exception = False
                self._py_tb_awaiting_chain_tb = True
                self._append_continuation(line, line_number, is_stack=True)
                return None
            if _PY_TB_FRAME_RE.match(line) or line[:1].isspace() or _PY_TB_GROUP_RE.match(line):
                self._append_continuation(line, line_number, is_stack=True)
                return None
            if not self._py_tb_has_exception:
                # Exception line ending the traceback (e.g. "ValueError: bad value")
                self._py_tb_has_exception = True
                self._append_continuation(line, line_number, is_stack=True)
                exc = extract_exception_from_text(line)
                if exc:
                    self._current.exception_type = exc
                return None
            # After the exception line, check if another chained marker or stack frame follows;
            # otherwise fall through to start a new record.

        # Handle stack-trace continuation or indented continuation for any active record
        if self._current is not None and (_STACK_CONT_RE.match(line) or line[:1].isspace()):
            is_stack = bool(_STACK_CONT_RE.match(line)) or bool(self._stack_lines)
            self._append_continuation(line, line_number, is_stack=is_stack)
            return None

        # Level-prefixed plain text (e.g. "ERROR: disk full")
        level_record = _try_parse_level_prefixed_text(line, line_number)
        if level_record is not None:
            completed = self._finalize_current()
            self._start_record(level_record)
            return completed

        # Unrecognized standalone plain-text line -> start a new UNKNOWN/TEXT record
        completed = self._finalize_current()
        exc_type = extract_exception_from_text(line)
        level = LogLevel.ERROR if exc_type is not None else LogLevel.UNKNOWN
        plain_record = LogRecord(
            line_number=line_number,
            end_line_number=line_number,
            raw=line,
            message=line.strip(),
            level=level,
            format=LogFormat.TEXT,
            exception_type=exc_type,
        )
        self._start_record(plain_record)
        return completed

    def flush(self) -> LogRecord | None:
        """Flush any buffered LogRecord at EOF."""
        return self._finalize_current()


def parse_lines(lines: Iterable[str], *, start_line: int = 1) -> Iterator[LogRecord]:
    """Parse an iterable of text lines into multi-line-aware LogRecords."""
    parser = StreamParser()
    for line_number, line in enumerate(lines, start=start_line):
        record = parser.feed_line(line, line_number)
        if record is not None:
            yield record
    trailing = parser.flush()
    if trailing is not None:
        yield trailing


def _is_gzip_file(path: Path) -> bool:
    if path.suffix.lower() == ".gz":
        return True
    try:
        with path.open("rb") as handle:
            magic = handle.read(2)
        return magic == b"\x1f\x8b"
    except OSError:
        return False


@contextmanager
def open_log_source(source: str | Path, *, stdin: TextIO | None = None) -> Iterator[TextIO]:
    """Open a plain log file, gzip-compressed archive, or stdin ('-')."""
    if str(source) == "-":
        yield stdin if stdin is not None else sys.stdin
        return

    path = Path(source)
    if not path.exists():
        raise TracefoldError(f"Log file not found: {path}")
    if path.is_dir():
        raise TracefoldError(f"Expected a log file, got a directory: {path}")

    try:
        if _is_gzip_file(path):
            with gzip.open(path, mode="rt", encoding="utf-8", errors="replace") as gz_handle:
                yield gz_handle
        else:
            with path.open(mode="r", encoding="utf-8", errors="replace") as txt_handle:
                yield txt_handle
    except OSError as exc:
        raise TracefoldError(f"Failed to read {path}: {exc}") from exc


def parse_file(source: str | Path, *, stdin: TextIO | None = None) -> Iterator[LogRecord]:
    """Stream LogRecords from a file path, .gz archive, or '-' for stdin."""
    with open_log_source(source, stdin=stdin) as handle:
        yield from parse_lines(handle)
