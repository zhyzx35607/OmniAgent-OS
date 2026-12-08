# OmniAgent-OS

OmniAgent-OS 是一个轻量级 Python 智能体运行框架，提供可重复的有向图执行、能力受控的工具调用、持久化事件记录、任务工作区和多模型服务商路由。运行数据保存在本地，外部模型凭据由调用者自行配置。

## 功能

- 通过图运行时执行带状态、随机种子、步数限制和可恢复检查点的工作流。
- 使用 SQLite 事件账本记录运行轨迹，支持 JSONL 镜像、追踪查询、回放和运行比较。
- 在工具沙箱中按能力授权、JSON Schema 校验和超时控制执行工具。
- 通过 `LLMRouter` 接入 OpenAI Responses、OpenAI Chat Completions、Anthropic Messages 和 Gemini，并提供显式离线模拟模式。
- 使用任务工作区处理文件夹或附件，管理澄清问题、审批和文件运行。
- 启动代理任务时附加多个 Markdown、文本或 CSV 文件；运行详情保存所用副本，支持预览和下载。
- 在已完成运行详情中查看已登记的 Markdown、图片和 CSV 成果，预览或下载单个文件，并导出带运行摘要和文件目录的 ZIP 成果包。
- 使用可复用任务表单、配方、评测套件、知识图谱和分布式执行示例扩展工作流。

## 安装

需要 Python 3.12 或更高版本。开发环境安装命令如下：

```sh
python3 -m pip install -e '.[dev]'
```

如需运行仓库中的 Rust 沙箱和追踪图测试，还需安装 Rust 工具链。

## 一键运行

以下命令在本地启动任务工作区，浏览器打开页面后即可提交任务、查看运行结果和下载成果包：

```sh
omniagent folder-tasks web --data-dir .folder_tasks
```

打开 <http://127.0.0.1:8765/folder-tasks>。需要检查产物交付流程时，可运行内置 smoke 示例。它会创建临时工作区、通过本地运行入口生成 Markdown、图片和 CSV，并验证详情页接口与 CLI 的列举、预览、单文件下载和 ZIP 导出：

```sh
python3 scripts/smoke_artifact_packet.py
```

### 使用本地资料启动代理任务

`examples/task_attachments/` 提供了一份原创纸桥活动说明、一份匿名报名 CSV 和对应指令。安装项目后，可以通过重复传入 `--file` 将两份本地资料一起交给代理：

```sh
omniagent file-tasks run \
  --file examples/task_attachments/activity-brief.md \
  --file examples/task_attachments/signups.csv \
  --instruction-file examples/task_attachments/instruction.md \
  --out .task-attachments-demo \
  --execution agent
```

运行前请配置模型服务商凭据。完成后，CLI 会输出 `run_id`；产物保存在 `.task-attachments-demo/`，运行数据和附件快照保存在 `.task-attachments-demo/.runtime/`。启动任务工作区后，打开 `http://127.0.0.1:8765/folder-tasks?run_id=<run_id>` 查看这次运行。详情页将“任务使用的附件”和“运行产物”分开展示：可展开每个附件预览实际送入代理的内容，也可点击“下载本次副本”；产物在独立的“运行产物”区域预览和下载。

要确认运行保留的是原始附件快照，可在启动任务前将两个示例文件复制到临时目录；任务完成后编辑或替换原始示例文件，再从运行详情下载“本次副本”，用 `cmp` 与临时目录中的副本比较。两个文件内容仍一致，说明查看和下载读取的是这次运行保存的附件快照，而不是后来修改的源文件。使用 `--execution local` 可运行不需要模型的 CSV 合并任务，该模式要求至少两个 CSV 文件。

```sh
omniagent folder-tasks web --data-dir .task-attachments-demo/.runtime
```

### CSV 批量任务

批量任务可将 CSV 的每一行作为独立输入提交给已有任务配方。批次入口位于文件任务工作区的批次页面：选择配方、导入 CSV 并预览内容，再把 CSV 列映射到配方字段；确认后逐行启动任务。批次页面会分别显示等待、运行、完成和失败状态，并可打开对应任务详情。停止批次派发会跳过尚未启动的行，已启动任务继续保留自己的运行结果。

本地示例配方和三行 CSV 位于 [`examples/batch_jobs/`](examples/batch_jobs/)。先导入配方，再预览 CSV 的 `text` 列到 `document` 字段的映射；确认无误后启动批次：

```sh
python3 -m omniagent.cli recipe import examples/batch_jobs/local-text.json --store .folder_tasks/task-recipes
python3 -m omniagent.cli batch preview \
  --recipe local-text --csv examples/batch_jobs/rows.csv \
  --map document=text --id-column id --data-dir .folder_tasks
python3 -m omniagent.cli batch run \
  --recipe local-text --csv examples/batch_jobs/rows.csv \
  --map document=text --id-column id --data-dir .folder_tasks --provider local-text
```

这个文本处理配方由本地执行器运行，不需要模型 API 密钥。示例第三行带有 `[[业务失败]]` 标记，会让该行真实执行失败；其他行仍会完成并可分别打开结果。批次入口也支持导出包含原始行标识、状态和任务链接的 CSV。

运行批次功能的完整冒烟验证会导入这三行 CSV、确认字段映射、启动每行任务、打开结果，并检查单行失败后的其他结果和状态 CSV 导出：

```sh
python3 scripts/smoke_batch_jobs.py
```

## CSV 表格运行

表格运行页可将 CSV 每一行映射到已有工作流。先预览列内容，勾选少量行通过真实运行引擎试跑，再提交整张表。每行都会保存实际运行编号和详情链接，工作流输出可按字段选择后导出为 CSV。失败或停止的行可以修改输入并创建新运行，之前的尝试仍保留在行历史中。

仓库提供无需模型密钥的本地文本整理工作流，以及五行示例数据。导入工作流并启动本地界面：

```sh
python3 -m omniagent.cli recipe import examples/batch_jobs/local-text.json \
  --store .table-runs/task-recipes
omniagent table-runs web --data-dir .table-runs
```

打开 <http://127.0.0.1:8765/table-runs>，上传 `examples/table_runs/records.csv`，将 `text` 映射到“待整理文本”，并选择 `id` 作为行标识。选择本地文本处理服务商后，可先勾选一行试跑，再提交整批记录；此方式不需要模型密钥。需要使用其他服务商时，选择环境变量中配置的模型。示例中 `样例-003` 带有故意设置的失败标记，删除该标记后重试即可查看新的运行和仍可打开的旧运行。选择“工作流输出”后下载结果表，其中保留五行标识、最新实际运行编号、详情链接和对应文本结果。

实跑冒烟脚本通过 HTTP 启动此界面，导入五行 CSV，完成列映射和真实单行试跑，再执行整批、打开逐行运行详情、修正失败行并核对结果下载：

```sh
python3 scripts/smoke_table_runs.py
```

本地实跑记录见 [`examples/table_runs/实跑记录.md`](examples/table_runs/实跑记录.md)。

## 命令行

```sh
# 运行任务并保存追踪与产物
omniagent run "总结这份故障报告" --trace trace.sqlite --artifacts artifacts

# 启动文件任务工作区，查看并回答待澄清问题
omniagent folder-tasks web --data-dir .folder_tasks
omniagent folder-tasks questions --data-dir .folder_tasks
omniagent folder-tasks answer QUESTION_ID "中文" --data-dir .folder_tasks

# 查看某次文件任务登记的成果
omniagent folder-tasks artifacts list RUN_ID --data-dir .folder_tasks
omniagent folder-tasks artifacts preview RUN_ID ARTIFACT_ID --data-dir .folder_tasks
omniagent folder-tasks artifacts download RUN_ID ARTIFACT_ID summary.md --data-dir .folder_tasks

# 只选择要交付的文件，填写包名和中文说明后导出 ZIP
omniagent delivery list RUN_ID --data-dir .folder_tasks
omniagent delivery export RUN_ID ./项目交付.zip \
  --artifact-id ARTIFACT_ID --artifact-id ANOTHER_ARTIFACT_ID \
  --package-name "项目阶段成果" --note "请查收本阶段报告和图表。" \
  --data-dir .folder_tasks

# 检索追踪、运行评测和运行分布式执行示例
omniagent trace --store trace.sqlite
omniagent eval run --suite examples/suite.json --format markdown
omniagent distributed demo --store distributed.sqlite
```

运行默认使用环境变量配置的模型服务商。OpenAI 默认需要设置 `OPENAI_API_KEY`，也可通过 `OMNIAGENT_PROVIDER`、`OMNIAGENT_MODEL` 和对应服务商凭据选择其他支持的服务商。兼容 OpenAI 的自定义服务地址可使用 `OPENAI_BASE_URL`。将 `--offline` 传给支持该选项的命令，可显式使用确定性的本地模拟服务。

## 选择成果并下载交付包

完成一次本地文件任务或代理运行后，运行详情只展示这次运行登记并且实际存在的产出。打开任务工作区中的运行详情，预览文本或图片，勾选准备交付的报告、代码或图片，修改交付包名称并编辑中文说明，然后选择“下载交付包”。ZIP 仅包含勾选的成果、`交付说明.md` 和 `文件清单.md`；成果按运行登记的相对路径保留目录结构，不会收集整个工作区。

可以不配置模型密钥，用仓库自带的本地 CSV 工作流生成文本、图片和表格，完整验证网页与 CLI 的选择结果：

```sh
python3 scripts/smoke_artifact_packet.py
```

该示例通过文件任务运行入口提交 CSV，等待任务生成 `summary.md`、`chart.svg` 和 `combined.csv`；网页导出会取消其中一个文件，CLI 则从同一运行导出指定成果。脚本解压两份 ZIP 并核对所选内容、中文说明和目录结构。

对已有运行，可先查看成果编号，再显式重复指定要交付的编号。也可以从 UTF-8 文件读取较长说明：

```sh
omniagent delivery list RUN_ID --data-dir .folder_tasks
omniagent delivery export RUN_ID ./项目交付.zip \
  --artifact-id ARTIFACT_ID --artifact-id ANOTHER_ARTIFACT_ID \
  --package-name "项目阶段成果" --note-file ./交付说明.txt \
  --data-dir .folder_tasks
```

网页和 CLI 都使用同一已登记成果清单与 ZIP 打包逻辑；未指定的成果不会进入交付包。

## 可复用任务与成果

完成一次任务后，可以把请求中的可变内容保存为命名字段，预览新请求，再提交后续运行：

```sh
omniagent run "总结这份文档：待摘要的文档" --trace trace.sqlite --offline
omniagent task-app create "文档摘要" --run-id RUN_ID --trace trace.sqlite \
  --field document="待摘要的文档" --label document="文档内容"
omniagent task-app preview APP_ID --input document="新的文档内容"
omniagent task-app run APP_ID --input document="新的文档内容" --artifacts artifacts --approve
omniagent task-app history APP_ID
omniagent task-app open APP_ID --run-id RUN_ID --artifacts artifacts
```

示例中的 `RUN_ID` 和 `APP_ID` 分别替换为上一步输出的运行编号和表单编号。可复用表单运行需要显式传入 `--approve`。在任务工作区中选择一次成功运行，也可保存其任务说明为可复用配方。任务表单和配方只保存可移植定义，不包含凭据或会话历史。运行详情中的成果列表来自已登记且实际存在的文件，执行日志不会作为交付成果展示。单文件下载保留成果的相对路径名称；按需交付 ZIP 只包含用户勾选的成果和中文说明文件。

### 定时工作流

已保存的任务模板可以保存输入并按一次、每天或每周自动运行。启动文件任务工作区后，打开 <http://127.0.0.1:8765/workflow-schedules>，选择工作流并填写内容、运行时间和 IANA 时区。计划列表会显示接下来三次运行时间、启停状态、错过的运行以及历次成果下载链接。服务重启时会保留未来计划，已错过的计划会注明并跳过。

仓库提供无需模型密钥的“每日文件汇总”示例。先导入工作流，再创建一个每日计划：

```sh
python3 -m omniagent.cli recipe import examples/workflow_schedules/daily-file-summary.json \
  --store .folder_tasks/task-recipes
omniagent workflow-schedules create daily-file-summary \
  --frequency daily \
  --at "$(python3 -c 'from datetime import datetime, timedelta; from zoneinfo import ZoneInfo; print((datetime.now(ZoneInfo("Asia/Shanghai")) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M"))')" \
  --file document=examples/workflow_schedules/daily-notes.txt \
  --provider local-text --data-dir .folder_tasks
```

将 `--at` 替换为所选时区中的未来日期和时间。`local-text` 会在本机整理文本，不需要模型服务凭据。可通过 `omniagent workflow-schedules list` 查看三次计划，通过 `show` 查看单项记录，并使用 `update`、`pause`、`resume` 和 `delete` 修改计划。定时运行会生成普通任务运行记录和产物，可沿用工作区中的已有成果查看和下载入口。

### 定时工作流

已保存的任务模板可以保存输入并按一次、每天或每周自动运行。启动文件任务工作区后，打开 <http://127.0.0.1:8765/workflow-schedules>，选择工作流并填写内容、运行时间和 IANA 时区。计划列表会显示接下来三次运行时间、启停状态、错过的运行以及历次成果下载链接。服务重启时会保留未来计划，已错过的计划会注明并跳过。

仓库提供无需模型密钥的“每日文件汇总”示例。先导入工作流，再创建一个每日计划：

```sh
python3 -m omniagent.cli recipe import examples/workflow_schedules/daily-file-summary.json \
  --store .folder_tasks/task-recipes
omniagent workflow-schedules create daily-file-summary \
  --frequency daily \
  --at "$(python3 -c 'from datetime import datetime, timedelta; from zoneinfo import ZoneInfo; print((datetime.now(ZoneInfo("Asia/Shanghai")) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M"))')" \
  --file document=examples/workflow_schedules/daily-notes.txt \
  --provider local-text --data-dir .folder_tasks
```

将 `--at` 替换为所选时区中的未来日期和时间。`local-text` 会在本机整理文本，不需要模型服务凭据。可通过 `omniagent workflow-schedules list` 查看三次计划，通过 `show` 查看单项记录，并使用 `update`、`pause`、`resume` 和 `delete` 修改计划。定时运行会生成普通任务运行记录和产物，可沿用工作区中的已有成果查看和下载入口。

## Python 示例

```python
from omniagent import GraphRuntime, Node


def add(state, rng):
    state["count"] = state.get("count", 0) + 1
    return state


runtime = GraphRuntime([Node("add", add)], "add")
result = runtime.run(max_steps=1)
print(result)
```

`EventLedger` 将结构化事件写入 SQLite，可选同步到 JSONL。`ToolSandbox` 在运行工具前检查能力授权和 JSON Schema，并限制运行时长。`LLMRouter` 提供服务商重试和熔断。任务运行、追踪、回放、审批收件箱、评测、知识检索、任务租约和运行恢复等命令均通过 `omniagent --help` 查看。

## 开发检查

```sh
ruff check .
pytest -q
```
