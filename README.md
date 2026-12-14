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

成功时输出包含 `"status": "completed"` 和 `"provider": "mock"`。命令会在当前目录创建运行数据和产物目录；建议在临时目录运行，或用 `--trace`、`--scheduler`、`--artifacts` 指定文件位置。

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

## 创建并运行第一个工作流

工作区会在模板库中提供“CSV 本地文本整理”模板。打开 <http://127.0.0.1:8765/workflow-templates>，点击该模板的“创建工作流副本”，再在工作流编辑器中点击“运行工作流”。“待整理文本”字段已预填示例内容，也可替换后运行；完成后会跳转到运行详情，查看各步骤输出。这个示例仅使用本地 `copy` 和 `prefix` 操作，无需模型服务或密钥。若模板库中没有该模板，可先导入 [`local-text-template.json`](examples/batch_workflow_runs/local-text-template.json)。

若要将 CSV 的多行内容批量提交给工作流，请参阅[CSV 批量运行示例](examples/batch_workflow_runs/README.zh-CN.md)。

## 从失败运行再次执行

在工作区的“运行记录”中打开失败的工作流详情，先检查失败步骤及错误信息，再点击“使用原参数重跑”。表单会填入该次运行实际使用的输入；按需修正字段并提交，即可启动新的运行。重跑会创建独立记录，不会覆盖原运行或其输入；运行历史会关联新旧记录，并显示参数差异，方便分别检查两次结果。

可用仓库中的“本地文件摘要”工作流尝试这一流程。以下命令导入示例并启动无需模型密钥的本地工作区：

```sh
PYTHONPATH=src python3 -m omniagent.cli recipe import examples/workflow_forms/file-summary.json \
  --store .folder_tasks/task-recipes
PYTHONPATH=src OMNIAGENT_PROVIDER=local-text python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

打开 <http://127.0.0.1:8765/>，在“工作流”中选择“本地文件摘要”并点击“配置填写表单”，为 `document`、`style`、`count`、`title` 设置表单字段并保存。然后打开 <http://127.0.0.1:8765/workflow-forms/file-summary>，在内容中加入 `[[业务失败]]` 标记并提交；本地示例会故意拒绝处理该内容，生成失败运行。打开详情检查失败信息，点击“使用原参数重跑”，从 `document` 中删除标记后提交。详情和运行记录会分别保留失败运行与成功重跑，并可查看两次结果及参数差异。

也可运行真实浏览器冒烟脚本，检查从运行详情复制原输入、修改字段并启动新运行；脚本会使用临时工作区，并验证浏览器控制台无错误、页面无脚本异常且没有 HTTP 5xx。先安装 Playwright Python 包，脚本会复用现有 Chromium，不会下载浏览器：

```sh
python3 -m pip install -e '.[dev,browser]'
python3 scripts/smoke_run_rerun.py
```

Playwright 默认从浏览器缓存中查找 Chromium；若无法发现已安装的浏览器，可将 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 设置为现有 Chromium 可执行文件路径后重试。

要验证失败运行在服务重启后仍可恢复，可运行专用冒烟脚本。它会创建失败记录、重启服务、从历史详情载入原输入、移除失败标记后重新运行，并核对两次运行仍分别保存在历史中。工作区会保留在 `$TMPDIR`（未设置时使用系统临时目录）下，脚本会打印具体路径以便检查：

```sh
python3 scripts/smoke_failed_run_recovery.py
```

在仓库根目录运行 HTTP API 恢复脚本，可在真实本地应用中验证服务重启后的修订输入重跑。

```sh
bash scripts/smoke_ruff_recovery.sh
```

脚本从临时本地文本文件读取内容，通过工作区表单 API 触发业务失败，重启服务后以 `source_run_id` 提交修订输入，核对新旧运行、输入差异及原记录保留，并通过 `result_url` 回读产物检查修订内容。退出时自动删除临时输入和工作区，脱敏的 `evidence.json` 保存在 `$TMPDIR`（默认 `/tmp`）下的 `ruff-recovery.*` 目录。脚本会打印具体路径，检查后可手动删除该目录。

## 并排比较工作流运行

下面的命令使用仓库提供的确定性本地工作流，先执行成功运行，再生成一个修改过参数且因能力不可用而失败的变体，然后启动网页工作区；无需模型服务或密钥。在仓库根目录复制运行：

```sh
set -eu
python3 -m pip install -e .

DEMO_DIR=$(mktemp -d)
RUNS="$DEMO_DIR/run-replay"
ARTIFACTS="$DEMO_DIR/run-replay-artifacts"
FAILED_WORKFLOW="$DEMO_DIR/workflow-failed.json"

RUN1_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
RUN1_ID=$(printf '%s' "$RUN1_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

python3 - "$FAILED_WORKFLOW" <<'PY'
import json
import sys
from pathlib import Path

workflow = json.loads(Path("examples/run-replay/workflow.json").read_text(encoding="utf-8"))
draft = next(task for task in workflow["tasks"] if task["id"] == "draft")
draft["payload"]["prefix"] = "Revised launch: "
draft["required_capabilities"] = ["unavailable-publisher"]
Path(sys.argv[1]).write_text(json.dumps(workflow, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

RUN2_JSON=$(omniagent run-replay create \
  --workflow "$FAILED_WORKFLOW" \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
RUN2_ID=$(printf '%s' "$RUN2_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
printf '成功运行：%s\n失败运行：%s\n' "$RUN1_ID" "$RUN2_ID"

omniagent folder-tasks web --host 127.0.0.1 --port 8765 --data-dir "$DEMO_DIR"
```

服务启动后打开 <http://127.0.0.1:8765/run-replay>，进入成功运行详情，在“比较其他运行”中选择失败运行并点击“比较运行”。比较结果会显示 `draft.prefix` 从 `Launch update: ` 变为 `Revised launch: `，以及 `draft` 成功与失败的步骤状态；失败运行中后续步骤会跳过。点击比较结果中的“下载比较 Markdown 报告”，再用支持 Markdown 的编辑器（例如 VS Code 的 Markdown 预览）打开下载的 `.md` 文件。运行详情页的“下载 Markdown 报告”则导出单次运行报告。

在仓库根目录运行冒烟脚本，可验证工作流运行并排比较流程：

```sh
python3 -m pip install -e '.[browser]'
python scripts/smoke_workflow_run_diff.py
```

脚本会启动本地应用、创建一组成对的成功与失败示例运行，并用真实 Chromium 检查参数、步骤状态和输出差异，以及失败步骤链接是否能打开对应详情；它不会下载浏览器。若浏览器不在默认缓存位置，可设置 `PLAYWRIGHT_BROWSERS_PATH` 或 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指向已有 Chromium。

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

### Ruff 检查修复记录

修复前基线为提交 `137ab10bc7ac5a526a4cb0243763e78ab145c537`。在该提交的干净归档中运行 Ruff 0.12.12，得到 130 项：128 项 `UP038`（`isinstance` 类型元组应改用 PEP 604 联合类型）和 2 项 `B008`（函数默认参数直接构造对象）。以下命令可复现基线：

```sh
BASELINE=137ab10bc7ac5a526a4cb0243763e78ab145c537
TMP_DIR=$(mktemp -d)
git archive "$BASELINE" | tar -x -C "$TMP_DIR"
(cd "$TMP_DIR" && ruff check --no-cache --output-format=concise .)
rm -rf "$TMP_DIR"
```

相关检查运行：[49204672788](https://github.com/zhyzx35607/OmniAgent-OS/actions/runs/49204672788) 对应提交 `334819fe4a69f7e287bb044fbdacdbf17af3faf7`，[49211848190](https://github.com/zhyzx35607/OmniAgent-OS/actions/runs/49211848190) 对应提交 `2ccf2ddc5ba150952cb2b9babbe9e45f0a125dfd`。本次无法取得这两个运行的完整 job 日志，因此不将运行页面上的通用失败信息当作 Ruff 诊断；上述根因与数量来自本地干净归档重放。修复后使用 CI 同款 `ruff check .` 检查通过。

运行基础开发检查：

```sh
ruff check .
pytest -q
```

完整 CI（包括 Rust 检查）见 [工作流定义](.github/workflows/ci.yml)。
