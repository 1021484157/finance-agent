"""区分随安装包分发的资源和用户自己配置的本机工作区。"""
from pathlib import Path


def workspace_root(package: Path, cwd: Path) -> Path:
    """源码启动仅认直接所属的 src 项目。安装包从启动目录读取本机配置。

    不向上寻找其他项目的 pyproject.toml，避免误用父仓库的账户、密钥或历史记录。
    """
    if package.parent.name == "src":
        root = package.parent.parent
        if (root / "pyproject.toml").is_file() and (root / "configs").is_dir():
            return root
    return cwd


PACKAGE_ROOT = Path(__file__).resolve().parent
ROOT = workspace_root(PACKAGE_ROOT, Path.cwd())
CONFIG_ROOT = PACKAGE_ROOT / "configs"
WEB = PACKAGE_ROOT / "web"
ADVISOR_PROMPT = PACKAGE_ROOT / "agent/prompts/main/system.txt"
PAPER_PROMPT = PACKAGE_ROOT / "agent/prompts/main/paper.txt"
