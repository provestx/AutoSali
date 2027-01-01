# AutoSali 0.6.17 · 构建 53

AutoSali 在 Mac 上使用 **ProvMO 0.2.2** 评估 OKX 永续合约。只支持官方模拟盘和虚拟资金。

## 使用 ProvMO 0.2.2

1. 在「ProvMO」点击「检查模型」。如果尚未安装，点击「安装模型」并确认。已经安装并验证的版本无需重装。安装不会启动交易。
2. 在「模拟盘会话」验证模拟账户。只想记录账户变化时选择「仅观察专户」。要模拟交易，选择「ProvMO 0.2.2 模拟交易」和「使用此模型」，设置席位上限，查看「策略详情」并确认启动。
3. 启动后用历史行情和实时数据准备 96 个周期。历史信号不会触发委托。每 15 分钟评估一次，满足条件时可以自动提交模拟委托。多空仓位可能无法同时成交，扣费后可能亏损。
4. 「信号筛选」显示本次会话最近记录的交易计划。「委托与成交」显示实际回执。「持仓与收尾」用于核对持仓、保护和待处理委托。暂停或关闭窗口后仍需核对账户。
5. 「模拟盘观察」和「资金复盘」只显示能核实属于 0.2.2 的会话。可按会话或北京时间日期导出。缺少确切版本的历史记录仍在本机，不会按预测周期推断归属。

## 在 Mac 上开始

需要 Apple 芯片 Mac、macOS 14 或以上版本和 Swift 5.10 或以上命令行开发工具。请使用 OKX 模拟盘 API，切勿提供实盘凭据。凭据仅在本机配置。

安装前请在[对应版本页面](https://github.com/provestx/AutoSali/releases/tag/v0.6.17)核对完整包 `AutoSali-0.6.17.zip` 和 SHA-256。解压到新目录后双击 `start.command`。应用未经 Apple 公证。

已有安装请先在原版结束会话，确认没有遗留持仓、挂单、保护单或待确认的回执，导出需要的历史记录并备份。在「更新中心 → 软件更新」检查目标为 0.6.17，再确认安装。原会话不会自动切换模型。

**保留预热进度**　使用同一系统用户、同一数据目录启动。保留原安装、数据库、备份和行情缓存。启动新会话后会验证并复用兼容的历史分钟线、结算记录和已完成的复算，补齐缺失数据。滚动时间窗口会变化，进度可能短暂回落。不要删除 release 或手工修改版本记录。

[安装与更新](docs/Mac使用与更新.md) · [更新与迁移](docs/更新与迁移.md) · [开发进度](DEVELOPMENT.md) · [验收记录](docs/验收记录.md)

## 开发者验证路径

如只在自己的 Mac 上检查原生客户端，可先在 `macos` 下执行 `/bin/bash verify.command`。脚本使用本机开发工具、临时套接字和冻结快照，结果保存在同目录的 `AutoSali-report-*.zip`。无需配置 XCTest、交易所或数据库。具体范围见 [Mac 实机验收](macos/README.md)。

开发验证需要 Python 3.12 和 uv。以下命令在仓库根目录执行，离线回放不用密钥、不依赖数据库。第一次安装依赖需要网络。探针只读取交易所公开时间和合约。

```bash
uv sync --locked --python 3.12 --extra local --extra research
uv run --locked --extra local --extra research ruff check src tests scripts
uv run --locked --extra local --extra research pytest -q
uv run --locked --extra local --extra research autosali replay
uv run --locked --extra local --extra research autosali probe
```

未设置专用测试库时，pytest 会跳过 PostgreSQL 集成用例。完整测试请固定 Python 3.12，并保留 `--extra local --extra research`。安装 Swift 后可用 `uv run --locked --extra local --extra research python scripts/verify_link.py` 创建临时数据库并串联测试。附加 `--github` 核对两仓与在线下载。CLI 的 `--help` 列出全部命令。退出码 0 表示本次命令完成，1 表示运行失败或存在待核实项，2 表示参数或环境被拒绝。退出码不能授权交易。

## 数据库与后台

使用 PostgreSQL 16 或兼容版本。以下示例假设当前用户有可用的本机 PostgreSQL 实例和建库权限。若库已存在，跳过对应的建库命令。业务表由版本化迁移创建，研究、管理与测试库须隔离。

```bash
createdb autosali_demo
createdb autosali_research
createdb autosali_test
export AUTOSALI_DSN=postgresql:///autosali_demo
export AUTOSALI_RESEARCH_DSN=postgresql:///autosali_research
export AUTOSALI_TEST_DSN=postgresql:///autosali_test
uv run --locked --extra local --extra research autosali init-db
uv run --locked --extra local --extra research pytest -q
uv run --locked --extra local --extra research autosali survey
uv run --locked --extra local --extra research autosali watch BTC-USDT-SWAP ETH-USDT-SWAP SOL-USDT-SWAP --seconds 110
```

- `observe` 每六小时更新公开名单，逐小时重算已收盘评分。`drill` 持久化多空两次离线演练。两条命令仅使用本地状态和公开数据。
- `survey` 核对公告线索、过去七日成交额和五档盘口，保留排除原因。公开观察名单不能当作账户币池。
- `watch` 订阅四类模拟行情，校验收盘、补缺、去重并写入心跳。传 `--seconds 0` 持续运行，按 Control-C 停止。最多支持同时观察 36 个合约，容纳 30 币、BTC 和池外余仓时应按实际去重数量分配订阅。
- `audit` 汇总当次只读证据。未配置专户时执行 `uv run --locked --extra local --extra research autosali audit` 应返回待核实和退出码 1。真实模拟只读核查步骤见[运行说明](docs/运行与验收.md)。
- 另开终端，在同样的数据库环境中执行 `uv run --locked --extra local --extra research autosali manage`。默认只使用本机 Unix 套接字，管理进程不托管行情进程。使用 `uv run --locked --extra local --extra research autosali guard --once --market` 核查两者心跳，邮件默认关闭。
- Mac 原生入口为 [Swift 包](macos/Package.swift)。无后台时可查看脱敏研究快照。连接后台后以当前服务数据为准。只有专用设置表单接收模拟盘专用凭据，单独保存在本机钥匙串。

## 复跑历史研究

普通模拟站历史接口与全市场官方日包使用独立数据源。以下第一条只补模拟行情库，后四条复现本轮日包回放。区间以 UTC 毫秒表示，日包按 UTC+8 日界左闭右开。建议预留至少 5 GB 可用空间。默认归档位于 `data/history`，结果位于 `reports/study`，两者均已从版本库排除。

```bash
uv run --locked --extra local --extra research autosali archive BTC-USDT-SWAP --bar all --mark --days 7
uv run --locked --extra local --extra research autosali history --start 1791993600000 --end 1798041600000
uv run --locked --extra local --extra research autosali prepare
uv run --locked --extra local --extra research autosali study train
uv run --locked --extra local --extra research autosali study holdout
uv run --extra research python scripts/verify_study.py
```

可用 `AUTOSALI_ARCHIVE`、`AUTOSALI_REPORTS`、`AUTOSALI_AUDIT` 指向各自独立的目录。Mac 内置 v3 冻结研究摘要，本版仅附审计表。若另有完整的研究归档，可把 `AUTOSALI_REPORTS` 指向解压后包含 `前段.json` 和 `保留期.json` 的目录，再启动管理服务。重复调用保留期命令读取已有结果，不能据此迭代调参。数据或规则发生变化须另留未用样本。

## 验收边界

[系统定稿](01-OKX动态币池全天候自动交易系统.md)与[候选参数和验收矩阵](02-OKX模拟盘候选参数与验收矩阵.md)是业务依据。回放采用有限历史样本与撮合代理。九组保留期均为负，真实保护连续性、账户资格、交易成本和秒级执行均缺证据。现有结果不足以启用任何候选参数。没有执行模拟盘下单、实盘操作或生产部署。
