"""个人助手的会话附件。仅接收用户选择的 PDF，按页读取有界文本。"""

import binascii
import json
import re
from base64 import b64decode
from finance_agent.data.storage import atomic_text
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from pypdf import PdfReader
from pypdf.errors import PyPdfError
from tempfile import NamedTemporaryFile


MAX_PDF_BYTES = 4 * 1024 * 1024


def write_archived_pdf(path, content):
    """完整写入后原子替换按指纹命名的原件；路径与指纹由调用方核对。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
    try:
        temporary.write_bytes(content)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def attachment_info(root, chat_id):
    """读取当前会话的附件索引。"""
    path = root / chat_id / "current.json"
    return json.loads(path.read_text(encoding="utf8")) if path.is_file() else None


def save_attachment(root, payload):
    """验证 PDF 后，以内容指纹保存到当前会话，再切换附件索引。"""
    if not isinstance(payload, dict):
        raise ValueError("请先选择一个 PDF")
    chat_id, name, encoded = (payload.get(key) for key in ("chat_id", "name", "data"))
    if not isinstance(chat_id, str) or not re.fullmatch(r"[a-f0-9]{32}", chat_id):
        raise ValueError("附件缺少有效会话")
    if not isinstance(name, str) or not name.lower().endswith(".pdf") or len(name) > 150:
        raise ValueError("请选择文件名不超过 150 字的 PDF")
    try:
        content = b64decode(encoded, validate=True)
    except (TypeError, binascii.Error, ValueError) as exc:
        raise ValueError("PDF 数据格式不正确") from exc
    if not content.startswith(b"%PDF-") or len(content) > MAX_PDF_BYTES:
        raise ValueError("PDF 最大支持 4 MiB")
    try:
        reader = PdfReader(BytesIO(content))
        count = len(reader.pages) if not reader.is_encrypted else 0
    except (PyPdfError, ValueError, TypeError, KeyError, IndexError, RecursionError) as exc:
        raise ValueError("无法读取 PDF 页目录") from exc
    if not 1 <= count <= 300:
        raise ValueError("请选择可读取的未加密 PDF，最多 300 页")
    directory = root / chat_id
    directory.mkdir(parents=True, exist_ok=True)
    identifier = sha256(content).hexdigest()
    info = {"name": name, "pages": count, "id": identifier}
    # 文件按内容寻址，历史读页即使换了当前附件也可以按指纹复核。
    with NamedTemporaryFile(dir=directory, delete=False) as temp:
        temporary = Path(temp.name)
        try:
            temp.write(content)
        except OSError:
            temp.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(directory / (identifier + ".pdf"))
    finally:
        temporary.unlink(missing_ok=True)
    atomic_text(directory / "current.json", json.dumps(info, ensure_ascii=False))
    return info


def read_attachment(root, chat_id, info, pages):
    """从本轮绑定的 PDF 读取最多两页，给模型实际页码和文字。"""
    if not info:
        raise ValueError("当前会话没有 PDF 附件")
    if not re.fullmatch(r"[a-f0-9]{64}", info["id"]):
        raise ValueError("附件编号无效")
    return read_pdf_pages(root / chat_id / (info["id"] + ".pdf"), info, pages)


def verified_pdf_bytes(path, identifier, max_bytes):
    """只读一次有上限的原件。解析和下载都使用核对过的同一份字节，避免校验后重新打开。"""
    with path.open("rb") as stream:
        content = stream.read(max_bytes + 1)
    if len(content) > max_bytes or not content.startswith(b"%PDF-") or sha256(content).hexdigest() != identifier:
        raise ValueError("本地 PDF 超出大小限制或与已登记指纹不一致，请恢复对应版本的原件")
    return content


def read_pdf_pages(path, info, pages, *, max_bytes=MAX_PDF_BYTES):
    """从已获授权的 PDF 路径提取指定页，附件和研究 Wiki 共用。"""
    if (not isinstance(pages, list) or not 1 <= len(pages) <= 2
            or any(type(page) is not int or not 1 <= page <= info["pages"] for page in pages)):
        raise ValueError(f"请选择 1 到 {info['pages']} 之间的页码，每次最多两页")
    try:
        content = verified_pdf_bytes(path, info["id"], max_bytes)
    except OSError as exc:
        raise ValueError("PDF 无法读取所选页") from exc
    try:
        reader = PdfReader(BytesIO(content))
        excerpts = [{"页码": page, "文本": " ".join((reader.pages[page-1].extract_text() or "").split())[:2200]}
                    for page in dict.fromkeys(pages)]
    except (OSError, PyPdfError, ValueError, TypeError, KeyError, IndexError, RecursionError) as exc:
        raise ValueError("PDF 无法读取所选页") from exc
    return {"文件": info["name"], "页数": info["pages"], "片段": excerpts}
