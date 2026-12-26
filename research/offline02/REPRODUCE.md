# R02 离线复验手册

从私有仓库下载本分支的固定提交并解压，进入 `research/offline02`。在有写权限的目录运行，不需要 API 密钥、交易账户、网络或第三方 Python 包。本次使用 Linux x86-64 和 CPython 3.12.14，建议使用相同版本。其他平台尚未验证。

## 一次验收

```sh
python3 acceptance.py
```

程序先检查 [SHA256SUMS](SHA256SUMS)，再执行测试、数据重建、账本勾稽、补充诊断、制图、逐笔与盘口抽样复验，最后按时间段在临时目录独立跑三次并复查文件。成功时末行输出 `PASS: offline acceptance complete`。要快速核对文件，可单独执行 `python3 acceptance.py --checksums-only`。文件摘要用于相同快照的完整性检查，版本以私有仓库提交为准。

| 入口 | 复验内容 |
|---|---|
| `python3 -m unittest -v` | 缺数、重复、异常值、未来扰动、交易量约束、未平仓计价、盘口增量等。测试中的构造样本不进入研究结果。 |
| `python3 run.py verify --deep` | 从原始七日分钟档重算名单，对照日月资金费，审核小时与分钟数据，生成模型与两段回放并核对全部主输出。 |
| `python3 acceptance.py --isolation-only` | 每次只复制本段数据、共同的历史名单、冻结参数、源文件和校验元数据。训练仅按训练输入拟合，复核时才与存档阈值比较。验证和保留只读冻结模型及本段，不重训。各段运行前无结果文件。 |
| `python3 run.py train`、`python3 run.py validation`、`python3 run.py holdout` | 分别在 `local/` 生成独立副本，便于逐笔排查。单段入口不进行跨期的事后分钟核对。 |
| `python3 diagnostics.py`、`python3 figures.py`、`python3 micro.py` | 重建未平仓诊断、同样本延迟比较、报告图和盘口抽样。不改变主账本。 |

主入口会建 `local/`。单独执行补充脚本前可先运行快速校验。主程序用 Python 审计钩子禁止联网、启动子进程和执行系统命令，外层验收器只调用随包的离线脚本。文件级 SHA-256 覆盖原始字节，主回放 [lock.json](lock.json) 对 gzip 使用解压后的内容，以免时间戳和压缩实现影响逻辑对照。出现摘要差异时请保留差异文件，回到同一提交的干净目录重试，不要覆盖冻结文件。

## 数据索引和边界

所有时刻均为 UTC，归档文件名的自然日另有说明。公开源为 [OKX 历史数据](https://www.okx.com/historical-data) 和 [OKX API 文档](https://www.okx.com/docs-v5/en/)。无登录、无账户、无真实订单。API 与档案来自同一家交易所，不能替代独立数据供应商。

| 层 | 文件及核对方法 |
|---|---|
| 样本前名单 | [七日来源](inputs/cohort/sources.json)、[每日计价成交额](inputs/cohort/daily.csv)、[选取排名](inputs/cohort/ranking.csv)。模块 2 全 SWAP 档用 UTC+8 日界，按时间戳逐分钟校验。 |
| 价格和标记 | `inputs/{train,validation,holdout}/*.jsonl.gz`。每行保留公开 history-candles 或 history-mark-price-candles 请求 URL、抓取时间、SHA-256、原始响应。时间为小时开盘毫秒。原始页中的 51001 也保留。 |
| 资金费 | [日档索引](inputs/archives/daily.json) 与 [月档索引](inputs/archives/monthly.json)，对应 ZIP 含原始模块 3 文件。归档日按 UTC+8，结算按实际毫秒，分割用 UTC。每段 `audit/<段名>/funding.csv.gz` 并排保留两种来源。八小时锚点缺失、冲突、非整点或 None 都不能当作零费率。非锚点在两档都漏记的风险尚无法排除。 |
| 分钟交叉检查 | [分钟来源](inputs/crosscheck/sources.json)、[隔离记录](inputs/crosscheck/bad_minutes.csv)、[额外查询](inputs/crosscheck/minutes.json)。全期分钟原始档约 578 MB，包内保存其逐小时聚合 `hourly.csv.gz` 和原始文件摘要。完整分钟 ZIP 仅在采集缓存。 |
| 事后成交核查 | [抽样规则](MICROSTRUCTURE.md)、[意图](micro/sample.csv)、[含跨日文件的索引](micro/slices/index.json)。每个时点目录保留首分钟逐笔的时间、价格、张数、方向及盘口原始消息切片，含源文件和切片摘要。不附数 GB 的整日无关消息。 |
| 缺口 | [逐合约覆盖](audit/coverage.csv)、[缺失时间段](audit/gaps.csv)、[资金费对账](audit/funding_summary.csv)、[隔离原值](audit/quarantine.csv)、[归档出现期](audit/observed.csv)、[分钟核对](audit/crosscheck.csv)、[争议时点复查](audit/spotchecks.csv)。缺失锚点只指预期检查位置无记录，下架后的空档不等于交易所故障。 |

### 可选重新采集

仅在确需验证原始源时使用。需要 curl 和公网连接，产生大量下载。脚本只读公开历史档案，输出到本地缓存和 `local/`，不会自动替换冻结样本。重复请求时可能命中本地缓存。原始链接、历史接口或文件内容可能变更，不能把新抓取结果直接当作旧快照。

```sh
python3 collect.py select
python3 collect.py daily
python3 collect.py monthly
python3 collect.py prices
python3 crosscheck.py --download
python3 investigate.py --download
python3 micro_acquire.py
```

前四步默认输出到 `local/acquisition/`。分钟档检查按冻结名单输出到 `local/crosscheck/`，以文件名、源摘要和解压后的聚合 CSV 对照。额外一分钟争议查询写入 `local/minutes.json`。盘口下载器读冻结索引，把原始档和切片写到 `local/depth/`、`local/micro/`，比对时忽略新的抓取时间。重新获取全部档案需要数 GB 流量，普通复验无需此步骤。

## 如何读账本

- `results/<段名>/windows.csv` 中每行对应合约、五日窗口、方法和成本情景。CSV 中第一个窗口编号为 0，图中从 1 显示。两段各有 30 × 24 × 2 × 7 = 10,080 行。未满足训练覆盖的行为 `insufficient_train`，无法按期退出的行为 `unclosed`，这些行的收益为空。未发生任何成交但完整可验证的窗口保留零收益。
- `ledger.csv.gz` 存原始特征、方向、请求量、成交增量、持仓、模拟成交价、资金费、标记净值和拒绝原因。数量单位为基础币，金额为 USDT，正资金费代表净付出。lag=2 是基准，lag=3 是额外延迟一小时。纯成本情景复用相同路径重计，不重复存六份相同的时序。独立脚本按旧仓至开盘与新仓至小时末的价格变化复算，与现金流方法逐笔核对。
- `paired.csv` 用双方都能完整结算的同一批窗口。`averages.csv` 和 `instruments.csv` 按各自完成的窗口汇总，分母可能不同。两者不能混作同一次比较。净收益和回撤以百分数记，`diff_pp` 等差值以百分点记，1 个基点等于 0.01 个百分点。
- [未平仓表](diagnostics/unclosed.csv) 的 `abs_exposure_usdt` 为期末绝对名义金额，不是已实现损失。窗口独立重置，无法从结果拼接连续实盘权益曲线。[流动性标记](diagnostics/minute_flags.csv) 使用事后首分钟成交量，不参与主回放。
