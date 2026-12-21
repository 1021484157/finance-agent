# 条件策略与历史回放

交易策略里，研究理由可以用自然语言表达，执行条件却需要精确到价格、方向、数量和有效期。若由模型分别撰写执行说明和策略卡，回放时就得再判断两份表达是否一致。

我们让聊天和历史模拟共用一套条件单定义。**模型提交结构化条件，程序据此生成卡片的执行说明，历史回放也读取同一组字段。** 自由文本保留分析理由，回放程序只处理明确提交的规则。

## 约束可执行的操作

系统支持定价买入、定价卖出、反弹买入和回落卖出。定价单直接比较价格。反弹与回落单触及监控价之后，还要跟踪监控期间的最低价或最高价，再判断反向变化幅度是否达到设定值。

观察提醒只记录事件。交易条件触发后才产生模拟限价委托，能否成交还取决于后续价格、委托限价和可用数量。回放分别保存提醒、触发、委托和成交结果，方便追溯一次仓位变化的依据。

## 保留历史时点和价格顺序

历史模拟使用独立账本，按交易日推进，和个人聊天的已确认账户分开。历史研究按披露截止日限制可见资料，查看过去某一天时只展示截至当日的记录。

日线可以说明价格到过哪里，却不一定能说明先后顺序。如果监控、反转、失效或限价成交的顺序会改变结果，而现有价格数据又无法区分，程序会记录顺序不明，不凭空补出一笔成交。有经过校验的日内价格序列时，程序可以沿着该序列逐步判断。

使用冻结策略卡回放，可以核对相同条件如何演变成不同的账本事件。这个过程没有重新生成当时的策略，结果也不能用来推断未来收益。

<details>
<summary>代码入口</summary>

- `src/finance_agent/conditional_orders.py` 中的 `order_type` 和 `execution_text` 负责条件类型与执行说明。
- `src/finance_agent/paper/ledger.py` 负责模拟委托、撮合、失效与结算。`src/finance_agent/paper/workspace.py` 负责推进模拟和按日查看。撮合规则可与 [LEAN 股票成交模型](https://github.com/QuantConnect/Lean/blob/master/Common/Orders/Fills/EquityFillModel.cs) 对照。
- `src/finance_agent/paper/filings.py` 管理历史披露材料。时点控制可参考 [Qlib Point-in-Time 数据库](https://qlib.readthedocs.io/en/latest/advanced/PIT.html)。

</details>

## 参考资料

按日期倒序，论文以 arXiv 首次提交日为准。

- **2026-06**　[QuantConnect · 日线和小时线中的旧价成交](https://www.quantconnect.com/announcements/20949/closing-the-stale-price-loophole-on-daily-and-hourly-data/p1)　方案对照  
  检查下单时点与可用价格的先后关系，避免用早于委托的行情模拟成交。

- **2025-07-30**　[东方财富 · 智能条件单功能介绍](https://caifuhao.eastmoney.com/news/20250730092438015059840)　设计借鉴  
  参考定价、反弹和回落条件的表达。项目只实现四种模拟规则。

- **2025-05-16**　[DeepFund · 持续前向评估](https://arxiv.org/abs/2505.11065)　延伸阅读  
  区分用后续新数据评估策略与重放已冻结的策略卡，明确回放能验证什么。

[← 返回主页](../README.md)
