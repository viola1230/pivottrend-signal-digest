# PivotTrend Signal Digest

把 Telegram 群 **PivotTrend Live** 发布的信号册 PDF 拉取到本地，解析进 SQLite，并按自选列表生成中文或英文的信号汇总。

输出包含信号变化、方向、Fit、胜率、t-N、收线状态、两根止损、距信号价、过线判断、回撤入场区、持仓警示、全市场新过线信号及可选图表。默认生成自包含 HTML，同时输出 JSON；Markdown 可选。

> 仅供信息参考，不构成投资建议。本项目不会下单、修改订单或向 Telegram 群发送消息。

## 特性

- Telegram 增量下载，只处理新的 PivotTrend PDF。
- PDF → 文本 → SQLite，保留信号快照与状态变化。
- 中文、英文和自定义时区。
- 自选列表、可选持仓列表及标的别名。
- 6H 以上与 2H–4H 分档过线门槛。
- Fit ≥ 50 异常值、Fit < 1 无优势和信号有效期规则。
- 两根止损、距信号价、ADR22 与 2×ADR 止损检查。
- 新信号、翻向、越止损、收线、过线变化与信号消失检测。
- 自包含 HTML、JSON，以及可选 Markdown。
- 兼容 Claude Code Skills 与 Codex Skills。

## 安全设计

- Telegram 文件名必须是安全 basename；拒绝绝对路径、目录穿越和路径分隔符。
- Telegram 拉取失败时默认中止，避免发布可能过期的汇总。
- PDF 清理默认关闭；只有显式设置 `PURGE_PDFS=1` 才会永久删除过期副本。
- YAML 使用安全解析；外部命令使用参数数组，不通过 shell 拼接 PDF 内容。
- Telegram session 登录后设置为仅当前用户可读写。

Telegram session 等同于账号凭证。不要上传 `config.yaml`、`.env`、`data/`、`out/`、PDF、SQLite 数据库或 `*.session` 文件。本仓库的 `.gitignore` 已排除这些内容。

## 系统要求

- Python 3.10+
- macOS、Linux，或 Windows WSL
- Poppler：`pdftotext` 与 `pdftoppm`
- 已加入 PivotTrend Live 的 Telegram 账号
- 从 [my.telegram.org](https://my.telegram.org/) 申请的 `api_id` 与 `api_hash`

安装 Poppler：

```bash
# macOS
brew install poppler

# Debian / Ubuntu / WSL
sudo apt-get update && sudo apt-get install -y poppler-utils
```

## 安装

### 从 GitHub Release 安装包安装

从 [Releases](https://github.com/viola1230/pivottrend-signal-digest/releases) 下载 `pivottrend-signal-digest-v1.0.0.zip` 和 `SHA256SUMS`，先验证完整性：

```bash
# macOS
shasum -a 256 -c SHA256SUMS

# Linux / WSL
sha256sum -c SHA256SUMS
```

验证通过后解压，把 `pivottrend-signal-digest` 整个目录复制到对应工具的 skills 目录。安装包不包含凭证、配置、Telegram session、PDF、数据库或生成结果。

### Codex

```bash
git clone --depth 1 https://github.com/viola1230/pivottrend-signal-digest.git \
  ~/.codex/skills/pivottrend-signal-digest
cd ~/.codex/skills/pivottrend-signal-digest
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.yaml config.yaml
```

### Claude Code

```bash
git clone --depth 1 https://github.com/viola1230/pivottrend-signal-digest.git \
  ~/.claude/skills/pivottrend-signal-digest
cd ~/.claude/skills/pivottrend-signal-digest
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp config.example.yaml config.yaml
```

如果当前工具尚未自动发现新 skill，请开启新的会话。

## 配置

编辑 `config.yaml`：

```yaml
language: zh
timezone: Asia/Shanghai

watchlist:
  - QQQ
  - NVDA
  - symbol: BTC
    aliases: [BINANCE:BTCUSDT]
  - symbol: XAU
    aliases: [CAPITALCOM:XAUUSD, OKX:XAUUSDT.P]

holdings: []
```

裸代码会匹配对应交易所代码；需要精确匹配时使用交易所前缀或 `aliases`。

建议通过环境变量提供 Telegram 凭证，不要写入配置文件：

```bash
export TG_API_ID='your_api_id'
export TG_API_HASH='your_api_hash'
export TG_PHONE='+your_phone_number'
```

## 首次 Telegram 登录

```bash
.venv/bin/python scripts/tg_pull.py --config config.yaml --login
```

在终端中输入 Telegram 发送的验证码；如果账号开启了两步验证，还需要输入 2FA 密码。登录会生成 `data/tg.session`。

不要把验证码、2FA 密码或 session 文件发给 AI、提交到 Git，或复制到不可信设备。

## 运行

正常联网运行：

```bash
./run_all.sh config.yaml
```

执行顺序为：

1. 从 Telegram 拉取新 PDF。
2. 使用 `pdftotext` 提取并解析新的 `_signals.PDF`。
3. 写入 SQLite 并重建信号事件。
4. 生成 HTML 与 JSON 汇总。

Telegram 拉取失败时整个运行会失败，不会继续发布旧数据。

### 离线运行

把已有 PDF 放入 `data/pdf/`，然后明确跳过 Telegram：

```bash
SKIP_PULL=1 ./run_all.sh config.yaml
```

### Markdown 输出

```bash
./run_all.sh config.yaml --format html,md
```

### PDF 清理

默认不会删除 PDF。只有确认 `paths.pdf_dir` 中存放的是可删除副本，并检查过 `ingest.retain_days` 后，才启用：

```bash
PURGE_PDFS=1 ./run_all.sh config.yaml
```

此操作会永久删除成功入库且超过保留期的 `_signals.PDF` 及对应整本 PDF。

## 输出

```text
out/latest.html              最新自包含 HTML
out/digest_<stamp>.html      带时间戳的 HTML
out/digest_latest.json       最新结构化 JSON
out/digest_<stamp>.json      带时间戳的 JSON
out/digest_latest.md         可选 Markdown
data/pivottrend.sqlite       本地信号数据库
data/state.json              上次汇总状态，用于变化检测
```

HTML 中的图表使用 base64 内嵌，可以直接移动或作为附件发送。

## 定时运行

Linux cron 示例，每天本地时间 10:00、15:00、23:00 运行：

```cron
0 10,15,23 * * * cd /path/to/pivottrend-signal-digest && ./run_all.sh config.yaml >> out/cron.log 2>&1
```

首次 Telegram 登录必须提前手动完成。定时任务不会交互式登录，也不会在拉取失败后继续生成汇总。

macOS 可使用 `launchd`；Claude Code 和 Codex 也可以通过各自的定时任务或自动化调用 `run_all.sh`。

## 项目结构

```text
SKILL.md                 Claude/Codex skill 指令
config.example.yaml      无凭证的示例配置
requirements.txt         锁定版本的 Python 依赖
run_all.sh               安全的 pull → ingest → digest runner
scripts/tg_pull.py       Telegram PDF 下载器
scripts/ingest.py        PDF 文本解析与 SQLite 入库
scripts/digest.py        HTML / Markdown / JSON 汇总
scripts/ptlib.py         阈值、标的解析与 ADR22
```

## 限制

- 只能读取 Telegram 账号已经加入的群。
- 册中没有的标的会显示“不在任何册中”，需要用户自行在群里使用 `/go`。
- 图表需要整本 PDF，仅有 `_signals.PDF` 时仍可生成表格和 JSON。
- ADR22 使用 Yahoo 公共日线；不可用时会跳过 2×ADR 检查，也可配置为 `off`。
- 不包含券商持仓、risk-on/off、宏观灯、共振分或双顶/二探形态。
- 本项目不验证财报日期；持有期内遇到财报时应另行核对。

## 隐私

仓库不应包含任何个人数据。发布前请确认不存在：

- Telegram `api_id`、`api_hash`、手机号或 session
- 持仓、账户或券商数据
- PivotTrend PDF 或解析文本
- SQLite 数据库、state 或生成的汇总

## 免责声明

本项目仅用于整理用户有权访问的信息，不提供投资建议，也不保证信号、价格、胜率、Fit、止损、ADR 或财报日期准确。任何交易决定与风险均由使用者自行承担。
