"""本机只读预览。直接使用应用的前端文件，只提供空列表，不加载 Agent 和个人工作区。"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from string import Template
from urllib.parse import urlsplit


WEB = Path(__file__).resolve().parents[1] / "src" / "finance_agent" / "web"
ASSETS = {
    "advisor.js", "advisor-markdown.js", "paper.js", "theme.js", "wiki.js",
    "style.css", "cards.css", "paper.css", "theme.css", "wiki.css",
}
EMPTY = {
    "/api/chats": {"chats": [], "deleted_chats": []},
    "/api/memory": {"preference": "", "use_preference": False, "notes": [], "positions": {}},
    "/api/wiki": {"documents": []},
    "/api/paper": {"examples": [], "runs": [], "max_usd": 0},
}


def pages():
    """用空目录渲染 Wiki 模板。只给预览页加载只读控件，保留原始应用文件。"""
    wiki = Template((WEB / "wiki.html").read_text(encoding="utf-8")).substitute(
        scope="本地预览", categories="", levels="", cards="<p>暂无研究笔记</p>",
        paper='<section id="paper-reviews"><h2>模拟复盘</h2><p>暂无复盘记录</p></section>',
        document_count=0, originals="<p>暂无归档原件</p>", trash_nav="", trash="",
    )
    html = {
        "/": (WEB / "index.html").read_text(encoding="utf-8"),
        "/api/wiki/index.html": wiki,
        "/paper.html": (WEB / "paper.html").read_text(encoding="utf-8"),
    }
    for path, body in html.items():
        body = body.replace("</head>", '<script defer src="/preview.js"></script></head>')
        yield path, ("text/html", body.encode("utf-8"))


def resources():
    """只公开列出的静态文件和空状态接口。请求路径不参与磁盘寻址。"""
    files = dict(pages())
    files["/index.html"] = files["/"]
    files["/preview.js"] = ("text/javascript", Path(__file__).with_name("preview.js").read_bytes())
    for name in ASSETS:
        mime = "text/css" if name.endswith(".css") else "text/javascript"
        files["/" + name] = (mime, (WEB / name).read_bytes())
    for url, value in EMPTY.items():
        files[url] = ("application/json", json.dumps(value).encode("utf-8"))
    return files


class Preview(BaseHTTPRequestHandler):
    """仅响应 GET，未提供的资源和写入操作均不转发。"""

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/favicon.ico":
            self.send_response(204)
            self.end_headers()
            return
        item = self.server.files.get(path)
        if not item:
            self.send_error(404)
            return
        mime, body = item
        self.send_response(200)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 0), Preview) as server:
        server.files = resources()
        print(f"浏览器打开 http://127.0.0.1:{server.server_port}/   Ctrl+C 退出", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
