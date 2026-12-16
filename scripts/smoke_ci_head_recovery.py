#!/usr/bin/env python3
"""兼容旧入口，转交给当前提交的真实任务回放检查。"""

from smoke_current_head_ci_recovery import main

if __name__ == "__main__":
    raise SystemExit(main())
