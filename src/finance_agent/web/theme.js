// 三个页面共用外观与导航。只保存颜色偏好，不在回测和 Wiki 页面读取个人会话或账户。
(() => {
  "use strict";
  const root = document.documentElement;
  const key = "advisor.appearance";
  const system = matchMedia("(prefers-color-scheme: dark)");
  const narrow = matchMedia("(max-width: 760px)");
  let choice;
  try { choice = localStorage.getItem(key); } catch { /* 禁用存储时沿用系统外观 */ }

  // 同步脚本在样式表加载前选色，后续变化通知回测页重绘画布。
  function paint() {
    const current = ["light", "dark"].includes(choice) ? choice : system.matches ? "dark" : "light";
    root.dataset.appearance = current;
    for (const button of document.querySelectorAll("[data-appearance-choice]")) {
      button.setAttribute("aria-pressed", String(button.dataset.appearanceChoice === current));
    }
    window.dispatchEvent(new Event("sage:themechange"));
  }
  paint();
  system.addEventListener("change", paint);
  window.addEventListener("storage", event => {
    if (event.key === key || event.key === null) {
      choice = event.newValue;
      paint();
    }
  });

  const logo = '<svg viewBox="0 0 28 28" aria-hidden="true"><path d="M3 21V9l6.9-4v16L3 25zM12.3 22V3.5l6.5 3.8v15.2L12.3 26zM21 23V12l4-2.4v11z" fill="currentColor" stroke="none"/></svg>';
  const landscape = `
<svg class="sage-art" viewBox="0 0 224 204" fill="none" aria-hidden="true">
<circle class="sun" cx="148" cy="78" r="28" fill="#d9b892" opacity=".68"/>
<g class="night">
<path d="M150 39A22 22 0 1 0 175 68A23 23 0 0 1 150 39Z" fill="#e9dfc1"/>
<g fill="#cbd8c0" opacity=".84">
<circle cx="31" cy="65" r="1.1"/><circle cx="50" cy="33" r=".8"/><circle cx="110" cy="43" r="1"/><circle cx="125" cy="80" r=".9"/><circle cx="200" cy="35" r="1.2"/><circle cx="57" cy="91" r=".9"/><circle cx="184" cy="15" r=".7"/><circle cx="96" cy="12" r=".65"/>
<path d="m78 56 1.3 4.6L83 62l-3.7 1.4L78 68l-1.3-4.6L73 62l3.7-1.4z"/>
</g>
</g>
<path class="back-hill" d="M-2 98Q20 90 43 108T96 106C122 88 152 120 187 90Q208 78 225 82V206H-2Z" fill="#c7c7ae" opacity=".54"/>
<path class="far-hill" d="M-2 88C44 87 57 136 117 125Q150 116 183 139T226 122V206H-2Z" fill="#95a589" opacity=".48"/>
<path class="mid-hill" d="M225 100C189 99 171 142 137 145S96 135 55 147Q24 155-2 142V206H225Z" fill="#829278" opacity=".61"/>
<path class="near-hill" d="M-2 133Q25 116 53 141T123 174C164 177 185 185 226 166V206H-2Z" fill="#667d63" opacity=".66"/>
<path class="front-hill" d="M-2 184C31 183 47 160 83 172Q148 190 172 167Q200 145 225 152V206H-2Z" fill="#526a53"/>
<path class="rim" d="M-2 169Q33 145 83 173Q105 186 143 181T226 178" stroke="#f9f6e8" opacity=".54" stroke-width="1.2"/>
<path class="sun" d="M99 65q4 0 6 3 2-4 7-5m-25-5q3 0 4 2 2-3 5-3" stroke="#526a53" stroke-width="1.3" stroke-linecap="round"/>
</svg>
  `;
  const icons = {
    toggle: "M5 4h14q3 0 3 3v10q0 3-3 3H5q-3 0-3-3V7q0-3 3-3ZM9 4v16",
    chat: "M5 12h14M12 5v14",
    wiki: "M12 6C9 4 5 4 2 5v14a12 12 0 0 1 10 1c3-2 7-2 10-1V5c-3-1-7-1-10 1Zm0 0v14",
    positions: "M6 5h12q3 0 3 3v9q0 3-3 3H6q-3 0-3-3V8q0-3 3-3ZM7 15v-2m5 2V9m5 6v-4",
    paper: "M4 8a9 9 0 1 1-.4 7M4 3v5h5M7.5 15.5 11 12l2.5 2.5L17 10",
    light: "M16 12a4 4 0 1 1-8 0 4 4 0 1 1 8 0M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5",
    dark: "M20.5 14A9 9 0 0 1 10 3.5 9 9 0 1 0 20.5 14Z",
    close: "m6 6 12 12M6 18 18 6",
  };
  // 仅渲染本文件里的固定图标。会话、资料和页面数据仍使用 textContent。
  const icon = name => '<svg aria-hidden="true" viewBox="0 0 24 24"><path d="' + icons[name] + '"/></svg>';
  const titles = { chat: "新对话", wiki: "研究 Wiki", positions: "我的持仓", paper: "模拟回测" };
  const routes = { chat: "/", wiki: "/api/wiki/index.html", positions: "/#positions", paper: "/paper.html" };

  function shell() {
    const body = document.body;
    const page = body.dataset.sagePage;
    if (!page) return;
    const content = body.querySelector(".page-body");
    let bar = content.querySelector(".sage-toolbar");
    if (!bar) {
      bar = document.createElement("div");
      bar.className = "sage-toolbar";
      const title = document.createElement("strong");
      title.textContent = titles[page];
      bar.append(title);
      content.prepend(bar);
    }
    let side = document.getElementById("app-sidebar");
    if (!side) {
      side = document.createElement("aside");
      side.id = "app-sidebar";
      side.className = "app-sidebar";
      side.setAttribute("aria-label", "主导航");
      body.prepend(side);
    }
    const brand = document.createElement("div");
    brand.className = "sage-brand";
    brand.innerHTML = logo + "A 股助手";
    const greeting = document.querySelector(".welcome-logo");
    if (greeting) greeting.innerHTML = logo;
    const nav = document.createElement("nav");
    nav.className = "sage-nav";
    nav.setAttribute("aria-label", "常用功能");
    for (const [id, href] of Object.entries(routes)) {
      const existing = id === "chat" ? document.getElementById("reset")
        : id === "positions" ? document.getElementById("open-memory") : null;
      const item = existing || document.createElement("a");
      if (!existing) {
        item.href = href;
        item.textContent = titles[id];
        // 从会话看资料时保留尚未发出的输入和运行中的任务。
        if (page === "chat") {
          item.target = "_blank";
          item.rel = "noopener noreferrer";
        }
      }
      if (id === page && page !== "chat" && !location.pathname.startsWith("/api/paper/")) {
        item.setAttribute("aria-current", "page");
      }
      item.className = "sage-link sage-" + id;
      item.insertAdjacentHTML("afterbegin", icon(id));
      nav.append(item);
    }
    side.prepend(brand, nav);
    side.insertAdjacentHTML("beforeend", landscape);
    const toggle = document.createElement("button");
    toggle.className = "sage-icon";
    toggle.setAttribute("aria-controls", side.id);
    toggle.setAttribute("aria-label", "切换侧栏");
    toggle.innerHTML = icon("toggle");
    bar.prepend(toggle);
    const picker = document.createElement("div");
    picker.className = "sage-picker";
    picker.setAttribute("role", "group");
    picker.setAttribute("aria-label", "外观");
    for (const [style, label] of [["light", "浅色"], ["dark", "深色"]]) {
      const button = document.createElement("button");
      button.dataset.appearanceChoice = style;
      button.setAttribute("aria-label", label);
      button.innerHTML = icon(style) + "<span>" + label + "</span>";
      button.onclick = () => {
        choice = style;
        try { localStorage.setItem(key, choice); } catch { /* 仅本页生效 */ }
        paint();
      };
      picker.append(button);
    }
    bar.append(picker);
    paint();
    // 手机的侧栏作为抽屉打开，关闭时把键盘焦点交回工具栏。桌面独立收起。
    const close = document.createElement("button");
    close.setAttribute("aria-label", "关闭侧栏");
    close.className = "sage-close sage-icon";
    close.innerHTML = icon("close");
    brand.append(close);
    const shade = document.createElement("div");
    shade.className = "sage-shade";
    body.append(shade);
    let folded = false;
    function display(drawer) {
      const mobile = narrow.matches;
      const open = mobile && drawer;
      const visible = mobile ? open : !folded;
      side.hidden = !visible;
      shade.hidden = !open;
      content.inert = open;
      body.classList.toggle("sage-drawer", open);
      toggle.setAttribute("aria-expanded", String(visible));
      if (open) close.focus();
      else if (side.contains(document.activeElement) && !visible) toggle.focus();
    }
    toggle.onclick = () => {
      if (!narrow.matches) folded = !folded;
      display(true);
    };
    shade.onclick = close.onclick = () => display(false);
    side.addEventListener("click", event => {
      if (narrow.matches && event.target.closest(".sage-link, [data-chat]")) display(false);
    }, true);
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !document.querySelector("dialog[open]")) display(false);
    });
    narrow.addEventListener("change", () => display(false));
    display(false);
  }
  document.addEventListener("DOMContentLoaded", shell, {once:true});
})();
