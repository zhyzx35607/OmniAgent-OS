"""用户界面资源和命令行入口。"""

from pathlib import Path

WEB_ROOT = Path(__file__).with_name("web")

__all__ = ["WEB_ROOT"]
