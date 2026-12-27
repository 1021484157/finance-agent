"""本机文本的原子写入。会话、专题和模拟仓共享写入方式，数据目录分别由调用方选择。"""
import os
from pathlib import Path
import tempfile


def atomic_text(path, text):
    """同目录临时写入后原子替换；出错清理临时文件，不截断原文件。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.pending-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
