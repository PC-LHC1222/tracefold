# tracefold

[![CI](https://github.com/PC-LHC1222/tracefold/actions/workflows/ci.yml/badge.svg)](https://github.com/PC-LHC1222/tracefold/actions/workflows/ci.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

[English](README.md) | 简体中文

**tracefold** 是一个零运行时依赖的 Python 3.11+ 命令行工具，专为多行日志与堆栈跟踪（stack trace）的快速分诊而设计。它可自动识别 JSONL、logfmt、Python 异常堆栈以及带时间戳的纯文本日志，将多行堆栈折叠为完整记录，对重复故障生成稳定指纹并聚类，并输出清晰的终端、JSON 或 Markdown 报告。

## 核心特性

- **零运行时依赖** — 仅使用 Python 标准库（`>=3.11`），开箱即用。
- **多格式自动识别** — 自动解析 JSONL（兼容 `ts`/`time`/`@timestamp`、`lvl`/`severity`、`msg`/`error`、`logger`/`service` 等常见字段别名）、`logfmt`、ISO-8601/Python 标准文本日志以及 syslog 风格日志，支持同一日志流中混合格式。
- **多行与堆栈感知** — 将 Python 异常堆栈（从 `Traceback (most recent call last):` 到链式异常末尾）以及缩进的 Java/Go/Node/Python 堆栈帧折叠为单条 `LogRecord`，避免传统逐行过滤截断堆栈。
- **确定性错误指纹与聚类** — 自动将 UUID、ISO 时间戳、十六进制地址（`0x...`）、IPv4/IPv6、长数字 ID、源码行号和动态引号内容归一化为稳定占位符（`<UUID>`、`<HEX>`、`<IP>`、`<NUM>` 等），聚合重复告警与报错。
- **支持压缩文件与标准输入** — 原生读取 `.log`/文本文件、`.gz` 压缩日志与标准输入（`-`）。
- **CI 友好与终端兼容** — 支持 `terminal`、`json`、`markdown`、`raw` 输出格式，遵循 `NO_COLOR` 与 TTY 检测，在非 UTF-8 Windows 控制台自动降级为 ASCII 字符，提供稳定的退出码（`0` / `1` / `2`）。

## 安装

```bash
pip install tracefold
```

或从源码以开发模式安装：

```bash
git clone https://github.com/PC-LHC1222/tracefold.git
cd tracefold
pip install -e ".[dev]"
```

## 快速上手

### 1. 错误聚类摘要（`summary`）

按出现频次对高频错误与警告进行排序：

```bash
tracefold summary app.log
tracefold summary app.log.gz --top 10 --level ERROR --min-count 2
tracefold summary app.log --since 2h --format markdown
cat app.log | tracefold summary - --format json --fail-on-error
```

### 2. 多行日志过滤（`filter`）

按级别、时间窗口、正则与结构化字段过滤，完整保留异常堆栈与记录级上下文：

```bash
tracefold filter app.log --level ERROR --before 1 --after 1
tracefold filter app.log --since 30m --match "timeout|refused" --exclude "healthcheck"
tracefold filter app.log --field service=billing --field env=prod --format json
tracefold filter app.log --level =WARNING --format raw
```

> `--since` 与 `--until` 中的相对时间（如 `30s`、`30m`、`2h`、`7d`、`1h30m`）基于输入日志流中的**最新记录时间戳**进行计算。

### 3. 日志健康概览（`stats`）

查看总记录数、格式分布、严重级别条形图、时间跨度、错误率及活跃组件排行：

```bash
tracefold stats app.log
tracefold stats app.log.gz --since 24h --format markdown
tracefold stats app.log --format json --fail-on-error
```

### 4. 实时日志追踪（`tail`）

查看末尾记录并支持持续追踪新增日志（自动处理文件截断与轮转）：

```bash
tracefold tail app.log -n 30
tracefold tail app.log -f --level WARNING --match "db"
tracefold tail app.log -f --poll-interval 0.5 --no-color
```

## 退出码约定

| 退出码 | 含义 |
|--------|------|
| `0`    | 执行成功 |
| `1`    | 未匹配到任何记录（`filter`），或在启用 `--fail-on-error` 时检测到错误 |
| `2`    | 参数用法错误、文件 I/O 错误，或无效的正则表达式 / 时间戳 / 字段条件 |

## 本地开发与验证

```bash
ruff check src tests
ruff format --check src tests
mypy src
pytest --cov=tracefold --cov-report=term-missing
```

## 参与贡献

欢迎提交 Issue 与 Pull Request！请先阅读 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md)。

## 安全说明

如发现安全漏洞，请参考 [SECURITY.md](SECURITY.md) 中的流程进行报告。

## 开源协议

本项目基于 MIT 协议开源，详见 [LICENSE](LICENSE)。
