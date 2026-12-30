"use strict";

// 页面维护当前会话选择与展示状态，问答和执行回执来自本机服务。
const state = { chatId: null, latest: null, routing: null, attachment: null, chatUsage: null, tasks: [],
  busy: false, running: false, waiting: false, poll: null };
const live = location.protocol === "http:" && location.hostname === "127.0.0.1";
const byId = id => document.getElementById(id);

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

function renderFacts(id, metrics) {
  byId(id).replaceChildren(...metrics.map(([label, value]) => {
    const row = document.createElement("div");
    row.append(element("dt", label), element("dd", value));
    return row;
  }));
}

function renderUsage() {
  const usage = state.chatUsage;
  byId("usage-panel").hidden = !usage;
  if (!usage) {
    byId("usage-detail").open = false;
    return;
  }
  const tokens = new Intl.NumberFormat("zh-CN");
  const money = new Intl.NumberFormat("zh-CN", { style: "currency", currency: "CNY", maximumFractionDigits: 8 });
  const cost = (amount, incomplete) => (incomplete ? "已知 " : "") + money.format(amount);
  const missing = usage.incomplete_model_turns || usage.unknown_web_attempts;
  const metrics = [
    ["累计费用估算", cost(usage.total_cny, missing)],
    ["模型 / 联网", cost(usage.model_cny, usage.incomplete_model_turns) + " / "
      + cost(usage.web_cny, usage.unknown_web_attempts)],
    ["累计 Token", tokens.format(usage.total_tokens)],
    ["输入 / 输出 Token", tokens.format(usage.input_tokens) + " / " + tokens.format(usage.output_tokens)],
    ["已结束轮次 / 模型请求", usage.turns.length + " / " + usage.model_requests],
  ];
  if (missing) metrics.push(["费用统计缺项", `模型 ${usage.incomplete_model_turns} 轮，联网 ${usage.unknown_web_attempts} 次`]);
  renderFacts("usage-total", metrics);
  byId("usage-detail").hidden = !usage.turns.length;
  byId("usage-turns").replaceChildren(...usage.turns.map(turn => {
    const row = element("li", "");
    const status = turn.state === "failed" ? "（失败）" : "";
    const price = cost(turn.total_cny, turn.incomplete_model_turns || turn.unknown_web_attempts);
    row.append(element("strong", `第 ${turn.number} 轮${status} · ${price}`),
      element("small", `${tokens.format(turn.total_tokens)} Token · ${turn.model_requests} 次模型请求`),
      element("small", `模型 ${cost(turn.model_cny, turn.incomplete_model_turns)} · 联网 ${cost(turn.web_cny, turn.unknown_web_attempts)}`));
    if (turn.compaction) {
      const compact = turn.compaction;
      const amount = compact.estimated_cny === null ? "费用待核对" : money.format(compact.estimated_cny);
      const usageText = compact.total_tokens === null ? "Token 待核对" : `${tokens.format(compact.total_tokens)} Token`;
      row.append(element("small", `会话压缩 · ${usageText} · ${amount}`));
    }
    return row;
  }));
}

function renderTask() {
  byId("task-panel").hidden = !state.tasks.length;
  const generalStatuses = { pending: "待完成", completed: "已完成", cancelled: "已取消" };
  const statuses = { waiting_input: "等待补充资料", waiting_confirmation: "等待确认持仓或资金", ready: "可继续生成策略", running: "正在生成策略",
    paused: "已暂停", failed: "策略未交付", completed: "已交付", cancelled: "已取消" };
  const inputLabels = { quantity: "持仓股数", available_cash_cny: "可用现金", sellable_quantity: "可卖股数" };
  byId("task-list").replaceChildren(...state.tasks.map(task => {
    const row = element("li", "");
    const general = task.kind === "general";
    const prefix = task.number ? "#" + task.number + " " : "";
    if (general) {
      row.append(element("strong", prefix + task.title + " · " + generalStatuses[task.status]));
    } else {
      const waiting = (task.prerequisites || []).filter(item => item.status === "waiting_input");
      // 持仓补充项按股票分别编号，保留旧策略的追问和回执。
      const label = item => (item.number ? "#" + item.number + " " : "")
        + (task.stocks.find(stock => stock.symbol === item.symbol)?.name || "") + inputLabels[item.field];
      const status = task.status === "waiting_input" && waiting.length
        ? "等待补充 " + waiting.map(label).join("、") : statuses[task.status];
      row.append(element("strong", prefix + task.stocks.map(stock => stock.name).join("、") + " · " + status),
        element("small", task.question));
    }
    // 一轮可新建多个普通待办，发起记录定位到原对话轮，操作仍使用独立的任务 ID。
    const origin = general ? task.origin_session : task.session;
    if (origin) {
      const trace = element("a", "发起记录");
      trace.href = "/chat-trace/" + encodeURIComponent(state.chatId) + "#" + encodeURIComponent(origin);
      trace.target = "_blank";
      trace.rel = "noopener noreferrer";
      row.append(trace);
    }
    const actions = [];
    if (!general && task.status === "failed" && task.confirmation_session) actions.push(["只重试策略", "retry", task.question]);
    if (!["running", "completed", "cancelled"].includes(task.status)) actions.push(["取消任务", "cancel", "取消任务"]);
    for (const [label, action, question] of actions) {
      const button = element("button", label, "quiet");
      button.type = "button";
      button.disabled = state.busy || state.waiting;
      button.addEventListener("click", () => send(question, task.session, action));
      row.append(button);
    }
    return row;
  }));
}

function copyIdButton(id, label) {
  const copy = element("button", label, "text-button");
  copy.type = "button";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(id);
      copy.textContent = "已复制";
    } catch {
      copy.textContent = "请手动复制";
    }
  });
  return copy;
}

function renderDebug() {
  const latest = state.latest;
  const stocks = state.routing?.stocks?.map(stock => stock.name + " " + stock.symbol.split(".")[1]) || [];
  const stage = state.running || state.waiting ? "执行中" : latest?.error ? "失败" : latest?.answer ? "已回复" : "待提问";
  const focus = byId("focus-preview");
  focus.textContent = stocks.length ? "讨论标的 · " + stocks.join("、") : "";
  focus.title = focus.textContent;
  updateChatTitle();
  const file = state.attachment;
  byId("attachment-note").textContent = file ? file.name + " · " + file.pages + " 页" : "";
  const metrics = [
    ["任务状态", stage], ["讨论标的", stocks.join("、") || "未指定"],
    ["本轮偏好", latest?.routing_state?.preference_used ? "已提供给助手" : "未提供"],
    ["本轮读取记忆", latest?.routing_state?.memories?.join("、") || "无"],
    ["同会话历史", (latest?.history_turns ?? 0) + " 轮"],
  ];
  const context = latest?.context_management;
  if (context) {
    const labels = { not_needed: "未压缩", saved: "已压缩", reused: "沿用摘要", failed: "压缩失败" };
    const omitted = context.omitted_turns ? ` · ${context.omitted_turns} 轮未直接提供` : "";
    const description = context.runtime === "claude_agent_sdk"
      ? (context.mode === "resumed" ? "Claude Agent SDK · 续接会话" : "Claude Agent SDK · 新建会话")
      : `${labels[context.compaction]} · ${context.raw_turns} 轮原始问答${omitted}`;
    metrics.push(["本轮上下文", description]);
  }
  if (state.chatId) metrics.push(["Chat ID", state.chatId]);
  if (latest?.session) metrics.push(["本轮 Trace ID", latest.session]);
  if (latest?.model) {
    metrics.push(["模型", latest.model], ["耗时", latest.seconds + " 秒"],
      ["输入 / 输出 Token", latest.usage.input_tokens + " / " + latest.usage.output_tokens],
      ["模型请求", latest.model_requests],
      ["工具", latest.tool_calls.map(call => call.name + (call.ok ? "" : "（失败）")).join("、") || "未调用"]);
  }
  renderUsage();
  renderTask();
  renderFacts("debug", metrics);
  const chatTrace = byId("chat-trace-link");
  chatTrace.hidden = !state.chatId || !latest;
  if (!chatTrace.hidden) chatTrace.href = "/chat-trace/" + encodeURIComponent(state.chatId);
  // LiteLLM 的详情链接要求完整 ID，只有列表的 Session ID 筛选支持部分匹配。
  const filter = byId("proxy-chat-filter");
  filter.hidden = !state.chatId;
  if (state.chatId) {
    const logs = element("a", "打开 LiteLLM");
    logs.href = latest?.proxy_url?.split("?")[0] || "http://localhost:4017/ui/logs/";
    logs.target = "_blank";
    logs.rel = "noopener noreferrer";
    filter.replaceChildren(copyIdButton(state.chatId, "复制 Chat ID"), " → ", logs, " → Filters → Session ID");
  }
  const trace = byId("trace-link");
  trace.hidden = !latest?.session || latest.proxy_started === false;
  if (!trace.hidden) {
    const proxy = latest.proxy_url || "http://localhost:4017/ui/logs/?session_id=";
    trace.href = proxy + encodeURIComponent(latest.proxy_session_id || latest.session);
  }
}

function syncControls() {
  const locked = state.busy || state.waiting;
  byId("question").readOnly = locked;
  byId("attachment").disabled = locked;
  for (const button of document.querySelectorAll(".edit-question, [data-account-draft] button")) button.disabled = locked;
  byId("chat-form").querySelector("button[type=submit]").disabled = locked;
  for (const button of document.querySelectorAll("#chat-list button, #deleted-chat-list button, #reset")) {
    button.disabled = state.busy;
  }
}

// 当前回复携带已关闭的确认卡。加载历史时使用同一状态，保留原卡文字供比对。
function showProposalState(card, status) {
  const reason = {
    withdrawn: "这张草稿已撤回，未保存。",
    superseded: "这张草稿已被更新，请核对新版。",
    saved: "已保存到本机。"
  }[status];
  if (!reason) return;
  delete card.dataset.accountDraft;
  for (const button of card.querySelectorAll("button")) {
    button.disabled = true;
    button.hidden = true;
  }
  card.querySelector("[data-proposal-result]").textContent = reason;
}

// 历史对话沿用当轮工具回执。无回执的旧记录保持未知，不从答案或来源链接推断。
function readingSummary(receipt) {
  const pages = receipt.pdf_pages_by_version;
  const parts = [];
  if (receipt.note_versions) parts.push(`笔记正文 ${receipt.note_versions} 版`);
  if (receipt.topic_excerpts) parts.push(`专题摘录 ${receipt.topic_excerpts} 段`);
  if (receipt.topic_rows) parts.push(`专题表格证据 ${receipt.topic_rows} 条`);
  if (!pages.length && !receipt.topic_excerpts && !receipt.topic_rows) parts.push("未取得 PDF 原页正文");
  else if (pages.length === 1) parts.push(`PDF 第 ${pages[0].join("、")} 页片段`);
  else if (pages.length > 1) parts.push(`PDF 共 ${pages.length} 个版本，取得 ${pages.flat().length} 页片段（按版本计）`);
  return "本轮工具回执 · " + parts.join(" · ");
}

// 跳转地址只取回执。沿用公开 HTTPS 和本机 Wiki 原页两种路径，异常旧记录退回文本。
function sourceLink(source, text, className) {
  const href = source.href;
  if (typeof href !== "string") return null;
  if (!/^\/api\/wiki\/pdf\/[a-f0-9]{64}#page=[1-9]\d*$/.test(href)) {
    if (!/^https:\/\/[^/\\]/i.test(href) || /[\\\u0000-\u001f]/.test(href)) return null;
    try {
      const url = new URL(href);
      if (!url.hostname || url.username || url.password) return null;
    } catch {
      return null;
    }
  }
  const link = element("a", text, className);
  // 只用归档工具返回的物理页定位，不从回答文本推测页码或更改已有锚点。
  if (source.task_id && source.evidence_id && /\.pdf$/i.test(href) &&
      Number.isSafeInteger(source.physical_page) && source.physical_page > 0) {
    link.href = href + "#page=" + source.physical_page;
  } else link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function sourceLocation(source) {
  const date = source.evidence_on || source.observed_at;
  const available = source.review_from || source.published_at;
  return [source.locator, date && !source.locator?.includes(date) && `资料日期 ${date}`,
    available && available !== date && `可用日期 ${available}`, source.evidence_scope].filter(Boolean).join(" · ");
}

// 列表、正文预览和策略依据共用来源回执，保留页码、日期与历史版本。片段始终按纯文本处理。
function sourceRow(source, number, inAnalysis = false) {
  const row = element("div", "", "source");
  const title = number ? `[${number}] ${source.title}` : source.title;
  const origin = source.wiki_note_version ? wikiOrigin(source) : (source.historical ? "沿用此前来源 · " : "");
  row.append(sourceLink(source, title) || element("span", title),
    element("small", (inAnalysis ? "策略总述 · " : "") + origin + sourceLocation(source)));
  // 专题返回核验过的摘录。旧版单页预览把页码和文本一起序列化，展示时只解开已知格式。
  let text = source.excerpt || source.verified_excerpt;
  if (typeof text === "string" && text.startsWith("{") && source.research_kind === "filing") {
    try {
      const page = JSON.parse(text);
      if (Number.isInteger(page.页码) && page.页码 > 0 && typeof page.文本 === "string") {
        text = "摘录自第 " + page.页码 + " 页\n" + page.文本;
      }
    } catch { /* 旧回执可能只有截断的文本，原样展示。 */ }
  }
  if (typeof text === "string" && text.trim()) {
    const excerpt = element("details");
    excerpt.append(element("summary", "查看证据片段"), element("blockquote", text));
    row.append(excerpt);
  }
  return row;
}

function inlineCitation(source, number, answer) {
  const link = sourceLink(source, `[${number}]`, "report-citation");
  if (!link) return null;
  link.title = [source.title, sourceLocation(source)].filter(Boolean).join(" · ");
  link.setAttribute("aria-label", `查看来源 ${number} · ${link.title}`);
  return citationTrigger(link, answer, () => sourceRow(source, number));
}

// 单条链接和专题组按钮共用展开状态。每次点击才构建预览，避免重复渲染长摘录。
function citationTrigger(link, answer, preview) {
  link.setAttribute("aria-expanded", "false");
  // 每条回答只展开一条预览。保留原始 href，允许组合键或右键直接打开原件。
  link.addEventListener("click", event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || event.button) return;
    event.preventDefault();
    const previous = answer.querySelector('.report-citation[aria-expanded="true"]');
    previous?.setAttribute("aria-expanded", "false");
    answer.querySelector(".citation-preview")?.remove();
    if (previous === link) return;
    const panel = preview();
    panel.classList.add("citation-preview");
    panel.querySelectorAll("details").forEach(details => { details.open = true; });
    const close = element("button", "收起", "text-button");
    close.type = "button";
    close.addEventListener("click", () => {
      link.setAttribute("aria-expanded", "false");
      panel.remove();
      link.focus();
    });
    panel.prepend(close);
    // 表格内的引用预览占据回复宽度，避免被单元格和横向滚动容器截断。
    link.closest(".answer-table, p, h3, ul, ol, blockquote").after(panel);
    link.setAttribute("aria-expanded", "true");
  });
  return link;
}

function renderReply(response, data) {
  if (data.session) response.dataset.turnSession = data.session;
  response.replaceChildren(element("div", "助手", "sender"));
  // 只有完整的结构化买卖卡才折叠重复说明。观察、缺项、部分交付及历史卡保留原文。
  const analysis = data.strategy_analysis;
  const compact = data.position_cards?.length && data.position_cards.every(card => card.order && card.execution_text)
    && data.reply_quality !== "partial" && !data.strategy_interrupted && !data.missing_notice
    && analysis?.thesis && analysis.risk && analysis.counter_evidence;
  if (compact) response.append(element("p", analysis.thesis, "strategy-thesis"));
  if (data.position_cards?.length) response.append(renderPositionCards(data.position_cards, data.sources, data.session, data));
  const answer = element("div", "", "answer-body");
  // 展示序号仅在这条回答内有效。策略卡另有编号，查询列表和冲突 ID 都不能证明引用。
  const citations = new Map();
  if (!data.position_cards?.length && data.source_scope !== "queried") {
    for (const [index, source] of (data.sources || []).entries()) {
      const id = source.citation_id;
      if (/^S\d{3,}$/.test(id)) citations.set(id, citations.has(id) ? null : index + 1);
    }
  }
  answer.append(renderAdvisorMarkdown(data.answer, citations.size ? id => {
    const number = citations.get(id);
    return number ? inlineCitation(data.sources[number - 1], number, answer) : null;
  } : null));
  if (compact) {
    const notes = element("div", "", "strategy-notes");
    notes.append(element("p", "风险与局限　" + analysis.risk), element("p", "反证与待核　" + analysis.counter_evidence));
    const full = element("details", "", "sources strategy-full");
    full.append(element("summary", "完整答复与委托说明"), answer);
    response.append(notes, full);
  } else response.append(answer);
  // 缺项属于任务状态。即使保留阶段分析，也不能把正文解析为正式策略卡。
  if (data.missing_notice && !data.answer?.includes(data.missing_notice)) {
    response.append(element("small", data.missing_notice));
  }
  if (data.reading_receipt) response.append(element("small", readingSummary(data.reading_receipt)));
  const hasPreview = data.account_draft || data.position_proposal || data.account_proposal;
  const draftChanged = data.account_draft_changed || Boolean(data.account_draft);
  if (hasPreview) response.append(renderAccountDraft(data));
  if (data.trade_review_proposal) response.append(renderTradeReview(data.trade_review_proposal, data.chat_id || state.chatId, data.session));
  for (const card of response.querySelectorAll("[data-proposal-session]")) {
    showProposalState(card, data.proposal_status);
  }
  // 同一聊天只有一张有效账户卡。闲聊不改草稿，删除最后一项则关闭旧卡，不影响成交复盘。
  if (data.closed_proposals || draftChanged) {
    for (const card of byId("turns").querySelectorAll("[data-proposal-session]")) {
      const session = card.dataset.proposalSession;
      const replaced = draftChanged && card.hasAttribute("data-account-draft") && session !== data.session;
      showProposalState(card, data.closed_proposals?.[session] ||
        (replaced && (data.account_draft ? "superseded" : "withdrawn")));
    }
  }
  if (data.wiki_research?.原件) {
    const research = data.wiki_research;
    const pages = research.发送给模型的页码.join("、");
    response.append(element("small", `原件 ${research.原件.原件总页数} 页 · 解析 ${research.本机解析页数} 页 · 模型读取第 ${pages} 页片段（${research.发送给模型的原文字符数} 字符）`));
  }
  if (data.wiki_auto || (data.wiki_sources?.length && data.chat_id && data.session)) response.append(renderWikiSave(data));
  if (data.wiki_note) {
    const note = data.wiki_note;
    const row = element("div", "", "wiki-save");
    if (note.id) {
      const labels = { created: "研究笔记已保存", updated: "研究笔记已更新", unchanged: "已复用同一研究笔记" };
      row.append(element("small", labels[note.status]), wikiLink(note.title, `/api/wiki/index.html#note-${note.id}`));
    } else {
      row.append(element("small", "研究笔记未保存 · " + note.reason));
    }
    response.append(row);
  }
  const receipts = element("div", "", "reply-evidence");
  if (data.sources?.length) {
    const sources = element("details", "", "sources");
    const label = data.source_scope === "queried" ? "查询资料" : "来源";
    sources.append(element("summary", label + "（" + data.sources.length + "）"));
    for (const source of data.sources) {
      const number = citations.get(source.citation_id);
      const inAnalysis = data.analysis_source_numbers?.includes(source.source_number);
      sources.append(sourceRow(source, number, inAnalysis));
    }
    receipts.append(sources);
  } else if (!hasPreview && !draftChanged && !data.trade_review_proposal &&
      !data.position_overview && data.tool_calls?.some(call => call.ok)) {
    response.append(element("small", "本轮查询无可展示的引用。"));
  }
  const steps = data.tool_calls?.filter(call => call.summary || call.ok === false) || [];
  if (steps.length) {
    const activity = element("details", "", "sources");
    const list = element("ul", "", "tool-activity");
    for (const step of steps) {
      const text = step.summary || step.name || "工具";
      list.append(element("li", step.ok === false ? "未成功 · " + text : text));
    }
    const failed = steps.filter(step => step.ok === false).length;
    const summary = element("summary", "本轮查了什么" + (failed ? ` · ${failed} 步未成功` : ""));
    if (failed) summary.className = "tool-warning";
    activity.append(summary, list);
    receipts.append(activity);
  }
  if (data.session) {
    const trace = element("details", "", "sources trace-id");
    const footer = element("div", "", "reply-session");
    const copy = copyIdButton(data.session, "复制 ID");
    footer.append(element("code", data.session), copy);
    trace.append(element("summary", "本轮 Trace ID"), footer);
    receipts.append(trace);
  }
  if (receipts.childElementCount) response.append(receipts);
}

// 保留服务端给出的北京时间和非零秒数，不根据浏览器时区重算策略有效期。
function strategyPeriod(order) {
  const local = value => value.slice(0, 19).replace("T", " ").replace(/(\d\d:\d\d):00$/, "$1");
  const start = local(order.valid_from), end = local(order.valid_until);
  return start + " 至 " + (start.slice(0, 10) === end.slice(0, 10) ? end.slice(11) : end);
}

// 条件单字段来自服务端校验结果。反转单先启动监控，达到监控价不等于触发委托。
function renderOrderMetrics(card) {
  const { trigger, limit_price_cny, quantity } = card.order;
  const comparison = trigger.operator === "gte" ? "≥" : "≤";
  const metrics = element("dl", "", "order-metrics");
  const fields = [
    [trigger.reversal_pct ? "监控起点" : "最新价触发条件", `${comparison} ${trigger.price_cny}`, "元"],
    ["委托限价", limit_price_cny, "元"], [card.action + "数量", quantity, "股"]
  ];
  for (const [label, value, unit] of fields) {
    const field = element("div", "");
    const amount = element("dd", "");
    amount.append(element("b", value), " " + unit);
    field.append(element("dt", label), amount);
    metrics.append(field);
  }
  return metrics;
}

function renderStructuredStrategyCard(card, sources, session, index, reply) {
  const section = element("section", "", "strategy-order");
  const order = card.order;
  const header = element("div", "", "order-title");
  const heading = element("h3", card.name);
  const buySide = ["买入", "加仓"].includes(card.action);
  const reversal = order?.trigger.reversal_pct;
  const kind = order ? (reversal ? (buySide ? "反弹买入" : "回落卖出") : (buySide ? "定价买入" : "定价卖出"))
    : card.watch_trigger ? "买入观察" : card.action;
  heading.append(element("span", kind));
  const status = order ? "草案 · 未下单" : "无委托";
  header.append(heading, element("span", (card.hypothetical ? "模拟 · " : "") + status));
  section.append(header);
  if (order) {
    const compare = condition => `最新价 ${condition.operator === "gte" ? "≥" : "≤"} ${condition.price_cny} 元`;
    section.append(renderOrderMetrics(card));
    // 回看时始终使用出卡当时的核对结果。缺少原持仓的旧卡只列成交后的数值。
    const valuation = card.valuation;
    const after = element("dd", "");
    if (valuation?.before_quantity != null) after.append(valuation.before_quantity + " 股 → ");
    after.append(element("strong", card.after_quantity == null ? "待核算" : card.after_quantity + " 股"));
    const weight = card.after_weight_pct == null ? "账户占比待估算" :
      `账户占比约 ${card.after_weight_pct}%${card.after_weight_estimated ? "（据本机持仓和现金估算）" : ""}`;
    if (card.after_weight_pct != null) after.append(" · " + weight);
    const facts = element("dl", "", "order-primary");
    if (reversal) {
      const move = buySide ? "最低价反弹" : "最高价回落";
      facts.append(element("dt", "触发条件"), element("dd", `从监控以来的${move}至少 ${reversal}%`));
    }
    if (order.invalidate) facts.append(element("dt", "提前失效"), element("dd", "触发前" + compare(order.invalidate)));
    facts.append(element("dt", "全部成交后"), after, element("dt", "有效期（北京时间）"),
      element("dd", strategyPeriod(order)));
    section.append(facts, element("small", "限价委托，触发不保证成交。", "order-warning"));
    const calculation = element("details", "", "sources order-calculation");
    const breakdown = element("dl", "", "strategy-order-facts");
    const rows = [];
    if (card.execution_text) rows.push(["执行条件", card.execution_text]);
    if (card.order_amount_cny != null) {
      rows.push([card.purchase ? "买入本金上限" : "限价委托金额", `¥${card.order_amount_cny}`]);
    }
    if (card.after_weight_pct == null) rows.push(["成交后占比", weight]);
    const buy = card.purchase;
    if (buy) {
      const assets = buy.assets_estimated ? "估算总资产" : "总资产";
      rows.push(["本笔占交易前资产", buy.order_weight_pct == null ? "总资产未知，无法测算" :
        `${card.order_amount_cny} 元 ÷ ${assets} ${buy.before_assets_cny} 元 ≈ ${buy.order_weight_pct}%`]);
      if (buy.cash_usage_pct != null) {
        rows.push(["本笔占交易前可用现金", `${card.order_amount_cny} 元 ÷ ${buy.before_cash_cny} 元 ≈ ${buy.cash_usage_pct}%（不含费用）`]);
      }
      const before = buy.before_average_cost_cny == null ? "" : `（原均价 ${buy.before_average_cost_cny} 元/股）`;
      rows.push(["买入后预计均价", buy.after_average_cost_cny == null ? "原成本未知，无法测算" :
        `${buy.after_average_cost_cny} 元/股${before}`]);
    }
    // 这里只排版程序校验过的同一张卡。旧卡和缺总资产时不反推分母。
    if (valuation) {
      const value = `${card.after_quantity} 股 × ${order.trigger.price_cny} 元 = ${valuation.market_value_cny} 元`;
      const basis = order.trigger.reversal_pct ? "监控价" : "触发价";
      rows.push([basis + "估值", value]);
      if (valuation.assets_at_trigger_cny != null && card.after_weight_pct != null) {
        rows.push(["仓位测算", `持仓市值 ${valuation.market_value_cny} 元 ÷ 调整后总资产 ${valuation.assets_at_trigger_cny} 元 ≈ ${card.after_weight_pct}%`]);
      }
      rows.push(["测算假设", `本单按限价全部成交，持仓按${basis}估值。忽略费用，其他资产不变。` +
        (order.trigger.reversal_pct ? "实际触发价取决于监控后的价格变化。" : "")]);
    }
    if (card.after_execution) rows.push(["成交后复核", card.after_execution]);
    for (const [label, value] of rows) breakdown.append(element("dt", label), element("dd", value));
    calculation.append(element("summary", "执行说明与测算"), breakdown);
    if (rows.length) section.append(calculation);
  } else if (card.watch_trigger) {
    const { operator, price_cny } = card.watch_trigger;
    section.append(element("p", `最新价 ${operator === "gte" ? "≥" : "≤"} ${price_cny} 元时复核买入机会`),
      element("small", "价格观察，暂无委托股数。"));
  } else {
    section.append(element("small", card.after_quantity == null ? "持仓待确认" : `持仓 ${card.after_quantity} 股`));
  }
  const evidence = element("details", "", "sources");
  evidence.append(element("summary", "策略依据"), element("p", card.reason));
  for (const item of sources || []) {
    if (card.source_numbers?.includes(item.source_number)) evidence.append(sourceRow(item, item.source_number));
  }
  section.append(evidence);
  if (reply?.strategy_analysis) {
    const download = element("button", "下载策略卡", "text-button");
    download.type = "button";
    download.addEventListener("click", () => downloadStrategyCard(card, reply, index));
    section.append(download);
  }
  if (order && !card.hypothetical && session) {
    const button = element("button", "复盘此策略", "text-button");
    button.type = "button";
    button.addEventListener("click", () => {
      const question = byId("question");
      if (question.readOnly) return;
      question.value = `复盘 ${card.name} 的实际成交，关联 ${session} 第 ${index} 张策略卡。成交时间：；实际买卖：；股数：；成交价：`;
      question.focus();
    });
    section.append(button);
  }
  return section;
}

function wikiOrigin(source) {
  return "旧笔记 · " + (source.wiki_note_title || source.wiki_note_id?.slice(0, 8) || "历史判断") +
    " · " + source.wiki_note_version + " · ";
}

// 只导出当前卡、同轮总述和采用的引用。复用服务端已核算的字段，避免重新推算或混入其他卡。
function downloadStrategyCard(card, reply, index) {
  const selected = new Set([...card.source_numbers, ...(reply.analysis_source_numbers || [])]);
  const payload = {
    session: reply.session, card_number: index, card, analysis: reply.strategy_analysis,
    analysis_source_numbers: reply.analysis_source_numbers || [],
    sources: (reply.sources || []).filter(item => selected.has(item.source_number))
      .map(({source_number, title, href, locator}) => ({source_number, title, href, locator})),
    assumptions: "单卡独立测算，按限价全部成交，按触发价或监控价估值，不含费用。仅为草案，未下单。"
  };
  const blob = new Blob([JSON.stringify(payload, null, 2)], {type: "application/json;charset=utf-8"});
  const link = element("a", "");
  link.download = `strategy-${card.symbol}-${reply.session}-${index}.json`;
  link.href = URL.createObjectURL(blob);
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}

function renderPositionCards(cards, sources, session, reply) {
  const wrapper = element("div", "", "position-cards");
  cards.forEach((card, index) => {
    if ("order" in card) wrapper.append(renderStructuredStrategyCard(card, sources, session, index + 1, reply));
  });
  if (cards.filter(item => item.order).length > 1) {
    wrapper.append(element("small", "各条件按当前账户独立测算。任一成交后，先复核其他条件单，再决定后续操作。"));
  }
  const legacy = cards.filter(item => !("order" in item));
  if (!legacy.length) return wrapper;
  const table = element("table", "");
  table.append(element("caption", "条件策略草案"));
  const header = element("tr", "");
  for (const title of ["标的", "触发条件", "动作和股数", "操作后股数 / 占比", "生效及取消"]) {
    const cell = element("th", title);
    cell.scope = "col";
    header.append(cell);
  }
  const head = element("thead", "");
  head.append(header);
  const body = element("tbody", "");
  for (const card of legacy) {
    const row = element("tr", "");
    const comparator = card.operator === "gte" ? "≥" : "≤";
    const trigger = card.price_cny ? `${card.trigger} · ${comparator} ${card.price_cny} 元` : card.trigger;
    const action = `${card.action} · ${card.quantity === null ? "股数待核算" : card.quantity + " 股"}`;
    const after = card.after_quantity === null ? "股数待核算" : `${card.after_quantity} 股`;
    const weight = card.after_weight_pct === null ? "占比待核算" : `约 ${card.after_weight_pct}%`;
    for (const value of [card.name + (card.hypothetical ? "（模拟）" : ""), trigger, action, `${after} / ${weight}`, card.validity]) {
      row.append(element("td", value));
    }
    body.append(row);
  }
  table.append(head, body);
  const scroll = element("div", "", "legacy-orders");
  scroll.append(table);
  wrapper.append(scroll, element("small", "每条是独立情景。发生交易或账户变化后，请重新核对。"));
  return wrapper;
}

// 草稿展示更新后的整份快照。只把当前会话和卡片版本交回服务端，不从页面拼装持仓或金额。
function renderAccountDraft(data) {
  const { account_draft: draft, session, position_task: task } = data;
  const chatId = data.chat_id || state.chatId;
  const row = element("div", "", "position-proposal");
  const result = element("small", "加粗项为本次更新。确认后一起保存到本机。");
  row.dataset.proposalSession = session;
  result.dataset.proposalResult = "";
  result.setAttribute("role", "status");

  function group(title, fields, changed) {
    const values = element("small", "");
    for (const [key, text] of Object.entries(fields)) {
      if (values.childNodes.length) values.append(" · ");
      values.append(changed?.includes(key) ? element("strong", text) : text);
    }
    row.append(element("div", title), values);
  }

  // 旧消息只保留当时的预览和保存状态，不能用旧卡的部分字段覆盖当前账户。
  const positions = draft?.positions ?? (data.position_proposal ? [data.position_proposal] : []);
  for (const stock of positions) {
    group(`${stock.name} · ${stock.symbol}`, {
      quantity: `总持仓 ${stock.quantity} 股`,
      average_cost_cny: stock.average_cost_cny == null ? "成本待补充" : `成本 ¥${stock.average_cost_cny}/股`,
      sellable_quantity: stock.sellable_quantity == null ? "可卖股数待补充" : `可卖 ${stock.sellable_quantity} 股`,
    }, stock.changed_fields);
  }
  const funds = draft ? draft.account : data.account_proposal ?? data.position_proposal;
  if (funds?.account_value_cny != null || funds?.available_cash_cny != null) {
    group("账户资金", {
      account_value_cny: funds.account_value_cny == null ? "总资产待补充" : `总资产 ¥${funds.account_value_cny}`,
      available_cash_cny: funds.available_cash_cny == null ? "可用现金待补充" : `可用现金 ¥${funds.available_cash_cny}`,
    }, draft?.changed_funds);
  }
  if (!draft) {
    result.textContent = "旧版确认卡仅供查看。如需保存，请重新说明持仓或资金。";
    row.append(result);
    return row;
  }

  row.dataset.accountDraft = "";
  const save = element("button", task ? "确认并继续策略" : "确认保存", "quiet");
  const discard = element("button", "撤回整张卡", "text-button");
  save.type = discard.type = "button";
  save.addEventListener("click", () => submit(true));
  discard.addEventListener("click", () => submit(false));
  row.append(save, discard, result);
  return row;

  async function submit(confirm) {
    if (state.busy || state.waiting || state.chatId !== chatId || !row.hasAttribute("data-account-draft")) return;
    state.busy = true;
    state.running = true;
    syncControls();
    renderDebug();
    result.textContent = confirm ? (task ? "正在保存并继续原策略…" : "正在保存…") : "正在撤回…";
    try {
      const path = confirm ? "/api/account/confirm" : "/api/account/discard";
      const receipt = await workspaceRequest(path, { chat_id: chatId, session });
      if (receipt.status !== (confirm ? "saved" : "withdrawn")) throw new Error("未收到操作回执，请刷新后核对。");
      showProposalState(row, receipt.status);
      if (Array.isArray(receipt.tasks)) state.tasks = receipt.tasks;
      if (receipt.task_notice) result.textContent += receipt.task_notice;
      if (!confirm) return;
      memoryView.loaded = false;
      const next = receipt.continuation;
      if (next && state.chatId === chatId) {
        if (!next.reply?.session) {
          result.textContent += next.reply?.error || "原策略暂未能继续。";
        } else {
          state.latest = next.reply;
          state.routing = next.reply.routing_state ?? state.routing;
          state.chatUsage = next.reply.chat_usage ?? state.chatUsage;
          state.tasks = next.reply.tasks ?? state.tasks;
          const response = addTurn(next.question, next.reply);
          showOutcome(response, next.reply, next.question);
          response.scrollIntoView({ block: "nearest" });
        }
      }
    } catch (error) {
      result.textContent = error.message || "操作未完成，请刷新后核对。";
    } finally {
      state.busy = false;
      state.running = false;
      syncControls();
      renderDebug();
    }
  }
}

// 确认卡和已保存的复盘使用同一份成交与原计划展示。
function renderTradeReview(record, chatId, session) {
  const card = element("section", "", "position-proposal");
  // 仅有日期的成交保留用户给出的精度，旧版带时区的记录仍按北京时间显示。
  const time = record.executed_at.includes("T")
    ? "成交时间 " + record.executed_at.slice(0, 16).replace("T", " ") + "（北京时间）"
    : "成交日期 " + record.executed_at + "（未提供时分）";
  card.append(element("strong", `${record.name} · ${record.side} ${record.quantity} 股 · ¥${record.price_cny}/股`),
    element("small", time));
  if (record.plan) {
    const { plan, comparison } = record;
    const link = element("a", `原策略 · 第 ${plan.card} 张`);
    link.href = `/chat-trace/${plan.chat_id}#${plan.session}`;
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    card.append(link, element("p", `原计划 ${plan.action} ${plan.order.quantity} 股，限价 ¥${plan.order.limit_price_cny}。`),
      element("small", `实际股数与计划差 ${comparison.quantity_difference} 股 · ${comparison.within_plan_window ? "在有效期内" : "在有效期外"}`));
  } else {
    card.append(element("small", "自主成交 · 未关联策略卡"));
  }
  card.append(element("p", record.review));
  if (session) {
    const button = element("button", "确认保存复盘", "quiet");
    const status = element("small", "");
    card.dataset.proposalSession = session;
    status.dataset.proposalResult = "";
    button.type = "button";
    status.setAttribute("role", "status");
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        await workspaceRequest("/api/trade/confirm", { chat_id: chatId, session });
        status.textContent = "复盘已保存到投资记忆。";
        button.hidden = true;
        memoryView.loaded = false;
      } catch (error) {
        status.textContent = error.message || "暂时无法保存复盘。";
        button.disabled = false;
      }
    });
    card.append(button, status);
  }
  return card;
}

function renderWikiSave(data) {
  const row = element("div", "", "wiki-save");
  let saved = data.wiki_auto?.documents?.[0]?.id;
  const status = element("small", saved ? "已自动归档原件及本轮分析。" : data.wiki_auto?.reason || "");
  status.setAttribute("role", "status");
  if (!saved && !(data.wiki_sources?.length && data.chat_id && data.session && !data.wiki_auto)) {
    row.append(status);
    return row;
  }
  const button = element("button", saved ? "在 Wiki 查看" : "保存到研究 Wiki", "quiet");
  button.type = "button";
  button.addEventListener("click", async () => {
    if (saved) {
      await openMemory("wiki", saved);
      return;
    }
    button.disabled = true;
    try {
      const result = await workspaceRequest("/api/wiki", { chat_id: data.chat_id, session: data.session });
      saved = result.saved[0].id;
      button.textContent = "在 Wiki 查看";
      status.textContent = `已保存 ${result.saved.length} 份原件及本轮分析。`;
    } catch (error) {
      status.textContent = error.message || "研究资料暂时无法保存。";
    } finally {
      button.disabled = false;
    }
  });
  row.append(button, status);
  return row;
}

function actionLabel(data) {
  const labels = {
    resume_position: "已确认持仓 · 自动继续原策略",
    resume_account: "已确认资金 · 自动继续原策略",
    retry: "重新生成策略", cancel: "取消任务",
  };
  if (data.system_action_kind) return labels[data.system_action_kind] || "任务操作";
  // 历史记录仅有系统标记，须核对同轮任务及确认回执，不能按相同提问文本猜测。
  const task = data.tasks?.find(item => item.last_session === data.session);
  if (task?.status === "cancelled") return labels.cancel;
  if (!task?.confirmation_session) return "任务操作";
  return task.confirmation_kind === "account" ? labels.resume_account : labels.resume_position;
}

function addTurn(message, data = {}) {
  byId("welcome").hidden = true;
  const question = data.system_action
    ? element("p", actionLabel(data), "turn-action")
    : element("article", "", "message user");
  if (!data.system_action) question.append(element("div", "你", "sender"), element("p", message));
  const response = element("article", "", "message");
  byId("turns").append(question, response);
  return response;
}

const editDialog = byId("edit-message-dialog");
const editInput = byId("edit-message");

// 编辑的目标由原会话和轮次定位。原句重发和修改后发送共用同一入口。
function editQuestion(session, question) {
  if (state.busy || state.waiting || !state.chatId) return;
  editDialog.dataset.session = session;
  editDialog.dataset.chatId = state.chatId;
  editDialog.dataset.branchId = crypto.randomUUID().replace(/-/g, "");
  editInput.value = question;
  editInput.setCustomValidity("");
  byId("edit-status").textContent = "";
  editDialog.showModal();
  editInput.setSelectionRange(question.length, question.length);
}

byId("edit-cancel").addEventListener("click", () => editDialog.close());
editDialog.addEventListener("cancel", event => {
  if (state.busy) event.preventDefault();
});
editInput.addEventListener("input", () => {
  editInput.setCustomValidity("");
  byId("edit-status").textContent = "";
});
editInput.addEventListener("keydown", event => {
  if (event.isComposing || event.keyCode === 229 || event.key !== "Enter" || event.shiftKey) return;
  event.preventDefault();
  if (!event.repeat) editInput.form.requestSubmit();
});

byId("edit-message-form").addEventListener("submit", async event => {
  event.preventDefault();
  const { session, chatId, branchId } = editDialog.dataset;
  if (state.busy || state.waiting || state.chatId !== chatId) return;
  const question = editInput.value.trim();
  if (!question || question === "@" || /^@深度搜索[\s:：]*$/.test(question)) {
    editInput.setCustomValidity("请输入完整的问题。");
    editInput.reportValidity();
    return;
  }
  const sendButton = byId("edit-send");
  state.busy = true;
  editInput.readOnly = sendButton.disabled = byId("edit-cancel").disabled = true;
  sendButton.textContent = "正在回答…";
  byId("edit-status").textContent = "";
  syncControls();
  try {
    const result = await fetch("/api/chat/branch", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ chat_id: branchId, source_chat_id: chatId, source_session: session, question }),
    });
    const data = await result.json();
    // 模型失败也可能已经归档。根据服务端返回的会话号切换，防止重复发送并保留失败记录。
    if (data.chat_id !== branchId) {
      byId("edit-status").textContent = data.error || "未能创建分支，请重试。";
      return;
    }
    editDialog.close();
  } catch {
    byId("edit-status").textContent = "暂未收到回执，请先检查最近对话，避免重复发送。";
    refreshChats();
    return;
  } finally {
    state.busy = false;
    editInput.readOnly = sendButton.disabled = byId("edit-cancel").disabled = false;
    sendButton.textContent = "保存并发送";
    syncControls();
  }
  await openChat(branchId);
  refreshChats();
});

function showOutcome(response, data, question) {
  if (live && data.session && !data.system_action) {
    const edit = element("button", "", "edit-question");
    edit.type = "button";
    edit.title = "编辑消息";
    edit.setAttribute("aria-label", edit.title);
    edit.setAttribute("aria-haspopup", "dialog");
    edit.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m4 16-1 5 5-1L20 8a2.83 2.83 0 0 0-4-4Z M14 6l4 4"/></svg>';
    edit.addEventListener("click", () => editQuestion(data.session, question));
    response.previousElementSibling.prepend(edit);
  }
  if (data.inherited) {
    // 分支只展示原问答，旧确认、引用、重试和 Trace 操作都归原会话。
    response.classList.add("inherited-answer");
    const answer = element("div", "", "answer-body");
    answer.append(renderAdvisorMarkdown(data.error || data.answer || ""));
    response.append(element("div", "助手", "sender"), answer);
    return;
  }
  if (!data.error) {
    renderReply(response, data);
    return;
  }
  response.classList.add("response-error");
  renderReply(response, { answer: data.error, session: data.session });
  // 取消失败后仍由面板按任务 ID 操作，不能把「取消任务」当成新的聊天消息重试。
  if (data.system_action_kind === "cancel") return;
  const retry = element("button", "重试", "text-button");
  retry.type = "button";
  retry.addEventListener("click", () => {
    const task = data.tasks?.find(item => item.last_session === data.session && item.status === "failed");
    if (task?.status === "failed" && task.confirmation_session) {
      if (state.tasks.some(item => item.status === "failed" && item.session === task.session)) send(task.question, task.session);
    } else {
      send(question);
    }
  });
  response.append(retry);
}

// 只有停止回执能区分费用预留、模型次数和取证工具限制。旧记录缺少分类时不猜原因。
function topicStatus(task) {
  const result = task.result || {};
  if (task.state === "finished" && result.report?.delivery === "reviewed_partial") return "部分交付";
  if (task.state !== "failed") {
    return { proposed: "待确认", running: "执行中", cancelling: "正在停止", cancelled: "已取消",
      timed_out: "已超时", interrupted: "已中断", finished: "已结束" }[task.state] || "状态未知";
  }
  if (result.stop_reason === "CALL_BUDGET_EXHAUSTED") {
    const reason = { run_spend: "费用预算拦截", cumulative_spend: "累计费用预算拦截",
      model_calls: "模型请求次数达上限", collection_tools: "取证工具次数达上限",
      hook_calls: "工具调用总次数达上限（含 Skill 和 Read）" }[result.stop_detail?.budget_kind];
    return "执行失败 · " + (reason || "预算限制");
  }
  return result.stop_reason === "REPAIR_BUDGET_EXHAUSTED" ? "执行失败 · 纠错次数达上限" : "执行失败";
}

let researchPoll, researchRead = 0;

async function refreshPublicTopics(chatId) {
  // 轮询只读当前聊天；切换或发起更新时，旧响应不能覆盖新页面。
  clearTimeout(researchPoll);
  const read = ++researchRead;
  const conversation = byId("conversation");
  const panel = byId("public-topics");
  if (!chatId) return;
  try {
    const { tasks } = await workspaceRequest(`/api/research/${chatId}`);
    if (state.chatId !== chatId || researchRead !== read) return;
    // origin 是发起工具调用的那轮答复编号。只有找不到原轮次的旧记录才留在会话级入口。
    const turns = byId("turns");
    const replies = new Map([...turns.querySelectorAll(":scope > [data-turn-session]")]
      .map(reply => [reply.dataset.turnSession, reply]));
    const prior = new Map([...conversation.querySelectorAll("details[data-task]")]
      .map(item => [item.dataset.task, item]));
    for (const task of tasks) {
      const target = replies.get(task.origin) || panel;
      const previous = prior.get(task.id);
      // 其他专题轮询或继续追问时，保留已完成报告中打开的原文预览。
      if (previous?.parentElement === target && task.state === "finished" &&
          previous.dataset.state === "finished" && previous.dataset.version === String(task.version)) {
        prior.delete(task.id);
        continue;
      }
      // 取消与最后一份回执可能交错。保留原始记录，恢复对话时不展示迟到的报告。
      const result = task.state === "cancelled" && task.result?.report
        ? { ...task.result, report: null, handoff: null } : (task.result || {});
      const active = task.state === "running" || task.state === "cancelling";
      const card = element("details", "", "reply-details");
      card.dataset.task = task.id;
      card.dataset.state = task.state;
      card.dataset.version = task.version;
      // 已经有后续问答时不自动展开长报告，避免推走读者正在看的内容。
      card.open = previous?.dataset.state === task.state ? previous.open :
        task.state === "proposed" || (target === turns.lastElementChild && Boolean(result.report));
      const request = task.request;
      const budget = task.budget;
      const heading = element("summary", `公开专题 · ${request.stock} · `);
      const status = element("span", topicStatus(task), "topic-status");
      if (active) status.classList.add("is-active");
      heading.append(status);
      // 主助手续答跟随已核对的原卡。折叠时也能阅读，引用和原文仍只在报告内展开。
      const reply = typeof result.assistant_reply === "string" ? result.assistant_reply.trim() : "";
      if (task.state === "finished" && result.handoff === "verified" && result.report &&
          result.report.delivery !== "reviewed_partial" && reply && reply !== result.report.body?.trim()) {
        heading.append(element("span", reply, "topic-reply"));
      }
      card.append(heading);
      card.append(element("p", request.public_question));
      card.append(element("p", `资料期间 ${request.period} · 发布截止 ${request.published_through} · ${request.allow_web ? "可补查公开网页" : "只查公开披露原件"}`));
      if (task.state === "proposed") {
        const names = { filings: "定期报告", announcements: "公告" };
        const sources = (request.required_sources ?? []).map(kind => names[kind] ?? kind).join("及");
        // PublicTopic 省略默认允许的字段。这里只展示权限，实际入库以研究结果为准。
        const wiki = request.allow_wiki_save === false ? "禁止保存研究 Wiki" : "允许保存研究 Wiki";
        card.append(element("p", `报告期末 ${request.report_period_end || "未指定"} · 检索范围 ${sources || "未指定"} · ${wiki}`));
      }
      if (request.unverified_premise) card.append(element("p", "待核前提 · " + request.unverified_premise));
      request.deliverables.forEach(item => card.append(element("div", "· " + item)));
      (request.publication_dates_for || []).forEach(title =>
        card.append(element("div", "· 核对《" + title + "》的披露日期")));
      if (["proposed", "running"].includes(task.state)) {
        if (task.state === "proposed") card.append(element("p", `确认后调用模型和公开资料，最多 ${budget.model_requests} 次模型请求 / US$${budget.max_spend_usd}。`));
        const actions = task.state === "proposed" ? ["start", "cancel"] : ["cancel"];
        const feedback = element("p");
        for (const action of actions) {
          const button = element("button", action === "start" ? "确认并开始" : "取消");
          button.type = "button";
          button.onclick = async () => {
            button.disabled = true;
            try {
              await workspaceRequest(`/api/research/${action}`, { chat_id: chatId, task_id: task.id, version: task.version });
              if (state.chatId === chatId) await refreshPublicTopics(chatId);
            } catch (error) {
              feedback.textContent = error.message;
              button.disabled = false;
            }
          };
          card.append(button);
        }
        card.append(feedback);
      }
      if (result.report) card.append(renderPublicTopicReport(result.report));
      const savedPlan = result.plan || task.checkpoint?.plan;
      if (savedPlan?.plan) {
        const detail = element("details");
        detail.append(element("summary", "研究计划 · 第 " + savedPlan.revision + " 版"),
          element("p", savedPlan.plan));
        card.append(detail);
      }
      const questions = result.report ? [] : (savedPlan?.questions || []);
      const labels = { planned: "计划中", in_progress: "取证中", answered: "已回答", partial: "部分回答", blocked: "受阻", deferred: "待补" };
      for (const question of questions) card.append(element("p", `${labels[question.status] || question.status} · ${question.question}`));
      const handoff = { verified: "已核对", frozen_unread: "已冻结，交接未核对", unfrozen: "未冻结" }[result.handoff];
      const stop = result.stop_detail?.reason || { user_cancelled: "用户取消", model_budget_closing: "预算收尾", handoff_read: "收集及交接结束" }[result.stop_reason] || result.stop_reason;
      if (task.state === "failed" && result.stop_detail?.budget_kind === "run_spend") {
        card.append(element("p", "下一次请求所需的费用预留超过了当时的可用额度，专题已停止。结算后的估算费用可能低于上限。"));
      } else if (handoff && !result.report) {
        card.append(element("p", `交接 ${handoff} · ${stop}`));
      } else if (task.state === "failed" && result.stop_detail?.reason) {
        card.append(element("p", result.stop_detail.reason));
      }
      for (const gap of result.report ? [] : (result.gaps || [])) card.append(element("div", "缺口 · " + gap));
      for (const evidence of result.report ? [] : (result.evidence || []).slice(0, 16)) {
        const row = element("p", `${evidence.title || evidence.evidence_id} · ${evidence.locator || "暂无定位"} `);
        if (/^https?:\/\//i.test(evidence.source_uri || "")) {
          const link = element("a", "原始来源");
          link.href = evidence.source_uri;
          link.target = "_blank";
          link.rel = "noreferrer";
          row.append(link);
        }
        if (evidence.selection_summary?.excerpt_preview) row.append(element("span", " · " + evidence.selection_summary.excerpt_preview));
        card.append(row);
        if (evidence.selection_summary?.excerpt_preview) {
          const readExcerpt = element("button", "查看归档片段");
          readExcerpt.type = "button";
          readExcerpt.onclick = async () => {
            const path = `/api/research/${chatId}/${task.id}?evidence_id=${encodeURIComponent(evidence.evidence_id)}`;
            readExcerpt.disabled = true;
            try {
              const original = await workspaceRequest(path);
              row.append(element("pre", original.payload.excerpt || "此条是索引，正文另按页定位。"));
            } catch (error) {
              row.append(element("small", error.message));
              readExcerpt.disabled = false;
            }
          };
          row.append(readExcerpt);
        }
      }
      if (result.proxy_logs_url) {
        const trace = element("a", `LiteLLM Session · ${result.proxy_session_id}`);
        trace.href = result.proxy_logs_url;
        trace.target = "_blank";
        trace.rel = "noreferrer";
        card.append(trace);
      } else card.append(element("small", `专题 ID · ${task.id}`));
      if (result.usage) {
        const usage = result.usage;
        const denied = usage.local_pre_dispatch_denial_ids?.length;
        const calls = denied && Number.isInteger(usage.accepted_upstream_attempts)
          ? `已导出 ${usage.logged_calls} 条 · 已转发 ${usage.accepted_upstream_attempts} 次 · 本地拦截 ${denied} 次`
          : `已导出 ${usage.logged_calls} 条`;
        card.append(element("p", `${calls} · ${usage.total_tokens} Token · 估算 US$${usage.proxy_spend_estimate_usd}${usage.accepted_attempts_match_reservations ? "" : "（对账未齐）"}`));
      }
      if (task.state === "interrupted") card.append(element("p", "已保留已提交进度。本版无法在进程重启后自动续跑。"));
      target.append(card);
    }
    for (const obsolete of prior.values()) obsolete.remove();
    panel.hidden = !panel.childElementCount;
    if (tasks.some(task => ["running", "cancelling"].includes(task.state))) {
      researchPoll = setTimeout(() => refreshPublicTopics(chatId), 3000);
    }
  } catch (error) {
    if (state.chatId === chatId && researchRead === read && conversation.querySelector("details[data-task]")) {
      // 连接失败时用重试提示代替旧动画，待下一次成功轮询再恢复服务端状态。
      for (const badge of conversation.querySelectorAll(".topic-status.is-active")) {
        badge.classList.remove("is-active");
        badge.textContent = "状态更新失败，正在重试";
      }
      researchPoll = setTimeout(() => refreshPublicTopics(chatId), 5000);
    }
  }
}

// 只认本篇报告随附的明确分组。来源缺失、地址不安全或组定义冲突都退回单条脚注。
function topicCitationGroups(report, article) {
  if (!Array.isArray(report.citation_groups)) return null;
  const groups = new Map();
  for (const group of report.citation_groups) {
    const numbers = group?.numbers;
    if (typeof group?.id !== "string" || !group.id.trim() || typeof group.label !== "string") continue;
    if (!Array.isArray(numbers) || numbers.length < 2 || new Set(numbers).size !== numbers.length) continue;
    if (!numbers.every(n => Number.isSafeInteger(n) && n > 0 &&
      /^https:\/\//i.test(report.sources[n - 1]?.href) && sourceLink(report.sources[n - 1], ""))) continue;
    const key = numbers.map(n => "[[" + n + "]]").join("");
    groups.set(key, groups.has(key) ? null : group);
  }
  return references => {
    const group = groups.get(references);
    if (!group) return null;
    const label = group.label || "相关原文";
    const button = element("button", "[" + group.id + "]", "report-citation");
    button.type = "button";
    button.title = label + " · " + group.numbers.length + " 条原文";
    button.setAttribute("aria-label", "查看" + button.title);
    return citationTrigger(button, article, () => {
      const panel = element("div");
      panel.append(element("strong", label));
      for (const number of group.numbers) panel.append(sourceRow(report.sources[number - 1], number));
      return panel;
    });
  };
}

// 原稿未通过核验。仅在主动展开后按纯文本显示，原稿中的链接和标号不绑定报告来源。
function topicReviewDraft(items) {
  const detail = element("details", "", "sources topic-review");
  detail.append(element("summary", `待复核原稿（${items.length} 段）`));
  detail.addEventListener("toggle", () => {
    if (!detail.open || detail.childElementCount > 1) return;
    detail.append(element("strong", "以下原稿未经核实，不能作为研究依据。", "tool-warning"));
    for (const item of items) {
      const label = Number.isInteger(item.paragraph) ? `原稿第 ${item.paragraph} 段` : "原稿";
      detail.append(element("p", `${label} · ${item.reason || "需核对原文"}`),
        element("blockquote", item.text));
    }
  });
  return detail;
}

function renderPublicTopicReport(report) {
  // 新报告在所述事实旁显示已核验链接；历史报告保留原来的按段展示。
  const article = element("article", "", "answer-body");
  article.append(element("h3", report.title));
  const reviewed = report.delivery === "reviewed_partial";
  const items = reviewed && Array.isArray(report.review_items)
    ? report.review_items.filter(item => typeof item?.text === "string" && item.text.trim()) : [];
  if (reviewed) {
    const notice = element("p");
    notice.append(element("strong", "部分交付"), items.length
      ? ` · ${items.length} 段未核实，已移至文末的待复核原稿。` : " · 仍有未核实事项。");
    article.append(notice);
  } else if (report.status === "partial") article.append(element("p", "部分结果"));
  function citationLink(number, inline) {
    if (typeof number !== "number") return null;
    const source = report.sources[number - 1];
    if (!source || !/^https:\/\//i.test(source.href)) return null;
    // 每一篇专题独立管理自己的预览，不能复用聊天答复的容器或来源编号。
    if (inline) return inlineCitation(source, number, article);
    const link = sourceLink(source, ` 来源 ${number} · ${source.locator}`);
    if (!link) return null;
    link.title = `${source.title} · ${source.locator}`;
    link.setAttribute("aria-label", `来源 ${number} · ${link.title}`);
    return link;
  }

  const hasBody = typeof report.body === "string";
  if (hasBody) {
    article.append(renderAdvisorMarkdown(report.body, number => citationLink(number, true),
      topicCitationGroups(report, article)));
  } else {
    let previousHeading = null;
    for (const section of report.sections || []) {
      if (section.heading !== previousHeading) article.append(element("h4", section.heading));
      previousHeading = section.heading;
      const paragraph = element("p", section.text);
      const link = citationLink(section.source_number, false);
      if (link) paragraph.append(link);
      article.append(paragraph);
    }
  }
  if (report.gaps.length) {
    const gapTitle = report.delivery === "evidence_excerpt_fallback" ? "交付局限与待复核事项" :
      hasBody ? "未核实事项" : "核对范围与局限";
    article.append(element("h4", gapTitle));
    const notes = element("ul");
    for (const note of report.gaps) notes.append(element("li", note));
    article.append(notes);
  }
  if (items.length) article.append(topicReviewDraft(items));
  return article;
}

// 标题来自正在查看的会话。讨论标的独立展示，不能拿它给历史回答重新贴标签。
function updateChatTitle() {
  const current = document.querySelector('#chat-list [data-chat][aria-current="true"]');
  const name = state.chatId ? current?.title || "当前对话" : "新对话";
  const title = byId("chat-title");
  title.textContent = name;
  title.title = name;
}

const branchOrigin = byId("branch-origin");
branchOrigin.addEventListener("click", event => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  if (!state.busy && !state.waiting) openChat(branchOrigin.hash.slice(1));
});

function selectChat(chatId) {
  state.chatId = chatId;
  branchOrigin.hidden = true;
  byId("public-topics").replaceChildren();
  byId("public-topics").hidden = true;
  clearTimeout(researchPoll);
  ++researchRead;
  if (live) history.replaceState(null, "", chatId ? "#" + chatId : location.pathname);
  for (const button of document.querySelectorAll("#chat-list button[data-chat]")) {
    button.setAttribute("aria-current", String(button.dataset.chat === chatId));
  }
  updateChatTitle();
}

let historyRequest = 0;

async function refreshChats() {
  const requestId = ++historyRequest;
  try {
    const result = await fetch("/api/chats");
    const data = await result.json();
    if (requestId !== historyRequest) return;
    if (!result.ok) throw new Error(data.error);
    byId("history-note").textContent = data.chats.length ? "" : "暂无会话";
    byId("chat-list").replaceChildren(...data.chats.map(chat => {
      const button = element("button", chat.title);
      button.type = "button";
      button.title = chat.title;
      button.dataset.chat = chat.chat_id;
      button.setAttribute("aria-current", String(chat.chat_id === state.chatId));
      button.addEventListener("click", () => openChat(chat.chat_id));
      const remove = element("button", "", "chat-history-action");
      remove.title = "移入最近删除";
      remove.innerHTML = '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 6h16M9 6V3h6v3M6 6l1 14h10l1-14M10 10v6m4-6v6"/></svg>';
      remove.type = "button";
      remove.setAttribute("aria-label", "删除对话 " + chat.title);
      remove.addEventListener("click", () => confirmChatDeletion(chat));
      const row = element("li", "", "chat-history-row");
      row.append(button, remove);
      return row;
    }));
    updateChatTitle();
    const deleted = data.deleted_chats || [];
    byId("deleted-chats").hidden = !deleted.length;
    byId("deleted-chat-list").replaceChildren(...deleted.map(chat => {
      const row = element("li", "", "chat-history-row");
      const title = element("span", chat.title, "chat-history-title");
      title.title = chat.title;
      const button = element("button", "恢复", "chat-history-action");
      button.type = "button";
      button.setAttribute("aria-label", "恢复对话 " + chat.title);
      button.addEventListener("click", () => changeChatVisibility(chat.chat_id, "restore"));
      row.append(title, button);
      return row;
    }));
    syncControls();
  } catch {
    if (requestId === historyRequest) byId("history-note").textContent = "暂时无法读取历史会话。";
  }
}

// 侧栏可删除非当前聊天。按目标会话查运行状态，确认只对弹窗打开时的专题版本生效。
async function confirmChatDeletion(chat) {
  if (state.busy) return;
  state.busy = true;
  syncControls();
  try {
    const { running } = await workspaceRequest("/api/chats/" + chat.chat_id + "/trash");
    const dialog = byId("chat-delete-dialog");
    byId("chat-delete-name").textContent = chat.title;
    byId("chat-delete-warning").hidden = !running;
    byId("chat-delete-confirm").textContent = running ? "终止研究并删除" : "移入最近删除";
    dialog.querySelector("form").onsubmit = event => {
      if (event.submitter?.value === "trash") changeChatVisibility(chat.chat_id, "trash", running);
    };
    dialog.showModal();
  } catch (error) {
    byId("history-note").textContent = error.message || "无法核对研究状态，请稍后再试。";
  } finally {
    state.busy = false;
    syncControls();
  }
}

async function changeChatVisibility(chatId, action, running = null) {
  if (state.busy) return;
  state.busy = true;
  syncControls();
  try {
    await workspaceRequest(`/api/chats/${chatId}/${action}`, running || {});
    if (action === "trash" && state.chatId === chatId) resetChat();
    await refreshChats();
    byId("history-note").textContent = running ? "已请求终止研究，对话已移入最近删除。" :
      action === "trash" ? "已移入最近删除。" : "会话已恢复。";
  } catch (error) {
    byId("history-note").textContent = error.message || "会话操作失败。";
  } finally {
    state.busy = false;
    syncControls();
  }
}

async function openChat(chatId, poll = false) {
  if (state.busy || (poll && state.chatId !== chatId)) return;
  clearTimeout(state.poll);
  state.busy = true;
  if (!poll) {
    selectChat(chatId);
    byId("question").value = "";
    questionInput.setCustomValidity("");
    showMentionMenu(false);
    byId("turns").replaceChildren();
    byId("welcome").hidden = true;
    state.latest = null;
    state.routing = null;
    state.attachment = null;
    state.chatUsage = null;
    state.tasks = [];
    renderDebug();
  }
  syncControls();
  try {
    const result = await fetch("/api/chats/" + chatId);
    const data = await result.json();
    if (result.status === 404) resetChat();
    if (!result.ok) throw new Error(data.error);
    branchOrigin.hidden = !data.branch;
    if (data.branch) {
      branchOrigin.href = "#" + data.branch.source_chat_id;
      branchOrigin.textContent = "第 " + data.branch.turn + " 轮分支 · 返回原对话";
    }
    state.attachment = data.attachment || null;
    state.chatUsage = data.chat_usage || null;
    state.tasks = data.tasks || [];
    state.waiting = data.turns.some(turn => turn.state === "pending");
    if (!poll || !state.waiting) {
      byId("turns").replaceChildren();
      byId("welcome").hidden = data.turns.length > 0;
      for (const turn of data.turns) {
        const response = addTurn(turn.question, turn.reply);
        if (turn.state === "pending") {
          renderReply(response, { answer: "正在回答…", session: turn.reply.session });
          response.setAttribute("aria-busy", "true");
        } else {
          showOutcome(response, turn.reply, turn.question);
        }
        state.latest = turn.reply;
        if (turn.reply.routing_state) state.routing = turn.reply.routing_state;
      }
      // 等历史答复建立后再定位专题。等待中的轮次结束也会重建整段历史。
      refreshPublicTopics(chatId);
      byId("conversation").scrollTop = byId("conversation").scrollHeight;
    }
    if (state.waiting) state.poll = setTimeout(() => openChat(chatId, true), 2000);
  } catch (error) {
    state.waiting = false;
    byId("history-note").textContent = error.message || "该会话暂时无法读取。";
  } finally {
    state.busy = false;
    syncControls();
    renderDebug();
  }
}

async function send(raw, taskSession = null, action = "retry") {
  const message = raw.trim();
  if (!message || state.busy || state.waiting) return;
  const actionInfo = taskSession ? { system_action: true, system_action_kind: action } : {};
  const response = addTurn(message, actionInfo);
  if (!live) {
    renderReply(response, { answer: "请打开 http://127.0.0.1:8765/ 开始对话。" });
    return;
  }
  if (!state.chatId) selectChat(crypto.randomUUID().replace(/-/g, ""));
  state.busy = true;
  state.running = true;
  syncControls();
  renderDebug();
  response.setAttribute("aria-busy", "true");
  response.append(element("p", "正在回答…", "response-status"));
  response.scrollIntoView({ block: "nearest" });
  try {
    state.latest = null;
    const payload = taskSession ? { task_session: taskSession } : { question: message };
    const result = await fetch(taskSession ? "/api/tasks/" + action : "/api/chat", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...payload, chat_id: state.chatId }),
    });
    const data = await result.json();
    state.latest = data;
    if ("tasks" in data) state.tasks = data.tasks;
    state.chatUsage = data.chat_usage ?? state.chatUsage;
    if (data.routing_state) state.routing = data.routing_state;
    showOutcome(response, result.ok ? data : { ...data, ...actionInfo, error: data.error || "当前请求失败。" }, message);
  } catch (error) {
    showOutcome(response, { ...actionInfo, error: "暂未收到本地服务的答复。", session: state.latest?.session }, message);
  } finally {
    response.removeAttribute("aria-busy");
    state.busy = false;
    state.running = false;
    syncControls();
    renderDebug();
    response.scrollIntoView({ block: "nearest" });
    refreshChats();
    refreshPublicTopics(state.chatId);
  }
}

const researchMention = "@深度搜索";
const questionInput = byId("question");
const mentionMenu = byId("mention-menu");
const researchOption = byId("mention-research");

function activeMention() {
  // 只识别光标前的独立 @，邮箱地址、已选模式和选中的文本不触发菜单。
  if (questionInput.readOnly || questionInput.selectionStart !== questionInput.selectionEnd ||
      /^@深度搜索(?:[\s:：]|$)/.test(questionInput.value.trimStart())) return null;
  const left = questionInput.value.slice(0, questionInput.selectionStart);
  const match = /(^|[\s，。！？；：、(（])@([^\s@，。！？；：、(（）)]*)$/u.exec(left);
  return match && "深度搜索".startsWith(match[2]) ? { start: match.index + match[1].length, end: left.length } : null;
}

function showMentionMenu(show) {
  mentionMenu.hidden = !show;
  questionInput.setAttribute("aria-expanded", String(show));
  if (show) questionInput.setAttribute("aria-activedescendant", researchOption.id);
  else questionInput.removeAttribute("aria-activedescendant");
}

function chooseResearchMention() {
  const token = activeMention();
  if (!token) return;
  // 同一个 @ 指令始终放在消息开头，随消息保存，重试和历史显示不另设会话开关。
  const before = questionInput.value.slice(0, token.start).trim();
  const after = questionInput.value.slice(token.end).trim();
  questionInput.value = `${researchMention} ${[before, after].filter(Boolean).join(" ")}`;
  questionInput.focus();
  const caret = before ? researchMention.length + 1 + before.length : researchMention.length + 1;
  questionInput.setSelectionRange(caret, caret);
  showMentionMenu(false);
}

questionInput.addEventListener("input", event => {
  questionInput.setCustomValidity("");
  showMentionMenu(!event.isComposing && Boolean(activeMention()));
});
questionInput.addEventListener("compositionend", () => showMentionMenu(Boolean(activeMention())));
questionInput.addEventListener("blur", () => showMentionMenu(false));
questionInput.addEventListener("keydown", event => {
  if (event.isComposing || mentionMenu.hidden) return;
  if (event.key === "Escape") showMentionMenu(false);
  else if (event.key === "Enter" || event.key === "Tab") chooseResearchMention();
  else if (event.key !== "ArrowDown" && event.key !== "ArrowUp") return;
  event.preventDefault();
});
researchOption.addEventListener("pointerdown", event => event.preventDefault());
researchOption.addEventListener("click", chooseResearchMention);

byId("chat-form").addEventListener("submit", event => {
  event.preventDefault();
  if (state.busy || state.waiting) return;
  if (questionInput.value.trim() === "@" || /^@深度搜索[\s:：]*$/.test(questionInput.value.trim())) {
    questionInput.setCustomValidity("请输入要深度搜索的问题。");
    questionInput.reportValidity();
    return;
  }
  showMentionMenu(false);
  send(questionInput.value);
  questionInput.value = "";
});
function resetChat() {
  clearTimeout(state.poll);
  state.waiting = false;
  selectChat(null);
  state.latest = null;
  state.routing = null;
  state.attachment = null;
  state.chatUsage = null;
  state.tasks = [];
  byId("welcome").hidden = false;
  byId("turns").replaceChildren();
  byId("question").value = "";
  questionInput.setCustomValidity("");
  showMentionMenu(false);
  byId("question").focus();
  syncControls();
  renderDebug();
}
byId("reset").addEventListener("click", resetChat);
byId("toggle-inspector").addEventListener("click", event => {
  const inspector = byId("inspector");
  inspector.hidden = !inspector.hidden;
  event.currentTarget.setAttribute("aria-expanded", String(!inspector.hidden));
});
document.addEventListener("keydown", event => {
  if (event.key === "Escape" && !byId("inspector").hidden && !document.querySelector("dialog[open]")) {
    byId("toggle-inspector").click();
    byId("toggle-inspector").focus();
  }
});

for (const preset of document.querySelectorAll("[data-draft]")) {
  preset.addEventListener("click", () => {
    if (!byId("question").readOnly) {
      byId("question").value = preset.dataset.draft;
      questionInput.setCustomValidity("");
      showMentionMenu(false);
      byId("question").focus();
    }
  });
}

async function workspaceRequest(path, payload) {
  const options = payload ? { method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload) } : {};
  const response = await fetch(path, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error);
  return data;
}

function renderMemory(data) {
  byId("preference").value = data.preference;
  byId("use-preference").checked = data.use_preference;
  renderPositions(data.positions || {});
  byId("account-assets").value = data.account?.account_value_cny ?? "";
  byId("account-cash").value = data.account?.available_cash_cny ?? "";
  byId("account-status").textContent = data.account?.updated_at
    ? "已保存 · 更新于 " + wikiDate.format(new Date(data.account.updated_at)) : "暂无已保存的账户资金。";
  byId("trade-review-list").replaceChildren(...(data.trade_reviews?.length
    ? data.trade_reviews.map(record => renderTradeReview(record)) : [element("small", "暂无已保存的成交复盘。")]));
  byId("memory-list").replaceChildren(...data.notes.map(note => {
    const row = element("details", "", "source");
    const label = note.kind === "research" ? "研究" : "经验";
    row.append(element("summary", note.title + " · " + label + " · v" + note.revision + (note.expired ? " · 已过期" : "")),
      element("p", note.text));
    if (note.until) row.append(element("small", "有效至 " + note.until));
    if (note.previous) {
      const previous = element("details", "", "sources");
      previous.append(element("summary", "上一版 v" + note.previous.revision), element("p", note.previous.text));
      row.append(previous);
    }
    const edit = element("button", "编辑", "text-button");
    edit.type = "button";
    edit.addEventListener("click", () => {
      byId("note-kind").value = note.kind;
      byId("note-title").value = note.title;
      byId("note-text").value = note.text;
      byId("note-until").value = note.until;
      byId("note-text").focus();
    });
    row.append(edit);
    return row;
  }));
}

function renderPositions(positions) {
  if (!Object.keys(positions).length) {
    byId("position-list").replaceChildren(element("small", "还没有持仓记录。未登记的股票不会被视为空仓。"));
    return;
  }
  byId("position-list").replaceChildren(...Object.values(positions).map(position => {
    const row = element("div", "", "source");
    const edit = element("button", "编辑", "text-button");
    edit.type = "button";
    edit.addEventListener("click", () => {
      byId("position-symbol").value = position.symbol;
      byId("position-quantity").value = position.quantity;
      byId("position-cost").value = position.average_cost_cny ?? "";
      byId("position-sellable").value = position.sellable_quantity ?? "";
      byId("position-quantity").focus();
    });
    row.append(element("strong", `${position.name} · ${position.quantity} 股`));
    const information = [position.sellable_quantity == null ? "可卖量待确认" : `可卖 ${position.sellable_quantity} 股`,
      position.average_cost_cny != null && `成本 ¥${position.average_cost_cny}/股`,
      position.updated_at && `更新于 ${wikiDate.format(new Date(position.updated_at))}`].filter(Boolean);
    if (information.length) row.append(element("small", information.join(" · ")));
    row.append(edit);
    return row;
  }));
}

async function saveMemory(payload, form) {
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    renderMemory(await workspaceRequest("/api/memory", payload));
    byId("memory-status").textContent = "已保存到本机。";
  } catch (error) {
    byId("memory-status").textContent = error.message || "记忆暂时无法保存。";
  } finally {
    button.disabled = false;
  }
}

const memoryView = { tab: "wiki", loaded: false, documents: [], selected: null, request: 0 };
const wikiDate = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai", dateStyle: "short" });

function wikiLink(label, href) {
  const link = element("a", label);
  link.href = href;
  link.target = "_blank";
  link.rel = "noopener noreferrer";
  return link;
}

function showWikiList() {
  const query = byId("wiki-filter").value.trim().toLocaleLowerCase();
  const docs = memoryView.documents.filter(doc => [doc.title, doc.stock, doc.symbol, doc.period, doc.published]
    .join(" ").toLocaleLowerCase().includes(query));
  byId("wiki-list").replaceChildren(...docs.map(doc => {
    const row = element("button", "", "wiki-entry");
    row.type = "button";
    row.setAttribute("aria-current", String(doc.id === memoryView.selected));
    row.append(element("span", doc.title), element("small", `${doc.published || wikiDate.format(new Date(doc.saved_at))} · ${doc.analysis_count} 条分析`));
    row.addEventListener("click", () => openWikiDocument(doc.id));
    return row;
  }));
  if (!docs.length) {
    byId("wiki-detail").replaceChildren();
    byId("wiki-status").textContent = query ? "没有匹配的归档原件。" : "暂无归档原件。研究笔记可以在完整 Wiki 中查看。";
  } else {
    byId("wiki-status").textContent = "";
  }
  return docs;
}

function renderWikiDocument(doc) {
  const detail = byId("wiki-detail");
  const actions = element("div", "", "wiki-actions");
  actions.append(wikiLink("查看 PDF 原件", doc.pdf), wikiLink("打开 Markdown", `/api/wiki/markdown/${doc.id}`));
  if (doc.original_url.startsWith("https://")) actions.append(wikiLink("公开披露", doc.original_url));
  const meta = [doc.symbol, doc.period && `报告期 ${doc.period}`, doc.published && `披露于 ${doc.published}`,
    `已读 ${doc.pages.length}/${doc.page_count} 页`].filter(Boolean).join(" · ");
  detail.replaceChildren(element("h3", doc.title), element("small", meta), actions);
  if (doc.versions.length) {
    const versions = element("details", "", "sources");
    versions.append(element("summary", `同报告期或同名原件（${doc.versions.length}）`));
    for (const other of doc.versions) {
      const button = element("button", `${other.title} · ${other.published || wikiDate.format(new Date(other.saved_at))}`, "text-button");
      button.type = "button";
      button.addEventListener("click", () => openWikiDocument(other.id));
      const row = element("div", "");
      row.append(button);
      versions.append(row);
    }
    detail.append(versions);
  }
  for (const note of doc.analyses) {
    const section = element("section", "", "wiki-note");
    const pages = element("div", "", "wiki-actions");
    for (const page of note.pages) pages.append(wikiLink(`第 ${page} 页`, `/api/wiki/pdf/${doc.id}#page=${page}`));
    const body = element("div", "", "answer-body");
    body.append(renderAdvisorMarkdown(note.text));
    section.append(element("h4", `保存于 ${wikiDate.format(new Date(note.saved_at))}`), pages, body);
    for (const limitation of note.limitations) section.append(element("small", `资料缺口 · ${limitation}`));
    for (const related of note.related) {
      const button = element("button", `同轮已读 · ${related.title}`, "text-button");
      button.type = "button";
      button.addEventListener("click", () => openWikiDocument(related.id));
      section.append(button);
    }
    const originalSources = (note.sources || []).filter(source => source.href.startsWith("https://"));
    if (originalSources.length) {
      const links = element("details", "", "sources");
      links.append(element("summary", note.source_scope === "cited" ? "本轮引用的网页" : "本轮查询的网页"));
      for (const source of originalSources) {
        const row = element("div", "", "source");
        row.append(wikiLink(source.title, source.href));
        links.append(row);
      }
      section.append(links);
    }
    detail.append(section);
  }
}

async function openWikiDocument(id) {
  memoryView.selected = id;
  const request = ++memoryView.request;
  showWikiList();
  byId("wiki-detail").replaceChildren(element("small", "正在读取研究笔记…"));
  try {
    const document = await workspaceRequest(`/api/wiki/document/${id}`);
    if (request === memoryView.request) renderWikiDocument(document);
  } catch (error) {
    if (request === memoryView.request) byId("wiki-detail").replaceChildren(element("small", error.message || "暂时无法读取。"));
  }
}

async function showMemoryTab(tab, selected = null) {
  memoryView.tab = tab;
  for (const button of document.querySelectorAll("[data-memory-tab]")) {
    const active = button.dataset.memoryTab === tab;
    button.setAttribute("aria-selected", String(active));
    button.tabIndex = active ? 0 : -1;
    byId(button.getAttribute("aria-controls")).hidden = !active;
  }
  if (tab === "wiki") {
    try {
      const data = await workspaceRequest("/api/wiki");
      memoryView.documents = data.documents;
      const docs = showWikiList();
      const id = selected || docs.find(doc => doc.id === memoryView.selected)?.id || docs[0]?.id;
      if (id) await openWikiDocument(id);
    } catch (error) {
      byId("wiki-status").textContent = error.message || "暂时无法读取研究目录。";
    }
  } else if (!memoryView.loaded) {
    try {
      renderMemory(await workspaceRequest("/api/memory"));
      memoryView.loaded = true;
      byId("memory-status").textContent = "";
      byId("position-status").textContent = "";
    } catch (error) {
      for (const id of ["memory-status", "position-status"]) byId(id).textContent = error.message || "记忆暂时无法读取。";
    }
  }
}

async function openMemory(tab = "wiki", selected = null) {
  if (!byId("memory-dialog").open) {
    memoryView.loaded = false;
    byId("memory-dialog").showModal();
  }
  if (selected) byId("wiki-filter").value = "";
  await showMemoryTab(tab, selected);
}

byId("wiki-filter").addEventListener("input", () => {
  const documents = showWikiList();
  if (documents.length && !documents.some(doc => doc.id === memoryView.selected)) openWikiDocument(documents[0].id);
  if (!documents.length) ++memoryView.request;
});
const memoryTabs = [...byId("memory-tabs").querySelectorAll("button")];
for (const button of memoryTabs) button.addEventListener("click", () => showMemoryTab(button.dataset.memoryTab));
byId("memory-tabs").addEventListener("keydown", event => {
  const index = memoryTabs.indexOf(event.target);
  if (index < 0 || !["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  event.preventDefault();
  const direction = event.key === "ArrowLeft" ? -1 : 1;
  const next = event.key === "Home" ? 0 : event.key === "End" ? memoryTabs.length - 1
    : (index + direction + memoryTabs.length) % memoryTabs.length;
  memoryTabs[next].focus();
  showMemoryTab(memoryTabs[next].dataset.memoryTab);
});
byId("open-memory").addEventListener("click", () => openMemory("positions"));
byId("close-memory").addEventListener("click", () => byId("memory-dialog").close());
byId("account-form").addEventListener("submit", async event => {
  event.preventDefault();
  const button = event.currentTarget.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    renderMemory(await workspaceRequest("/api/memory", { kind: "account",
      account_value_cny: byId("account-assets").value.trim(), available_cash_cny: byId("account-cash").value.trim() }));
  } catch (error) {
    byId("account-status").textContent = error.message || "暂时无法保存账户资金。";
  } finally {
    button.disabled = false;
  }
});
byId("position-form").addEventListener("submit", async event => {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type=submit]");
  button.disabled = true;
  try {
    const sellable = byId("position-sellable").value;
    const data = await workspaceRequest("/api/memory", { kind: "position", symbol: byId("position-symbol").value,
      quantity: Number(byId("position-quantity").value), average_cost_cny: byId("position-cost").value.trim(),
      sellable_quantity: sellable === "" ? null : Number(sellable) });
    renderPositions(data.positions);
    form.reset();
    byId("position-status").textContent = "持仓已保存到本机。";
  } catch (error) {
    byId("position-status").textContent = error.message || "暂时无法保存持仓。";
  } finally {
    button.disabled = false;
  }
});
byId("preference-form").addEventListener("submit", event => {
  event.preventDefault();
  saveMemory({ kind: "preference", text: byId("preference").value,
    enabled: byId("use-preference").checked }, event.currentTarget);
});
byId("note-form").addEventListener("submit", event => {
  event.preventDefault();
  saveMemory({ kind: byId("note-kind").value, title: byId("note-title").value,
    text: byId("note-text").value, until: byId("note-until").value }, event.currentTarget);
});

function encodeFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result.split(",", 2)[1]);
    reader.onerror = () => reject(new Error("无法读取本地文件"));
    reader.readAsDataURL(file);
  });
}

byId("attachment").addEventListener("change", async event => {
  const input = event.currentTarget;
  const file = input.files[0];
  input.value = "";
  if (!file || state.busy || state.waiting) return;
  state.busy = true;
  syncControls();
  let message = "";
  try {
    if (file.size > 4 * 1024 * 1024) throw new Error("PDF 最大支持 4 MiB。");
    if (!state.chatId) selectChat(crypto.randomUUID().replace(/-/g, ""));
    const result = await workspaceRequest("/api/attachment",
      { chat_id: state.chatId, name: file.name, data: await encodeFile(file) });
    state.attachment = result.attachment;
  } catch (error) {
    message = error.message || "附件暂时无法保存。";
  } finally {
    state.busy = false;
    syncControls();
    renderDebug();
    if (message) byId("attachment-note").textContent = message;
  }
});

byId("composer-note").textContent = live
  ? "消息保存在本机。对话、启用的偏好及按需读到的资料会发送给 DeepSeek。"
  : "通过本地服务打开后即可对话。";
renderDebug();
if (live) {
  const selectedChat = location.hash.slice(1);
  if (/^[a-f0-9]{32}$/.test(selectedChat)) openChat(selectedChat);
  if (selectedChat === "positions") {
    history.replaceState(null, "", location.pathname);
    openMemory("positions");
  }
  refreshChats();
}
