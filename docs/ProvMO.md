# 在 AutoSali 使用 ProvMO

模型仅供本机历史研究。AutoSali 不随软件安装权重，模型更新独立于软件更新。交易、策略、账户和风险进程都不读取模型。

## 私有仓库的首次连接

**已安装 0.5.2 的 Mac** 先在「ProvMO → 版本与更新」点「检查版本」。首次安装时直接进入「ProvMO」。如果显示仓库版本和提交号，版本检查已通过。0.5.2 同时依赖 Git HTTPS 和 GitHub API 的访问权限，已有同版时不会重复安装。原有模型可以继续离线查看，切勿为测试删除它。

若检查失败，先确认能访问 GitHub，且 Mac 上的 GitHub CLI 已登录可读此仓库的账户。未登录时才运行 `gh auth login --hostname github.com --git-protocol https --web`。如缺少 Git HTTPS 授权，可在本机运行一次 `gh auth setup-git --hostname github.com`，再重新检查。该设置会影响此用户对 github.com 的 Git 凭据助手，已有其他账户配置时先核对用途。登录与授权只在本机完成，勿粘贴凭据到聊天、终端命令或地址中。已有工作配置无需修改。

**0.5.3 本地候选** 可在「私有仓库授权」内点击「验证下载权限」。此操作强制通过本机授权读回整个包，验签、核对文件并复算，不安装、不登记新版本。出现「私有仓库读取成功」才说明这台 Mac 在私有状态下可以下载。检查与安装仍使用原按钮。仓库曾公开时的验证无法证明转私有后仍有权限。

- 已有授权的 GitHub CLI 可直接使用，无需另建令牌或修改 Git 配置。支持默认位置的配置和 /opt/homebrew/bin、/usr/local/bin 或 /usr/bin 下的 gh。只使用 github.com 的当前账户。
- 希望限定访问范围时，可选用只授予 `provestx/ProvMO` 的细粒度个人访问令牌，仓库内容 Contents 设为只读，保留 GitHub 必需的 Metadata 读取权限。用 Mac「钥匙串访问」在登录钥匙串中添加密码项目。名称为 `local.autosali.provmo.readonly`，账户为 `provestx/ProvMO`，密码只填在钥匙串窗口。此条目与模拟账户完全分离。
- 只有专用条目不存在才查找已登录的 gh。专用条目被拒绝、过期或失效时请在本机核对该条目，不自动换成权限可能更宽的账户。应用只做读取，无法从一次下载证明用户授予的全部权限范围。不要发送密钥、登录输出或诊断原文。
- 需要能直接访问 GitHub HTTPS。凭据仅发往 api.github.com 上的固定仓库，授权请求不使用自定义代理、Cookie 或第三方中转。断网或授权失败可继续离线查看、推理和回退。软件和模型独立更新，私有模型访问失败不阻断软件检查。

## 安装与复算

1. 打开「ProvMO」，点击「检查版本」。看到可用版本后，点一次「确认下载安装」，自动下载、校验和安装。已有 [0.1 版 ZIP](https://github.com/provestx/ProvMO/blob/8b99374cbc976af2c3f538d4f74de936c964a47c/releases/ProvMO-0.1.zip) 时可在「离线安装本机 ZIP」选择「导入模型包」，不要解压。
2. 所有在线版本均自动核对 SHA-256。离线安装自动匹配上次已核实的发布记录。0.1 还可匹配内置摘要。首次导入后打开「模型卡」核对训练窗口、冻结时间、文件摘要和评估。使用「特征与权重」查看系数、均值、标准差和截距，可在访达中查看原始文件。
3. 在「样本与验证」输入 `BTC-USDT-SWAP@2024-09-01`，点击「离线计算」。0.1 的上涨概率为 0.479415122105，实际未上涨。仅允许包中保留期内可评分的样本。计算时先使用 25 根已确认的历史收盘价生成预测，再用独立标签核对。不会读取即时价格或等待交易所响应。
4. 在「版本与更新」管理后续版本。已有两份可用模型时可切回上一份。仅当数据快照、窗口和可用样本数相同时显示分数差。首次导入后可「撤销首次导入」，再用「恢复 ProvMO 0.1」离线恢复。损坏数据不会继续展示，可使用已核验的同一包修复。异常副本另行保留。

## 读懂结果

Brier 是上涨概率与实际结果之差的平方均值。上涨记 1，未上涨记 0，分数越低越好。固定基准为训练期上涨比例。**ProvMO 0.1 在验证、保留和外推区间的误差均高于固定基准，未证明预测优势或盈利。** 0.1 保留期有 2,800 行可评分，客户端复算的 Brier 为 0.258810405625，基准为 0.253025038067。其他策略回放的资金曲线不属于本模型。

[完整评估与数据缺口](https://github.com/provestx/ProvMO/blob/8b99374cbc976af2c3f538d4f74de936c964a47c/research/offline03/README.md) · [训练代码](https://github.com/provestx/ProvMO/blob/8b99374cbc976af2c3f538d4f74de936c964a47c/research/offline03/learn.py) · [原始权重](https://github.com/provestx/ProvMO/blob/8b99374cbc976af2c3f538d4f74de936c964a47c/research/offline03/models/ProvMO-0.1.json)

## 客户端契约

- 检查和下载时，分别从 GitHub API 核实作者、网页签名验证结果、提交与文件树，公开路径与只读 Git 结果比对。私有路径从签名根树的对象号开始，在本机重算根树、releases 子树、索引和 ZIP 的 Git 对象号。按 `releases/current.json` 的 `provmo.release.v1` 取数字版本，拒绝额外字段与任意 URL。复核提交号、版本、大小、ZIP、manifest、权重的 SHA-256。版本 0.1 的包共 747,630 字节，摘要为 `c0ea6557c02bf0d3df59c063fa5b51e6088e4b23ef7f6cd6923c452339fbd8c6`。0.1 清单中的 provestx/autookx 为历史训练来源，下载只走 ProvMO。后续模型使用 provestx/ProvMO 血缘。
- 0.5.3 候选只有在匿名分支查询返回 401、403、404 或 429，或用户主动验证权限时，才进入授权读取路径。正式来源始终是 `main` 的签名树。0.1 仍直接读取 `releases/ProvMO-0.1.zip`。不需要创建 GitHub Release。若日后提供 `v<数字版本>` 的发行镜像，仅接受与同提交 ZIP 一致且唯一的已上传同名资产。没有对应发布记录时取已核实树中的普通文件。拒绝草稿、预发布、链接文件、摘要不符、超限与非授权跳转。仅允许资产接口一次 HTTPS 302 到 release-assets.githubusercontent.com 或 objects.githubusercontent.com，新请求不携带登录凭据。
- [发布契约](https://github.com/provestx/ProvMO/blob/495f85698e7ae9627e82f57929b50070f584cf1b/docs/契约.md) 限定五个 JSON 文件。清单格式 autosali.offline.probability.v1，用途 offline_history_only，适配器 research-only。应用读取器 1.0.0 需满足清单的最低版本和排他上限。仅支持当前六特征的逻辑回归和约定的四个评估阶段，其他算法需独立评审。无插件、包内代码执行或运行时模型依赖安装。
- 更新进程校验每个文件的摘要和长度、字段、时间、样本与评估，独立复算保留期概率和基准误差。先在临时目录复核副本，完成后切换本机版本指针。每次加载重新核验。其他三段的独立复算、重新训练和数据来源核对在 [ProvMO](https://github.com/provestx/ProvMO) 完成。
- 开发者可用 `python scripts/verify_link.py --model /path/to/ProvMO-0.1.zip` 离线联调，或显式用 `--github` 核对两仓并下载当前 0.1。脚本要求安装 Swift 及项目本地依赖，使用一次性空库，不接账户。详见[更新与迁移](更新与迁移.md)。
