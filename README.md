# OmniAgent-OS

OmniAgent-OS 是一个轻量级 Python 智能体运行框架。它通过可重复的工作流运行时、受能力约束的工具调用和本地运行记录，帮助开发者创建可检查、可恢复的任务。浏览器工作区可启动工作流、查看运行进度并预览或下载成果；运行数据保存在本地，模型凭据由使用者自行配置。

## 功能亮点

- 将已保存的工作流配置为中文启动表单。作者可为既有输入变量设置中文名称、说明、默认值和必填规则，提供文本、多行文本、数字或选项字段；使用者填写后即可启动真实工作流。
- 在同一个本地工作区启动工作流、处理文件和附件、回答澄清问题、查看运行详情及成果。
- 为每次运行保存输入附件快照和实际运行标识，支持查看、预览和下载登记的成果。
- 将 CSV 行映射到工作流，逐行运行并保留每行对应的真实运行详情。
- 使用 SQLite 保存事件记录，支持追踪查询、运行比较、回放、审批和检查点恢复。
- 通过能力授权、JSON Schema 校验和超时控制限制工具调用；通过 `LLMRouter` 接入 OpenAI、Anthropic 和 Gemini，也可显式使用本地执行器处理无需模型的任务。

## 安装

需要 Python 3.12 或更高版本。安装项目及开发工具：

```sh
python3 -m pip install -e '.[dev]'
```

如需运行 Rust 沙箱和追踪图相关检查，还需安装 Rust 工具链。

## 启动工作区

在项目目录启动本地工作区：

```sh
omniagent folder-tasks web --data-dir .folder_tasks
```

浏览器打开 <http://127.0.0.1:8765/folder-tasks>。工作区还提供批量任务、表格运行、定时工作流和运行比较页面。默认只监听本机回环地址，不提供匿名公网执行入口。

## 配置工作流启动表单

仓库提供无需模型密钥的本地文件摘要工作流。先将示例导入当前工作区，再启动界面：

```sh
python3 -m omniagent.cli recipe import examples/workflow_forms/file-summary.json \
  --store .folder_tasks/task-recipes
OMNIAGENT_PROVIDER=local-text omniagent folder-tasks web --data-dir .folder_tasks
```

在文件任务工作区找到“本地文件摘要”工作流并打开详情，配置启动表单。为已有输入变量选择字段类型，填写中文名称、说明、默认值和必填规则；选项字段还需为每个选项设置提交值。保存后可重新打开配置确认设置已保留。配置完成后，打开工作流的表单链接，例如：

```text
http://127.0.0.1:8765/workflow-forms/file-summary
```

表单会展示说明、默认值和必填提示。提交摘要内容后，工作流使用本地文本执行器运行，无需配置模型 API 密钥；成功时页面显示真实运行编号，并跳转到现有运行详情查看进度和摘要成果。这里的“本地文本执行器”只适用于仓库示例工作流；其他工作流按其配置的运行服务执行。

可以运行浏览器冒烟脚本，验证配置保存和重新打开、必填校验、默认值、选项值映射，以及两组不同输入产生的两条真实运行和对应摘要：

```sh
python3 -m pip install -e '.[dev,browser]'
python3 -m playwright install chromium
python3 scripts/smoke_workflow_forms.py
```

表单只收集并校验已有工作流输入，不定义新的执行引擎。工作流详情、表单和运行详情均通过当前工作区提供；访问权限沿用现有应用入口。

## 处理本地文件

`examples/task_attachments/` 提供活动说明、报名 CSV 和任务指令。可以把多个文件作为附件交给代理处理：

```sh
omniagent file-tasks run \
  --file examples/task_attachments/activity-brief.md \
  --file examples/task_attachments/signups.csv \
  --instruction-file examples/task_attachments/instruction.md \
  --out .task-attachments-demo \
  --execution agent
```

代理执行需要先配置所选模型服务商的凭据。命令会输出 `run_id`，运行数据和附件快照保存在 `.task-attachments-demo/.runtime/`。启动工作区后，可打开 `http://127.0.0.1:8765/folder-tasks?run_id=<运行编号>` 查看运行详情。详情页分别展示运行使用的附件快照和登记成果，可预览或下载。

使用 `--execution local` 可运行无需模型的 CSV 合并任务，此模式要求至少两个 CSV 文件。也可通过仓库自带的本地任务脚本验证文件任务和产物交付：

```sh
python3 scripts/smoke_artifact_packet.py
```

该脚本用本地 CSV 工作流生成文本、图片和表格，检查成果选择、网页与 CLI 的 ZIP 交付，以及中文说明和文件清单。

## CSV 批量运行

批量任务和表格运行都能把 CSV 列映射到已保存工作流的输入变量。批量任务按工作流配方运行每行；表格运行支持预览、少量试跑、整表提交、失败行重试和结果 CSV 导出。每行会保留真实运行编号和运行详情链接。

批量任务示例位于 [`examples/batch_jobs/`](examples/batch_jobs/)，使用本地执行器，无需模型密钥：

```sh
python3 -m omniagent.cli recipe import examples/batch_jobs/local-text.json \
  --store .folder_tasks/task-recipes
python3 -m omniagent.cli batch preview \
  --recipe local-text --csv examples/batch_jobs/rows.csv \
  --map document=text --id-column id --data-dir .folder_tasks
python3 -m omniagent.cli batch run \
  --recipe local-text --csv examples/batch_jobs/rows.csv \
  --map document=text --id-column id --data-dir .folder_tasks --provider local-text
```

也可启动表格运行页面：

```sh
omniagent table-runs web --data-dir .folder_tasks
```

打开 <http://127.0.0.1:8765/table-runs>，上传 `examples/table_runs/records.csv`，把 `text` 映射到“待整理文本”，并选择 `id` 作为行标识。选择本地文本处理服务后可先试跑一行，再提交整表。运行冒烟验证：

```sh
python3 scripts/smoke_batch_jobs.py
python3 scripts/smoke_table_runs.py
```

## 运行成果与 CLI

运行详情只列出已登记且实际存在的产物。可在网页预览文本或图片，下载单个文件，或勾选需要交付的成果并导出 ZIP。ZIP 保留成果相对路径，并包含中文交付说明和文件清单。

常用命令：

```sh
# 启动工作区，并列出或回答待澄清问题
omniagent folder-tasks web --data-dir .folder_tasks
omniagent folder-tasks questions --data-dir .folder_tasks
omniagent folder-tasks answer QUESTION_ID "中文答复" --data-dir .folder_tasks

# 列出、预览或下载某次运行登记的成果
omniagent folder-tasks artifacts list RUN_ID --data-dir .folder_tasks
omniagent folder-tasks artifacts preview RUN_ID ARTIFACT_ID --data-dir .folder_tasks
omniagent folder-tasks artifacts download RUN_ID ARTIFACT_ID summary.md --data-dir .folder_tasks

# 仅将选中的成果打包，并填写简体中文说明
omniagent delivery list RUN_ID --data-dir .folder_tasks
omniagent delivery export RUN_ID ./项目交付.zip \
  --artifact-id ARTIFACT_ID --package-name "项目阶段成果" \
  --note "请查收本阶段报告。" --data-dir .folder_tasks

# 查询追踪，运行评测或分布式执行演示
omniagent trace --store trace.sqlite
omniagent eval run --suite examples/suite.json --format markdown
omniagent distributed demo --store distributed.sqlite
```

默认运行会根据环境变量选择模型服务商。OpenAI 默认使用 `OPENAI_API_KEY`；也可通过 `OMNIAGENT_PROVIDER`、`OMNIAGENT_MODEL` 和所选服务商凭据配置模型。兼容 OpenAI 的服务地址可通过 `OPENAI_BASE_URL` 设置。支持离线模式的命令可使用 `--offline` 显式运行确定性的本地模拟服务。

## 定时工作流

工作流可以按指定日期、每天或每周自动运行。启动工作区后，打开 <http://127.0.0.1:8765/workflow-schedules>，选择工作流、填写输入，并设置运行时间和时区。计划会显示后续运行时间、状态和历次运行成果。

仓库包含无需模型密钥的每日文件摘要示例。导入后，可在页面创建计划：

```sh
python3 -m omniagent.cli recipe import examples/workflow_schedules/daily-file-summary.json \
  --store .folder_tasks/task-recipes
```

计划会生成普通工作流运行记录，可从现有运行详情查看进度和成果。CLI 也提供 `omniagent workflow-schedules` 下的创建、列表、查看、暂停、恢复和删除命令。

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

`EventLedger` 将结构化事件写入 SQLite，可选同步到 JSONL。`ToolSandbox` 会检查能力授权和 JSON Schema，并限制工具运行时长。CLI 命令帮助可通过 `omniagent --help` 查看。

## 开发检查

```sh
ruff check .
pytest -q
```
