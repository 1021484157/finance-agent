/* 模拟仓页面只通过同源 API 读取指定日期的投影。新建才推进运行；翻页、选日、导出不发起模型调用。 */
"use strict";
const $ = id => document.getElementById(id);
const form = $("setup-form");
let catalog, view, run, selectedEvent, sequence = 0, timer;
let currentTab = "overview";
const names = {published:"原卡发布", admitted:"准入", rejected:"拒绝", watch:"观察提醒", monitor:"开始监控", trigger:"交易条件触发",
  fill:"模拟成交", limit_wait:"已触发，等待限价", expired:"到期未成交", invalidated:"提前失效", ambiguous:"日内顺序不明", research_failed:"研究未完成"};
const states = {ready:"已就绪", running:"推进中", completed:"已结算", blocked:"已暂停", verified:"结构核验通过",
  claimed:"请求已登记，待对账", failed:"复盘失败", needs_review:"历史答复按当前证据待复核"};
function node(tag,text,cls) {
  const el = document.createElement(tag);
  if (text !== undefined) el.textContent = text;
  if (cls) el.className = cls;
  return el;
}
function showError(e) { $("message").textContent = e.message; }
async function api(path,options) {
  const res = await fetch(path,options);
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || "读取失败");
  return body;
}
function option(value,text) { return new Option(text,value); }
function preset() { return catalog.examples.find(x=>x.id === $("example").value); }
function protocol() {
  const p = preset();
  if (!p) return;
  $("protocol").textContent = p.start+" 至 "+p.end+" · "+p.cadence+"决策 · 初始现金 ¥"+p.cash+" · 投入上限 ¥"+p.cap;
  const funded = Number(catalog.max_usd)>0;
  for (const mode of ["with_reviews", "agent_research", "learning"]) {
    const entry = $("mode").querySelector('[value="'+mode+'"]');
    entry.disabled = !funded || (mode !== "with_reviews" && !p.agent_research);
    if (entry.disabled && $("mode").value === mode) $("mode").value = "frozen";
  }
  const paid = $("mode").value !== "frozen";
  $("paid-row").hidden = $("budget").disabled = !paid;
  $("budget").required = paid;
  $("mode-info").textContent = paid ?
    ($("mode").value === "with_reviews" ? "回放原卡并调用模型复盘。" : "按历史时点可见资料调用模型重新出卡。")+
    "本次共用预算，服务上限 "+catalog.max_usd+" 美元。" :
    "只回放归档记录，不调用模型。"+(funded ? "" : "当前服务未开启付费模式。");
  form.querySelector("[type=submit]").textContent = paid ? "确认预算并开始" : "开始免费回放";
}
async function catalogLoad() {
  catalog = await api("/api/paper");
  $("example").replaceChildren(...catalog.examples.map(x=>option(x.id,x.name+" · "+x.start)));
  $("runs").replaceChildren(...catalog.runs.map(r=>{
    const p = catalog.examples.find(x=>x.id === r.example);
    const type=r.mode==="learning" ? "连续研究与复盘" : r.mode==="agent_research" ? "Agent 历史研究" :
      r.arm ? ({base:"基础决策",with:"读取复盘出卡",without:"独立出卡",repeat:"方法组重复"}[r.arm] || r.arm) : r.requests>0 ? "模型复盘":"原卡回放";
    return option(r.id,(p?.name || r.example)+" · "+(p?.start || "")+" · "+type+" · "+r.id.slice(0,6));
  }));
  $("budget").max = catalog.max_usd;
  $("runbar").hidden = !catalog.runs.length;
  $("empty").hidden = !!catalog.runs.length;
  $("first").disabled = $("new").disabled = !catalog.examples.length;
  if (!catalog.examples.length) $("message").textContent = "未找到可用的策略归档。";
  protocol();
}
// 每次打开默认免费。只有主动选中模型模式并确认预算才允许提交付费参数。
function openSetup() {
  $("mode").value="frozen"; $("budget").value="0";
  protocol(); $("setup").showModal();
}
$("new").onclick = openSetup; $("first").onclick = openSetup; $("cancel").onclick = ()=>$("setup").close();
$("example").onchange = $("mode").onchange = protocol;
form.onsubmit = async e=>{
  e.preventDefault();
  const b = form.querySelector("[type=submit]"); b.disabled = true;
  try {
    // 同一次提交的请求号固定；网络中断重试可取回同一账户。
    const example = preset(), mode=$("mode").value, usd = mode === "frozen" ? "0" : $("budget").value || "0";
    if (mode !== "frozen" && !(Number(usd) > 0 && Number(usd)<=Number(catalog.max_usd))) {
      throw new Error("请输入大于零且不超过服务上限的模型预算。");
    }
    const key=JSON.stringify([example.id,usd,mode]);
    const pending=JSON.parse(sessionStorage.getItem("paper-create") || "null");
    const id=pending?.key === key ? pending.id : crypto.randomUUID();
    sessionStorage.setItem("paper-create",JSON.stringify({key,id}));
    const result=await api("/api/paper/start",{method:"POST",headers:{"Content-Type":"application/json"},
      body:JSON.stringify({example:example.id,request_id:id,mode,usd,
        requests:Number(usd)>0 ? example.decisions*({agent_research:8,learning:10}[mode] || 2) : 0})});
    sessionStorage.removeItem("paper-create"); $("setup").close(); await catalogLoad(); await load(result.run);
  } catch(err) { $("setup").close(); showError(err); } finally { b.disabled=false; }
};
function metric(label,value) { const el=node("div",undefined,"metric");el.append(node("small",label),node("b",value));return el; }
const cny = x=>x == null ? "—" : "¥"+Number(x).toLocaleString("zh-CN",{minimumFractionDigits:2});
// 投影中的净值已包含未投入现金。两组均按同一初始现金展示累计涨跌，显示值不回写账本。
function changePct(value, initial) {
  if (value == null || !Number.isFinite(+value) || !(Number(initial)>0)) return "—";
  return ((Number(value)-Number(initial))/Number(initial)).toLocaleString("zh-CN", {
    style:"percent", signDisplay:"exceptZero", minimumFractionDigits:2, maximumFractionDigits:2
  });
}
// 只画当前投影已经返回的数据。主题切换和侧栏收放只重绘，不重新请求或推动回测。
function draw() {
  if (!view?.curve.length || $("overview").hidden) return;
  const c=$("chart"), w=c.clientWidth, h=c.clientHeight, ratio=window.devicePixelRatio || 1;
  if (!w || !h) return;
  c.width=w*ratio;c.height=h*ratio;const ctx=c.getContext("2d");ctx.scale(ratio,ratio);
  const style=getComputedStyle(c), color=key=>style.getPropertyValue(key).trim();
  const rows=view.curve, vals=rows.flatMap(d=>[+d.equity,+d.benchmark]);
  const min=Math.min(...vals), max=Math.max(...vals), step=Math.max(1, Math.ceil((max-min)/3));
  const low=Math.floor(min/step)*step;
  const n=Math.max(3, Math.ceil((max-low)/step));
  const ticks=Array.from({length:n+1},(_,i)=>(low+step*i).toLocaleString("zh-CN"));
  ctx.font="12px "+style.fontFamily;
  const left=12+Math.max(...ticks.map(t=>ctx.measureText(t).width)), right=w-8;
  const x=i=>left+(right-left)*i/Math.max(1,rows.length-1), y=v=>14+(h-47)*(1-(v-low)/(step*n));
  ctx.textAlign="right"; ctx.textBaseline="middle";
  ctx.fillStyle=color("--sub"); ctx.strokeStyle=color("--hair");
  ticks.forEach((text,i)=>{
    const py=y(low+i*step);
    ctx.fillText(text,left-10,py);
    ctx.beginPath();ctx.moveTo(left,py);ctx.lineTo(right,py);ctx.stroke();
  });
  for(const [key,ink] of [["benchmark",color("--basis")],["equity",color("--accent")]]){
    ctx.strokeStyle=ink; ctx.lineWidth=key==="equity"?2.5:2; ctx.lineJoin="round";
    ctx.setLineDash(key==="equity"?[]:[5,4]); ctx.beginPath();
    rows.forEach((r,i)=> i ? ctx.lineTo(x(i),y(+r[key])) : ctx.moveTo(x(i),y(+r[key])));
    ctx.stroke();
    ctx.fillStyle=ink; ctx.beginPath();
    ctx.arc(x(rows.length-1),y(+rows.at(-1)[key]),3.5,0,2*Math.PI); ctx.fill();
  }
  ctx.fillStyle=color("--sub");
  ctx.textAlign="left"; ctx.fillText(rows[0].day,left,h-10);
  if(rows.length>1){
    ctx.textAlign="right"; ctx.fillText(rows.at(-1).day,right,h-10);
  }
  c.setAttribute("aria-label","截至 "+view.as_of+"，模拟账户净值 "+cny(rows.at(-1).equity)+"，同股持有基准 "+cny(rows.at(-1).benchmark));
}
function fold(label, ...children) { const d=node("details");d.append(node("summary",label),...children);return d; }
function trace(id) {const a=node("a","查看 Trace · "+id);a.href="http://127.0.0.1:4000/ui/logs/?session_id="+encodeURIComponent(id);a.target="_blank";a.rel="noopener noreferrer";return a;}
function describe(card) {
  if(card.execution_text) return card.execution_text;
  const cond=card.order?.trigger || card.watch_trigger;
  return card.action+(cond ? " · "+(cond.operator==="gte"?"≥ ":"≤ ")+cny(cond.price_cny):"")+
    (card.order?" · 限价 "+cny(card.order.limit_price_cny)+" · "+card.order.quantity+" 股":"");
}
function detailsFor(item) {
  selectedEvent=item;
  Array.from($("events").children).forEach((button,index)=>{
    button.setAttribute("aria-pressed",String(matchesEvent(view.events.at(-1-index),item)));
  });
  const d=$("detail"), t=view.decisions.find(r=>r.day===item.decision), bar=view.bars[item.day];
  d.replaceChildren(node("h2",names[item.kind] || item.kind),node("p",item.day+" · 来自 "+item.decision+" 原卡"));
  const label=item.kind==="limit_wait" ? " · 委托限价 " : " · 价格 ";
  if(item.at) d.append(node("p","北京时间 "+item.at.slice(11,19)+(item.price ? label+cny(item.price) : "")+
    (item.extreme ? " · 监控极值 "+cny(item.extreme) : "")));
  if(item.share_delta !== undefined) d.append(node("p","持仓变化 "+item.share_delta+" 股 · 现金变化 "+cny(item.cash_delta)));
  if(item.reason) d.append(node("p",item.reason));
  if(bar) d.append(node("p","当日日线　开 "+bar.open+"　高 "+bar.high+"　低 "+bar.low+"　收 "+bar.close));
  if(!t) return;
  // 历史归档保留全部查询结果。只按当时冻结的编号标注位置，不能用今天的 Wiki 补写旧卡。
  const links=t.sources.map((s,i)=>{
    const places=[];
    if(t.analysis_source_numbers?.includes(i+1)) places.push("总述");
    t.cards.forEach((card,k)=>{if(card.source_numbers?.includes(i+1)) places.push("卡 "+(k+1));});
    const el=node("p","["+(i+1)+"] "+(places.join("、") || "未标注引用位置")+" · "+s.title+" · "+(s.locator || ""));
    if(s.wiki_note_version) {
      const note=node("small","旧笔记 · "+(s.wiki_note_title || s.wiki_note_id?.slice(0,8) || "历史判断")+" · "+s.wiki_note_version);
      note.title=s.wiki_note_id || "";
      el.append(node("br"),note);
    }
    try {
      const url=new URL(s.href);
      if(["http:","https:"].includes(url.protocol)) {
        const a=node("a"," 查看原始来源");
        a.href=url.href;a.target="_blank";a.rel="noopener noreferrer";el.append(a);
      }
    } catch { /* 归档缺少可打开的地址时只保留原定位。 */ }
    return el;
  });
  d.append(fold("查看 "+t.day+" 冻结原卡",node("h3","当时正文"),node("p",t.analysis),node("h3","结构化规则"),
    ...t.cards.map((c,i)=>node("p",(i+1)+". "+describe(c)+"　"+c.reason)),...links,trace(t.trace),node("small","版本 "+t.version)));
}
function matchesEvent(a,b) {
  return !!b && a.day===b.day && a.decision===b.decision && a.card===b.card && a.kind===b.kind;
}
function orders(last) {
  $("balance").replaceChildren(metric("总持仓 / 当日可卖",last.quantity+" / "+last.sellable+" 股"),metric("每股成本",cny(last.avg_cost)),
    metric("已实现损益",cny(last.realized)),metric("浮动损益",cny(last.unrealized)));
  const rows=view.events.slice().reverse();
  $("events").replaceChildren(...rows.map(e=>{const b=node("button",e.day+"　"+(names[e.kind] || e.kind),"event");
    const t=view.decisions.find(r=>r.day===e.decision);
    b.append(node("small",e.card && t?.cards[e.card-1] ? describe(t.cards[e.card-1]):(e.reason||"")));
    b.onclick=()=>detailsFor(e);return b;}));
  const current=rows.find(e=>matchesEvent(e,selectedEvent));
  if(current || rows[0]) detailsFor(current || rows[0]);
  else {
    // 向前回看时，之前选中的成交可能尚未发生，不能遗留未来订单详情。
    selectedEvent=null;
    $("events").append(node("small","截至查看日暂无订单记录。"));
    $("detail").replaceChildren(node("h2","订单详情"),node("p","没有可查看的原卡。"));
  }
}
// 胜率按完整开平仓计算，复盘按原卡有效期归档。一段持仓可跳到多个不同的决策期。
function cycleSummary(stats) {
  const box=node("article");
  const title=stats.win_rate_pct==null ? "暂无完整平仓" : "平仓胜率 "+stats.win_rate_pct+"%";
  box.append(node("h2",title),node("p",stats.cycles.length+" 个完整周期 · "+stats.wins+" 盈 / "+stats.losses+" 亏 / "+stats.flat+" 平"),
    node("small","一次建仓到全部卖出计一次，持平计入分母。仅统计查看日及以前的模拟成交，不计费用与滑点。"));
  // 账本事实到期就有，模型复盘可能未生成、失败或旧版本复核未通过。
  const paired=view.reviews.filter(r=>["prior","outcome"].every(stage=>view.assessments.some(
    j=>j.decision===r.decision && j.stage===stage && j.status==="verified")));
  if(view.reviews.length)box.append(node("p","到期决策 "+view.reviews.length+" 期 · 事前和期末两份模型复盘均通过结构核验 "+paired.length+" 期"));
  if(stats.open_quantity)box.append(node("p",stats.open_since+" 起还持有 "+stats.open_quantity+" 股，本段暂不计入。"));
  for(const c of stats.cycles.slice().reverse()){
    const entries=c.legs.map(e=>{
      const p=node("p",e.day+" · "+(e.share_delta>0?"买入":"卖出")+Math.abs(e.share_delta)+" 股 · 现金变化 "+cny(e.cash_delta));
      const jump=node("button",e.decision+" 原卡 "+e.card);
      jump.onclick=()=>{tab("orders");detailsFor({...e,kind:"fill"});};
      p.append(node("br"),jump);
      if(view.reviews.some(r=>r.decision===e.decision)){
        const review=node("button","查看该期复盘");
        review.onclick=()=>$("period-"+e.decision).scrollIntoView({block:"start"});
        p.append(review);
      }else p.append(node("small"," 本期未归档复盘"));
      return p;
    });
    box.append(fold(c.opened+" → "+c.closed+" · 盈亏 "+cny(c.pnl),...entries));
  }
  return box;
}
function guidanceText(g) {
  return g ? [node("p","适用　"+g.when+"　核对　"+g.check),node("p","动作　"+g.action+"　放弃条件　"+g.unless)] : [];
}
// 只展示本次实际交给模型的候选及其声明，旧仓的可用列表不能证明使用。
function lessonFeedback(turn) {
  const block=node("div"), checks=turn.program_checks;
  if(checks)block.append(node("p","合计预占 "+cny(checks.reserve_cny)+" · 计划卖出 "+checks.sell_quantity+
    " 股 · 新增仓位至参考线的风险测算 "+cny(checks.incremental_risk_cny)+"（实际损失可能更大）"));
  if(!turn.presented_lessons?.length) {
    if(turn.method_hash)block.append(node("small","本期未提供早期复盘。"));
    return block;
  }
  block.append(node("h3","本期如何处理早期复盘"),
    node("p","本期提交 "+turn.cards.filter(c=>c.order).length+" 笔条件委托。以下为模型自述，实际成交见本期流水。"));
  for(const item of turn.presented_lessons){
    const use=turn.lesson_usage?.find(x=>x.version===item.version && x.ref===item.ref);
    const decision=use ? {apply:"声明采用",partial:"部分采用",reject:"拒绝",irrelevant:"无关"}[use.action] : "未声明";
    const label=use?.rule_numbers?.length ? " · 卡 "+use.rule_numbers.join("、") : "";
    block.append(node("p",item.decision+" 的经验 · "+decision+label+"　"+(use?.reason || "")),
      fold("查看原经验与版本",node("p",item.finding),...guidanceText(item.guidance),node("small",item.as_of+" · "+item.version)));
  }
  return block;
}
function reviews() {
  const root=$("review-list");root.replaceChildren();
  if(view.round_trips)root.append(cycleSummary(view.round_trips));
  $("agent-wiki").hidden=!["agent_research","learning"].includes(view.mode) && !view.topic_chats?.length;
  if (!$("agent-wiki").hidden) {
    $("agent-wiki").href="/api/paper/"+view.run+"/wiki?as_of="+encodeURIComponent(view.as_of);
    for (const chat of view.topic_chats || []) {
      const item=node("article"), wiki=node("a","打开当时的议题笔记");
      wiki.href="/api/paper/"+view.run+"/wiki?as_of="+encodeURIComponent(chat.day);
      item.append(node("h3",chat.day+" · 公开专题"),node("p",chat.question),wiki,trace(chat.trace));
      root.append(item);
    }
    view.research?.slice().reverse().forEach(r=>{
      const item=node("article");
      const note=r.wiki_write?.status;
      const text=note==="created" ? "新增研究笔记" : note==="updated" ? "更新研究笔记" :
        note==="unchanged" ? "沿用已有笔记" : note==="rejected" ? r.wiki_write.reason : "本轮无新增笔记";
      item.append(node("h3",r.day+" · "+(r.status==="published"?"策略已出卡":"研究未出卡")),
        node("p",r.error || (text+" · 回读 "+(r.wiki_reads?.length || 0)+" 条完整笔记")),trace(r.trace));
      root.append(item);
    });
  }
  view.reviews.slice().reverse().forEach(r=>{
    const a=node("article");a.id="period-"+r.decision;a.append(node("h2",r.decision+" → "+r.day),node("p",r.execution+" · "+r.outcome),
      node("p","期末 "+r.end.quantity+" 股 · 净值 "+cny(r.end.equity)+" · 区间净值变化 "+cny(+r.end.equity-+r.start.equity)));
    const turn=view.decisions.find(d=>d.day===r.decision);
    if(r.vs_unchanged!=null)a.append(node("p","相对期初原仓不动　"+cny(r.vs_unchanged)));
    a.append(lessonFeedback(turn),fold("当时判断与来源",node("p",turn.analysis),
      ...turn.cards.map((card,i)=>node("p","卡 "+(i+1)+"　"+describe(card)+"　"+card.reason)),trace(r.trace)));
    const changes=r.events.filter(e=>!["published","admitted"].includes(e.kind));
    a.append(fold("后续执行与反证",...changes.map(e=>node("p",e.day+"　"+(names[e.kind]||e.kind)+" · 原卡 "+e.card+(e.reason?" · "+e.reason:"")))));
    for(const j of view.assessments.filter(j=>j.decision===r.decision)){
      const kind=j.stage==="prior"?"事前盲评":"期末模型复盘";
      if(j.status==="ready"){
        const blocked=j.stage==="outcome" && view.assessments.some(p=>p.decision===j.decision &&
          p.stage==="prior" && ["failed","needs_review"].includes(p.status));
        a.append(node("small",kind+(blocked?" · 事前盲评未通过，本期不生成经验":" · 未生成")));
        continue;
      }
      const children=[node("p",states[j.status] || j.status)];
      if(j.result?.error)children.push(node("p",j.result.error));
      if(j.status==="verified"){
        children.push(node("p",j.result.judgment),node("p","反证　"+j.result.counterevidence),
          node("p","候选经验　"+j.result.lesson),...guidanceText(j.result.guidance));
        const citations=j.result.refs.map(id=>{
          const [kind,index]=id.split("-"), ev=kind==="event" && r.events[Number(index)-1];
          if(ev){const b=node("button",ev.day+" · "+(names[ev.kind] || ev.kind));
            b.onclick=()=>{tab("orders");detailsFor(ev);};return b;}
          if(kind==="card" && turn.cards[Number(index)-1])return node("p","原卡 "+index+"　"+describe(turn.cards[Number(index)-1]));
          const refRows={wiki:turn.wiki,lesson:turn.eligible_lessons,source:turn.sources}[kind];
          const content=refRows?.[Number(index)-1] ?? {analysis:turn.analysis,market:turn.visible_bars,market_after:r.market_after,
            period_result:{period_pnl:r.period_pnl,vs_unchanged:r.vs_unchanged},
            account:turn.account,mandate:turn.question,end:r.end,execution:r.execution}[id];
          return node("p",id+"　"+(typeof content==="string"?content:JSON.stringify(content ?? "")));
        });
        children.push(fold("核对复盘引用",...citations));
      }
      if(j.trace)children.push(trace(j.trace));a.append(fold(kind,...children));
    }
    root.append(a);
  });
  if(!view.reviews.length)root.append(node("p","截至查看日，还没有到期的决策区间。"));
  for(const issue of view.issues)root.append(fold("工程坏例 "+issue.id,node("p",issue.text)));
  const past=view.archived_review;if(past)root.append(fold("原历史试验的模型复盘",node("p",past.text),trace(past.trace)));
}
function syncLink(){if(view)history.replaceState(null,"","#"+new URLSearchParams({run:view.run,day:view.as_of,tab:currentTab}));}
function tab(id) { currentTab=id;for(const b of document.querySelectorAll("#paper-main [data-tab]")){
  const active=b.dataset.tab===id;$(b.dataset.tab).hidden=!active;b.setAttribute("aria-pressed",String(active));}draw();syncLink();}
document.querySelectorAll("#paper-main [data-tab]").forEach(b=>b.onclick=()=>tab(b.dataset.tab));
// 归档深链、滑动选日和回测进度查询共用最后一次请求。切仓期间隐藏旧仓，未读到新数据时不得混用。
async function load(id, day) {
  if(!id) return;
  if (run!==id) {
    selectedEvent=null; view=null; $("runs").value=id;
    $("workspace").hidden=true; $("instrument").textContent="历史模拟仓";
    $("progress").textContent=""; $("status").textContent="读取中";
  }
  run=id;const seq=++sequence;clearTimeout(timer);
  try {
    const v=await api("/api/paper/"+id+(day?"?as_of="+encodeURIComponent(day):""));if(seq!==sequence)return;
    view=v;$("runs").value=id;$("empty").hidden=true;$("message").textContent=v.error || "";
    $("instrument").textContent=v.name || v.symbol;
    $("workspace").hidden=!v.curve.length;$("status").textContent=states[v.status] || v.status;
    $("progress").textContent=(v.progress?"运行至 "+v.progress:"等待首日结算")+" · "+v.settled_count+" / "+v.calendar.length+" 个交易日";
    if(v.mode==="learning")$("progress").textContent+=" · 截至查看日出卡 "+v.decisions.filter(d=>d.status===200).length+"/"+v.decisions.length+" 期";
    if(v.usage) $("progress").textContent+=" · 截至查看日新增 "+v.usage.model_requests+" 条请求记录，"+
      (v.usage.incomplete_model_turns?"已知费用 ¥":"约 ¥")+Number(v.usage.total_cny).toFixed(4)+(v.usage.incomplete_model_turns?"（部分待对账）":"");
    const evaluated=v.assessments.filter(a=>a.trace);
    if(evaluated.length) $("progress").textContent+=" · 复盘核验通过 "+evaluated.filter(a=>a.status==="verified").length+
      "，失败 "+evaluated.filter(a=>a.status==="failed").length;
    if(v.experiment) $("progress").textContent+=" · 对照组："+(v.experiment.arm==="with"?"读取复盘":"不读取复盘");
    if(v.curve.length){
      $("asof").textContent=v.as_of;$("slider").max=v.settled_count-1;$("slider").value=v.calendar.indexOf(v.as_of);
      $("slider").setAttribute("aria-valuetext",v.as_of);
      $("slider").disabled=v.settled_count<=1;
      $("prev").disabled=+$("slider").value===0;$("next").disabled=+$("slider").value>=v.settled_count-1;
      $("export").href="/api/paper/"+id+"/export?as_of="+v.as_of;$("export").download="paper-"+v.symbol+"-"+v.as_of+".json";
      const last=v.curve.at(-1);
      $("metrics").replaceChildren(metric("账户净值（元）",cny(last.equity).replace(/^¥/,"")),
        metric("策略收益率",changePct(last.equity,v.cash)),metric("基准收益率",changePct(last.benchmark,v.cash)));
      $("difference").textContent="相对基准差额 "+cny(last.benchmark_diff)+"　·　区间最大回撤 "+last.max_drawdown_pct+"%";
      $("summary").textContent="持仓 "+last.quantity+" 股　·　现金余额 "+cny(last.cash)+"　·　基准净值 "+cny(last.benchmark);
      $("limits").textContent="初始现金 "+cny(v.cash)+"，两组收益率均以此为分母。基准按投入上限于首个执行日开盘整手买入。不复权日线 · 费用与滑点为零";
      $("limits").textContent+=v.execution_version==="ordered-limit-v3" ? " · 有序价格回放 v3（缺路径的日期按日线判断）" :
        v.execution_version==="daily-limit-v2" ? " · 限价撮合 v2" : " · 旧版按触发价模拟 v1";
      const stats=v.round_trips;
      if(stats)$("limits").textContent+=stats.win_rate_pct==null?" · 暂无完整平仓":" · 平仓胜率 "+stats.win_rate_pct+"%（"+stats.wins+"/"+stats.cycles.length+"，详见复盘）";
      orders(last);reviews();draw();syncLink();
    }
    if(v.status!=="blocked" && (v.status!=="completed" || v.assessments.some(j=>j.status==="claimed")))timer=setTimeout(()=>load(id,day),900);
  }catch(e){
    if(seq!==sequence)return;
    if(view) $("slider").value=view.calendar.indexOf(view.as_of);
    else $("status").textContent="读取失败";
    showError(e);
  }
}
$("slider").oninput=()=>load(run,view.calendar[+$("slider").value]);
$("prev").onclick=()=>load(run,view.calendar[+$("slider").value-1]);
$("next").onclick=()=>load(run,view.calendar[+$("slider").value+1]);
$("runs").onchange=()=>load($("runs").value);
window.addEventListener("sage:themechange",draw);
new ResizeObserver(draw).observe($("chart"));
(async()=>{try{await catalogLoad();const q=new URLSearchParams(location.hash.slice(1));const id=q.get("run");
  if(["overview","orders","reviews"].includes(q.get("tab")))tab(q.get("tab"));
  if(id && catalog.runs.some(r=>r.id===id)) await load(id,q.get("day"));else if(catalog.runs.length)await load(catalog.runs[0].id);
}catch(e){showError(e);}})();

