# AutoSali

**0.5.32 · 手动平仓后只读结案**　打开「模拟盘会话 → 核对手动平仓并结案…」。仅限已暂停执行、正在收尾的三分钟模拟场次。若旧版只剩一笔无交易所编号的只减仓请求，且本人已在欧易模拟盘手动平仓，请先在欧易确认无持仓、普通挂单和保护单，保留旧记录。更新后点击「验证连接」，等待原号复核，再选择只读结案。无需恢复交易授权。

两次只读核对原专户、原请求、近三天同币历史委托、独立平仓成交和空仓状态。仅在原请求仍查无记录、外部一笔逐仓只减仓完全成交、方向和逐笔合计均匹配时结束本机场次。原请求保持未知，外部成交不计为模型成交。证据不足时保留待核。不会补发或撤单。

按交易所委托号复查逐笔，区分记录生成与实际成交时刻。证据不齐时，按钮下方显示具体等待项。只支持官方模拟环境。

**0.5.30 · 欧易时间校准**　模拟盘自动采样交易所时间，签名、预测、持仓和收尾共用校准结果，不更改系统设置。「模拟盘会话 → 资金明细与时间记录」可查看最近偏差和采样不确定度。保留策略 0.4、组合并行只减仓及原编号复核。

面向 OKX 全球站模拟账户的 USDT 本位永续合约研究系统。Python 后台负责行情、模拟专户接入与隔离账本，PostgreSQL 保存可回放记录，SwiftUI 管理端单独运行。

**AutoSali 0.5.32 · 三分钟组合模拟探索。** 分批扫描专户可用 USDT 永续，首页显示覆盖、信号和回执。BTC、ETH 以外为未验证外推。 [ProvMO 0.1 双周期](docs/三分钟模拟探索.md) 使用真实 180 秒目标，Daily 0.1 保持 24 小时。默认仅观察。双周期通过已有私仓授权一键安装。三分钟探索须单独确认，签名策略 3.0.0 可选最多五个币种分别单向持仓，仅在 OKX 官方模拟盘以虚拟资金运行。10 bp 对照独立记录，未证明优势。支持[专户核验](docs/模拟盘会话界面.md)和[主动脱敏导出](docs/模拟盘研究导出.md)。

**研究日包**　本人确认启动三分钟模拟探索后，后台在本机另存研究记录。打开「模拟盘会话 → 导出 3M 研究包…」，按 UTC 日期保存 ZIP。北京时间当天 08:00 至次日 08:00 对应一个 UTC 日。研究包不含模拟订单、成交和账户余额。原有按北京时间导出的交易日志仍可使用。

**读取故障与恢复**　读取 OKX 保护单列表时，51290 表示策略引擎升级，51054 表示请求超时。三分钟模拟会话暂缓提交，按原编号核对。连续两次核清后按原授权继续，已开始收尾的会话只继续收尾。若自动复核超时，打开「管理会话」，按原状态选择「复核并恢复原会话…」或「复核并继续收尾…」。本人确认后仍要重新核实两次。

**预算状态**　首页「组合持仓」分别显示席位、名义预占和预算状态。已核实原仓及保护时，单币或组合名义预占因价格或权益变化超出对应上限不超过 0.5%，仅暂停新增。原仓继续按授权复评，预算回落后自动复核。保护异常、归属冲突与未决委托仍须单独核对。

**动态换仓**　在「模拟盘会话 → 180 秒模拟探索」开启「连续持仓」和「成本感知」，保持「严格成本筛选」关闭，确认框会显示「动态换仓」。新场次不再对空席固定冷却六分钟。本场未持有过的合格币种可独立试仓。刚退出的币种须有独立新预测，预计收益覆盖费用、价差、滑点和缓冲，并有明显改善或连续两窗同向达标。弱信号不会因时间到了自动重开。

**新场次**　完成「结束」并看到「已结束」后，再次验证连接。模拟专户核实空仓、无挂单、无遗留保护单和未决回执后，新场次不继承上一场的重入限制。本人确认启动后立即回读行情，合格信号可在首轮试仓。暂停、断线或重启后继续原场次仍保留原策略和重入记录，重启不会自动授权。

**成本感知**　在「模拟盘会话 → 180 秒模拟探索」保留「连续持仓」和「成本感知 · 抑制频繁换仓」。新场次默认关闭「严格成本筛选」。本人确认后，空席可按原方向和风险规则试仓，预计收益不足时提示「探索信号，预期未覆盖费用」。勾选严格筛选会沿用 0.5.21 的开仓条件，可能整场空仓。

已持有的仓位每 180 秒复评，同向合格时保持原仓和保护，轻微转弱最多缓冲两轮，总计最多十窗。止损等退出缺少复评预测时，同币重入仍须有覆盖成本的新窗口。止损、保护、收尾和未知回执处理保留原规则。

组合持仓按币显示当前仓净盈亏。「模拟盘观察 → 持仓快照 → 本场逐币累计」包含已平仓和当前仓。成交时间线列出本笔净额，单独保留手续费、费率和滑点。未核清时显示待核实。首页预测按合约与窗口计数，实际开仓按有成交的委托去重，空槽包含在途预留的扣减。

**资金预算**　在「模拟盘会话 → 180 秒模拟探索 → 资金预算」可选「满仓探索」。默认仍为最小张数，原有 5% 至 25% 名义仓位选项保持原规则。满仓探索仅在本人确认的新场次启用，按模拟专户可用 USDT 为每席分配含费用的预算。按名义金额预留开仓 10 基点、退出 30 基点。组合名义上限为 USDT 权益的 100%，单币最多 25%，杠杆、信号与风险限制可能使实际保证金占用低于预算。首页显示计划名义额、保证金、费用与滑点预留、实际占用及限制原因。

**连续持仓**　在「模拟盘会话」选择 180 秒，新场次预选「连续持仓 · 每 180 秒复评」。启动前可关闭，启动时须本人确认。相同方向的新预测通过条件时保留原仓与保护，最多十个预测窗口。可单独勾选「用 OKX 匿名公开行情预测 · 实验」，委托、深度、资金和回执始终来自官方模拟盘。

**两类日志**　首页或「模拟盘观察 → 按日导出…」选择北京时间日期，默认今天，运行中也能保存跨场次的交易记录。「运行日志 → 运维日志」可按日期或全部可用范围导出结构化诊断。二者均由本人保存到本地，不上传。

**[策略中心](docs/策略中心.md)**　在「模拟盘会话」选择 180 秒，展开「策略中心 → 检查新策略」。在「五币组合」安装并选择保守、均衡、探索或激进探索的 **3.0.0**，回到启动区勾选「使用策略库」，在「本场最多持有」选择 1 至 5 币。首次选择 3.0.0 预选 5 席，同一窗口按策略摘要记住本次编辑。旧规则仍按原上限选择。核对确认框的名称、阈值、摘要和上限后再启动。1.0.0 限单仓，2.0.0 最多三仓。上限不代表必定开仓。

[开发进度](DEVELOPMENT.md) · [系统架构](ARCHITECTURE.md) · [验收与故障处置](docs/运行与验收.md) · [研究结果](docs/组合研究.md) · [Mac 验收](macos/README.md) · [版本记录](CHANGELOG.md)

## 已发布版本入口

- **ProvMO** 从 [独立模型仓库](https://github.com/provestx/ProvMO) 获取纯数据包，查看真实权重、评估和校准曲线，按历史样本离线推理。首次打开可检查版本或导入已核实的 ZIP。私有仓库的联网更新需要 GitHub 访问权限，离线使用不需要登录。
- **更新中心** 核对签名主线、发布标签和本机清单，列出差异与预计下载量。优先获取变化文件，复验整包、备份数据库、在独立目录准备新版，原版保留供回退。
- [更新与迁移约定](docs/更新与迁移.md) · [ProvMO 数据说明](docs/ProvMO.md) · [本轮验收](docs/验收记录.md)

## 在 Mac 上开始

[安装、模拟 API 配置与更新](docs/Mac使用与更新.md) · [本轮交接清单](DEVELOPMENT.md)

**已安装 0.5.4 至 0.5.31** 的用户打开「更新中心 → 检查版本」，核对软件为 0.5.32 后点一次「确认下载安装」。更新器优先复用已验证文件并重建完整包，校验通过后备份，保留旧版供回退。完成后退出并重新打开。首次仍需在本机编译。软件更新不更换模型，不自动启用模拟实验。

全新安装使用 macOS 14 及以上。请从 [0.5.32 发布页](https://github.com/provestx/AutoSali/releases/tag/v0.5.32) 取得页首的正式包 `AutoSali-0.5.32.zip`，按[安装说明](docs/Mac使用与更新.md)核实摘要并解压到新目录，双击 `start.command`。首次需要网络和 Apple 命令行开发工具（Swift 5.10 以上）。GitHub 自动生成的 Source code 压缩包缺少正式清单，不能用于更新。

本次提供更新中心和完整源码 ZIP，未提供新版 DMG 或 Apple 公证。已装的访达启动器可继续使用，原有启动面板不会随源码更新。

- 无密钥即可使用“总览 → 发单准备”“币池评分 → 本轮观察”“风险与演练 → 运行双向检查”。在交易所执行的订单数为零。
- 官方模拟实验请在首页「设置模拟盘 API」填写本人的三项模拟凭据。普通模拟账户 UID 可留空自动核对，无需创建子账户。另保留旧版只读入口。停掉原后台，用 `api.command` 在本机配置，再用 `account.command` 启动。禁止使用实盘 API，切勿分享凭证。
- 源码包可按需运行 `history.command` 安装历史研究数据。以后在“更新中心”或“ProvMO → 版本与更新”检查版本，发现新版后点一次“确认下载安装”。两条通道均自动核对 SHA-256。新安装使用 `~/.autosali`。有旧数据时沿用 `~/.autookx`、原库和原钥匙串条目，避免复制凭证。
- 本版继承用户上传的 Mac v3 界面。已核实 Swift 协议层与 Python 后台连接。0.5.5 的 SwiftUI 已在 Apple Silicon Mac 构建，0.5.32 的原生界面待实机复核。钥匙串、专户和实际模拟回执须由用户在本机核验。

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

未设置专用测试库时，pytest 会跳过 PostgreSQL 集成用例。完整测试请固定 Python 3.12，并保留 `--extra local --extra research`。安装 Swift 后可用 `uv run --locked --extra local --extra research python scripts/verify_link.py` 创建临时数据库并串联测试。附加 `--model /path/to/ProvMO-0.1.zip` 验证本机模型或 `--github` 核对两仓与在线下载。CLI 的 `--help` 列出全部命令。退出码 0 表示本次命令完成，1 表示运行失败或存在待核实项，2 表示参数或环境被拒绝。退出码不能授权交易。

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
