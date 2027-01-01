# AutoSali 0.6.26 · 构建 62

进入「模拟盘会话」后会自动载入已安装的模型。需要更换策略时再点「检查策略目录」。目录刷新或读取失败不影响已选策略的预算设置和启动确认。实际启动时，后台会重新核对授权、账户和未决记录。详见[独立模拟模块](docs/独立模拟模块.md)。

「行情与评估」分别列出已收盘分钟行情、结算、历史行情、96 个周期的风险基准、连续估值和最新一分钟。尚未收到数据时显示等待。预测与决策按轮次核对，委托是否成交请查看回执。

AutoSali 在 Apple 芯片 Mac 上使用 ProvMO 0.2.2 评估 OKX 永续合约。仅支持官方模拟盘。请从[正式发行页](https://github.com/provestx/AutoSali/releases/tag/v0.6.26)下载，或使用更新中心升级。请参阅[报价核验](docs/报价核验.md)和[开仓诊断](docs/开仓诊断.md)。

主动启动官方模拟组合会话后自动[采集公开行情](docs/公开行情被动采集.md)，可以单独暂停。升级本身不会启动模拟交易。

请在更新中心核对安装目标为 0.6.26。手动安装时，核对完整包 `AutoSali-0.6.26.zip` 与[正式发行页](https://github.com/provestx/AutoSali/releases/tag/v0.6.26)提供的校验值。

[原仓优先](docs/模拟探索候选.md)需要策略和模型分别授权，再由用户明确开启。每轮开始时已达占用目标就不再补仓。每 15 分钟重新决定是否继续持有，不设固定持仓总时长。历史研究对照在常规和压力情景下均亏损，当前执行规则的回放结果须单独核对。

## 开始模拟

1. 首次安装时，在「ProvMO」检查更新，核对版本并确认安装。会话使用启动时确认的模型和策略。
2. 验证模拟账户。只记录账户变化时选择观察。需要模拟交易时选择「模拟交易」，核对席位、风险与策略详情，再点「核对并启动…」。
3. 每 15 分钟评估一次。查看本轮实际使用的历史周期、估值和信号筛选结果。历史预测仅供风险检查。满足条件后才可能提交模拟委托，两边可能无法同时成交。
4. 在「委托与成交」核对实际回执。结束会话后核对剩余仓位、挂单和保护单。按会话或北京时间日期导出，查找以前的记录可选择全部会话。

## 更新和预热

正式更新前先结束会话，确认没有遗留仓位、委托或待确认回执并备份。沿用同一系统用户和数据目录，保留数据库、模型、行情缓存与原安装。软件和模型可分别更新。新会话会校验分钟行情、结算记录、历史预测和连续估值。首次升级可能需要重新计算 96 个周期，已有行情仍可复用。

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
