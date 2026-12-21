"use strict";

// 聊天和专题只排版常用 Markdown，正文用文本节点，引用链接由调用方按已核验来源提供。
function renderAdvisorMarkdown(markdown, citationLink = null, citationGroup = null) {
  const fragment = document.createDocumentFragment();
  const lines = markdown.replace(/\r\n?/g, "\n").split("\n");
  const listPattern = /^\s*(?:([-+*])|(\d+)[.)])[ \t]+(.+)$/;
  let paragraph = null;
  let list = null;

  function addText(node, text) {
    // 专题 [[1]] 传数字，聊天 [S001] 传完整 ID。外链、图片和转义示例不生成引用。
    const pattern = /\*\*([^*\n]+)\*\*|`([^`\n]+)`|((?:\[\[[1-9]\d*\]\])+)|(?<![\[!\\])\[(S\d{3,})\](?!\]|\s*\()|<[bB][rR]\s*\/?>/g;
    let start = 0;
    for (const match of text.matchAll(pattern)) {
      node.append(document.createTextNode(text.slice(start, match.index)));
      if (match[0].startsWith("<")) {
        // Markdown 表格常用无属性的换行标记。只构造 BR 节点，其他 HTML 保持普通文本。
        node.append(document.createElement("br"));
      } else if (match[3]) {
        // 整串按原顺序匹配，不能把更长的连续编号拆出一组。未知组合仍逐条显示。
        const group = citationGroup?.(match[3]);
        if (group) node.append(group);
        else {
          for (const ref of match[3].matchAll(/\[\[([1-9]\d*)\]\]/g)) {
            node.append(citationLink?.(Number(ref[1])) || document.createTextNode(ref[0]));
          }
        }
      } else if (match[4]) {
        node.append(citationLink?.(match[4]) || document.createTextNode(match[0]));
      } else {
        const inline = document.createElement(match[1] ? "strong" : "code");
        if (match[1] && citationLink) addText(inline, match[1]);
        else inline.textContent = match[1] ?? match[2];
        node.append(inline);
      }
      start = match.index + match[0].length;
    }
    node.append(document.createTextNode(text.slice(start)));
    return node;
  }

  function cells(line) {
    return line.trim().replace(/^\||\|$/g, "").split("|").map(cell => cell.trim());
  }

  for (let index = 0; index < lines.length; index++) {
    const line = lines[index].trim();
    if (!line) {
      paragraph = list = null;
      continue;
    }
    const heading = line.match(/^#{1,6}\s+(.+)$/);
    const item = line.match(listPattern);
    const separator = lines[index + 1] || "";
    const isTable = line.includes("|") && separator.includes("|")
      && cells(separator).every(cell => /^:?-{3,}:?$/.test(cell));
    const fence = line.match(/^(?:`{3,}|~{3,})/);
    if (fence) {
      paragraph = list = null;
      const code = document.createElement("code");
      const content = [];
      const closing = new RegExp(`^\\s*${fence[0][0]}{${fence[0].length},}\\s*$`);
      while (++index < lines.length && !closing.test(lines[index])) content.push(lines[index]);
      code.textContent = content.join("\n");
      const pre = document.createElement("pre");
      pre.append(code);
      fragment.append(pre);
    } else if (line.startsWith("> ")) {
      // 引文沿用正文的文本渲染和引用校验，不解析原始 HTML。
      paragraph = list = null;
      fragment.append(addText(document.createElement("blockquote"), line.slice(2)));
    } else if (heading) {
      paragraph = list = null;
      fragment.append(addText(document.createElement("h3"), heading[1]));
    } else if (isTable) {
      paragraph = list = null;
      const headers = cells(line);
      const wrap = document.createElement("div");
      wrap.className = "answer-table";
      const table = document.createElement("table");
      const alignments = cells(separator).map(rule =>
        rule.endsWith(":") ? (rule.startsWith(":") ? "align-center" : "align-end") : "");
      const head = table.createTHead().insertRow();
      for (const header of headers) {
        const cell = addText(document.createElement("th"), header);
        cell.className = alignments[head.cells.length] || "";
        cell.scope = "col";
        head.append(cell);
      }
      const body = table.createTBody();
      index++;
      while (index + 1 < lines.length && lines[index + 1].includes("|") && cells(lines[index + 1]).length === headers.length) {
        const row = body.insertRow();
        for (const cell of cells(lines[++index])) {
          const td = row.insertCell();
          td.className = alignments[td.cellIndex] || "";
          addText(td, cell);
        }
      }
      wrap.append(table);
      fragment.append(wrap);
    } else if (item) {
      paragraph = null;
      const type = item[2] ? "ol" : "ul";
      if (!list || list.localName !== type) {
        list = document.createElement(type);
        if (item[2]) list.start = Number(item[2]);
        fragment.append(list);
      }
      list.append(addText(document.createElement("li"), item[3]));
    } else {
      list = null;
      if (!paragraph) {
        paragraph = document.createElement("p");
        fragment.append(paragraph);
      } else {
        paragraph.append(document.createElement("br"));
      }
      addText(paragraph, line);
    }
  }
  return fragment;
}
