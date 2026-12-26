# R02 数据核对补充（查看收益前登记）

2026-12-26 UTC。预注册后先核对价格和资金费。固定 30 个席位后发现 UXLINK、PNUT 的交易和标记历史接口均返回 51001，OL 接口只覆盖重上以后的区间。将这三者保留在各表和分母中。禁止用分钟成交价代替缺失标记价。资金费日档、月档出现 None 和非整点结束记录，保留原文并隔离，缺失锚点另记。

四个全市场档案日抽查（2025-01-02、2025-12-26、2026-04-27、2026-08-23，UTC+8）以及三只残缺合约的月档显示，按首根分钟线开盘、全部分钟高低聚合时，部分小时与 1H 接口不同。为定位原因，追加所有 30 个席位所有月份分钟档检查。逐小时同时比较 60 根原始分钟线及剔除零量分钟后的 OHLCV、记录首分钟成交量、第一次有成交的分钟序号。允许相对 1e-9、绝对 1e-8 的浮点舍入差。非完整小时单列。此步骤只审计数据，不补回任何缺数，不重新筛选名单、拟合或改变收益口径。分钟与小时归档均来自 OKX，不视为第二家独立数据商。

按原始模拟账本追加事后核查，报告首分钟零成交、模拟成交数量超过首分钟全部成交量、超过首分钟成交量 1% 的笔数。首分钟完整成交量在下单时不可得，禁止回流信号或用来挑选窗口。额外列出完全无成交的配对窗口、无法退出窗口和两方法至少一方有成交的子集统计。主结果仍以预注册的全部有效配对为准。

核对资料：
- [OKX 历史市场数据](https://www.okx.com/historical-data) 和 [公开 API](https://www.okx.com/docs-v5/en/#public-data-rest-api-get-historical-market-data)。
- [UXLINK 2025-09-23 下架](https://www.okx.com/zh-hans/help/okx-to-delist-perpetual-futures-for-uxlinkusdt)。
- [OL 2025-10-24 下架](https://www.okx.com/en-ae/help/okx-to-delist-several-perpetual-futures-20251021) 和 [2025-10-29 重上](https://www.okx.com/en-gb/help/okx-to-list-perpetual-futures-for-enso-ol-crypto)。
- [PNUT 2026-12-14 下架](https://www.okx.com/help/okx-to-delist-perpetual-futures-for-pnutusdt)，时间在 R02 样本结束后。
