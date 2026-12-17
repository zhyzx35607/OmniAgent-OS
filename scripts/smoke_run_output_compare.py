#!/usr/bin/env python3
"""使用真实本地运行验证运行输出对比。"""

from __future__ import annotations

import sys


def main() -> int:
    sys.dont_write_bytecode = True
    from smoke_task_run_compare import main as run_smoke

    return run_smoke()


if __name__ == "__main__":
    raise SystemExit(main())
