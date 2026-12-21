// 目录只整理服务端已按资料库与时点裁剪的快照；多入口共用一份正文、版本与表单。
(() => {
const byId = id => document.getElementById(id);
const list = value => value ? value.split("，") : [];
const search = byId("wiki-search");
const filters = byId("filters");
const stock = byId("company-select");
const category = byId("categories");
const tag = byId("topics");
const level = byId("level");
const review = byId("review-only");
const catalog = byId("catalog");
const sections = [...document.querySelectorAll(".wiki-page > section")];
const entries = [...byId("entries").querySelectorAll("article")].map(node => {
  const data = node.dataset;
  const title = node.querySelector(".note-title").textContent;
  const preview = node.querySelector(".preview").textContent;
  const text = [data.stock, data.symbol, title, preview, data.categories, data.tags, data.industries].join(" ").toLowerCase();
  return {node, title, preview, text, ...data, categories: list(data.categories),
    tags: list(data.tags), industries: list(data.industries)};
}).sort((a, b) => Date.parse(b.date) - Date.parse(a.date));

function element(kind, text, className = "") {
  const node = document.createElement(kind);
  node.textContent = text;
  node.className = className;
  return node;
}

// 栏目和主题可多选，统计总数时仍按笔记去重。行业不从标题或主题推测。
function groups(items, field) {
  const buckets = new Map();
  for (const item of items) {
    const labels = {company: [item.symbol], category: item.categories, topic: item.tags, industry: item.industries}[field];
    for (const label of labels.length ? labels : [""]) {
      const key = label.toLowerCase();
      if (!buckets.has(key)) {
        const name = field === "company" ? item.stock : label || (field === "industry" ? "未标行业" : "未标主题");
        buckets.set(key, {key, name, rows: []});
      }
      buckets.get(key).rows.push(item);
    }
  }
  return [...buckets.values()].sort((a, b) => Number(!a.key) - Number(!b.key) || b.rows.length - a.rows.length);
}

function companyCode(key) {
  return key.includes(".") ? key.split(".").pop() : "";
}

const companies = groups(entries, "company");
for (const {key, name} of companies) stock.add(new Option([name, companyCode(key)].join(" ").trim(), key));
for (const name of [...list(byId("notes").dataset.categories), "未分类"]) {
  if (entries.some(item => item.categories.includes(name))) category.add(new Option(name, name));
}
for (const {key, name} of groups(entries, "topic")) {
  if (key) tag.add(new Option(name, key));
}

// 浏览器历史保留同一目录的检索条件和展开路径，搜索词不进入 URL。
let group = "company";
let expanded = new Set(companies.length ? [JSON.stringify(["company", companies[0].key])] : []);
let lastLink, returning = false;
function remember() {
  const directory = {
    group, expanded: [...expanded], filters: !filters.hidden, query: search.value,
    symbol: stock.value, category: category.value, tag: tag.value, level: level.value, review: review.checked,
  };
  // 某些独立打开的快照禁用 History API，仍允许在当前页浏览。
  try { history.replaceState({...history.state, directory}, ""); }
  catch (error) { if (error.name !== "SecurityError") throw error; }
}

function showFilters(open) {
  filters.hidden = !open;
  byId("toggle-filters").setAttribute("aria-expanded", String(open));
}

function restore(state) {
  if (!state) return;
  group = state.group;
  expanded = new Set(state.expanded);
  showFilters(state.filters);
  search.value = state.query;
  stock.value = state.symbol;
  category.value = state.category;
  tag.value = state.tag;
  level.value = state.level;
  review.checked = state.review;
}

function overview(pool) {
  const box = byId("overview");
  box.replaceChildren();
  box.hidden = true;
  if (!stock.value || !pool.length) return;
  const current = pool.filter(item => item.review !== "1");
  const lead = current.find(item => item.level === "L3") || current[0] || pool[0];
  const caption = lead.review === "1" ? "尚待复核" : lead.level === "L3" ? "投资认知" : "最近研究";
  const heading = element("a", lead.title);
  heading.href = "#" + lead.node.id;
  box.append(element("small", caption), heading);
  if (lead.review !== "1") {
    const question = lead.node.querySelector("dl dd:last-of-type")?.textContent;
    if (question) box.append(element("p", "下次核验 · " + question));
  }
  box.hidden = false;
}

function noteLink(item) {
  const link = element("a", "", "note-link");
  link.href = "#" + item.node.id;
  const copy = element("span", "");
  copy.append(element("strong", item.title), element("small", item.review === "1" ? "待复核" : item.preview));
  link.append(copy);
  return link;
}

// 只在展开时创建下一层目录或短摘要。路径按实际标签和代码保存，不依赖筛选后的行号。
let folderId = 0;
function folder(field, bucket, path = []) {
  const {key, name, rows} = bucket;
  const branch = element("div", "", "branch");
  const toggle = element("button", "", "folder");
  toggle.type = "button";
  toggle.append(element("span", name, "folder-name"));
  if (field === "company" && companyCode(key)) toggle.append(element("small", companyCode(key), "code"));
  toggle.append(element("small", rows.length + " 篇", "size"));
  const children = element("div", "", "branches");
  children.id = "wiki-folder-" + (++folderId);
  toggle.setAttribute("aria-controls", children.id);
  const address = JSON.stringify([group, ...path, key]);
  function reveal() {
    const open = expanded.has(address);
    toggle.setAttribute("aria-expanded", String(open));
    children.hidden = !open;
    if (!open || children.childElementCount) return;
    if (path.length) {
      for (const item of rows) children.append(noteLink(item));
    } else {
      const next = field === "company" ? "category" : "company";
      for (const row of groups(rows, next)) children.append(folder(next, row, [key]));
    }
  }
  toggle.addEventListener("click", () => {
    if (expanded.has(address)) expanded.delete(address);
    else expanded.add(address);
    reveal();
    remember();
  });
  branch.append(toggle, children);
  reveal();
  return branch;
}

function render(searching = false) {
  const words = search.value.toLowerCase().split(/\s+/).filter(Boolean);
  const shown = entries.filter(item =>
    (!stock.value || stock.value === item.symbol.toLowerCase())
    && (!category.value || item.categories.includes(category.value))
    && (!tag.value || item.tags.some(value => value.toLowerCase() === tag.value))
    && (!level.value || item.level === level.value) && (!review.checked || item.review === "1")
    && words.every(word => item.text.includes(word)));
  const active = [stock.value, category.value, tag.value, level.value, review.checked].filter(Boolean).length;
  byId("toggle-filters").textContent = active ? "筛选 · " + active : "筛选";
  for (const button of byId("grouping").children) {
    button.setAttribute("aria-pressed", String(button.dataset.group === group));
  }
  const buckets = groups(shown, group);
  const unit = {company: " 家公司", industry: " 个行业", topic: " 个主题"}[group];
  const distinct = buckets.filter(row => row.key && !(group === "company" && row.key === "public")).length;
  byId("count").textContent = distinct + unit + " · " + shown.length + " 篇笔记";
  byId("empty").hidden = shown.length > 0 || !entries.length;
  catalog.replaceChildren();
  // 精确搜索的小结果集直接显示标题，不必再次猜测所在目录。
  if (searching && words.length && shown.length <= 12) {
    for (const row of buckets) {
      expanded.add(JSON.stringify([group, row.key]));
      for (const child of groups(row.rows, group === "company" ? "category" : "company")) {
        expanded.add(JSON.stringify([group, row.key, child.key]));
      }
    }
  }
  for (const bucket of buckets) catalog.append(folder(group, bucket));
  overview(shown);
}

byId("grouping").addEventListener("click", event => {
  const button = event.target.closest("button[data-group]");
  if (!button) return;
  group = button.dataset.group;
  render(true);
  remember();
});
byId("toggle-filters").addEventListener("click", () => {
  showFilters(filters.hidden);
  remember();
});
function refilter() {
  render(true);
  remember();
}
search.addEventListener("input", refilter);
filters.addEventListener("change", refilter);
function reset() {
  search.value = stock.value = category.value = tag.value = level.value = "";
  review.checked = false;
  refilter();
}
byId("reset-filters").addEventListener("click", reset);
byId("clear-search").addEventListener("click", reset);
byId("directory").addEventListener("click", event => {
  const link = event.target.closest("a");
  if (link) {
    lastLink = link;
    remember();
  }
});

// 同一篇笔记在多个分组只保留一个原始锚点。历史版本直达必须打开指定修订，不能跳转到最新版摘要。
function navigate() {
  const target = byId(location.hash.slice(1));
  const section = sections.find(node => node.contains(target)) || byId("notes");
  for (const node of sections) node.hidden = node !== section;
  for (const link of document.querySelectorAll(".wiki-page nav a")) {
    if (link.hash === "#" + section.id) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  }
  const article = target?.closest("#entries article");
  const back = byId("return-directory");
  byId("directory").hidden = Boolean(article);
  back.hidden = !article;
  for (const item of entries) item.node.hidden = item.node !== article;
  if (article) {
    article.querySelector(".note-panel").open = true;
    for (let el = target; el && el !== article; el = el.parentElement) {
      if (el.matches("details")) el.open = true;
    }
  } else if (section.id === "notes") {
    if (history.state?.directory || !catalog.childElementCount) {
      restore(history.state?.directory);
      render();
    }
  } else if (target?.id.startsWith("paper-")) {
    target.querySelector("details")?.setAttribute("open", "");
  }
  const resume = returning && target === byId("notes") && lastLink?.isConnected;
  returning = false;
  if (target) requestAnimationFrame(() => {
    if (resume) {
      lastLink.focus({preventScroll: true});
      lastLink.scrollIntoView({block: "center"});
    } else if (target === section || target === article) window.scrollTo(0, 0);
    else target.scrollIntoView({block: "start"});
  });
}

byId("return-directory").addEventListener("click", () => {
  returning = true;
});

for (const node of byId("entries").querySelectorAll(".body > ul, .body details[id] > ul")) {
  if (!node.children.length) continue;
  const evidence = element("details", "", "evidence");
  evidence.append(element("summary", "证据来源 · " + node.children.length + " 条"));
  node.before(evidence);
  evidence.append(node);
}
document.documentElement.classList.add("wiki-ready");
window.addEventListener("hashchange", navigate);
navigate();

// 编辑、移除和恢复仍由服务端按原版本核对。只有写入成功才刷新到对应锚点。
document.addEventListener("submit", async (event) => {
  const form = event.target;
  if (!form.matches("form[data-note]")) return;
  event.preventDefault();
  const {action, note, version} = form.dataset;
  if (action === "trash" && !window.confirm("移入回收站？该笔记将从助手的研究召回中隐藏。")) return;
  const button = form.querySelector("button");
  const status = form.querySelector(".form-status");
  button.disabled = true;
  status.textContent = "正在保存…";
  try {
    const payload = {action, version};
    if (action === "edit") {
      const fields = new FormData(form);
      payload.edits = Object.fromEntries(fields);
      payload.edits.categories = fields.getAll("categories");
      payload.edits.tags = fields.get("tags").split(/[，,]/).map(item => item.trim()).filter(Boolean);
    }
    const response = await fetch("/api/wiki/note/" + note, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "更改未能保存。");
    location.hash = action === "trash" ? "trash" : "note-" + note;
    location.reload();
  } catch (error) {
    status.textContent = error.message;
    button.disabled = false;
  }
});
})();
