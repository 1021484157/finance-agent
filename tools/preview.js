// 仅供独立预览使用。保留导航、主题、草稿和目录筛选，不提交输入或读取附件。
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  document.addEventListener("submit", event => {
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);

  if (document.body.dataset.sagePage === "paper") {
    byId("message").hidden = true;
    byId("first").hidden = true;
    byId("empty").querySelector("h1").textContent = "暂无回测记录";
    byId("empty").querySelector("p").textContent = "本地预览未加载策略和行情。";
    return;
  }
  if (document.body.dataset.sagePage !== "chat") return;

  byId("composer-note").textContent = "界面预览 · 可编辑草稿，消息不会发送";
  byId("question").placeholder = "输入草稿，或键入 @ 查看功能…";
  byId("toggle-inspector").hidden = true;
  byId("memory-title").textContent = "个人账户与记忆 · 只读预览";
  for (const field of document.querySelectorAll("#memory-dialog .memory-form :is(input, textarea, select, button)")) {
    field.disabled = true;
  }

  // 会话列表加载完成和新建对话都会重置控件。只锁定发送与附件，仍允许编辑草稿。
  const send = byId("chat-form").querySelector("button[type=submit]");
  send.title = "预览模式下无法发送";
  send.style.cursor = "not-allowed";
  byId("attachment").labels[0].title = "预览模式下无法添加附件";
  const lock = new MutationObserver(records => {
    for (const {target} of records) {
      if (!target.disabled) target.disabled = true;
    }
  });
  for (const control of [send, byId("attachment")]) {
    control.disabled = true;
    lock.observe(control, {attributeFilter: ["disabled"]});
  }
})();
