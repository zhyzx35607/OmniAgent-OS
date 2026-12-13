# OmniAgent-OS

OmniAgent-OS 是一个轻量级 Python 智能体工作流框架。它提供可重复执行的工作流、受能力约束的工具调用、本地运行记录和浏览器工作区，帮助开发者在本机创建、运行、检查和恢复任务。浏览器工作区默认只监听本机地址；模型服务凭据由使用者自行配置。

## 功能概览

- 通过浏览器创建和运行工作流，实时查看步骤进度、运行记录及生成的文件。
- 在工作流中加入人工确认或人工输入步骤，暂停运行，等待用户审核或补充内容后继续。
- 在模板库保存、浏览、导入和导出工作流模板，并从模板创建可编辑副本；也可将 CSV 行或目录中的文件提交给工作流批量处理。
- 查看、预览、下载和打包运行成果；比较运行、查询事件记录，并从检查点恢复。
- 从运行详情页或 CLI 导出包含输入、步骤输出、状态、耗时和最终结果的 Markdown、HTML 报告。
- 使用能力授权、JSON Schema 校验和超时控制约束工具调用；可连接支持的模型服务，也可使用无需模型的本地工作流操作。

## 环境与安装

需要 Python 3.12 或更高版本。在仓库根目录安装命令行工具：

```sh
python3 -m pip install -e .
```

如需运行测试和代码检查，再安装开发依赖：

```sh
python3 -m pip install -e '.[dev]'
```

## 快速开始

先运行离线模拟，验证 Python 环境和源码入口。该命令不需要安装项目、模型密钥或网络服务：

```sh
PYTHONPATH=src python3 -B -m omniagent.cli run '本地冷启动验证' --offline
```

成功时输出包含 `status: completed` 和 `provider: mock`。命令会在当前目录创建运行数据和产物目录；建议在临时目录运行，或用 `--trace`、`--scheduler`、`--artifacts` 指定文件位置。

## 启动本地工作区

安装项目后，在仓库根目录启动浏览器工作区：

```sh
omniagent folder-tasks web --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

然后打开 <http://127.0.0.1:8765/>。在“工作流”页面创建、编辑和启动工作流，在“运行记录”查看进度与结果；也可直接打开 <http://127.0.0.1:8765/workflow-templates> 浏览、导入或导出模板，并创建可编辑的工作流副本。运行数据会保存在 `.folder_tasks/`。也可不安装项目，直接从源码启动：

```sh
PYTHONPATH=src python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

默认仅监听本机回环地址，不会开放匿名公网执行入口。需要模型的任务应先配置相应服务商的凭据；下方人工输入示例只使用本地步骤，无需模型服务或密钥。

## 查看与重放运行记录

### 在网页查看记录并从失败步骤续跑

1. 在[模板库](http://127.0.0.1:8765/workflow-templates)点击“创建工作流副本”。副本独立于原模板，可编辑后点击“保存修改”。填写运行参数，点击“运行工作流”。
2. 回到[工作流](http://127.0.0.1:8765/run-workflows)，在该副本的卡片上打开“运行记录”。根据开始时间、输入摘要和输出摘要找到目标运行，或在“按状态筛选”中选择“失败”。
3. 点击“查看运行详情”，在失败步骤下查看“失败原因”，展开“实际使用的参数”和“本次步骤输入与输出”核对出错的值。
4. 在“续跑工作流”中选择失败步骤，在“输入覆盖”中填写修正后的 JSON 值（例如文本 `"修正后的正文"`），点击“重新执行此步骤”。这只会覆盖所选失败步骤的输入，不会修改工作流定义。留空沿用原输入，`null` 表示传入空值。
5. 续跑会创建新记录，原失败记录仍保留。切回“所有状态”即可查看两次运行，点击详情中的关联编号可在新旧记录间切换。重新打开页面或用相同的 `--data-dir` 重启工作区后，仍可查看两条记录。

### 用 CLI 重放已成功的运行

以下示例从一次成功运行的指定步骤开始重放。请在仓库根目录执行，使用工作区数据目录下的记录和产物目录：

```sh
RUNS=.folder_tasks/run-replay
ARTIFACTS=.folder_tasks/run-replay-artifacts
SOURCE_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
SOURCE_RUN_ID=$(printf '%s' "$SOURCE_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
printf '原运行：%s\n' "$SOURCE_RUN_ID"
```

在[运行记录](http://127.0.0.1:8765/run-replay)中找到上面打印的运行编号，查看 `research`、`draft` 和 `publish` 三个步骤。以下命令先预览从 `draft` 开始、使用修改后正文的重放计划，再执行重放：

```sh
omniagent run-replay plan "$SOURCE_RUN_ID" \
  --step draft --input '"修订后的正文"' \
  --runs "$RUNS" --artifacts "$ARTIFACTS"

REPLAY_JSON=$(omniagent run-replay replay "$SOURCE_RUN_ID" \
  --step draft --input '"修订后的正文"' \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
REPLAY_RUN_ID=$(printf '%s' "$REPLAY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
printf '重放运行：%s\n' "$REPLAY_RUN_ID"
```

重放也会创建一条关联原运行的新记录。将 `http://127.0.0.1:8765/run-replay/RUN_ID` 中的 `RUN_ID` 替换为新运行编号，即可查看修改后的输入及后续步骤输出。若工作区使用其他 `--data-dir`，请相应调整 `RUNS` 和 `ARTIFACTS`。完整 CLI 示例见[运行重放示例](examples/run-replay/README.md)。

## 本地人工输入示例

仓库包含一个三步工作流：先生成初稿，再暂停等待用户修改并提交，最后将提交内容写入 `最终稿.md`。无需模型服务即可在本地运行。启动工作区后，在浏览器打开 <http://127.0.0.1:8765/workflow-templates>，选择模板库中的“本地人工修改初稿”模板并创建工作流副本，然后运行并提交正文。若模板库中尚未显示该示例，也可导入下方 JSON 文件后再创建副本。

- [人工输入示例操作说明](examples/human_input/README.zh-CN.md)
- [工作流模板 JSON](examples/human_input/local-human-input-template.json)

## CSV 批量运行示例

仓库提供无需模型服务或密钥的确定性本地工作流，可将 CSV 每行文本整理为带中文前缀的结果，并下载包含运行详情链接、输出和失败说明的逐行结果表。完整操作步骤、中文任务定义和验收测试命令见[批量运行示例说明](examples/batch_workflow_runs/README.zh-CN.md)。

在仓库根目录运行覆盖真实工作区 HTTP 流程的 API 验收测试：

```sh
python3 -m pytest tests/test_table_runs_acceptance.py -q
```

## 导出运行报告

工作流运行详情页提供 Markdown 和 HTML 报告下载入口。命令行也支持从 `run-replay` 保存的运行记录导出报告；完整步骤、目录参数和可运行示例见[报告导出指南](docs/run-report-export.md)。

示例报告：[Markdown](examples/run-reports/launch-brief.md) · [HTML](examples/run-reports/launch-brief.html)

## 文档与开发

- [完整使用指南](docs/user-guide.md)：工作区、工作流、文件处理、CLI 与 Python 示例。
- [报告导出指南](docs/run-report-export.md)：网页下载、CLI 导出和报告内容说明。
- [架构边界与冷启动审计](docs/architecture-audit.md)：架构/API/CLI 边界、风险与验证。

运行基础开发检查：

```sh
ruff check .
pytest -q
```

完整 CI（包括 Rust 检查）见 [工作流定义](.github/workflows/ci.yml)。
