"""从随包配置展开预设。入口代码选择模式，用户原话和工具参数都不能切换权限。"""

from dataclasses import dataclass
from pathlib import Path
import tomllib

from pydantic import BaseModel, StrictBool


class _Preset(BaseModel, extra="forbid"):
    groups: list[str]
    skills: StrictBool = False
    wiki_overview: StrictBool = False
    restore_context: StrictBool = False


class _Config(BaseModel, extra="forbid"):
    groups: dict[str, list[str]]
    profiles: dict[str, _Preset]


@dataclass(frozen=True)
class ToolProfile:
    """不可变的单个入口配置。业务工具仍需在对应 Agent 绑定和授权。"""

    names: tuple[str, ...]
    skills: bool = False
    wiki_overview: bool = False
    restore_context: bool = False


def load_profiles(path: Path) -> dict[str, ToolProfile]:
    """保留首次出现的顺序，避免重复注册和无关的会话重建。未知组直接报错。"""
    with path.open("rb") as stream:
        config = _Config.model_validate(tomllib.load(stream))
    profiles = {}
    for name, preset in config.profiles.items():
        names = {}
        for group in preset.groups:
            if group not in config.groups:
                raise ValueError(f"工具预设 {name} 引用了未知组 {group}")
            for tool in config.groups[group]:
                if not tool or tool != tool.strip():
                    raise ValueError(f"工具组 {group} 含无效名称")
                names[tool] = None
        profiles[name] = ToolProfile(tuple(names), preset.skills, preset.wiki_overview, preset.restore_context)
    return profiles


_PROFILES = load_profiles(Path(__file__).resolve().parents[2] / "configs" / "tool_groups.toml")


def get_profile(name: str) -> ToolProfile:
    """进程启动时读取一次。配置错误时禁止回退到更大的工具范围。"""
    if name not in _PROFILES:
        raise ValueError(f"未知工具预设 {name}")
    return _PROFILES[name]
