# AutoSali 本机研究模块 · ProvMO 0.1

**用途限离线历史检验。** 本包能在本机重训、复算概率和核对两种独立规则的模拟结果。没有账户、实时输入、订单、交易指令、策略启用或软件安装功能。主程序无需为了同一格式的新权重重新安装。此模块尚未接入主程序的 Mac 界面。

## 从这里开始

在终端进入含 `ProvMO.py` 的目录。用已安装的原生 Python 3.12 更便于与主程序配套。轻量读取器使用 CPython 3.10 以上的 POSIX 标准库，建议 3.12 或 3.13。系统若仅有较旧的命令行工具 Python，须先准备符合要求的解释器。正常离线流程不需要网络、pip、云服务、凭证或 Git。

在独立轻量包根目录首先用 `shasum -a 256 -c SHA256SUMS` 验证解压后的文件。若从完整研究包进入 `offline03/mac_lab`，应先在上级 `offline03` 目录运行 `python3 -B run.py --checksums-only`。清单校验可以发现损坏，首装还应通过可信渠道确认来源和外层包摘要。

```bash
python3 -I -B -S ProvMO.py verify --refit
python3 -I -B -S ProvMO.py predict holdout24 BTC-USDT-SWAP@2024-09-01
python3 -I -B -S ProvMO.py evaluate holdout24
python3 -I -B -S ProvMO.py compare forward26
python3 -I -B -S check_store.py
```

应看到 21 个已校验文件，四段有效行数为 4,984、1,680、2,800、540。例中读到的历史概率为 0.479415122105。特征截止 2024-08-31 23:00 UTC，标签区间为下一日 00:00 起的 24 小时。输出为历史分类概率，实际标签为未上涨。无可用特征时返回状态和 `null`。不接受实时价格或任意路径中的代码。

`verify --refit` 用已登记的训练价格和标签重新拟合并比较标准化和权重。`metrics_reproduced` 表示复算结果在 1e−10 的绝对误差内，`refit_byte_identical` 单列是否逐字节相同。平台数学库若导致末位变化要单独记录，不能靠改清单通过。`compare` 只给方向法与中位数法的五日首日分类诊断和纸面回放，模型没有收益曲线。

## Apple Silicon 真机验收

```bash
python3 -I -B -S check_local.py --require-arm-mac --runs 3
python3 -I -B -S check_store.py
```

首条只接受 macOS 原生 arm64 进程，Rosetta 或 Linux 应明确拒绝。每个子任务使用全新解释器，禁止网络与额外子程序调用。记录 Python 和 CPU 架构、运行时间、进程峰值 RSS 及三轮输出摘要。第二条在私有临时目录测试 CLI、中文和空格路径、导入、复算、损坏包拒绝及原版本保留。两条均不改长期模型库。真实 Mac 验收还要在允许的系统权限下检查默认目录、离线重启、终端与图形界面的 PATH 差异。云端只测过 Linux x86_64。

## 查看与导入一个明确版本

固定只读注册表 `registry/ProvMO-0.1` 含训练与四段检验资料。可更新模型库由 `model_store.py` 管理，两者彼此独立。初始模型库可以为空。便携数据包只带权重、清单和一段独立历史检验的输入、标签、评分，合计 5 个 JSON 文件，747,630 字节。模型 JSON 1,089 字节。

```bash
package=ProvMO-0.1.zip
if [ ! -f "$package" ]; then package=../releases/ProvMO-0.1.zip; fi
shasum -a 256 "$package"
python3 -I -B -S model_store.py review --version 0.1 "$package"
python3 -I -B -S model_store.py import --version 0.1 "$package"
python3 -I -B -S model_store.py list
python3 -I -B -S model_store.py verify --version 0.1
python3 -I -B -S model_store.py details --version 0.1
python3 -I -B -S model_store.py predict --version 0.1 BTC-USDT-SWAP@2024-09-01
python3 -I -B -S model_store.py evaluate --version 0.1
```

| 核验对象 | SHA-256 |
|---|---|
| 模型包 | `c0ea6557c02bf0d3df59c063fa5b51e6088e4b23ef7f6cd6923c452339fbd8c6` |
| 模型 JSON | `2205ac66739b58f21deadb44be8f6fc4ee16c6ab7dced2653ffaaaae0fcfa923` |
| 只读注册表清单 | `c084c933e9babfd6ef75e5f5efe58882fcf7a957cd1cc5177d71e7e53c342743` |
| 研究输入清单 | `475e8efd14e1cc40de2d388dccf46e09db1e6cc5cc65e7af84af3f6b9f69fa34` |

- `review` 只做核验与预览，检查同版本冲突。`import` 才落盘。默认 Mac 路径为 `~/Library/Application Support/AutoSali/ResearchModels`，Linux 路径为 `~/.local/share/AutoSali/ResearchModels`。可在子命令前显式加 `--store "$HOME/…/ResearchModels"`。目录必须本人所有且仅本人可访问，建议 0700。
- 对旧位置只允许明确指定普通文件路径，例如 `"$HOME/.autookx/research/ProvMO-0.1.zip"`。不扫描旧目录，不读取密钥，不移动原文件。旧位置文件也必须满足当前清单、品牌、版本及可信摘要要求。
- 安装前校验整包摘要、大小上限 1,000,000 字节、恰好五个普通无压缩 JSON、无重复字段或非有限数、文件哈希、固定来源、兼容性、模型参数、时段隔离和在包内检验集上的复算。直接在内存读成员，不提取、导入或执行其中的文件。
- 临时文件写入后刷新、重新核验，并以同目录硬链接原子发布为 0600 文件。目标路径已存在时，同字节返回 `already_present`，不同字节报冲突，旧版保持原样。文件系统若不支持硬链接，导入失败。意外断电后未发布的临时文件不会被当成版本。`list` 只列文件，每次读取另核验。没有当前版本指针、自动更新或启用机制。
- 同一技术格式的后续候选必须给出新版本号和经独立核实的 `--sha256`，在导入和后续每次读取时传入。内置 0.1 摘要不可被命令行覆盖。版本清单或同次下载的摘要不能自行建立信任。回退时直接指定经核验的旧版本。比较两个已导入版本可用 `compare --version … --sha256 … --reference 0.1`，两份评估输入与标签必须逐字节相同。当前只发布 0.1，其他版本仅在临时测试中模拟。
- 若输入特征、算法、输出语义或模型格式改变，须另行评审读取器兼容性。没有从仓库下载并执行新读取器的通道。

## 可选的远端检查和同步

仅当本机已有授权访问私有仓库的 GitHub CLI，且用户主动要求检查或导入时执行。请使用最小只读权限。脚本不接收或保存明文令牌。它使用既有本机 `gh` 会话，不会登录。查找位置限 `/opt/homebrew/bin/gh`、`/usr/local/bin/gh` 或 `/usr/bin/gh`。

```bash
commit=b9bd541b6ed2d046a96b4b782db5023573b6bf2d
python3 -I -B -S model_store.py check --version 0.1 --commit "$commit"
# 选择导入后再单独执行下一行
python3 -I -B -S model_store.py sync --version 0.1 --commit "$commit"
```

每次命令只从 `provestx/autookx` 指定的完整提交读取 `research/offline03/releases/ProvMO-0.1.zip`。拒绝 `latest`、分支名和任意 URL。`check` 在内存校验同一个数据包，不写入模型库。`sync` 重新读取并验证后才原子导入，仍然不启用。断网时可继续用已导入版本。若需要从头验证真实下载路径，`python3 -I -B -S check_store.py --remote` 在临时目录各执行一次检查与同步。

## Python 接口

将已审核的本地读取器置于应用的可信模块路径，模型库不能加入 Python 的搜索路径。下列例子在轻量包目录内使用。完整研究包内可从 `mac_lab` 导入同名模块。

```python
import ProvMO
from model_store import Store

print(ProvMO.registry()["evaluation"])
print(ProvMO.evaluate("holdout24")["candidate"]["brier"])
store = Store()
print(store.versions())
# 已显式导入后
card = store.details("0.1")
print(card["features"], card["rescored"]["blocks"])
print(store.predict("0.1", "BTC-USDT-SWAP@2024-09-01"))
```

`details` 的契约名为 `autosali.offline.details.v1`。`features` 含六项定义、中心、尺度和系数，`intercept` 单列。`fit` 给出训练参数和来源。`evaluation` 包含四段发布摘要，`rescored_part` 标明便携包实际可重算的独立检验段，`rescored` 提供该段的逐五日误差、校准和指标。完整训练与其他时段的复算使用 `ProvMO.py`。所有版本只供历史研究。

本候选最终检验 Brier 分数 0.258810，高于训练正例率常数的 0.253025。验证和时间外推也未优于常数。不能据此断言预测优势或盈利。
