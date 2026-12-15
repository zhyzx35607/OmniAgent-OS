# OmniAgent-OS

OmniAgent-OS 是一个轻量级 Python 智能体工作流框架。它提供可重复执行的工作流、受能力约束的工具调用、本地运行记录和浏览器工作区，帮助开发者在本机创建、运行、检查和恢复任务。浏览器工作区默认只监听本机地址；模型服务凭据由使用者自行配置。

## 功能亮点

- 通过浏览器创建和运行工作流，实时查看步骤进度、运行记录及生成的文件。
- 在工作流中加入人工确认或人工输入步骤，暂停运行，等待用户审核或补充内容后继续。
- 在模板库保存、浏览、导入和导出工作流模板，并从模板创建可编辑副本；也可将 CSV 行或目录中的文件提交给工作流批量处理。
- 查看、预览、下载和打包运行成果，查询事件记录，并从检查点恢复。
- 从工作流运行详情选择基准运行，并排查看两次运行的阶段状态、耗时和最终输出。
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

安装后可通过 `omniagent --help` 查看命令；不安装项目时，也可使用 `PYTHONPATH=src python3 -m omniagent.cli ...` 从源码运行。

## 快速开始

先运行离线模拟，验证 Python 环境和源码入口。该命令不需要安装项目、模型密钥或网络服务：

```sh
PYTHONPATH=src python3 -B -m omniagent.cli run '本地冷启动验证' --offline
```

成功时输出包含 `status: completed` 和 `provider: mock`。命令会在当前目录创建运行数据和产物目录；建议在临时目录运行，或用 `--trace`、`--scheduler`、`--artifacts` 指定文件位置。

## 一键启动本地工作区

安装项目后，在仓库根目录启动浏览器工作区：

```sh
omniagent folder-tasks web --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

然后打开 <http://127.0.0.1:8765/>。在“工作流”页面创建、编辑和启动工作流，在“运行记录”查看进度与结果。也可将安装和启动合并为一次操作：

```sh
python3 -m pip install -e . && omniagent folder-tasks web --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

默认仅监听本机回环地址，不会开放匿名公网执行入口。需要模型的任务应先配置相应服务商凭据；下方本地示例只使用本地步骤，无需模型服务或密钥。

也可不安装项目，直接从源码启动工作区：

```sh
PYTHONPATH=src python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

运行数据保存在 `.folder_tasks/`。打开 <http://127.0.0.1:8765/workflow-templates> 可浏览、导入和导出模板，并创建可编辑的工作流副本。

## 创建并运行第一个工作流

工作区会在模板库中提供“CSV 本地文本整理”模板。打开 <http://127.0.0.1:8765/workflow-templates>，点击该模板的“创建工作流副本”，再在工作流编辑器中点击“运行工作流”。“待整理文本”字段已预填示例内容，也可替换后运行；完成后会跳转到运行详情，查看各步骤输出。这个示例仅使用本地 `copy` 和 `prefix` 操作，无需模型服务或密钥。若模板库中没有该模板，可先导入 [`local-text-template.json`](examples/batch_workflow_runs/local-text-template.json)。

若要将 CSV 的多行内容批量提交给工作流，请参阅[CSV 批量运行示例](examples/batch_workflow_runs/README.zh-CN.md)。

## 复制运行输入并创建新运行

从工作流运行详情点击“使用原参数重跑”，可以把该次运行实际使用的输入载入可编辑表单。检查或修改字段后提交，会启动同一个工作流的新运行。新运行拥有独立编号，原运行及其输入保持不变；运行历史会关联两次运行，并显示输入参数差异，方便检查修改对结果的影响。

以下示例使用无需模型服务或密钥的“本地文件摘要”工作流。先在仓库根目录导入示例并启动本地工作区：

```sh
PYTHONPATH=src python3 -m omniagent.cli recipe import examples/workflow_forms/file-summary.json \
  --store .folder_tasks/task-recipes
PYTHONPATH=src OMNIAGENT_PROVIDER=local-text python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

打开 <http://127.0.0.1:8765/>，在“工作流”中选择“本地文件摘要”，为 `document`、`style`、`count`、`title` 配置填写表单。打开 <http://127.0.0.1:8765/workflow-forms/file-summary>，填写摘要内容并提交。运行完成后，在详情页点击“使用原参数重跑”，将“要点数量”从 `3` 改为 `5`，再提交。新运行会保留原来的摘要要求并使用修改后的要点数量，可在运行历史中查看两次运行及其参数差异。

也可直接打开带有原运行输入的表单，将 `RUN_ID` 替换为运行详情中的编号：

```text
http://127.0.0.1:8765/workflow-forms/file-summary?source_run_id=RUN_ID
```

### 修正失败运行的输入

在运行详情检查失败步骤和错误信息，再点击“使用原参数重跑”。表单会载入该次运行实际使用的输入；修正字段并提交后，详情和运行记录会分别保留原运行与新运行。

若希望在同一运行中重试单个阶段，可在运行详情找到状态为失败或超时的步骤，点击该步骤卡片上的“重试此步骤”。重试会保留已有成功步骤的结果，并在原运行记录中追加该阶段的尝试历史。报告会分别列出原始执行和重试的状态、输出及错误信息。此方式适用于修复环境问题后继续执行；如果需要修改输入或工作流配置，请使用上面的“使用原参数重跑”，创建一条独立运行记录。

在仓库根目录运行以下冒烟脚本，可验证阶段重试、已成功步骤结果保留、尝试历史持久化，以及服务重启后的报告内容：

```sh
python3 scripts/smoke_stage_retry.py
```

可用仓库中的“本地文件摘要”工作流尝试这一流程。以下命令导入示例并启动无需模型密钥的本地工作区：

```sh
PYTHONPATH=src python3 -m omniagent.cli recipe import examples/workflow_forms/file-summary.json \
  --store .folder_tasks/task-recipes
PYTHONPATH=src OMNIAGENT_PROVIDER=local-text python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

在上面启动的工作区打开 <http://127.0.0.1:8765/workflow-forms/file-summary>，在内容中加入 `[[业务失败]]` 标记并提交；本地示例会故意拒绝处理该内容，生成失败运行。打开详情检查失败信息，点击“使用原参数重跑”，从 `document` 中删除标记后提交。详情和运行记录会分别保留失败运行与成功重跑，并可查看两次结果及参数差异。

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

## 并排比较工作流运行

在工作区的“运行记录”中找到要检查的工作流运行，点击“查看运行详情”。详情页的“运行对比”面板会将当前运行放在左侧；选择同一工作区中的另一条运行作为右侧对照，再点击“比较运行”。

同一详情页会并排显示当前运行和所选运行的状态、任务目标和最终结果，并列出参数差异。“阶段状态、输入、输出与耗时”按阶段 ID 对齐两次运行，也可从各阶段打开对应的运行详情。比较和下载报告只读取已保存的运行记录及产物，不会启动新任务、覆盖原运行或修改原参数。

真实网页入口分为两处。工作流运行的并排比较位于“运行记录”页面 `/run-replay`，进入任一运行详情后使用“运行对比”面板；CSV 和文件任务的结果比较位于工作区页面 `/folder-tasks`，在结果比较区域选择左右两条运行后开始比较。使用下方示例启动服务后，可直接打开 `http://127.0.0.1:8765/run-replay` 验收工作流运行比较，也可打开 `http://127.0.0.1:8765/folder-tasks` 查看 CSV 和文件任务的结果比较入口。

某一侧缺少对应阶段时，该侧显示“此运行中没有对应阶段”。没有计时数据的阶段显示“暂无耗时记录”。运行失败或缺少最终输出时，“最终结果”显示“未生成最终结果”，已有阶段的状态和输出仍可查看。只有两侧都成功且最终输出完整时，才适合据此判断结果相同或不同；不能把两侧都没有最终输出当作结果相同。

比较结果可通过“下载比较 Markdown 报告”保存。报告会按已有规则将密钥、密码等敏感字段及可识别的凭证替换为 `[redacted]`；自动规则不保证识别所有业务敏感内容。分享报告或网页截图前，请人工检查任务目标、参数和输出，不要仅凭报告的脱敏规则认定页面截图可直接公开。

### 复制即跑示例

在仓库根目录复制运行以下命令，即可用本地工作流创建两次成功运行并启动工作区。修订运行修改了任务目标、输入和前缀，可直接查看这些改动如何影响输出。示例无需模型服务或密钥。

```sh
set -eu
python3 -m pip install -e .

DEMO_DIR=$(mktemp -d "${TMPDIR:-/tmp}/omniagent-compare.XXXXXX")
RUNS="$DEMO_DIR/run-replay"
ARTIFACTS="$DEMO_DIR/run-replay-artifacts"
UPDATED_WORKFLOW="$DEMO_DIR/workflow-updated.json"

RUN1_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
RUN1_ID=$(printf '%s' "$RUN1_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

python3 - "$UPDATED_WORKFLOW" <<'PY'
import json
import sys
from pathlib import Path

workflow = json.loads(Path("examples/run-replay/workflow.json").read_text(encoding="utf-8"))
workflow["objective"] = "根据调整后的发布日期，生成修订版发布简报。"
research = next(task for task in workflow["tasks"] if task["id"] == "research")
research["payload"]["input"] = "The launch moves to 25 June."
draft = next(task for task in workflow["tasks"] if task["id"] == "draft")
draft["payload"]["prefix"] = "Revised launch: "
Path(sys.argv[1]).write_text(json.dumps(workflow, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PY

RUN2_JSON=$(omniagent run-replay create \
  --workflow "$UPDATED_WORKFLOW" \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
RUN2_ID=$(printf '%s' "$RUN2_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
printf '工作区：%s\n运行记录：http://127.0.0.1:8765/run-replay\n首次运行编号：%s\n修订运行编号：%s\n' "$DEMO_DIR" "$RUN1_ID" "$RUN2_ID"

omniagent folder-tasks web --host 127.0.0.1 --port 8765 --data-dir "$DEMO_DIR"
```

服务启动后，打开命令打印的运行记录地址，按以下路径验收：

1. 按编号打开首次运行详情，从“选择另一条运行”选定修订运行，点击“比较运行”；左侧应为首次运行，右侧应为修订运行。
2. 检查任务目标已变化，参数差异中包含 `research` 的 `input` 和 `draft` 的 `prefix`；阶段区域按 ID 并列显示 `research`、`draft`、`publish`。
3. 检查“最终结果”中 `publish` 的两份输出：左侧为 `Launch update: The launch is scheduled for 18 June. [ready]`，右侧为 `Revised launch: The launch moves to 25 June. [ready]`。
4. 点击“下载比较 Markdown 报告”，核对报告中包含两次运行编号、参数差异和最终结果。刷新详情页后，两条原运行仍应保留。

按 `Ctrl+C` 停止服务不会删除此示例工作区；原始记录和产物保留在命令打印的目录中，确认不再需要后可自行清理。

### 真实浏览器验收

在仓库根目录运行以下命令，可启动真实应用并创建两条 CSV 运行和四条工作流运行，通过 Chromium 验证从运行列表进入详情、选择对照运行、比较参数、阶段、耗时及最终输出。脚本还会覆盖成功、等待填写和成功但无文本结果的比较，记录比较前后的工作区文件 SHA256，并检查浏览器错误和 HTTP 5xx 响应。

```sh
python3 -m pip install -e '.[browser]'
python3 scripts/smoke_run_comparison.py
```

脚本会复用现有 Chromium，不会自动下载浏览器。用 `PLAYWRIGHT_BROWSERS_PATH` 指定浏览器缓存目录，或用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定现有 Chromium 的可执行文件路径。脚本默认在 `$TMPDIR`（未设置时使用系统临时目录）创建并打印新的 `run-comparison-evidence-*` 目录，保存日志、截图及运行前后文件校验和。也可显式指定一个位于该临时目录下且启动前尚不存在的目录：

```sh
TMP_ROOT="${TMPDIR:-$(python3 -c 'import tempfile; print(tempfile.gettempdir())')}"
EVIDENCE_DIR="$TMP_ROOT/run-comparison-evidence-$$"
while [ -e "$EVIDENCE_DIR" ]; do EVIDENCE_DIR="${EVIDENCE_DIR}-x"; done
python3 scripts/smoke_run_comparison.py --evidence-dir "$EVIDENCE_DIR"
```

截图会遮挡运行编号、哈希值和部分本机路径等识别信息，但仍保留比较页面的验收内容。冒烟脚本退出时会清理临时工作区。也可运行 `python3 scripts/smoke_workflow_run_diff.py`，验证成功与失败运行的参数、阶段状态、输出差异及失败阶段定位链接。

## 收藏运行记录

在“运行记录”列表中点击“收藏”即可标记需要持续关注的运行，再次点击“取消收藏”可移除标记。运行详情页也能切换收藏状态，列表和详情会保持同步，刷新页面或重启工作区后状态仍会保留。列表页提供“仅看收藏”筛选，启用后只显示已收藏的运行记录。自动化调用可使用 `GET /api/runs?favorite=true` 获取筛选结果。

在仓库根目录运行以下冒烟脚本，可验证收藏、取消收藏、列表筛选和服务重启后的状态持久化：

```sh
python scripts/smoke_run_bookmarks.py
```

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

打开浏览器工作区的“运行记录”，进入某次运行详情页后，可点击“预览 Markdown 报告”在线查看，也可点击“下载 Markdown 报告”或“下载 HTML 报告”导出。HTML 文件可直接用浏览器预览；Markdown 文件可用 VS Code 等编辑器打开。命令行也可将 `run-replay` 保存的运行记录导出到指定路径。网页工作区和 `run-replay` 使用不同的运行数据目录，完整命令示例见[报告导出指南](docs/run-report-export.md)。

手动体验真实网页运行与导出，可在仓库根目录复制执行：

```sh
python3 -m pip install -e .
omniagent folder-tasks web --host 127.0.0.1 --port 8765 \
  --data-dir "${TMPDIR:-/tmp}/omniagent-run-report-demo"
```

打开 <http://127.0.0.1:8765/run-workflows?new=1>，填写名称，将[示例工作流](examples/run-replay/workflow.json)的 `objective` 填入“说明”、`tasks` 数组填入“任务与连接关系”。点击“创建工作流”→“运行工作流”，自动进入 `/run-replay/<RUN_ID>`；等待状态为“成功”，再点击“下载 Markdown 报告”。浏览器保存的文件名为 `workflow-run-<RUN_ID>.md`，下载路径为 `/api/run-replay/<RUN_ID>/report.md`，报告包含任务目标、三个阶段的输出及最终结果。

下面的命令创建一次真实的三步本地工作流运行，并导出两种格式的报告。请先按上文安装项目，再在仓库根目录复制执行；无需模型服务或密钥：

```sh
set -eu
: "${TMPDIR:?请先设置 TMPDIR，并将临时文件保存在该目录中}"
DEMO_DIR=$(mktemp -d "$TMPDIR/omniagent-run-report.XXXXXX")
RUNS="$DEMO_DIR/runs"
ARTIFACTS="$DEMO_DIR/artifacts"

RUN_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
RUN_ID=$(printf '%s' "$RUN_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

omniagent run-report "$RUN_ID" --format markdown \
  --output "$DEMO_DIR/$RUN_ID.md" --runs "$RUNS" --artifacts "$ARTIFACTS"
omniagent run-report "$RUN_ID" --format html \
  --output "$DEMO_DIR/$RUN_ID.html" --runs "$RUNS" --artifacts "$ARTIFACTS"

printf '报告目录：%s\n' "$DEMO_DIR"
```

导出已有运行时，将 `RUN_ID` 替换为实际运行编号，并使用创建该运行时相同的 `--runs` 和 `--artifacts` 目录。`--format` 支持 `markdown` 和 `html`，默认为 Markdown；不提供 `--output` 时，报告保存在当前目录，文件名为 `omniagent-run-<运行编号>.md` 或 `.html`。网页工作区中的运行请使用详情页下载入口，不要将 `--data-dir` 直接作为 `run-report --runs`。

运行报告包含输入、各步骤的状态与输入输出，以及最终结果；对于已重试的步骤，报告也会列出各次尝试的状态、错误和输出，重试记录还会显示开始与结束时间。分享前请检查是否包含不应公开的信息。可在本仓库运行以下命令，验证报告生成与网页下载接口：

```sh
python3 -m pytest tests/test_run_reports.py -q
```

也可复制以下命令运行端到端冒烟：脚本通过真实工作区入口，在 Chromium 中创建上述示例并点击“运行工作流”，随后从运行详情点击预览及 Markdown、HTML 下载。它会核验下载的 Markdown 中的任务目标、每个阶段的成功状态与实际输出、最终结果，并确认预览与下载一致；无需模型服务或密钥，临时数据和下载文件在结束时自动清理（使用 `$TMPDIR`，未设置时使用系统临时目录）。

```sh
python3 -m pip install -e '.[browser]'
python scripts/smoke_run_report_export.py
```

脚本会复用现有 Chromium，不会自动下载或跳过浏览器验证。可设置 `PLAYWRIGHT_BROWSERS_PATH` 或 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指向现有浏览器。

示例报告：[合成数据 Markdown 示例](examples/run-reports/synthetic-workflow-report.md) · [Markdown](examples/run-reports/launch-brief.md) · [HTML](examples/run-reports/launch-brief.html)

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
