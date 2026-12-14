# tracefold

[![CI](https://github.com/PC-LHC1222/tracefold/actions/workflows/ci.yml/badge.svg)](https://github.com/PC-LHC1222/tracefold/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

English | [简体中文](README.zh-CN.md)

**tracefold** is a zero-runtime-dependency Python 3.11+ CLI for multi-line log and stack-trace triage. It automatically detects JSONL, logfmt, Python tracebacks, and timestamped plain-text logs, folds multi-line stack traces into cohesive records, fingerprints recurring failures, and outputs clean terminal, JSON, or Markdown reports.

## Features

- **Zero runtime dependencies** — pure Python standard library (`>=3.11`), works anywhere without installing heavy observability stacks.
- **Multi-format auto-detection** — seamlessly parses JSONL (with common aliases like `ts`/`time`/`@timestamp`, `lvl`/`severity`, `msg`/`error`, `logger`/`service`), `logfmt`, ISO-8601 / Python logging text, and syslog-style logs—even mixed in the same stream.
- **Multi-line & stack-trace aware** — groups Python tracebacks (`Traceback (most recent call last):` through chained exceptions) and indented Java/Go/Node/Python stack frames into a single `LogRecord` instead of splitting them across lines.
- **Deterministic error fingerprinting & clustering** — normalizes UUIDs, ISO timestamps, hex pointers, IPv4/IPv6 addresses, numeric IDs, line numbers, and quoted dynamic values into stable placeholders (`<UUID>`, `<HEX>`, `<IP>`, `<NUM>`, etc.) to rank recurring issues.
- **Compressed & streaming input** — reads plain `.log`/text files, `.gz` gzip-compressed archives, and `stdin` (`-`).
- **CI-friendly & terminal-safe** — supports `terminal`, `json`, `markdown`, and `raw` outputs, respects `NO_COLOR` and TTY detection, falls back cleanly to ASCII on non-UTF-8 Windows consoles, and provides predictable exit codes (`0`, `1`, `2`).

## Installation

```bash
pip install tracefold
```

Or install from source in editable mode:

```bash
git clone https://github.com/PC-LHC1222/tracefold.git
cd tracefold
pip install -e ".[dev]"
```

## Quick Start

### 1. Summarize recurring errors (`summary`)

Rank top recurring warnings and errors by fingerprint:

```bash
tracefold summary app.log
tracefold summary app.log.gz --top 10 --level ERROR --min-count 2
tracefold summary app.log --since 2h --format markdown
cat app.log | tracefold summary - --format json --fail-on-error
```

### 2. Multi-line-aware filtering (`filter`)

Filter records while keeping entire stack traces intact, with record-level context:

```bash
tracefold filter app.log --level ERROR --before 1 --after 1
tracefold filter app.log --since 30m --match "timeout|refused" --exclude "healthcheck"
tracefold filter app.log --field service=billing --field env=prod --format json
tracefold filter app.log --level =WARNING --format raw
```

> Relative durations (`30s`, `30m`, `2h`, `7d`, `1h30m`) in `--since` and `--until` are resolved relative to the **latest timestamp** found in the input stream.

### 3. Log health overview (`stats`)

Inspect record counts, format mix, severity distribution with an ASCII/Unicode bar chart, time span, error rate, and busiest loggers:

```bash
tracefold stats app.log
tracefold stats app.log.gz --since 24h --format markdown
tracefold stats app.log --format json --fail-on-error
```

### 4. Colorized live tailing (`tail`)

Inspect the latest records and optionally follow new log entries as they arrive (with rotation/truncation detection):

```bash
tracefold tail app.log -n 30
tracefold tail app.log -f --level WARNING --match "db"
tracefold tail app.log -f --poll-interval 0.5 --no-color
```

## Exit Codes

| Code | Meaning |
|------|---------|
| `0`  | Success |
| `1`  | No matches found (`filter`), or error threshold triggered via `--fail-on-error` |
| `2`  | Usage error, unreadable file / I/O failure, or invalid regex / timestamp / filter expression |

## Python API

`tracefold` can also be imported as a typed library:

```python
from tracefold import compute_stats, parse_file, summarize_records

records = list(parse_file("app.log"))
clusters = summarize_records(records, top=5)
stats = compute_stats(records)
print(stats.error_rate, len(clusters))
```

## Development

```bash
ruff check src tests
ruff format --check src tests
mypy src
pytest --cov=tracefold --cov-report=term-missing
```

## Contributing

Contributions are welcome! Please read [CONTRIBUTING.md](CONTRIBUTING.md) and our [Code of Conduct](CODE_OF_CONDUCT.md) before submitting a pull request.

## Security

Please review [SECURITY.md](SECURITY.md) for reporting security vulnerabilities.

## License

MIT — see [LICENSE](LICENSE).
