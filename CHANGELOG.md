# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-12-14

### Added

- Multi-line streaming log parser supporting JSONL, logfmt, ISO-8601/Python text logs, syslog-style logs, `.gz` compressed archives, and `stdin` (`-`).
- Automatic multi-line grouping for Python tracebacks (including chained exceptions) and indented Java/Go/Node/Python stack frames.
- Deterministic error fingerprinting and clustering (`ErrorCluster`) normalizing UUIDs, ISO timestamps, hex addresses, IPv4/IPv6 addresses, numeric IDs, line numbers, and quoted dynamic tokens.
- CLI subcommands:
  - `tracefold summary` for ranked error/warning cluster reports.
  - `tracefold filter` for multi-line-aware level, time-window, regex, structured field, and record-context filtering.
  - `tracefold stats` for log health overview with severity distribution bar chart and top loggers.
  - `tracefold tail` for inspecting trailing records and following live log files.
- Terminal, JSON, Markdown, and raw formatters with `NO_COLOR`, TTY detection, and ASCII fallback for non-UTF-8 consoles.
- Stable exit codes (`0`, `1`, `2`) and `--fail-on-error` support for CI pipelines.
