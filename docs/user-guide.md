# OmniAgent-OS

本指南保留了原 README 的完整使用说明。除另有说明外，命令示例均假设在仓库根目录运行；文中的仓库示例链接相对于本指南所在目录。

## 项目简介

OmniAgent-OS 是一个轻量级 Python 智能体运行框架。它通过可重复的工作流运行时、受能力约束的工具调用和本地运行记录，帮助开发者创建可检查、可恢复的任务。浏览器工作区可启动工作流、查看运行进度并预览或下载成果；运行数据保存在本地，模型凭据由使用者自行配置。

## 功能亮点

- 将已保存的工作流配置为中文启动表单。作者可为既有输入变量设置中文名称、说明、默认值和必填规则，提供文本、多行文本、数字或选项字段；使用者填写后即可启动真实工作流。
- 在同一个本地工作区启动工作流、处理文件和附件、回答澄清问题、查看运行详情及成果。
- 从成功运行详情保存为新工作流，将实际执行的步骤、参数和连接关系带入现有工作流编辑器；可确认工作流名称、说明及后续运行时需要修改的输入。
- 将已调试的工作流保存为模板，记录说明、标签和默认输入；在模板库查看步骤数并创建可编辑副本，也可导入或导出单文件 JSON 模板。
- 在运行详情中按步骤查看已生成的文件和“未生成”状态，支持 CSV 与图片预览、单文件下载。独立的运行成果页面可按步骤和类型筛选、批量预览及打包交付。
- 工作流运行期间，在运行详情实时查看当前步骤、已完成步骤及逐步产生的输出；运行结束后仍可查看完整结果。
- 在运行详情页或 CLI 查看代理任务状态与进度，暂停后检查并继续，或取消任务。运行详情和已有成果仍可查看。
- 将 CSV 行映射到工作流，逐行运行并保留每行对应的真实运行详情。
- 为已保存的工作流设置每日或每周定时运行，可暂停、恢复或立即运行，并从运行记录查看每次执行结果。
- 为已保存的工作流生成专属触发链接。外部工具提交运行参数后会启动一次真实工作流运行，工作区保留触发记录并可打开对应运行详情。
- 从工作流运行详情复制本次输入并再次运行；可先修改参数，再查看新运行状态和结果。运行历史会关联原运行与新运行，展示参数差异并提供双方详情入口。
- 在运行记录中选择两次已结束的运行，并排比较输入、状态、耗时、已保存的结果正文和同路径产物；可从比较结果打开对应运行详情或产物。
- 使用 SQLite 保存事件记录，支持追踪查询、运行比较、回放、审批和检查点恢复。
- 通过能力授权、JSON Schema 校验和超时控制限制工具调用；通过 `LLMRouter` 接入 OpenAI、Anthropic 和 Gemini，也可显式使用本地执行器处理无需模型的任务。

## 快速开始

在 Python 3.12 或更高版本环境中，从项目根目录运行以下命令。它通过 `src` 加载源码并使用离线模拟服务，无需先安装项目或配置模型凭据：

```sh
PYTHONPATH=src python3 -B -m omniagent.cli run '本地冷启动验证' --offline
```

运行成功时，JSON 输出包含 `status` 值 `completed` 和 `provider` 值 `mock`。本地模拟响应为：

```json
{"response": "本地冷启动验证", "seed": 0}
```

## 安装

需要 Python 3.12 或更高版本。安装项目及开发工具：

```sh
python3 -m pip install -e '.[dev]'
```

如需运行 Rust 沙箱和追踪图相关检查，还需安装 Rust 工具链。

## 一键启动工作区

在项目目录启动本地工作区：

```sh
omniagent folder-tasks web --data-dir .folder_tasks
```

浏览器打开 <http://127.0.0.1:8765/folder-tasks>。工作区还提供批量任务、表格运行、定时工作流和运行比较页面；从运行记录选择两次已完成的运行即可并排查看差异。默认只监听本机回环地址，不提供匿名公网执行入口。

### 实时查看工作流进度

工作流运行时无需等待执行结束。在导航栏打开“工作流”，选择已保存的工作流并启动运行，页面会立即进入本次运行详情。详情页“步骤进度与输出”区域会随真实执行状态更新，显示当前运行中的步骤、已完成步骤、失败步骤以及逐步产生的输出。运行完成后，仍可从同一详情页查看完整结果和运行产物；也可复制详情页地址或从运行记录重新打开，地址格式为 `http://127.0.0.1:8765/run-replay/RUN_ID`，其中 `RUN_ID` 为运行编号。

### 导出运行分享报告

工作流运行详情页提供 Markdown 和 HTML 报告下载入口。报告包含本次运行的输入、最终结果，以及按步骤排列的状态、耗时和输入输出；失败时也会显示可用的失败说明。HTML 报告适合直接在浏览器打开，Markdown 报告适合放入代码仓库、知识库或归档目录。

命令行 `omniagent run-report` 可导出 `omniagent run-replay` 保存的运行记录。网页工作区中的运行可直接从详情页下载；两类运行记录使用不同的数据目录。完整 CLI 示例和参数说明见[运行报告导出指南](run-report-export.md)。

示例报告：[Markdown](../examples/run-reports/launch-brief.md) · [HTML](../examples/run-reports/launch-brief.html)

## 从成功的文件任务运行保存 CLI 配方

`recipe save-from-run` 可把成功的文件任务运行转换为可重复使用的 CLI 配方。命令需要原运行编号和成功文档编号；运行数据默认从 `.folder_tasks` 读取，可用 `--data-dir` 指定其他目录。配方定义保存在 `--store` 指定的目录中。

配方默认保留原指令。使用 `--variable NAME=文本片段` 可将指令中选定的准确文本替换为每次运行时填写的字段；使用 `--attachment NAME=标签` 可在指令末尾追加每次运行时提供的文本附件字段。两项都可重复指定。原文件内容和路径不会复制到配方定义，保存操作也不会创建配方运行历史；之后执行 `recipe run` 才会提交新的独立运行。

例如，把成功运行中“finance”这段指令文本改为可填写的受众字段，并添加报告附件字段：

```sh
STORE=.folder_tasks/task-recipes
python3 -m omniagent.cli recipe save-from-run RUN_ID DOCUMENT_ID \
  --name "Report summary" \
  --description "Summarize reports for a selected audience." \
  --variable audience=finance \
  --attachment document="Source document" \
  --data-dir .folder_tasks --store "$STORE"

python3 -m omniagent.cli recipe preview RECIPE_ID \
  --input audience=engineering --store "$STORE"
python3 -m omniagent.cli recipe run RECIPE_ID \
  --input audience=engineering --file document=report.txt \
  --offline --approve --store "$STORE"
```

将 `RUN_ID`、`DOCUMENT_ID` 和 `RECIPE_ID` 替换为对应编号。只有成功的文件任务文档可用于创建配方；保存配方不会改写源运行。省略 `--offline` 时，运行会按当前环境配置调用模型服务。

## 配置工作流启动表单

仓库提供无需模型密钥的本地文件摘要工作流。先将示例导入当前工作区，再启动界面：

```sh
python3 -m omniagent.cli recipe import examples/workflow_forms/file-summary.json \
  --store .folder_tasks/task-recipes
OMNIAGENT_PROVIDER=local-text omniagent folder-tasks web --data-dir .folder_tasks
```

在文件任务工作区的工作流列表选中“本地文件摘要”后，打开编辑区并点击“配置填写表单”；也可从填写页点击“配置表单”。为已有输入变量设置中文名称、说明、字段类型、默认值和必填规则，支持单行文本、多行文本、数字和选项。选项字段可分别设置展示名称与提交值。表单定义保存在当前工作区，保存后可重新打开配置确认设置已保留。配置完成后，打开工作流的表单链接，例如：

```text
http://127.0.0.1:8765/workflow-forms/file-summary
```

表单会展示说明、默认值和必填提示。提交摘要内容后，工作流使用本地文本执行器运行，无需配置模型 API 密钥；成功时页面显示真实运行编号，并跳转到现有运行详情查看进度和摘要成果。这里的“本地文本执行器”只适用于仓库示例工作流；其他工作流按其配置的运行服务执行。

### 保存和复用工作流输入预设

打开工作流表单（例如 <http://127.0.0.1:8765/workflow-forms/file-summary>）后，先填写一组常用输入，再在“输入预设”区域为它命名并保存。之后可直接选择已保存的预设填入表单，按本次任务修改个别字段后提交运行。预设支持新建、编辑、复制和删除；复制适合从一组常用输入派生另一组配置。预设只为表单填充输入，不改变工作流或执行方式。

以“本地文件摘要”为例，可以保存一份常用摘要要求作为预设；下次打开同一表单，选择这份预设，替换本次要整理的文本，再提交。运行仍通过该工作流的真实运行引擎启动，运行详情和运行列表记录的是提交时实际使用的输入，包括选择预设后所做的修改。输入预设按工作流保存在当前工作区的 `workflow-input-presets/` 目录中，重启工作区后仍可使用。

### 从历史运行再次执行工作流

打开一次工作流运行的详情页，例如 `http://127.0.0.1:8765/folder-tasks?run_id=RUN_ID`，点击“再次运行”。表单会标出原运行记录，并将该次运行实际使用的输入复制到当前表单；修改需要调整的字段后即可提交，启动同一个工作流的新运行。提交前可检查当前输入，提交后可查看新运行状态和结果。新记录有自己的运行编号，原运行及其输入保持不变；运行历史会关联这两次运行，显示输入参数差异，并提供打开原运行和新运行详情的入口。

例如，按上文导入并打开“本地文件摘要”工作流，先提交一份文本。完成后从该次运行详情点“再次运行”，将“要点数量”从 `3` 改为 `5`，再提交。也可以直接打开预填表单：

```text
http://127.0.0.1:8765/workflow-forms/file-summary?source_run_id=RUN_ID
```

将 `RUN_ID` 替换为历史运行编号。表单会显示原运行记录并保留其全部输入值，可按需修改后启动新运行；也可从新运行记录返回原运行，检查两次运行的参数差异及各自结果。

可以运行浏览器冒烟脚本，验证配置保存和重新打开、必填校验、默认值、选项值映射，以及两组不同输入产生的两条真实运行和对应摘要：

```sh
python3 -m pip install -e '.[dev,browser]'
python3 -m playwright install chromium
python3 scripts/smoke_workflow_forms.py
```

安装 Chromium 后，也可运行精简冒烟脚本，从运行详情打开“再次运行”，核对原输入已填入、修改一个字段后启动真实新运行，并验证原运行与新运行都能重新打开：

```sh
python3 scripts/smoke_run_rerun.py
```

表单只收集并校验已有工作流输入，不定义新的执行引擎。工作流详情、表单和运行详情均通过当前工作区提供；访问权限沿用现有应用入口。

### 在工作流中等待人工确认

需要人工检查关键结果时，在工作流列表打开工作流编辑器，选择“添加人工确认步骤”，填写确认提示并保存。确认步骤会以 `payload.type` 为 `approval` 的任务保存在“任务与连接关系”数组中，提示文字写在 `payload.prompt`，且不能为空。把需要审核的步骤设为确认步骤的依赖，再让后续步骤依赖确认步骤。下面的任务数组可以直接用于“任务与连接关系”：

```json
[
  {
    "id": "draft",
    "payload": {"operation": "copy", "input": "待审核的报告内容"}
  },
  {
    "id": "review",
    "depends_on": ["draft"],
    "payload": {
      "type": "approval",
      "prompt": "请检查报告内容及引用来源，确认后继续发布。"
    }
  },
  {
    "id": "publish",
    "depends_on": ["review"],
    "payload": {"operation": "append", "suffix": " [已发布]"}
  }
]
```

运行到确认步骤后，运行详情会显示确认提示和待确认结果，后续步骤保持未执行。审核者可填写意见并选择“记录意见”，也可在选择“确认继续”或“拒绝并结束”时附上意见。确认通过后，工作流从暂停位置恢复并执行依赖该确认步骤的后续任务；拒绝后本次运行结束。确认决定和意见会保留在运行详情的意见记录中。

### 在工作流中等待用户补充内容

人工输入步骤适合需要用户查看草稿、补充修改并提交正文后再继续的流程。步骤包含提示说明和一个多行文本框，可将上一步的文本输出作为默认内容。用户提交后，依赖该步骤的后续任务会收到提交正文。待填写运行保存在工作区中，刷新页面或重启应用后，仍可从“运行记录”或原运行详情继续处理。

下面的三步工作流无需模型服务。第一步生成初稿，第二步显示初稿并等待用户提交，第三步将提交正文写入 `最终稿.md`。在仓库根目录启动工作区：

```sh
omniagent folder-tasks web --data-dir .folder_tasks
```

浏览器打开 <http://127.0.0.1:8765/run-workflows>，点击“新建工作流”，填写工作流名称和说明。打开 [`examples/human_input/local-human-input-template.json`](../examples/human_input/local-human-input-template.json)，将 `workflow.tasks` 数组复制到编辑器的“任务与连接关系”文本框，然后点击“创建工作流”。编辑器会显示 `draft`、`human_input` 和 `final_file` 三个步骤，并为 `human_input` 启用“将上一步输出作为文本框默认内容”。点击“运行工作流”启动示例。

运行详情进入“等待填写”时，最终文件尚未生成。修改多行文本框中的初稿，点击“提交并继续”。工作流会继续执行并生成 `最终稿.md`。也可在运行详情页刷新，或重启工作区后，从“运行记录”中点击这条运行的“填写并继续”重新打开待填写页面。完成后，运行详情会展示用户提交内容和最终文件内容。

可运行精简端到端冒烟脚本，验证真实工作区 API 创建并执行同一示例、等待期间不生成文件、应用重启后仍可找到待填写运行，以及提交后最终文件使用修改正文：

```sh
python3 scripts/smoke_human_input.py
```

脚本使用临时数据目录和本地文本步骤，不调用模型服务。通过时会输出 `通过：应用创建并运行 <运行编号>，重启后提交正文并生成最终稿.md。`。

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

该脚本使用本地文本整理器和 CSV 工作流生成文本、图片和表格，检查成果选择、HTTP 与 CLI 的 ZIP 交付，以及中文说明和文件清单。完整网页操作和浏览器验证流程见下方“产物查看、筛选与下载”。

## 文件收件箱

文件收件箱可监听指定本地目录，将新文件映射到已保存工作流的输入字段，并为每个文件创建一条真实运行。监听范围仅为所选目录本身，不包含子目录；可选择文件扩展名，并将输入映射到文件内容、文件名或完整路径。文件写入稳定后才会提交。收件箱页面显示处理状态，提供运行详情和成果入口，也可重试失败项或明确选择已处理文件再次运行。处理记录保存在工作区中，重启后不会自动重复提交。

先在仓库根目录安装项目，导入无需模型密钥的文本整理工作流并启动本地工作区：

```sh
python3 -m pip install -e '.[dev]'
python3 -m omniagent.cli recipe import examples/folder_inbox/local-text-summary.json \
  --store .folder_tasks/task-recipes
OMNIAGENT_PROVIDER=local-text omniagent folder-tasks web --data-dir .folder_tasks
```

在浏览器打开 <http://127.0.0.1:8765/>，进入“文件收件箱”，选择 `examples/folder_inbox/documents` 和 `.txt`、`.md` 扩展名，把文件内容映射到“待整理文本”，然后开启收件箱。也可将工作流输入映射到文件名或完整路径。开启时可选择处理目录中已有的文件；之后也可点击“处理目录内已有文件”。新文件写入稳定后，应用会创建普通工作流运行，页面会显示处理状态，并提供运行详情和成果入口。停止收件箱后，新放入的文件不会提交。

工作流定义和两份原创输入示例位于 [`examples/folder_inbox/`](../examples/folder_inbox/)。更多说明见其中的 README。

## CSV 批量运行

CSV 批量运行直接调用已保存工作流的运行服务，按行顺序执行。每一行都保留独立运行编号和真实运行详情链接；单行失败会显示在对应记录中，后续行仍会继续。批次完成后可下载结果 CSV，其中包含原始输入列、行标识、运行编号、运行链接、状态和工作流结果。

启动本地工作区：

```sh
omniagent folder-tasks web --data-dir .folder_tasks
```

在浏览器打开 <http://127.0.0.1:8765/workflow-templates>，选择模板库中自动提供的“CSV 本地文本整理”模板并点击“创建工作流副本”。如果模板未显示，也可通过“导入模板”导入 [`examples/batch_workflow_runs/local-text-template.json`](../examples/batch_workflow_runs/local-text-template.json)。这个示例由本地工作流操作组成，无需模型密钥或外部账号。新工作流会在启动页打开；点击“从 CSV 批量运行”进入批量运行页面，上传 [`examples/batch_workflow_runs/records.csv`](../examples/batch_workflow_runs/records.csv)，把 CSV 列 `text` 映射到工作流参数“待整理文本”，并选择 `id` 作为行标识。确认 CSV 预览后启动批次。

批次详情会显示每一行的待运行、运行中、完成或失败状态。点击行内运行链接可查看该行的实际工作流运行详情。所有行处理完成后，点击“下载结果 CSV”即可取得包含输入、运行状态、运行详情链接、失败说明和工作流输出的逐行汇总表。API 验收测试会在临时工作区启动真实应用，通过 HTTP 提交成功和失败记录，并检查运行详情链接及导出的输出和失败说明：

```sh
python3 -m pytest tests/test_table_runs_acceptance.py -q
```

## 产物查看、筛选与下载

工作流运行后，打开 `http://127.0.0.1:8765/folder-tasks?run_id=<运行编号>` 查看详情。详情按工作流步骤列出声明的输出文件，已生成的文件可直接预览或单独下载。尚未生成的文件显示“未生成”。CSV 显示表格预览，图片显示图像预览。运行记录中的输入附件快照与工作流输出分开展示。

下面的可复制示例会启动正式工作区 CLI，在临时工作区提交仓库自带的两份 CSV 到本地合并任务，真实生成 `combined.csv`、`chart.png` 和其他输出，再打开运行详情验证每个输出的预览和单文件下载。脚本使用本地执行器，不需要模型 API 密钥。浏览器验证需要安装 Chromium。

```sh
python3 -m venv "${TMPDIR:-/tmp}/omniagent-artifact-gallery"
"${TMPDIR:-/tmp}/omniagent-artifact-gallery/bin/python" -m pip install -e '.[dev,browser]'
mkdir -p .tmp/playwright-browsers
PLAYWRIGHT_BROWSERS_PATH=.tmp/playwright-browsers "${TMPDIR:-/tmp}/omniagent-artifact-gallery/bin/python" -m playwright install chromium
PLAYWRIGHT_BROWSERS_PATH=.tmp/playwright-browsers "${TMPDIR:-/tmp}/omniagent-artifact-gallery/bin/python" scripts/smoke_run_output_gallery.py
```

脚本输出实际运行编号，使用该编号可在同一工作区打开运行详情。运行详情的交互验证会检查步骤归属、CSV/图片预览以及每个文件下载内容；成果汇总页还会验证筛选和 ZIP 下载。

运行成果也可从简体中文 CLI 帮助查询。`list` 获取成果编号，`preview` 在终端显示 UTF-8 文本或 CSV，`download` 保存单个原文件。PNG 等图片通过运行详情网页预览。

```sh
omniagent folder-tasks artifacts --help
omniagent folder-tasks artifacts list RUN_ID --data-dir .folder_tasks
omniagent folder-tasks artifacts preview RUN_ID ARTIFACT_ID --data-dir .folder_tasks
omniagent folder-tasks artifacts download RUN_ID ARTIFACT_ID .folder_tasks/chart.png \
  --data-dir .folder_tasks
```

也可将某次本地文件任务运行导出为 Markdown 报告。报告包含运行状态、结果摘要和当前可读取成果的本地存储位置；如果没有可用结果，报告会附上排查提示。使用创建该运行时相同的数据目录：

```sh
omniagent folder-tasks results report RUN_ID 报告.md --data-dir .folder_tasks
```

也可打开独立的运行成果页面 `http://127.0.0.1:8765/run-artifacts?run_id=<运行编号>`。该页面列出本次运行生成且仍存在的文件，并显示文件名、来源步骤、大小和生成时间。使用“按步骤筛选”和“按文件类型筛选”定位成果。选择“预览文件”可查看支持的文本、Markdown、图片和 CSV 文件内容；其他类型可在新窗口打开。选择“下载文件”保存单个原文件，或点击“下载本次运行全部成果”获取包含该次运行成果的 ZIP。点击来源步骤可返回运行详情并定位到该步骤。运行详情也保留自定义交付包功能，可勾选部分成果并编辑交付说明与包名，再导出附有中文说明和文件清单的 ZIP。

成果页面列出该次运行步骤生成且仍存在的文件，并显示文件名、来源步骤、大小和生成时间。使用“按步骤筛选”和“按文件类型筛选”定位成果。选择“预览文件”可查看支持的文本、Markdown、图片和 CSV 文件内容；其他类型可在新窗口打开。选择“下载文件”保存单个原文件，或点击“下载本次运行全部成果”获取包含该次运行成果的 ZIP。点击来源步骤可返回运行详情并定位到该步骤的成果卡片。运行详情也保留自定义交付包功能，可勾选部分成果并编辑交付说明与包名，再导出附有中文说明和文件清单的 ZIP。

若希望保留产物并在浏览器继续查看，可使用下面的完整示例。

1. 在项目目录运行无密钥示例，生成真实登记的文本和图片成果，并保留工作区。

   ```sh
   python3 scripts/smoke_artifact_packet.py --output-dir .smoke/delivery-bundles
   ```

   文本示例使用 `local-text` 整理本地文档；图片示例使用本地 CSV 合并器生成 `chart.svg`、`summary.md` 和 `combined.csv`。脚本同时通过 HTTP 和 CLI 导出四个 ZIP，并将运行编号、成果编号、选择与排除的文件、相对路径及 SHA-256 写入 `.smoke/delivery-bundles/verification.json`。

2. 查看验证记录，并用同一个工作区启动网页。

   ```sh
   python3 -m json.tool .smoke/delivery-bundles/verification.json
   omniagent folder-tasks web --data-dir .smoke/delivery-bundles/workspace
   ```

   将记录中的 `text.page` 或 `image.page` 拼接到 `http://127.0.0.1:8765` 后打开，即可进入对应运行详情，例如 `http://127.0.0.1:8765/folder-tasks?run_id=<运行编号>`。

3. 在“本次运行成果”查看文本或图片预览，勾选需要交付的成果。文本示例可只勾选 `results/报告/项目进展.md.result.md`；图片示例可只勾选 `chart.svg`。也可使用“全选成果”和“清空选择”调整勾选。

4. 在“整理交付包”编辑“压缩包名称”和“交付说明”。名称填写不带 `.zip` 的中文包名，例如“项目进展交付包”；说明填写本次交付内容。在“包内文件预览”核对所选成果、`交付说明.md` 和 `文件清单.md`，再点击“下载 ZIP 交付包”。浏览器按填写的包名下载 ZIP；解压后，`交付说明.md` 包含编辑后的包名和说明，`文件清单.md` 以中文列出所选成果的相对路径、类型和大小。文本示例保留 `results/报告/` 目录，图片示例只包含 `chart.svg` 和两份中文说明文件。

CLI 可以对同一运行重新选择成果并导出。将以下 `RUN_ID` 替换为记录中的 `text.run_id`，先列出成果，再将 `ARTIFACT_ID` 替换为目标文件的 `artifact_id`。

```sh
omniagent delivery list RUN_ID --data-dir .smoke/delivery-bundles/workspace
omniagent delivery export RUN_ID .smoke/项目进展交付包-CLI.zip \
  --artifact-id ARTIFACT_ID --package-name "项目进展交付包" \
  --note "项目进展摘要，供周会确认。" \
  --data-dir .smoke/delivery-bundles/workspace
python3 -m zipfile -l .smoke/项目进展交付包-CLI.zip
```

多个成果可重复传入 `--artifact-id`。图片导出使用 `image.run_id`，并从列表选择 `chart.svg` 的成果编号。CLI 的输出路径决定 ZIP 文件名，`--package-name` 决定包内交付说明的标题；多行说明可用 `--note-file .smoke/delivery-bundles/文本交付说明.txt` 代替 `--note`，文件使用 UTF-8 编码。

运行现有浏览器冒烟脚本，可自动在 Chromium 中打开上述两条真实运行，检查文本和图片预览、全选与清空、单独勾选、中文包名和说明编辑、包内文件预览及实际下载。脚本将网页 ZIP 与 HTTP、CLI 导出的成果逐字节比较，核对未选文件排除、相对目录和中文清单，并保留网页 ZIP、截图和 `browser-verification.json`。

```sh
python3 -m pip install -e '.[dev,browser]'
python3 -m playwright install chromium
python3 scripts/smoke_delivery_browser.py --output-dir .smoke/delivery-bundles
```

### 比较两次工作流运行

同一工作流使用不同输入运行，或修改工作流后再次运行，都可以在工作区的“运行记录”选择两次运行并点击“比较运行”。也可以在工作流的“最近运行”列表中勾选两次运行，再点击“比较所选运行”。比较页按步骤并排展示两次运行的输入、输出、状态和耗时，并标记发生变化的内容。只在其中一次运行出现的步骤会标明“仅此运行”，方便识别新增、删除或无法对齐的步骤。点击步骤对应的运行详情链接，可打开该次执行记录继续检查。

可以沿用上文“本地文件摘要”示例手动验证：启动本地工作区后，在工作流表单（例如 <http://127.0.0.1:8765/workflow-forms/file-summary>）提交两组不同的“待整理文本”，待两次运行完成后打开 <http://127.0.0.1:8765/folder-tasks>，从运行记录中选择这两次执行并开始比较。此示例使用 `local-text`，无需模型 API 密钥：

```sh
OMNIAGENT_PROVIDER=local-text omniagent folder-tasks web --data-dir .folder_tasks
```

也可运行 CLI 冒烟验证。脚本通过本地 `run-replay` 执行器创建三次真实工作流运行，核对两次及多次运行的比较结果；它不会启动网页或浏览器，无需模型服务、密钥或浏览器依赖，退出时清理临时目录：

```sh
python scripts/smoke_run_comparison.py
```

### 比较已保存的运行结果

要检查文件任务两次运行最终留下了哪些不同的内容，在一条已完成运行的详情页点击“与其他运行对比”。当前运行会被选为左侧基准；在右侧选择同一本地工作区中的另一条已结束运行，点击“比较运行”。比较结果并排显示两侧运行 ID、状态、按本地时区显示的完成时间、已保存的任务说明及输入信息，并保留各自的运行详情入口。未记录的信息会显示对应提示。

“输出差异”显示已保存结果正文的逐行变化，产物按相同相对路径匹配，标出新增、删除、内容变化或未变化；文本产物可点击“展开逐行差异”检查具体内容。`-` 表示左侧的行，`+` 表示右侧的行；交换左右后，新增和删除以及行差异的方向随之反转。图片和其他二进制文件继续使用已有的查看、预览或下载功能，不进行文本差异比较。运行没有生成结果或记录中的文件已不存在时会明确提示，不会补出内容。

比较只依据实际保存的输出，不重新运行任务、不调用模型智能推断或补写结果，也不修改原始运行记录及产物；保存比较、备注和首选运行只会更新独立的比较记录。工作区以单用户本地使用为权限边界，不提供账户或租户隔离。请只让可信的本机使用者访问服务和数据目录，分享比较报告前检查其中的输入、正文与产物信息。

在仓库根目录可运行浏览器冒烟验证。脚本通过既有本地执行入口创建三次真实 CSV 任务运行（基准、修订及基准的重复执行），从详情页进入比较，核对正文、完成时间、输入摘要、文本产物的可展开逐行差异，以及交换左右时 SVG/PNG 产物的新增、删除和图片预览；重复执行用于验证无差异提示和不出现逐行差异。另外使用明确标记为非真实执行的二进制保存记录夹具，核对不可预览提示、实际下载字节及跨运行下载和预览返回 404。脚本检查浏览器错误、HTTP 5xx，并确认原始运行文件的字节和修改时间均不变。无需模型服务或密钥，但需要已有 Chromium；脚本不自动下载浏览器，可用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定现有浏览器可执行文件。

```sh
python3 -m pip install -e '.[browser]'
python scripts/smoke_run_result_comparison.py
```

证据保存在 `$TMPDIR`（未设置时为系统临时目录）下的 `run-result-comparison-*` 目录，完整路径会打印到日志。脚本退出后保留六张截图（包括从任务详情完成比较的全页截图）、日志、`run-records.json`、四份比较 API 响应及成功时生成的 `summary.json`（含文件校验值和修改时间），检查完毕后可自行删除证据目录。仓库内保留的完整历史差异、权限边界和实跑证据见 [运行结果对比审查记录](run-result-comparison-review.md)。

其他常用命令：

```sh
# 启动工作区，并列出或回答待澄清问题
omniagent folder-tasks web --data-dir .folder_tasks
omniagent folder-tasks questions --data-dir .folder_tasks
omniagent folder-tasks answer QUESTION_ID "中文答复" --data-dir .folder_tasks

# 查询追踪，运行评测或分布式执行演示
omniagent trace --store trace.sqlite
omniagent eval run --suite examples/suite.json --format markdown
omniagent distributed demo --store distributed.sqlite
```

默认运行会根据环境变量选择模型服务商。OpenAI 默认使用 `OPENAI_API_KEY`；也可通过 `OMNIAGENT_PROVIDER`、`OMNIAGENT_MODEL` 和所选服务商凭据配置模型。兼容 OpenAI 的服务地址可通过 `OPENAI_BASE_URL` 设置。支持离线模式的命令可使用 `--offline` 显式运行确定性的本地模拟服务。

## 暂停、继续或取消运行

代理任务的运行详情页提供“暂停运行”“继续运行”和“取消运行”操作。控制结果会立即更新状态和日志。暂停会在当前模型调用结束后的检查点停住，检查当前进度后可继续同一运行。取消后运行进入终止状态，已有运行详情和已生成成果仍可查看。控制功能适用于代理执行，不适用于本地执行任务。CLI 通过本地网页服务执行控制，默认连接 `http://127.0.0.1:8765`。运行数据目录由网页服务的 `--data-dir` 参数指定。

```sh
# 启动本地工作区，运行数据保存在 .folder_tasks
omniagent folder-tasks web --data-dir .folder_tasks

# 查看运行状态、进度和最近控制日志
omniagent 运行控制 状态 RUN_ID --服务地址 http://127.0.0.1:8765

# 暂停后检查，再继续运行
omniagent 运行控制 暂停 RUN_ID --服务地址 http://127.0.0.1:8765
omniagent 运行控制 状态 RUN_ID --服务地址 http://127.0.0.1:8765
omniagent 运行控制 继续 RUN_ID --服务地址 http://127.0.0.1:8765

# 明确终止不再需要的运行
omniagent 运行控制 取消 RUN_ID --服务地址 http://127.0.0.1:8765
```

将 `RUN_ID` 替换为工作区启动运行后显示的运行编号。也可在浏览器打开 `http://127.0.0.1:8765/folder-tasks?run_id=RUN_ID`，在运行详情页查看控制后的状态和日志。

## 从成功运行保存为工作流

一次性任务成功后，可以直接从真实运行详情生成工作流，无需重新添加步骤和连接。先启动本地工作区并打开成功运行的详情页，例如 `http://127.0.0.1:8765/run-replay/RUN_ID`，然后点击“保存为工作流”。

保存前填写工作流名称和说明，并确认哪些本次运行输入应作为以后每次运行都可修改的变量。保存会把此次实际执行的步骤、参数和步骤间连接带入现有工作流编辑器；选为可变输入的值会成为新工作流的运行输入。检查或调整定义后即可保存，并从编辑器启动新工作流。`RUN_ID` 是运行详情地址中的本次运行编号。新工作流会保存在当前工作区，并出现在工作流列表中，之后可从该入口再次编辑和运行。

## 为 DAG 工作流配置填写表单

打开导航栏中的“工作流”，选择已保存的 DAG 工作流，再进入“打开并运行”页面。在编辑器的“运行表单字段”区域选择“添加输入字段”，为工作流中已有的任务配置字段标识、显示名称、说明、输入类型、必填规则和默认值。字段类型支持单行文本、多行文本、数字、选项和 JSON；选项字段可分别设置展示名称与提交值。每个表单字段对应一个任务的完整输入，字段定义会随工作流保存。

运行者在同一页面填写生成的表单并启动工作流。必填项未填写时无法提交。未修改的字段使用表单默认值，选填字段留空时沿用工作流中已保存的任务参数。表单值会传给现有工作流运行引擎，提交成功后页面显示运行编号和“查看运行详情”链接。也可从“运行记录”打开该次记录，查看实际提交的输入、运行状态和结果。详情页面地址格式为 `http://127.0.0.1:8765/run-replay/RUN_ID`。

### 根据上一步结果选择分支

在工作流编辑器的“任务与连接关系”中，为分支步骤的 `payload` 添加 `condition`。条件指定上一步任务 ID 和期望状态，`state` 支持 `succeeded` 与 `failed`。分支步骤的 `depends_on` 需要包含条件指定的任务。下面的配置会在 `source` 成功时执行成功结果步骤，失败时执行诊断步骤：

```json
[
  {
    "id": "source",
    "payload": {"operation": "copy", "input": "待整理的文本"}
  },
  {
    "id": "success_result",
    "depends_on": ["source"],
    "payload": {
      "operation": "prefix",
      "prefix": "成功结果：",
      "condition": {"task": "source", "state": "succeeded"}
    }
  },
  {
    "id": "diagnostic",
    "depends_on": ["source"],
    "payload": {
      "operation": "prefix",
      "prefix": "诊断：",
      "condition": {"task": "source", "state": "failed"}
    }
  }
]
```

保存后运行此配置，`source` 默认成功，运行详情中会记录条件评估并执行 `success_result`，未选中的 `diagnostic` 不会出现在步骤结果中。要检查失败分支，可在 `source` 对象中加入 `"required_capabilities": ["demo.unavailable"]`，本地工作流执行器因缺少该能力会将它标记为失败，随后选择并执行 `diagnostic`。运行详情会列出各条件的期望状态、实际状态和匹配结果，以及本次实际执行的步骤。

## 保存和分享工作流模板

先按上文步骤从成功运行详情保存工作流，或打开已有工作流并在编辑器中确认步骤与输入配置。进入工作流详情页后选择“保存为模板”，填写模板名称、说明和逗号分隔的标签。模板会沿用当前可编辑输入的值作为默认输入。保存后，打开 <http://127.0.0.1:8765/workflow-templates>，可查看每个模板的说明、标签、步骤数量和默认输入。

在模板卡片中选择“创建工作流副本”后，新工作流会加入当前工作区的工作流列表，可继续编辑并通过现有工作流运行引擎执行。选择“导出”可下载包含模板信息和完整工作流定义的单文件 JSON；在另一个工作区打开模板库，选择“导入模板”并上传该文件，即可创建可继续编辑和运行的模板。导入不会覆盖已有模板，重复导入会保留为独立模板。

## 定时工作流

工作流可以按计划运行一次，也可以每天或每周重复运行。计划会保存所选工作流的输入参数、执行服务商和时区，到期后通过工作区的工作流运行引擎启动任务。启动工作区后，在“文件任务”页的工作流列表中打开某个已保存工作流，在详情里的“定时运行”区域选择频率、首次运行时间和时区即可创建计划；此处使用当前填写的工作流输入，也可暂停、恢复计划或立即运行一次。也可以打开 <http://127.0.0.1:8765/workflow-schedules>，从已保存工作流中选择并创建计划，或集中管理现有计划。

计划页面会从已保存的工作流读取输入字段；选择一次、每日或每周频率、首次运行时间和时区，填写要保存的输入后即可创建计划。计划页面显示启用状态、接下来三次运行时间和历次运行结果，并提供修改、暂停、恢复和删除操作。工作流详情中的“立即运行”会使用该计划保存的输入和执行服务商启动一次真实运行，不改变周期安排。定时工作流页面的运行记录会标出触发来源、计划时间、实际执行与完成时间、结果和运行编号；点击“查看运行详情”可检查状态、输出和成果。修改计划时可更新后续运行使用的输入内容。

计划及其输入保存在 `--data-dir` 指定的本地工作区中（默认 `.folder_tasks/workflow-schedules.sqlite`），不需要云端调度服务；工作区进程运行时会按计划触发任务。选择其他 `--data-dir` 时，网页和 CLI 都应使用同一个目录。

仓库包含无需模型服务密钥的文件摘要工作流。按下面的步骤，可在本地创建一个约两分钟后到期的每日计划，并在网页查看运行结果。

```sh
python3 -m pip install -e '.[dev]'
python3 -m omniagent.cli recipe import examples/workflow_schedules/daily-file-summary.json \
  --store .folder_tasks/task-recipes
OMNIAGENT_PROVIDER=local-text omniagent folder-tasks web --data-dir .folder_tasks
```

保持工作区运行，在另一个终端创建计划。示例使用 UTC，首次运行时间由当前时间计算：

```sh
SCHEDULE_AT=$(python3 -c 'from datetime import UTC, datetime, timedelta; print((datetime.now(UTC) + timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M"))')
omniagent workflow-schedules create daily-file-summary \
  --frequency daily --at "$SCHEDULE_AT" --timezone Etc/UTC \
  --file document=examples/workflow_schedules/daily-notes.txt \
  --provider local-text --data-dir .folder_tasks
```

计划到期后会生成普通工作流运行记录。在定时工作流页面的“历次运行成果”查看该计划的执行结果，或在页面下方的“运行记录”打开本次真实运行详情并查看摘要成果。页面和 CLI 均可暂停、恢复及删除计划；CLI 还支持查看和修改计划：

```sh
omniagent workflow-schedules list --data-dir .folder_tasks
omniagent workflow-schedules show SCHEDULE_ID --data-dir .folder_tasks
omniagent workflow-schedules pause SCHEDULE_ID --data-dir .folder_tasks
omniagent workflow-schedules resume SCHEDULE_ID --data-dir .folder_tasks
NEXT_SHANGHAI_RUN=$(python3 -c 'from datetime import datetime, timedelta; from zoneinfo import ZoneInfo; print((datetime.now(ZoneInfo("Asia/Shanghai")) + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M"))')
omniagent workflow-schedules update SCHEDULE_ID --frequency weekly \
  --at "$NEXT_SHANGHAI_RUN" --timezone Asia/Shanghai --data-dir .folder_tasks
omniagent workflow-schedules delete SCHEDULE_ID --data-dir .folder_tasks
```

将 `SCHEDULE_ID` 替换为 `create` 或 `list` 输出的计划编号。`--input 名称=内容` 可保存文本输入，`--file 名称=路径` 可从 UTF-8 文件读取附件输入。

也可运行精简实跑冒烟脚本：它会启动真实工作区服务，创建立即到期的本地工作流计划，核对运行记录和成果，再暂停计划并确认它不会再次触发。

```sh
python scripts/smoke_workflow_schedules.py
```

## 通过专属链接触发工作流

在工作区的“工作流触发链接”页面选择已保存的工作流和执行服务商，创建专属链接。链接会启动一次真实运行；页面会列出提交时间、运行状态和输入，并可跳转到对应运行详情。链接支持停用、重新启用和轮换。轮换后，外部调用方需要改用新链接。

下面用无需模型密钥的“本地文件摘要”工作流演示。先导入示例并启动工作区：

```sh
python3 -m pip install -e '.[dev]'
python3 -m omniagent.cli recipe import examples/workflow_forms/file-summary.json \
  --store .folder_tasks/task-recipes
OMNIAGENT_PROVIDER=local-text omniagent folder-tasks web --data-dir .folder_tasks
```

打开 <http://127.0.0.1:8765/workflow-webhook-triggers> 创建链接并复制页面显示的调用地址。外部工具通过 HTTP POST 提交 JSON 对象，键使用工作流输入字段名，值使用字符串。例如：

```sh
curl -X POST 'http://127.0.0.1:8765/webhooks/workflows/替换为页面生成的令牌' \
  -H 'Content-Type: application/json' \
  -d '{"document":"项目上线时间为周五。","style":"简洁摘要","count":"3","title":"发布安排"}'
```

请求成功时返回 HTTP 202，响应 JSON 包含运行编号 `run_id`、初始状态 `running` 和运行接口地址 `task_url`。可通过该接口查询运行状态和结果：

```sh
curl 'http://127.0.0.1:8765/api/runs/替换为响应中的运行编号'
```

也可在触发链接页面刷新运行记录，或在浏览器打开 `http://127.0.0.1:8765/folder-tasks?run_id=<运行编号>` 查看运行详情。自定义工作流请将 JSON 字段替换为该工作流定义的输入字段，所有参数值均以字符串提交。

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
