# 架构边界与冷启动路径第一阶段深度审计
审计日期：2026-12-12

范围：Python 包与安装入口、核心运行时、一次 `run --offline` 的调用链/副作用、公共 API 与 CLI 边界，以及 README 文档入口。此阶段以代码和本地实跑为证据，不进行架构重构。

## 结论摘要

- **边界清楚的部分：** 根包只显式导出 `GraphRuntime` 与 `Node`；核心图运行时独立于 provider 实现；冷启动调用路径以 policy、scheduler、event ledger、artifact store 和 router 组成一条可追踪的用例链。
- **需要治理的部分：** `src/omniagent/` 已发展为大量功能子包，`cli.py` 与文件任务 Web facade 较大；安装元数据同时暴露多个独立领域命令，但没有在入口层标出稳定性/兼容承诺。
- **冷启动边界：** `--offline` 使用 mock provider，不需要模型凭据；命令仍会把事件、调度日志和产物写到当前工作目录的默认路径。因此“离线”不等于“无状态”或“自动脱敏”。
- **本轮文档交付：** 原 README 使用说明保留在 `docs/user-guide.md`；首页压缩为项目简介、快速开始、文档入口和开发检查，具体变更见下文。

## 架构与依赖边界

```text
安装元数据 / console scripts (pyproject.toml)
       ├── omniagent -> omniagent.cli:main (统一 argparse CLI)
       └── 领域命令 -> 各功能子包入口
                    │
                    ├── 核心 Python API: GraphRuntime / Node
                    ├── 用例编排: submission -> policy / scheduler / ledger / artifacts / router
                    ├── 功能域: folder_tasks、workflow_*、sandbox_*、trace_*、...
                    └── Rust crate: tool_sandbox、trace_graph
```

**已观察事实**

- 项目要求 Python `>=3.12`，`[project].dependencies` 为空；`dev` extra 提供 pytest/ruff，`browser` extra 提供 Playwright。Wheel 显式收录 `src/omniagent` 与独立的 selective-reexecution 包（`pyproject.toml:5`）。
- 包根的公开符号只有 `GraphRuntime` 和 `Node`（`src/omniagent/__init__.py:1`）。图运行时接受节点函数及有向边，提供 seed、最大步数、checkpoint/pause、fork 和 event replay 能力（`src/omniagent/runtime.py:12`）。
- provider 接口以 `Provider` protocol 表示；实现包括 mock、本地文本和 HTTP provider。`LLMRouter` 处理按序尝试、重试及 circuit breaker（`src/omniagent/router.py:14`）。
- `submit_request` 是跨域用例编排点：它直接组合能力策略、分布式 scheduler、SQLite event ledger、文件产物存储和 router（`src/omniagent/submission.py:26`）。这些实现仍位于独立模块，且 CLI 在命令分派时再导入该用例。
- `src/omniagent/` 中有大量独立领域子包；`pyproject.toml` 同时声明多项领域 console scripts。两个独立 Rust crate 位于 `omniagent/tool_sandbox` 与 `omniagent/trace_graph`，CI 对它们分别执行 Cargo 验证。

**边界判断**

- 核心图执行模型与外部模型提供方分离，是可复用、确定性执行的主要边界；`__init__` 公开 API 刻意窄于功能目录，也降低了意外承诺内部模块的风险。
- `submission.py` 是当前最清晰的应用服务边界，但其直接创建多个具体 adapter（而非接收统一依赖容器）使替换存储/调度器更依赖模块级测试替身。当前规模下这不是冷启动阻塞，后续可按真实替换需求演进，不建议为抽象而抽象。
- 多领域目录和 console scripts 体现功能扩展，但从包根目录不易判断哪些是稳定库 API、哪些是实验/演示入口。建议为公共 Python API 与命令分级，标示稳定性和弃用策略；不建议立即合并或删除功能子包。

## API 与 CLI 审计

### Python API

| 边界 | 当前观察 | 风险/建议 |
|---|---|---|
| 根包 API | `from omniagent import GraphRuntime, Node`；`__all__` 只有这两个符号。 | 将此二者视为当前唯一明确的根级 API；后续扩展时加兼容性测试与版本策略。 |
| 用例 API | `omniagent.submission` 导出 `submit_request`、`open_artifact`；请求校验、授权、调度、事件持久化和产物发布集中在 `submit_request`。 | 这是可调用的模块 API，但没有根级公开；文档应标明其支持级别，不宜默认承诺长期兼容。 |
| provider 扩展点 | `Provider.generate` protocol 接收 prompt 与 options；mock/local/http provider 由 router 对接。 | protocol 是清晰的替换缝；错误分类和跨 provider 配置仍应由统一入口文档说明。 |
| 持久化边界 | `EventLedger` 将包含请求/输出的事件写入 SQLite；artifact store 保存输出字节及摘要引用；scheduler 使用单独的事件日志。 | 默认落盘数据可能包含用户输入和模型输出；部署方需设置工作目录、权限和保留策略。当前离线测试没有凭据泄露，但不会自动脱敏业务文本。 |

目前仓库没有在 `pyproject.toml` 中定义 API 稳定性级别；包版本为 `0.1.0`。建议下一阶段补一张 API/support matrix（根级 API、模块 API、console scripts、预览/实验入口），然后用测试约束承诺，而非把所有可导入符号都当成公共接口。

### CLI

- 主入口是 `omniagent = omniagent.cli:main`。解析器在 `src/omniagent/cli.py:293` 创建，命令注册和分支分派集中在此文件；本次检查时该文件为 1495 行。
- `run` 是统一 CLI 上的一条基本命令，支持 `--trace`、`--scheduler`、`--artifacts`、`--provider`、`--model`、`--offline`。前三个默认值分别是 `omniagent.sqlite`、`scheduler.jsonl`、`omniagent-artifacts`，均为相对当前工作目录的路径（`src/omniagent/cli.py:339`）。
- `main` 对部分领域命令采用延迟导入，但 `folder-tasks`、`batch`、`compare` 等以 `argparse.REMAINDER` 转交专属子 CLI；其他功能又由独立 console script 直达领域模块。这样兼顾渐进式拆分，但命令目录/帮助语义分散，容易造成入口和参数规范不一致。
- CLI dispatch 的主要维护风险是命令注册与业务 dispatch 集中在一个长模块，而非已发现的冷启动错误。建议将 parser 注册和 handler dispatch 按领域拆成小模块；保持 `omniagent.cli:main` 兼容门面，避免破坏现有脚本。
- 默认工作目录写入是最值得先改善的用户边界：建议提供统一 `--data-dir`/workspace 配置或启动时打印最终路径；保留显式覆写各文件路径的能力，并避免用户在仓库根目录意外生成运行状态。

## 官方最小冷启动实跑

**运行环境与方法：** 2026-12-12，在新建目录 `/data/factory-tmp/craft-20261212-omniagent-arch-audit/official-cold-start.audit.2qDeEV` 将 `TMPDIR` 指向该目录，并以该目录为当前工作目录。为仍使用官方命令中的 `PYTHONPATH=src`，仅在临时目录中创建指向仓库 `src` 的符号链接。没有改动仓库源码，没有设置模型密钥；`--offline` 选择 mock provider。shell 将标准输出、标准错误及退出码分别保存到临时目录中的 `stdout.txt`、`stderr.txt` 与 `exit-code.txt`；以下 stdout 与 `stdout.txt` 逐字一致。

命令（原样）：

```sh
PYTHONPATH=src python3 -B -m omniagent.cli run '本地冷启动验证' --offline
```

真实 stdout（完整 JSON，原样）：

```json
{"artifacts": [{"digest": "sha256:94d1b4efcc57e98791c8ac350fc994afa76df9327968b174c28bb161ae934535", "media_type": "text/plain; charset=utf-8", "parent_digests": [], "producer_run": "c4510edeabb44f7688493255abb29c3d", "provenance": {"source": "model-response", "task_app_id": null}, "run_scope": "c4510edeabb44f7688493255abb29c3d", "schema_version": 1, "size": 69, "step_id": "response", "task_id": "response"}], "decision": {"effective_limits": {}, "explanations": [], "matched_rules": ["local-run-allow"], "outcome": "allow", "policy_fingerprint": "05ed8c622abde8a98e56b8459ec7b0ac52a3d31f2e4be145c192cc2f6ebc1972", "reason": "applicable allow rule matched"}, "execution_settings": {"model": "gpt-4o-mini", "provider": "mock"}, "model": "gpt-4o-mini", "output": "{\"response\": \"\\u672c\\u5730\\u51b7\\u542f\\u52a8\\u9a8c\\u8bc1\", \"seed\": 0}", "provider": "mock", "request": "\u672c\u5730\u51b7\u542f\u52a8\u9a8c\u8bc1", "run_id": "c4510edeabb44f7688493255abb29c3d", "status": "completed"}
```

> 结果说明：命令退出码为 `0`；标准错误为空；响应内容为 `{"response": "\u672c\u5730\u51b7\u542f\u52a8\u9a8c\u8bc1", "seed": 0}`，provider 为 `mock`，状态为 `completed`。

CLI 运行产生的文件仅位于临时工作目录：`omniagent.sqlite`（事件 ledger）、`scheduler.jsonl`（scheduler event log）及 `omniagent-artifacts/`（含 manifest、content-addressed object、run 记录和索引）。该目录还留有审计捕获的 `stdout.txt`、`stderr.txt`、`exit-code.txt` 与用于官方 `PYTHONPATH=src` 的源码符号链接。产物摘要与 stdout 中 `artifacts[0].digest` 一致。此结果验证的是本地离线最小路径，不代表外部 provider 凭据、网络、浏览器工作区或 Rust sandbox 的端到端行为。

**调用路径**

```text
cli.main / run parser
  -> submission.submit_request
     -> 输入及 offline 参数校验、生成 run_id
     -> capability_policy.evaluate（默认 local-run-allow）
     -> _provider(offline=True) -> MockProvider
     -> Scheduler.submit / poll（写 scheduler.jsonl）
     -> EventLedger.append（写 omniagent.sqlite）
     -> LLMRouter.generate -> mock JSON 响应
     -> FileArtifactStore.publish（写对象、manifest、索引）
     -> 记录 llm.completed / run.completed 并 complete scheduler lease
  -> cli.main 将结果序列化为 stdout JSON
```

该链路与代码实现相符：`run` 分派在 `src/omniagent/cli.py:1080`，用例在 `src/omniagent/submission.py:26`，默认离线路由在 `src/omniagent/submission.py:218`，mock 输出定义在 `src/omniagent/router.py:21`。

## README 精简差异

| 项 | 精简前 | 精简后 |
|---|---|---|
| 首页定位 | 525 行，包含产品简介、全部功能介绍、安装和完整的工作区操作手册、CLI/API 示例与开发检查。 | 实际缩为 28 行（减少 497 行，约 94.7%），以简介、离线快速开始、文档索引、开发检查作为入口。 |
| 长篇用户内容 | 与项目入口和具体功能教程混排。 | 原教程整体迁至 `docs/user-guide.md`；增加“示例命令默认在仓库根目录运行”的说明，并将指向 `examples/` 的 Markdown 链接改为相对文档目录的 `../examples/`。 |
| 快速开始边界 | 给出可运行命令和成功结果。 | 保留官方最小命令，明确当前目录会生成 trace、scheduler、artifact 数据，并建议在临时目录运行或传入路径覆盖项。 |
| 新增入口 | 没有架构审计入口。 | 增加本审计文档链接。 |

因此，本次精简是把首页从操作手册改为文档入口，详细用户说明没有删除；原 525 行说明迁入 `docs/user-guide.md`，仅增加迁移提示并修正示例 Markdown 链接的相对路径。README 实际从 525 行缩至 28 行，内容减少 94.7%。

## 风险与下一阶段建议

| 优先级 | 观察到的风险 | 建议的下一步 |
|---|---|---|
| 高 | 默认输出路径依赖当前目录；SQLite ledger 持久化请求/输出，易把数据写入仓库根目录或权限过宽的目录。 | 提供统一 workspace/data-dir 配置；在 CLI 帮助中显式说明副作用、权限和保留要求；补充路径隔离回归测试。 |
| 中 | CLI parser/dispatch 集中于 1495 行主模块，文件任务 web facade 为 2220 行；领域拆分存在，但适配器/facade 的变更面较大。 | 先按命令域拆分注册与 handler，再择机拆分 web facade；保留现有入口作为兼容转接层。 |
| 中 | Python API 与大量脚本入口缺少明确稳定级别，模块可导入性容易被误认为兼容承诺。 | 发布 API/CLI 支持矩阵；标注 stable/preview/internal，并建立关键 public surface 的兼容性测试。 |
| 低 | `submission` 用例直接创建 scheduler、ledger、artifact store 和 provider 实现。 | 仅当替换需求或测试成本实际增加时，再引入轻量依赖注入 seam；避免过早引入通用容器。 |

建议顺序：先明确数据目录和 API/CLI 支持策略，再模块化 CLI 命令注册；用当前全绿 CI 作为结构拆分基线。本次没有发现必须通过架构重写才能运行最小离线命令的问题。

## 验证结果

本轮按 `.github/workflows/ci.yml` 的 `run:` 命令执行；下表逐条记录命令与退出结果，除工作目录外命令与 workflow 一致。Python 检查使用 Python 3.12 虚拟环境，系统依赖步骤使用当前容器中已安装的 `bubblewrap`。

| 检查 | Workflow 命令 | 结果 |
|---|---|---|
| 系统依赖 | `sudo apt-get update && sudo apt-get install -y bubblewrap` | 通过，退出码 `0`；`bubblewrap` 已安装 |
| Python 安装 | `python -m pip install -e '.[dev]'` | 通过，退出码 `0`；Python 3.12 虚拟环境 |
| Ruff | `ruff check .` | 通过：`All checks passed!` |
| Selective reexecution verify | `python -m selective_reexecution.verify --seed 41 --graphs 200 --compare-full-reexecution`（工作目录 `omniagent/selective_reexecution`） | 通过：200 graphs、full reexecution 对比一致、status `ok` |
| Selective reexecution benchmark | `python -m selective_reexecution.bench --steps 10000 --change-fraction 0.01 --assert-identical-outputs --report-json`（工作目录 `omniagent/selective_reexecution`） | 通过：10,000 steps，2,712 重执行、7,288 复用、输出一致、status `ok` |
| Tool sandbox Rust tests | `cargo test --manifest-path omniagent/tool_sandbox/Cargo.toml` | 通过：1 passed，0 failed |
| Tool sandbox Clippy | `cargo clippy --manifest-path omniagent/tool_sandbox/Cargo.toml --all-targets -- -D warnings` | 通过，退出码 `0` |
| Tool sandbox build | `cargo build --manifest-path omniagent/tool_sandbox/Cargo.toml` | 通过，退出码 `0` |
| Tool sandbox fixtures | `python omniagent/tool_sandbox/fixtures/verify.py "$(cargo metadata --manifest-path omniagent/tool_sandbox/Cargo.toml --no-deps --format-version 1 | python -c 'import json, sys; print(json.load(sys.stdin)["target_directory"])')/debug/omniagent-tool-sandbox"` | 通过：5 个 fixture 均符合 allow/deny/timeout/output-budget 预期 |
| Artifact packet smoke | `python scripts/smoke_artifact_packet.py` | 通过：无密钥文本/图片流程完成，HTTP 与 CLI ZIP 一致 |
| Pytest | `pytest -q --junitxml=pytest-results.xml` | 通过：552 passed，4 skipped，213.65s |
| Trace graph Rust tests | `cargo test --all-targets`（工作目录 `omniagent/trace_graph`） | 通过：5 passed，0 failed |
| Trace graph Clippy | `cargo clippy --all-targets -- -D warnings`（工作目录 `omniagent/trace_graph`） | 通过，退出码 `0` |
| 文档/差异 | README、用户指南与审计文档的本地 Markdown 链接检查；`git diff --cached --check` | 通过：3 份 Markdown 文档的本地链接均可解析；暂存差异无空白错误 |
| 脱敏/密钥 | `gitleaks detect --source . --no-git --no-banner --redact` | 通过：扫描工作树文件（包含未跟踪文档），未发现泄漏；退出码 `0` |
