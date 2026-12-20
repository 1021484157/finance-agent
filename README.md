# 从零构建个人 A 股助手

基于 **Claude Agent SDK、LiteLLM 和 DeepSeek** 的个人 Agent 实战项目。支持多轮对话、财报深度研究、跨会话记忆和历史模拟回测。

## 界面展示

[多轮对话](#screen-1) · [持仓策略](#screen-5) · [研究 Wiki](#screen-6) · [深度研究](#screen-9) · [模拟回测](#screen-15) · [自动播放](#screen-auto)

左右滑动浏览 15 张截图。用鼠标时，按住 Shift 滚动滚轮或拖动下方滚动条。

<pre><img id="screen-1" src="assets/gallery/01-industry.svg" alt="01 · 多轮对话 · 对话节选 · 从 AI 服务器到两家公司的产业链位置" width="800">  <img id="screen-2" src="assets/gallery/02-holdings.svg" alt="02 · 多轮对话 · 另一段对话 · 拟定减仓计划前核对持仓" width="800">  <img id="screen-3" src="assets/gallery/03-switch.svg" alt="03 · 多轮对话 · 切换研究对象 · 从“另一家公司”定位沪电股份" width="800">  <img id="screen-4" src="assets/gallery/04-compare.svg" alt="04 · 多轮对话 · 财报对比 · 两家公司前三季度经营现金流与归母净利润" width="800">  <img id="screen-5" src="assets/gallery/05-strategy.svg" alt="05 · 持仓与策略 · 模拟账户 · 条件策略草案，未下单" width="800">  <img id="screen-6" src="assets/gallery/06-wiki.svg" alt="06 · 研究 Wiki · 公司目录与财务栏目" width="800">  <img id="screen-7" src="assets/gallery/07-note.svg" alt="07 · 研究 Wiki · 生益科技专题笔记与复核状态" width="800">  <img id="screen-8" src="assets/gallery/08-sources.svg" alt="08 · 研究 Wiki · 三份财报的 23 条证据来源" width="800">  <img id="screen-9" src="assets/gallery/09-scope.svg" alt="09 · 深度研究 · 专题范围与公开数据源确认" width="800">  <img id="screen-10" src="assets/gallery/10-plan.svg" alt="10 · 深度研究 · 生益科技 · 财报研究计划" width="800">  <img id="screen-11" src="assets/gallery/11-report.svg" alt="11 · 深度研究 · 专题报告与段落引用" width="800">  <img id="screen-12" src="assets/gallery/12-citations.svg" alt="12 · 深度研究 · 合并现金流量表 · 展开跨页引用" width="800">  <img id="screen-13" src="assets/gallery/13-header.svg" alt="13 · 深度研究 · 三季报第 10 页 · 比较期间与金额单位" width="800">  <img id="screen-14" src="assets/gallery/14-cash-flow.svg" alt="14 · 深度研究 · 三季报第 11 页 · 两期经营现金流净额" width="800">  <img id="screen-15" src="assets/gallery/15-simulation.svg" alt="15 · 模拟回测 · 模拟账户 · 工业富联历史策略回放" width="800">  <img id="screen-auto" src="assets/showcase.svg" alt="自动播放全部 15 张界面" width="800"></pre>

界面节选自多次对话、公开财报研究及独立模拟账户，部分画面仅展示相关段落。

## 核心功能

| 功能 | 实现 |
| --- | --- |
| **多轮对话与任务续办** | 跨轮识别研究对象和意图，保留待补项，确认后继续原任务。 |
| **对话回溯** | 编辑历史消息，从指定轮次创建分支，保留原对话。 |
| **研究 Wiki** | 按公司、行业和主题检索笔记，按需读取原文，保留版本、复核日期和回收站。 |
| **深度研究** | 独立研究 Agent 制定和修订计划，检索财报、核对证据、提交报告并按段修订。 |
| **大文件摘要与检索** | 按需生成文档结构摘要，结合章节、主题和关键词定位原页，支持指定页读取。 |
| **主动压缩与恢复** | 根据上下文用量和研究进度请求 SDK 压缩，保留原文指针，支持压缩后回读。 |
| **证据回溯** | 从段落引用展开财报原文，核对文件版本、物理页码、表头和金额。 |
| **条件策略与模拟回测** | 生成条件策略卡，按历史交易日回放，分别记录提醒、委托与成交。 |
| **Agent 评测** | 通过固定对话、模拟用户、Trace 回放与规则校验，检查任务结果和工具行为。 |

## 技术详解

正文审核中，先列出章节提纲。

- **多轮对话与任务状态**　会话恢复、待办更新、用户确认和分支重发
- **分层研究记忆**　跨会话检索、笔记版本、证据日期与复核
- **大文件阅读与证据回溯**　结构摘要、按页读取与跨页引用
- **深度研究与报告交付**　独立研究 Agent、研究计划和引用核验
- **主动压缩与上下文恢复**　按需提醒、压缩时机与原文回读
- **条件策略与历史回放**　确认边界、独立账本与成交核对
- **评测与 Trace**　固定用例、模拟用户和执行记录复核

---

首版展示项目功能。源码、安装说明及评测材料整理中。

本项目仅用于 Agent 技术研究与工程实践。展示内容包含模型生成结果，可能存在事实或推理错误。所有交易演示均使用模拟账户，不接入实盘交易，不构成投资建议。
