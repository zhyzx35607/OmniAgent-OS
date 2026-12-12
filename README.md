# OmniAgent-OS

轻量级 Python 智能体运行框架，提供可重复工作流执行、受能力约束的工具调用、本地运行记录与浏览器工作区。

## 快速开始

需要 Python 3.12 或更高版本。在仓库根目录运行离线模拟，不需安装项目、模型密钥或网络服务：

```sh
PYTHONPATH=src python3 -B -m omniagent.cli run '本地冷启动验证' --offline
```

成功时返回 `status: completed`、`provider: mock`。该命令会在当前目录创建 `omniagent.sqlite`、`scheduler.jsonl` 和 `omniagent-artifacts/`；请在临时目录运行，或使用 `--trace`、`--scheduler`、`--artifacts` 指定位置。

## 文档

- [使用指南](docs/user-guide.md)：安装、工作区、工作流、文件处理、CLI 与 Python 示例。
- [架构边界与冷启动审计](docs/architecture-audit.md)：架构/API/CLI 边界、实际冷启动记录、风险与验证。

## 开发检查

```sh
python3 -m pip install -e '.[dev]'
ruff check .
pytest -q
```

完整 CI（包括 Rust 检查）见 [工作流定义](.github/workflows/ci.yml)。
