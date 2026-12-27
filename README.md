# OmniAgent-OS

OmniAgent-OS 是一个轻量级 Python 智能体工作流框架。它提供可重复执行的工作流、受能力约束的工具调用、本地运行记录和浏览器工作区，帮助开发者在本机创建、运行、检查和恢复任务。浏览器工作区默认只监听本机地址；模型服务凭据由使用者自行配置。

## 功能亮点

- 通过浏览器创建和运行工作流，实时查看步骤进度、运行记录及生成的文件。
- 在工作流中加入人工确认或人工输入步骤，暂停运行，等待用户审核或补充内容后继续。
- 在模板库保存、浏览、导入和导出工作流模板，并从模板创建可编辑副本；也可将 CSV 行或目录中的文件提交给工作流批量处理。
- 查看、预览、下载和打包运行成果，查询事件记录，并从检查点恢复。
- 从工作流运行详情选择基准运行，并排查看两次运行的阶段状态、耗时和最终输出。
- 从运行详情页或 CLI 导出包含步骤输出、状态、耗时和最终结果的 JSON、Markdown 报告；分享前可检查并脱敏内容。
- 使用能力授权、JSON Schema 校验和超时控制约束工具调用；可连接支持的模型服务，也可使用无需模型的本地工作流操作。

## 环境与安装

需要 Python 3.12 或更高版本，以及 `uv`。若尚未安装 `uv`，可运行 `python3 -m pip install uv`。在仓库根目录设置临时环境与缓存目录，并安装项目及开发依赖：

```sh
export TMPDIR="${TMPDIR:-/tmp}"
mkdir -p "$TMPDIR"
export UV_PROJECT_ENVIRONMENT="$TMPDIR/omniagent-venv"
export UV_CACHE_DIR="$TMPDIR/omniagent-uv-cache"
uv sync --extra dev
uv run omniagent --help
```

在同一终端中可直接使用 `uv run omniagent ...`；新终端请重新导出上述变量。也可使用 `PYTHONPATH=src python3 -m omniagent.cli ...` 从源码运行。

## 快速开始

先运行离线模拟，验证 Python 环境和源码入口。该命令不需要安装项目、模型密钥或网络服务：

```sh
PYTHONPATH=src python3 -B -m omniagent.cli run '本地冷启动验证' --offline
```

成功时输出包含 `status: completed` 和 `provider: mock`。命令会在当前目录创建运行数据和产物目录；建议在临时目录运行，或用 `--trace`、`--scheduler`、`--artifacts` 指定文件位置。

### 本地任务成果交付

下面用仓库中的两份 CSV 运行正式文件任务入口，再从浏览器检查成果并导出精选交付包。命令使用本地 CSV 固定处理流程，不调用外部模型；`instruction.md` 记录任务目标，但不会让本地流程验证任意自然语言要求。

```sh
OUTPUT="$(mktemp -d "${TMPDIR:-/tmp}/omniagent-task-delivery.XXXXXX")"
uv run omniagent file-tasks run \
  --file examples/task_delivery/一月.csv \
  --file examples/task_delivery/二月.csv \
  --instruction-file examples/task_delivery/instruction.md \
  --execution local --out "$OUTPUT"
RUN_ID="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["run_id"])' "$OUTPUT/manifest.json")"
printf '成果目录：%s\n运行编号：%s\n' "$OUTPUT" "$RUN_ID"
printf '详情页路径：/folder-tasks?run_id=%s\n' "$RUN_ID"
```

运行完成后，`$OUTPUT/` 下会有 `summary.md`、`combined.csv`、`chart.svg`、`chart.png`、`manifest.json` 和自动生成的 `results.zip`。`results.zip` 是**全部成果**的原始归档；精选交付包需在网页中明确勾选成果，不能把这个全量归档当作精选包。

在同一终端启动工作区，`--data-dir` 必须指向本次 CLI 输出里的 `.runtime`，才能查看对应运行记录：

```sh
uv run omniagent folder-tasks web --host 127.0.0.1 --port 0 \
  --data-dir "$OUTPUT/.runtime"
```

服务启动后会打印实际本机网址；保留主机和实际端口，将路径替换为上方打印的详情页路径并打开。在任务详情预览四项成果；在“整理交付包”中清空选择，再明确勾选 `summary.md` 与 `combined.csv`，核对包内文件预览后下载 ZIP。此包只含所选成果及自动生成的 `交付说明.md`、`文件清单.md`，不含未选的两张图。若成果缺失或文件不可读取，页面会如实标出对应状态，不会把不可用文件算作已交付。

完整操作步骤和 CLI 精选导出方式见[本地任务成果交付示例](examples/task_delivery/README.md)。在仓库根目录可运行以下脚本验证任务运行、成果登记及精选 ZIP 内容：

```sh
python scripts/smoke_omni_task_delivery.py
```

### 面向本机执行任务及排查 CI Ruff 失败的开发者

本节适用于希望本地重现 Ruff 失败、确认修复，并在没有模型服务时验证正式 CLI 任务入口的开发者。在仓库根目录安装开发依赖并复验：

```sh
uv sync --extra dev
uv run ruff check .
uv run python scripts/smoke_omni_current_ci_recovery.py
```

已知失败运行：[PR #126 Actions 运行 #50509124793](https://github.com/zhyzx35607/OmniAgent-OS/actions/runs/50509124793)，对应 job [155849247804](https://github.com/zhyzx35607/OmniAgent-OS/actions/runs/50509124793/job/155849247804)，失败提交为完整 SHA `9c10211d9ede392e04b56d2c5cc1c12620c8962c`。这是 PR #126 的失败运行；目前没有证据证明它就是 Issue #127 所指的运行。运行页面元数据显示 `Run ruff check .` 失败，但本环境无法下载原始 job 日志：GitHub Actions 日志 API 返回 HTTP 403（未认证 API rate limit exceeded），网页日志也不可访问。因此，不将本地重放输出冒称为原始日志诊断。

在该失败提交的干净快照上重跑 `ruff check .`，首条诊断为 `src/omniagent/run_replay/cli.py:577` 的 `E501 Line too long (101 > 100)`；第二条为 `tests/test_run_replay_resume_preview.py:202` 的 `E501 Line too long (102 > 100)`。这两处的实际修复已在主线提交 [`effe7c1ea9292670827184056f5fc32352843d86`](https://github.com/zhyzx35607/OmniAgent-OS/commit/effe7c1ea9292670827184056f5fc32352843d86) 中：CLI 提示在 `src/omniagent/run_replay/cli.py:577` 拆为相邻字符串，测试调用在 `tests/test_run_replay_resume_preview.py:208` 拆为多行。也就是说修复已存在于本分支基线，而非本分支新增差异；本分支复验 `ruff check .` 通过。没有新增 Ruff 忽略、规则禁用或排除。可用 `git show --format=fuller effe7c1ea9292670827184056f5fc32352843d86 -- src/omniagent/run_replay/cli.py tests/test_run_replay_resume_preview.py` 查看修复差异。

`scripts/smoke_omni_current_ci_recovery.py` 在 `$TMPDIR` 下创建并自动清理临时工作区，以实际调用 `python -m omniagent.cli run <提示> --trace <临时数据库> --scheduler <临时日志> --artifacts <临时目录> --offline`。新增检查核对 CLI 退出码为 0、JSON 状态为 `completed`、provider 为 `mock`、请求与预期一致、唯一产物字节与 CLI 输出完全一致，并验证 trace 数据库、scheduler 日志和 artifacts 目录确实生成。它会打印执行命令、完整标准输出/错误及退出码；无需模型密钥、浏览器或外部服务。发生故障时可先按上一段复验 Ruff，再单独重跑脚本并依据打印的命令、输出和退出码定位失败。

2026-12-19 本地实测：`python scripts/smoke_omni_current_ci_recovery.py` 真实退出码为 `0`。关键输出为 `status=completed`、`provider=mock`、运行编号 `53fc6aeb8ced40adb2ec99fecfb3ed58`，结果 `{"response": "确认当前 CI 恢复冒烟任务已完成。", "seed": 0}`；唯一产物为 `115` 字节，SHA-256 为 `34f0a24fa03bb1f3833ebd580e191b54356f57d44408eab37b5d324dda8f0c2f`。脚本在返回前验证 trace 数据库、scheduler 日志及 artifacts 目录已生成，且持久化产物与 CLI 输出字节一致；临时目录随后自动清理。

同日按 `.github/workflows/ci.yml` 执行全部本地 CI 命令：Ruff、选择性重执行验证（200 个图）、10,000 步基准、tool_sandbox 的测试/clippy/build/fixtures、13 个 CI 冒烟脚本、pytest（709 passed）、trace_graph 测试（5 passed）和 clippy 最终均退出码 `0`。环境首次安装 Python 开发依赖因 PEP 668 限制失败，tool_sandbox 首次 fixture 运行也超时；之后改用隔离虚拟环境安装依赖并重跑受影响检查，两项均通过，未跳过或放宽任何 CI 检查。完整逐项记录及重跑结果分别保存在本机临时文件 `/tmp/omniagent-ci-round3.log` 和 `/tmp/omniagent-ci-round3-retry.log`，均非仓库文件。推送后仍须核对最终提交完整 head SHA 对应的全部必需 CI 检查链接及成功状态，不能以旧 SHA 的成功运行代替。

2026-12-19 脱敏检查：Gitleaks 全仓库历史与当前工作区均未发现泄露（退出码 `0`）；同时通过 `git diff --check`。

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

### 在任务详情预览和下载文件成果

以下示例使用真实的本地 CSV 合并任务，无需模型服务或密钥：

1. 启动工作区后，打开 <http://127.0.0.1:8765/folder-tasks>，点击“添加文件”，选择仓库中的 `examples/delivery_bundles/image/一月.csv` 和 `examples/delivery_bundles/image/二月.csv`。将“运行方式”设为“本地合并 CSV · 不调用模型”，填写指令“合并 CSV，生成中文摘要、图表和合并表格。”，点击“运行文件任务”。
2. 等待任务完成，在详情的“本次运行成果”中查看“CSV 本地汇总”步骤生成的 `summary.md`、`combined.csv`、`chart.png` 和 `chart.svg`；每项显示文件名、相对路径和大小。两份 CSV 各有 2 行数据（不计表头），因此中文摘要显示“合并总行数：4”；CSV 可按表格查看，图片可直接预览。
3. 点击“查看运行成果（4）”进入独立成果页，可按步骤或类型筛选，点击“预览文件”查看中文摘要、CSV 原文或图片，再用“下载文件”保存单个原文件，或用“下载本次运行全部成果”取得 ZIP。

没有文件成果时，页面会显示中文空状态说明；已生成的文件后来被移走或不可读取时，会保留该项并显示中文不可用说明，不再提供预览或下载。这些说明仅反映文件是否可用，不改变任务原有的成功或失败状态。

可在仓库根目录运行以下端到端验证。脚本会自行创建两份 CSV、启动本地工作区并提交真实任务，再通过浏览器检查详情、中文预览、单文件下载与 ZIP 内容，逐字节核对下载结果，并验证无产物及文件移走后的页面状态：

```sh
export UV_PROJECT_ENVIRONMENT="${TMPDIR:-/tmp}/omniagent-venv"
export UV_CACHE_DIR="${TMPDIR:-/tmp}/omniagent-uv-cache"
uv sync --extra browser
uv run python3 scripts/smoke_task_output_browser.py \
  --output-dir "${TMPDIR:-/tmp}/omniagent-task-output-evidence"
```

优先复用已有 Chromium：用 `PLAYWRIGHT_BROWSERS_PATH` 指向已有 Playwright 浏览器缓存，或用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指向可执行文件；仅没有浏览器的新用户才需另行运行 `uv run python3 -m playwright install chromium`。

`--output-dir` 指定的证据目录须位于 `$TMPDIR` 下。上例在 `${TMPDIR:-/tmp}/omniagent-task-output-evidence` 中保留输入 CSV、工作区数据、页面截图、下载文件和 `result.json`，脚本退出后不会自动删除；省略该选项时也会自动创建并保留临时证据目录，便于复核实际运行结果。

## 创建并运行第一个工作流

工作区会在模板库中提供“CSV 本地文本整理”模板。打开 <http://127.0.0.1:8765/workflow-templates>，点击该模板的“创建工作流副本”，再在工作流编辑器中点击“运行工作流”。“待整理文本”字段已预填示例内容，也可替换后运行；完成后会跳转到运行详情，查看各步骤输出。这个示例仅使用本地 `copy` 和 `prefix` 操作，无需模型服务或密钥。若模板库中没有该模板，可先导入 [`local-text-template.json`](examples/batch_workflow_runs/local-text-template.json)。

若要将 CSV 的多行内容批量提交给工作流，请参阅[CSV 批量运行示例](examples/batch_workflow_runs/README.zh-CN.md)。

## 在 CLI 中预览已保存的工作流

`workflow-preview` 会从工作区数据目录读取已保存的工作流，显示工作流说明、解析后的输入值，以及按依赖顺序排列的步骤。先在浏览器工作区保存工作流；将 `WORKFLOW_ID` 替换为该工作流的 ID，并让 `--data-dir` 指向启动工作区时使用的数据目录（默认 `.folder_tasks`）：

```sh
WORKFLOW_ID=替换为已保存工作流ID
omniagent workflow-preview "$WORKFLOW_ID" \
  --input 'document=海滨图书馆周六开放阅读区。' \
  --data-dir .folder_tasks
```

`--input 名称=值` 可重复指定；名称对应工作流表单字段名，不一定与任务 ID 相同。值必须符合字段配置：`text` 和 `textarea` 按文本传入，`json` 和 `number` 需提供有效 JSON 值，`select` 需匹配已配置的选项。未提供的字段会使用默认值；缺少必填值、字段名未知或值格式/选项不匹配时，命令会报错。成功时会显示输入来源（已提供、默认值或可选未设置）及步骤预览。此命令只读取已保存的定义，仅供预览，不会启动工作流、创建运行编号或运行记录，也不会生成产物或修改工作区数据。

## 在运行详情筛选步骤日志

在浏览器工作区的“运行记录”中打开一次运行详情，使用“步骤日志筛选”查看该运行已保存的步骤输入、输出和错误。可按步骤、状态和级别组合筛选；级别包括“错误”“警告”和“信息”。输入关键词可搜索步骤 ID、输入、输出和错误；多个关键词用逗号分隔，结果必须同时包含每个关键词。筛选只隐藏不匹配的步骤，结果仍按原始日志时间顺序显示。点击“清除筛选”可恢复全部步骤。

没有匹配项时，页面会显示“没有找到符合当前筛选条件的步骤日志。”。对于错误级别的步骤，点击“复制错误及前后文”可将该错误步骤以及原始日志中前后相邻步骤的状态、输入、输出和错误信息复制到剪贴板；上下文取自未筛选的日志，因此即使相邻步骤被当前条件隐藏也会包含在内。日志仅包含运行记录保存的步骤数据，未捕获的 `stdout` 或 `console` 日志无法显示或导出。

## 复制运行输入并创建新运行

从工作流运行详情点击“使用原参数重跑”，可以把该次运行实际使用的输入载入可编辑表单。检查或修改字段后提交，会启动同一个工作流的新运行。新运行拥有独立编号，原运行及其输入保持不变；运行历史会关联两次运行，并显示输入参数差异，方便检查修改对结果的影响。

以下示例使用无需模型服务或密钥的“本地文件摘要”工作流。首次使用该工作区时，在仓库根目录导入示例配方并启动本地工作区；重复导入会在配方库中新增配方。配方库和运行记录必须使用同一个数据目录：

```sh
PYTHONPATH=src python3 -m omniagent.cli recipe import examples/workflow_forms/file-summary.json \
  --store .folder_tasks/task-recipes
PYTHONPATH=src OMNIAGENT_PROVIDER=local-text python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

打开 <http://127.0.0.1:8765/>，在“工作流”中选择“本地文件摘要”，为 `document`、`style`、`count`、`title` 配置填写表单。打开 <http://127.0.0.1:8765/workflow-forms/file-summary>，填写摘要内容并提交。

要验证服务重启后仍能复用输入，先完成一次运行，再按 `Ctrl+C` 停止服务。重启时只运行下面的服务启动命令，不要再次导入配方；保留 `.folder_tasks`，并继续使用相同的 `--data-dir`：

```sh
PYTHONPATH=src OMNIAGENT_PROVIDER=local-text python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

从运行历史打开原运行详情，点击“使用原参数重跑”，将“要点数量”从 `3` 改为 `5`，再提交；若页面要求审批，按提示批准。复用会创建一个有独立编号、关联源运行的新运行；原运行及其输入保持不变，可在运行历史查看两次运行和输入差异。

复用要求原运行保存在当前工作区中、属于同一工作流，且记录包含当前表单所需的全部字段输入。缺少已保存输入或当前表单字段不匹配的旧记录无法载入；此操作会新建运行，不会恢复或修改原运行。表单值会保存在本地运行记录中，请勿填写密钥等敏感凭据。

也可直接打开带有原运行输入的表单，将 `RUN_ID` 替换为运行详情中的编号：

```text
http://127.0.0.1:8765/workflow-forms/file-summary?source_run_id=RUN_ID
```

可运行以下冒烟脚本检查服务重启后载入原运行输入、编辑并提交新运行的流程。安装浏览器依赖后，需要本机已有的 Chromium；脚本不会自动下载浏览器：

```sh
python3 -m pip install -e '.[browser]'
python3 scripts/smoke_reuse_run_inputs.py
```

脚本会在临时目录创建独立工作区，执行真实浏览器流程，并保留证据 JSON 与截图供检查；证据 JSON 中的输入值会脱敏。若 Chromium 不在 Playwright 默认缓存路径，可用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指向现有 Chromium 可执行文件。

## 使用 CLI 运行可重复使用的任务配方

`recipe` 命令可导入配方定义、查看配方库和运行历史、预览填入字段后的完整指令，并提交一次新的任务运行。配方定义可携带变量字段或 UTF-8 文本附件字段；`--input NAME=VALUE` 用于填写普通字段，`--file NAME=PATH` 用于读取附件字段，两种选项都可重复使用。`--store` 指定配方库目录，省略时使用用户目录下的默认存储位置。

以下从仓库根目录导入本地文本摘要配方，预览指令并离线运行。离线模式使用确定性模拟提供方，不需要模型凭据；`--approve` 明确批准提交受策略控制的任务。每次 `run` 都会创建独立运行，可用 `--trace`、`--scheduler` 和 `--artifacts` 指定运行数据位置：

```sh
STORE=.folder_tasks/task-recipes
PYTHONPATH=src python3 -m omniagent.cli recipe import examples/task_recipes/summarize-local-text.json --store "$STORE"
PYTHONPATH=src python3 -m omniagent.cli recipe list --store "$STORE"
PYTHONPATH=src python3 -m omniagent.cli recipe show summarize-local-text --store "$STORE"
PYTHONPATH=src python3 -m omniagent.cli recipe preview summarize-local-text \
  --file document=examples/task_recipes/example-report.txt --store "$STORE"
PYTHONPATH=src python3 -m omniagent.cli recipe run summarize-local-text \
  --file document=examples/task_recipes/example-report.txt --store "$STORE" \
  --trace .folder_tasks/task-recipe-traces.sqlite \
  --scheduler .folder_tasks/task-recipe-scheduler.jsonl \
  --artifacts .folder_tasks/task-recipe-artifacts --offline --approve
```

`show` 会同时列出配方定义和运行状态；`preview` 只渲染指令，不会提交任务。若要查看字段格式和更精简的运行示例，请参阅[本地文本配方示例](examples/task_recipes/README.md)。

使用 `recipe rerun <配方ID> <运行ID>` 可从配方运行历史复用输入并创建一次全新的运行。复用后，`--input 名称=值` 会覆盖普通文本字段，`--file 名称=路径` 会读取 UTF-8 文件并覆盖附件字段；未覆盖字段沿用历史值。两个选项都可重复指定。新运行会保留 `source_run_id` 关联，原运行记录不会被改写；用 `recipe show` 查看新旧记录和已脱敏的输入：

```sh
STORE=.folder_tasks/task-recipes
TRACE=.folder_tasks/task-recipe-traces.sqlite
SCHEDULER=.folder_tasks/task-recipe-scheduler.jsonl
ARTIFACTS=.folder_tasks/task-recipe-artifacts
SOURCE_JSON=$(PYTHONPATH=src python3 -m omniagent.cli recipe run summarize-local-text \
  --file document=examples/task_recipes/example-report.txt --store "$STORE" \
  --trace "$TRACE" --scheduler "$SCHEDULER" --artifacts "$ARTIFACTS" --offline --approve)
SOURCE_RUN_ID=$(printf '%s\n' "$SOURCE_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
OVERRIDE_FILE=$(mktemp)
printf '%s\n' '这是需要重新摘要的新版内容。' > "$OVERRIDE_FILE"
PYTHONPATH=src python3 -m omniagent.cli recipe rerun summarize-local-text "$SOURCE_RUN_ID" \
  --file document="$OVERRIDE_FILE" --store "$STORE" \
  --trace "$TRACE" --scheduler "$SCHEDULER" --artifacts "$ARTIFACTS" --offline --approve
PYTHONPATH=src python3 -m omniagent.cli recipe show summarize-local-text --store "$STORE"
rm -f "$OVERRIDE_FILE"
```

若配方还有普通文本字段，可在 `rerun` 命令中增加 `--input 字段名=新值` 覆盖它，也可一次覆盖多个字段。请勿把密钥作为配方参数保存；历史输入会过滤或脱敏常见凭据，但不能替代密钥管理。

运行以下端到端冒烟脚本，可验证真实 `recipe` CLI 将示例配方写入本地临时配方库后，能在后续 CLI 调用中读取、预览并复用；脚本还会检查审批门控、批准后的任务运行、产物内容和运行历史。整个流程使用 `local-text` 提供方，不需要模型凭据：

```sh
python scripts/smoke_task_run_recipe.py
```

本地端到端验证应确认配方先写入本地配方库，再由后续独立的 CLI 调用从同一 `--store` 读取并运行；最后用 `show` 确认运行历史。以下命令使用临时目录，不依赖模型密钥：

```sh
WORK_DIR=$(mktemp -d)
STORE="$WORK_DIR/recipes"
TRACE="$WORK_DIR/runs.sqlite"
SCHEDULER="$WORK_DIR/scheduler.jsonl"
ARTIFACTS="$WORK_DIR/artifacts"
PYTHONPATH=src python3 -m omniagent.cli recipe import examples/task_recipes/summarize-local-text.json --store "$STORE"
PYTHONPATH=src python3 -m omniagent.cli recipe run summarize-local-text \
  --file document=examples/task_recipes/example-report.txt --store "$STORE" \
  --trace "$TRACE" --scheduler "$SCHEDULER" --artifacts "$ARTIFACTS" \
  --offline --approve
PYTHONPATH=src python3 -m omniagent.cli recipe show summarize-local-text --store "$STORE"
```

验证成功时三个命令的退出码均为 `0`；导入结果包含 `id: summarize-local-text`，运行结果包含 `status: completed` 和输出产物摘要，`show` 的 `history` 包含同一运行编号及 `completed` 状态。可在完成后删除临时目录。

## 从成功的 CLI 运行创建可重复任务

`task-app` 可将一次成功 CLI 运行的提示词保存为可填写的任务表单。先按“环境与安装”配置模型提供方及凭据；创建时使用原运行对应的 `--trace`。`--field NAME=SOURCE` 中的 `SOURCE` 必须是原提示词里的准确文本片段，创建后该片段会成为表单字段。

以下示例先提交一次真实模型请求，再把其中的文本替换为 `text` 字段。命令会打印运行编号和任务表单编号；后续使用这两个编号即可预览、运行和查看历史：

```sh
set -eu
TRACE=.folder_tasks/task-app-traces.sqlite
SCHEDULER=.folder_tasks/task-app-scheduler.jsonl
ARTIFACTS=.folder_tasks/task-app-artifacts
STORE=.folder_tasks/task-apps
mkdir -p .folder_tasks

RUN_JSON=$(PYTHONPATH=src python3 -m omniagent.cli run \
  '请用中文将这段内容压缩成一句话，保留关键事实：项目将在周五完成测试。' \
  --trace "$TRACE" --scheduler "$SCHEDULER" --artifacts "$ARTIFACTS")
printf '%s\n' "$RUN_JSON"
RUN_ID=$(printf '%s\n' "$RUN_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

APP_JSON=$(PYTHONPATH=src python3 -m omniagent.cli task-app create summarize-one-line \
  --run-id "$RUN_ID" --trace "$TRACE" \
  --field text='项目将在周五完成测试。' --label text='待总结文本' \
  --store "$STORE")
printf '%s\n' "$APP_JSON"
APP_ID=$(printf '%s\n' "$APP_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["app"]["id"])')

PYTHONPATH=src python3 -m omniagent.cli task-app preview "$APP_ID" \
  --input text='本周三将发布候选版本。' --store "$STORE"
PYTHONPATH=src python3 -m omniagent.cli task-app run "$APP_ID" \
  --input text='本周三将发布候选版本。' --trace "$TRACE" \
  --scheduler "$SCHEDULER" --artifacts "$ARTIFACTS" --approve --store "$STORE"
PYTHONPATH=src python3 -m omniagent.cli task-app history "$APP_ID" --store "$STORE"
```

`preview` 只显示填入字段后的提示词，不会提交任务。`run` 会使用当前环境中的模型凭据创建新的运行编号、运行记录和产物，并将摘要追加到该任务表单的历史中；不会覆盖源运行。表单仅保存非敏感的提供方和模型设置，不会保存凭据。

## 重放已保存的任务运行

CLI 可直接读取已保存运行中的工作流和输入，无需重新提供工作流文件。用 `history` 列出运行并取得编号，再用 `show` 查看记录；`replay` 可一条命令重新执行整个工作流。省略 `--input` 会沿用原输入，也可用 `TASK=JSON` 覆盖一个或多个步骤的输入。重放会创建独立的新运行，不会改写原记录。

处理失败运行时，先用 `history --status failed --format text` 查找运行编号，再用 `show` 查看失败步骤、错误摘要和已生成成果路径。`show` 默认输出 JSON，其中 `replay_action.launch` 是可直接复制执行的完整重跑命令。也可手动运行 `rerun`，沿用原输入完整重跑；需要修正输入时，重复传入 `--input TASK=JSON` 覆盖指定步骤：

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
SOURCE_RUN_ID=替换为失败运行编号

omniagent run-replay history --runs "$RUNS" --status failed --format text
omniagent run-replay show "$SOURCE_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
```

沿用历史输入完整重跑：

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
SOURCE_RUN_ID=替换为失败运行编号

omniagent run-replay rerun "$SOURCE_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
```

修正输入后，可先用 `plan` 检查覆盖后的输入，再用相同的 `--input TASK=JSON` 完整重跑。`TASK` 是步骤 ID；字符串值使用 JSON 双引号，示例用 shell 单引号包住整个参数。以下示例对应仓库中的发布简报工作流：

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
SOURCE_RUN_ID=替换为失败运行编号

omniagent run-replay plan "$SOURCE_RUN_ID" \
  --input 'research="发布安排调整至6月25日。"' \
  --input 'draft="请撰写一段简短的发布更新。"' \
  --runs "$RUNS" --artifacts "$ARTIFACTS"

omniagent run-replay rerun "$SOURCE_RUN_ID" \
  --input 'research="发布安排调整至6月25日。"' \
  --input 'draft="请撰写一段简短的发布更新。"' \
  --runs "$RUNS" --artifacts "$ARTIFACTS"
```

`rerun` 会创建拥有新 `run_id` 的关联运行，并通过 `source_run_id` 指向源运行；源运行记录保持不变。`replay_action.launch` 中已包含该运行的 `--runs` 和 `--artifacts` 路径，路径包含空格时也会正确引用。

`create` 默认向标准输出返回 JSON，未指定摘要选项时行为保持不变。附加 `--summary` 可改为输出易读运行摘要；使用 `--summary-output FILE` 时会输出摘要并将其写入文件。对于已有运行，可用 `summary RUN_ID --output FILE` 查看并保存摘要。摘要最多展示三个关键最终输出，长内容会截断，可用 `show RUN_ID` 查看完整记录。累计执行耗时不含人工等待；旧记录若未保存该耗时，摘要会显示 `未记录`。

请先按上文安装项目，再在仓库根目录复制执行以下本地示例，无需模型服务或密钥；摘要文件保存在临时目录 `$DEMO_DIR` 中：

```sh
set -eu
DEMO_DIR=$(mktemp -d "${TMPDIR:-/tmp}/omniagent-run-summary.XXXXXX")
RUNS="$DEMO_DIR/runs"
ARTIFACTS="$DEMO_DIR/artifacts"

omniagent run-replay create --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS" --summary
omniagent run-replay create --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS" \
  --summary-output "$DEMO_DIR/new-summary.txt"

RUN_JSON=$(omniagent run-replay create --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
printf '%s\n' "$RUN_JSON"
RUN_ID=$(printf '%s\n' "$RUN_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
omniagent run-replay summary "$RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS" \
  --output "$DEMO_DIR/saved-summary.txt"
```

`history` 支持组合筛选：`--name` 按任务或工作流名称、ID 搜索，`--status` 按状态筛选，`--from` 和 `--to` 按运行创建时间限定范围（可使用 `YYYY-MM-DD` 日期或 ISO 时间）。日期边界包含当天；多个筛选条件同时使用时，结果须满足所有条件。默认输出 JSON 摘要；指定 `--format text` 可查看简洁易读的中文摘要和步骤结果统计。历史列表不包含步骤输入、输出等详情；取得 `run_id` 后继续用 `show` 查看完整记录。若没有匹配结果，请确认 `--runs` 指向正确的运行记录目录，并放宽筛选条件或调整日期范围。

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
RUN_ID=替换为实际运行ID
omniagent run-replay history --runs "$RUNS" \
  --name local-file-replay --status succeeded \
  --from 2026-06-01 --to 2026-06-30 --format text
omniagent run-replay history --runs "$RUNS" --status failed --format json
omniagent run-replay show "$RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
```

### 导出已保存的运行记录

先用 `history` 查找可用的运行编号，再将已保存运行记录导出为 JSON（供程序处理）或 Markdown（便于阅读）。导出读取运行详情，不会重新运行工作流或改写原记录；`--runs` 应指向保存该记录的目录。默认输出到终端，使用 `--output` 可保存为 UTF-8 文件：

```sh
omniagent run-replay history --runs "$RUNS" --format text
omniagent run-replay export "$RUN_ID" --runs "$RUNS" \
  --format json --output "$RUN_ID.json"
omniagent run-replay export "$RUN_ID" --runs "$RUNS" \
  --format markdown --output "$RUN_ID.md"
```

若提示未找到运行记录，请确认 `$RUN_ID` 来自该目录的历史列表，并检查 `--runs` 是否指向创建运行时使用的目录。导出内容包含步骤结果和耗时，分享前请检查其中是否含有不应公开的信息。

### 导出已保存运行的文件产物

执行 `create` 后，使用返回的运行编号执行 `show`，再用 `export-artifacts` 交付文件。`show` 的 `已生成成果` 只列出成功的 `write_file` 步骤中当前仍可读取的文件，并显示名称、字节数和原始位置。产物来源是已保存运行的步骤输出引用，不扫描工作目录或产物目录来猜测输出。`export-artifacts` 读取记录指向的真实文件并复制到 `--output` 指定的目标目录，同时生成清单 `运行产物说明.md`；它不会从步骤中的文本重建已丢失文件，也不导出完整运行记录或运行报告。请将 `--runs` 和 `--artifacts` 指向创建该运行时使用的目录。以下示例在临时目录创建本地工作流、运行、查看原始产物，再导出并核对文件；无需模型服务或密钥：

```sh
set -eu
DEMO_DIR=$(mktemp -d "${TMPDIR:-/tmp}/omniagent-artifact-export.XXXXXX")
WORKFLOW="$DEMO_DIR/workflow.json"
RUNS="$DEMO_DIR/runs"
ARTIFACTS="$DEMO_DIR/artifacts"
OUTPUT="$DEMO_DIR/exported"
cat > "$WORKFLOW" <<'JSON'
{
  "schema_version": 1,
  "id": "local-file-artifact",
  "tasks": [
    {
      "id": "write_report",
      "payload": {
        "operation": "write_file",
        "filename": "项目进展.md",
        "input": "本周完成用户访谈，并整理出三个主要需求。"
      }
    }
  ]
}
JSON

cd "$DEMO_DIR"
RUN_JSON=$(omniagent run-replay create --workflow "$WORKFLOW" \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
RUN_ID=$(printf '%s' "$RUN_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
omniagent run-replay show "$RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
SOURCE="$DEMO_DIR/workflow-output/$RUN_ID/项目进展.md"
ls -l "$SOURCE"
omniagent run-replay export-artifacts "$RUN_ID" --output "$OUTPUT" \
  --runs "$RUNS" --artifacts "$ARTIFACTS"
cmp "$SOURCE" "$OUTPUT/项目进展.md"
cat "$OUTPUT/运行产物说明.md"
ls -l "$OUTPUT"
cat "$OUTPUT/项目进展.md"
```

`show` 输出中的位置是执行时工作目录下 `workflow-output/<运行编号>/<文件名>` 的绝对路径，不是 `--runs` 的记录目录；导出清单显示目标文件的名称、字节数和实际位置。`cmp` 无输出且退出码为 `0` 表示源文件与导出文件逐字节一致。目标目录里若已有同名成果文件，命令会保留原文件、跳过该项并提示“目标已存在同名文件，未覆盖”；已有同名清单也不会覆盖，新清单依次使用 `运行产物说明 (2).md`、`运行产物说明 (3).md`。

没有文件产物的运行会提示“没有可导出的产物”，仍生成说明清单；已登记的源文件不存在或不可读时，除无可导出提示外，还会明确提示“源产物不存在或无法读取，已跳过”，并在清单的“源产物不可用”中记录原位置。后者不会冒用工作目录内的同名文件。找不到运行记录时，命令以非零退出码提示“未找到运行记录”，且不创建导出目录。

运行端到端冒烟验证：

```sh
python scripts/smoke_run_artifact_export.py
python scripts/smoke_run_artifact_handoff.py
```

第二条命令通过正式 `omniagent run-replay` 入口验证执行—查看—导出、字节一致、同名保护、无产物和源文件丢失，并输出可复核的实跑日志；[本轮验证记录](docs/run-artifact-handoff-verification.md) 包含原始失败和修复证据。

### 查看单次运行时间线

`timeline` 根据已保存的运行记录展示时间线，便于快速回顾运行过程。使用 `create --summary` 执行工作流时，摘要会给出 `run_id`；将该 ID 传给 `timeline` 即可查看对应记录。`--runs` 必须指向创建运行时使用的记录目录，默认目录为 `omniagent-runs`：

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
SUMMARY=$(omniagent run-replay create --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS" --summary)
printf '%s\n' "$SUMMARY"
RUN_ID=$(printf '%s\n' "$SUMMARY" | sed -n 's/^运行 ID：//p')
omniagent run-replay timeline "$RUN_ID" --runs "$RUNS"
```

时间线按每次步骤尝试的开始顺序排列，列出顺序号、步骤 ID、状态、开始时间和耗时。重试会为同一步骤增加一行，因此可以看到每次尝试的结果。工作流中没有执行尝试的步骤会以占位行显示，开始顺序、开始时间和耗时为“未记录”，并列入缺少步骤提示。旧运行记录或缺少时间线字段的记录也会将相应值显示为“未记录”；命令只读取持久化数据，不会重放工作流或推测时间。记录不完整时，输出会提示时间线可能只包含部分步骤。

需要归档或分享时，可将同一时间线导出为 Markdown 报告。`--runs` 和 `--artifacts` 都必须指向创建运行时使用的目录；导出只读取已保存记录，不会重新运行工作流：

```sh
omniagent run-replay export "$RUN_ID" --runs "$RUNS" \
  --artifacts "$ARTIFACTS" --format timeline-markdown \
  --output "$RUN_ID-timeline.md"
```

时间线 Markdown 报告包含运行编号与状态，以及按开始顺序排列的步骤尝试、状态、开始时间和耗时；重试会分别列出，未执行步骤和缺失字段会明确标为未记录，记录不完整时会附带提示。导出会遮盖凭据类信息，但脱敏不等于匿名化；分享前仍应复核报告中的步骤标识、时间和其他内容是否适合公开。

可运行以下端到端冒烟验证时间线查看与 Markdown 导出：

```sh
python scripts/smoke_execution_timeline.py
```

#### 多代理交接示例

代理 A 执行工作流并分享运行 ID、摘要和运行记录目录。以下本地工作流无需模型服务或密钥；两个代理都需要能访问同一个 `RUNS` 目录：

```sh
RUNS="$PWD/omniagent-runs"
ARTIFACTS="$PWD/omniagent-artifacts"
SUMMARY=$(omniagent run-replay create --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS" --summary)
printf '%s\n' "$SUMMARY"
RUN_ID=$(printf '%s\n' "$SUMMARY" | sed -n 's/^运行 ID：//p')
printf '交接给代理 B：RUN_ID=%s\nRUNS=%s\n' "$RUN_ID" "$RUNS"
```

代理 B 将收到的 `RUN_ID` 和 `RUNS` 值填入下方命令，检查已保存的步骤时间线：

```sh
RUN_ID='粘贴代理 A 分享的运行 ID'
RUNS='粘贴代理 A 分享的运行记录目录'
omniagent run-replay timeline "$RUN_ID" --runs "$RUNS"
```

### 筛选单次运行的步骤日志

`history` 用于查找运行；找到运行 ID 后，使用 `omniagent run-replay logs RUN_ID`（别名 `filter`）筛选该次运行中的步骤记录。步骤 ID、状态和关键词条件会同时生效；重复指定多个步骤 ID 时，任一 ID 匹配即可，重复指定多个关键词时则要求每个关键词都在该步骤的 ID、输入、输出或错误文本中匹配（不区分大小写的子串匹配）。

| 参数 | 用途 |
| --- | --- |
| `RUN_ID` | 要筛选的已保存运行编号。 |
| `--runs 目录`、`--artifacts 目录` | 指定运行记录和产物目录，默认分别为 `omniagent-runs`、`omniagent-artifacts`。 |
| `--step 步骤ID` | 选择指定步骤；可重复使用。 |
| `--steps 步骤ID [步骤ID ...]` | 一次选择一个或多个步骤 ID；可重复使用。 |
| `--status 状态` | 按步骤状态精确匹配。 |
| `--keyword 关键词` | 在步骤 ID、输入、输出和错误中搜索；可重复使用，多个关键词需全部匹配。 |
| `--format json\|markdown` | 选择 JSON 或 Markdown 输出，默认为 JSON。 |
| `--output 文件` | 将结果保存到 UTF-8 文件；未指定时输出到标准输出。 |

以下示例只选取 `source`、`decorate` 步骤中状态为 `failed`，且日志包含 `timeout` 的记录，并将 Markdown 保存到文件：

```sh
omniagent run-replay logs "$RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS" \
  --steps source decorate --status failed --keyword timeout \
  --format markdown --output "${TMPDIR:-/tmp}/omniagent-filtered-logs.md"
```

默认 JSON 结果包含运行摘要、筛选条件、匹配步骤数、`generated_output_paths` 成果文件路径和 `steps` 详情；每个步骤详情包含输入、输出、错误及产物引用位置。没有匹配步骤时，JSON 仍返回运行摘要且 `steps` 为空数组，Markdown 会显示未找到符合条件的步骤，并保留运行级成果路径及失败上下文。使用 `--output` 保存时，CLI 会在标准输出报告文件路径。日志可能包含任务输入、输出或错误中的敏感内容，分享导出文件前请先检查内容。

以下从头执行一个本地三步工作流：生成文本、加前缀并写入成果文件；随后查看运行历史、重放时覆盖输入，并核对两次运行各自的文件内容。所有工作流 fixture、运行记录、产物和成果文件均写在 `$TMPDIR` 下，无需模型密钥：

```sh
set -eu
REPO_ROOT="$PWD"
DEMO_DIR=$(mktemp -d "${TMPDIR:-/tmp}/omniagent-cli-replay.XXXXXX")
mkdir -p "$DEMO_DIR/fixtures"
WORKFLOW="$DEMO_DIR/fixtures/workflow.json"
RUNS="$DEMO_DIR/runs"
ARTIFACTS="$DEMO_DIR/artifacts"
cat > "$WORKFLOW" <<'JSON'
{
  "schema_version": 1,
  "id": "local-file-replay",
  "tasks": [
    {"id": "source", "payload": {"operation": "copy", "input": "原始内容"}},
    {"id": "decorate", "depends_on": ["source"], "payload": {"operation": "prefix", "prefix": "处理结果："}},
    {"id": "publish", "depends_on": ["decorate"], "payload": {"operation": "write_file", "filename": "result.txt"}}
  ]
}
JSON

cd "$DEMO_DIR"
SOURCE_JSON=$(PYTHONPATH="$REPO_ROOT/src" python3 -m omniagent.cli run-replay create \
  --workflow "$WORKFLOW" --runs "$RUNS" --artifacts "$ARTIFACTS")
SOURCE_RUN_ID=$(printf '%s' "$SOURCE_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
PYTHONPATH="$REPO_ROOT/src" python3 -m omniagent.cli run-replay history --runs "$RUNS"
SOURCE_SHOW=$(PYTHONPATH="$REPO_ROOT/src" python3 -m omniagent.cli run-replay show "$SOURCE_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
SOURCE_FILE=$(printf '%s' "$SOURCE_SHOW" | python3 -c 'import json, sys; print(json.load(sys.stdin)["steps"][-1]["output"]["path"])')
printf '原始成果：%s\n' "$SOURCE_FILE"
cat "$SOURCE_FILE"

REPLAY_JSON=$(PYTHONPATH="$REPO_ROOT/src" python3 -m omniagent.cli run-replay replay "$SOURCE_RUN_ID" \
  --input 'source="覆盖后的内容"' --runs "$RUNS" --artifacts "$ARTIFACTS")
REPLAY_RUN_ID=$(printf '%s' "$REPLAY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
PYTHONPATH="$REPO_ROOT/src" python3 -m omniagent.cli run-replay history --runs "$RUNS"
REPLAY_SHOW=$(PYTHONPATH="$REPO_ROOT/src" python3 -m omniagent.cli run-replay show "$REPLAY_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
REPLAY_FILE=$(printf '%s' "$REPLAY_SHOW" | python3 -c 'import json, sys; print(json.load(sys.stdin)["steps"][-1]["output"]["path"])')
printf '回放成果：%s\n' "$REPLAY_FILE"
cat "$REPLAY_FILE"
test "$SOURCE_FILE" != "$REPLAY_FILE"
```

`show` 的 `已生成成果路径` 和最后一步 `output.path` 可用于定位成果；这里用 `cat` 核对重放文件内容，并确认它与原运行文件路径不同。

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
SOURCE_RUN_ID=替换为已有运行编号

omniagent run-replay history --runs "$RUNS"
omniagent run-replay show "$SOURCE_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
REPLAY_JSON=$(omniagent run-replay replay "$SOURCE_RUN_ID" \
  --input 'research="The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
printf '%s\n' "$REPLAY_JSON"
REPLAY_RUN_ID=$(printf '%s' "$REPLAY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
omniagent run-replay show "$REPLAY_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
omniagent run-replay compare "$SOURCE_RUN_ID" "$REPLAY_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS"
```

重放结果中的 `source_run_id` 指向原运行，`run_id` 是新运行编号；两条记录的 `linked_runs` 也会显示关联关系。`compare` 会对照历史与新运行的状态及各步骤输入、输出。示例中的 `research` 输入对应仓库示例工作流；使用其他工作流时，请换成该运行中的步骤 ID 和 JSON 输入，若沿用原输入则删除 `--input` 行。完整示例见[已保存运行重放说明](examples/run-replay/README.md)。在仓库根目录运行以下命令可执行任务重放冒烟验证：

```sh
uv run python scripts/smoke_task_replay.py
```

要验证当前提交上的真实任务执行主路径，可运行专用回归冒烟脚本。脚本通过实际 CLI 创建三步工作流，执行完整输入覆盖重放和从 `decorate` 步骤开始的边界重放，再读取运行记录与文件成果；临时数据会在 `$TMPDIR` 中创建并于退出时清理。输出会包含验证时的 `head_sha`：

```sh
uv run python scripts/smoke_current_head_ci_recovery.py
```

完整重放会重新执行全部三步；边界重放复用成功的上游 `source` 步骤，仅执行 `decorate` 和 `publish`。脚本同时确认重放结果与源运行记录、成果文件相互隔离。

查看失败运行时，可用 `history --status failed --format text` 列出失败记录，再将运行编号传给 `show`。`show` 按步骤列出状态及输入、输出；`失败步骤` 列出失败或超时步骤的 ID、状态和错误，`错误摘要` 汇总这些错误，`已生成成果路径` 列出成功 `write_file` 步骤生成且可读取的文件路径：

旧运行记录若未保存某个失败步骤的错误，详情会显示“历史运行记录未保存错误信息”；没有失败或超时步骤时，`错误摘要` 显示“没有失败或超时步骤”。`已生成成果路径` 不会列出不存在或不可读取的文件。

```sh
FAILED_RUN_ID=替换为失败运行编号
omniagent run-replay history --runs "$RUNS" --status failed --format text
omniagent run-replay show "$FAILED_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
# 根据失败详情修复本地问题后，再预览续跑计划。
RESUME_PREVIEW=$(omniagent run-replay resume "$FAILED_RUN_ID" --preview \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
printf '%s\n' "$RESUME_PREVIEW"
# 检查计划后，CLI 会再次展示计划并请求确认。
omniagent run-replay resume "$FAILED_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS"
# 自动化执行时显式跳过确认：
omniagent run-replay resume "$FAILED_RUN_ID" --yes \
  --runs "$RUNS" --artifacts "$ARTIFACTS"
```

`resume --preview` 只读取已有运行记录，报告失败步骤及原因、已完成并会复用的步骤，以及本次续跑会执行的步骤；它不会执行任务，也不会修改运行记录或产物。先检查失败原因并修复对应的本地问题，再查看预览计划。正式运行 `resume` 时，CLI 会展示计划并请求确认；输入 `y` 或 `yes` 才会继续，其他输入或直接回车会取消，且不修改运行记录或产物。自动化执行可显式使用 `--yes` 跳过确认。正式续跑会在同一条运行记录中重试失败、超时或取消的步骤及其下游，并复用其余已成功步骤的结果，不会创建新的运行记录。输出中的 `run_id` 仍是原编号；恢复进度以简体中文写入标准错误，标准输出保留完整 JSON 结果。运行成功时，最终结果可在末端步骤的 `output` 中查看，再次运行 `show` 也能读取续跑后的状态与结果。

以下冒烟脚本通过真实 CLI 创建中断任务，确认预览前后运行记录和产物没有变化，再正式续跑并检查成功步骤未重跑、结果已保存。临时数据在 `$TMPDIR` 中创建并于退出时清理：

```sh
python scripts/smoke_resume_step_preview.py
```

以下冒烟脚本无需模型密钥，通过真实 CLI 创建三步本地任务，制造写文件失败、解除阻碍并恢复，验证成功步骤没有重跑且最终成果已保存。临时数据在 `$TMPDIR` 中创建并于退出时清理：

```sh
python scripts/smoke_task_resume.py
```

### 为失败运行创建关联重试

从真实任务运行记录中，用 `history --status failed` 找到失败运行 ID，再用 `show` 检查失败步骤、任务和原始输入。执行 `retry-failed` 前，CLI 会预览待执行步骤的配置 payload 和历史解析输入；旧记录未保存输入时显示“未记录”，依赖输入会在重试时根据本次依赖步骤结果重新解析。随后 CLI 会询问是否确认，默认选项为 `No`。确认后会创建关联的新运行，原运行记录保持不变，已成功步骤会复用。自动化场景可传入 `--yes` 跳过确认提示。预览中的输入和 payload 不会脱敏，请将输出视为敏感信息，分享前先检查。命令返回的新运行 ID 可用于查看两次运行的记录与结果。以下使用默认目录；若创建源运行时指定了其他目录，请替换为对应目录：

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
FAILED_RUN_ID=替换为失败运行编号
omniagent run-replay history --runs "$RUNS" --status failed
omniagent run-replay show "$FAILED_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
RETRY_JSON=$(omniagent run-replay retry-failed "$FAILED_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS" --yes --format json)
printf '%s\n' "$RETRY_JSON"
RETRY_RUN_ID=$(printf '%s\n' "$RETRY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["retry_run_id"])')
omniagent run-replay show "$FAILED_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
omniagent run-replay show "$RETRY_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
```

用于自动化时，可在命令中加入 `--yes`：

```sh
omniagent run-replay retry-failed "$FAILED_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS" --yes
```

在仓库根目录运行以下冒烟脚本验证失败步骤重试流程：

```sh
python scripts/smoke_retry_failed_step.py
```

以下端到端冒烟脚本使用隔离的本地任务记录，通过真实 CLI 验证失败运行重试、查看新旧结果以及保留原失败记录：

```sh
python scripts/smoke_failed_run_retry.py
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

同一详情页会并排显示当前运行和所选运行的状态、任务目标和最终结果，并列出参数差异。“阶段状态、输入、输出与耗时”按阶段 ID 对齐两次运行，也可从各阶段打开对应的运行详情。

某一侧缺少对应阶段时，该侧显示“此运行中没有对应阶段”。没有计时数据的阶段显示“暂无耗时记录”。运行缺少最终输出时，“最终结果”显示“未生成最终结果”，已有阶段的状态和输出仍可查看。

也可使用 `run-replay` CLI 比较已保存的工作流运行。先查看可用运行编号，再指定左右两侧的运行 ID：

```sh
RUNS=omniagent-runs
ARTIFACTS=omniagent-artifacts
LEFT_RUN_ID=替换为左侧运行编号
RIGHT_RUN_ID=替换为右侧运行编号

omniagent run-replay history --runs "$RUNS" --format text
omniagent run-replay compare "$LEFT_RUN_ID" "$RIGHT_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS" --format text
```

`--runs` 指向运行记录目录，`--artifacts` 指向对应的产物目录；默认分别为 `omniagent-runs` 和 `omniagent-artifacts`。比较会显示两次运行的状态、摘要、步骤计数，以及按步骤 ID 对齐的状态、输入、输出和耗时。步骤变化标签包括“有变化”“新增”“已移除”和“未变化”；某一侧没有对应步骤时，会显示“此运行中没有此步骤”。`--format` 支持 `text`（默认，适合终端阅读）、`json`（适合脚本处理）和 `markdown`；`--output` 可将 Markdown 比较报告保存到文件，且仅适用于 `--format markdown`。运行编号缺失时，命令会以退出码 2 返回错误，并在标准错误中提示“未找到运行记录 <运行编号>。”；记录无效或损坏时会提示“运行记录 <运行编号> 无效或已损坏。”，重复指定运行编号时会提示“运行 ID 不可重复：<运行编号>。”。

要导出简洁的 Markdown 比较报告，可将 `--format` 设为 `markdown` 并指定 `--output`。报告包含参与比较的运行状态、耗时、任务目标和最终结果，以及各次运行相对首个基准的步骤差异、状态、耗时和输入输出；导出后可直接查看文件：

```sh
REPORT=run-comparison.md
omniagent run-replay compare "$LEFT_RUN_ID" "$RIGHT_RUN_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS" --format markdown --output "$REPORT"
cat "$REPORT"
```

也可将三次或更多运行放入同一份报告。第一个运行 ID 是基准，后续每次运行都与它逐步比较。以下示例用本地工作流创建基准，再从基准重放两次并分别修改 `research` 输入，无需模型服务或密钥：

```sh
set -eu
DEMO_DIR=$(mktemp -d "${TMPDIR:-/tmp}/omniagent-compare-many.XXXXXX")
RUNS="$DEMO_DIR/runs"
ARTIFACTS="$DEMO_DIR/artifacts"

BASELINE_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
BASELINE_ID=$(printf '%s' "$BASELINE_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

FIRST_REPLAY_JSON=$(omniagent run-replay replay "$BASELINE_ID" \
  --input 'research="The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
FIRST_REPLAY_ID=$(printf '%s' "$FIRST_REPLAY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

SECOND_REPLAY_JSON=$(omniagent run-replay replay "$BASELINE_ID" \
  --input 'research="The launch moves to 2 July."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
SECOND_REPLAY_ID=$(printf '%s' "$SECOND_REPLAY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

omniagent run-replay compare "$BASELINE_ID" "$FIRST_REPLAY_ID" "$SECOND_REPLAY_ID" \
  --runs "$RUNS" --artifacts "$ARTIFACTS" \
  --format markdown --output "$DEMO_DIR/comparison.md"
cat "$DEMO_DIR/comparison.md"
```

报告会展示三次运行各自的状态、耗时、任务目标和最终结果，并按步骤列出两次重放相对基准的变化、状态、耗时、输入和输出。

将文件任务工作区中两次已结束运行的编号填入下列命令，用 `omniagent compare` 查看运行状态、任务说明、摘要、输入文件和产物。命令以只读方式读取历史运行数据。

```sh
LEFT_RUN_ID=替换为基准运行编号
RIGHT_RUN_ID=替换为对照运行编号

omniagent compare "$LEFT_RUN_ID" "$RIGHT_RUN_ID" --data-dir .folder_tasks
omniagent compare "$LEFT_RUN_ID" "$RIGHT_RUN_ID" --data-dir .folder_tasks \
  --format text --html comparison.html --notes '新版增加一条记录' --prefer right
```

`--data-dir` 指向保存这两次运行的文件任务数据目录，默认值为 `.folder_tasks`。`--format` 支持 `json`（默认，适合脚本处理）和 `text`（适合终端阅读）。`--html` 可另存便携式 HTML 报告，`--notes` 将备注记入本次比较，`--prefer` 可选择 `left`、`right` 或对应运行编号。

JSON 中的 `input_diffs` 和 `artifacts` 分别列出输入文件和产物的比较结果，`left_instruction` 和 `right_instruction` 是两侧保存的任务说明。`text` 格式在“输入对比”一节展示任务说明和输入文件差异。摘要为空时显示“（无摘要）”，两侧均无产物时显示“左右运行都没有记录产物。”

输入文件和产物按路径匹配，以左侧运行为基准，标出新增、删除、内容变化或未变化。记录中的文件无法读取时标为缺失。摘要和文本文件中的行级差异用 `-` 表示左侧的行，用 `+` 表示右侧的行。找不到运行记录时，命令返回退出码 `2`，并在标准错误中显示缺少的运行编号。

在仓库根目录运行以下冒烟脚本。脚本用本地 CSV 任务创建成功和失败的运行，核对状态、摘要、输入和产物差异，并验证真实失败运行的空结果以及运行记录或产物文件缺失时的中文提示。脚本还会比对命令执行前后的运行数据，退出时清理临时目录。

```sh
python scripts/smoke_run_output_compare.py
```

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
printf '运行记录：http://127.0.0.1:8765/run-replay\n首次运行编号：%s\n修订运行编号：%s\n' "$RUN1_ID" "$RUN2_ID"

omniagent folder-tasks web --host 127.0.0.1 --port 8765 --data-dir "$DEMO_DIR"
```

服务启动后，打开命令打印的运行记录地址。按编号打开首次运行详情，从“选择另一条运行”选定修订运行，点击“比较运行”。“最终结果”会并排列出 `publish` 的两份输出，分别是 `Launch update: The launch is scheduled for 18 June. [ready]` 和 `Revised launch: The launch moves to 25 June. [ready]`。比较成功后，可点击“预览比较 Markdown”先核对报告，再点击“下载比较 Markdown 报告”保存为 `.md` 文件。报告包含双方运行概览、比较摘要、任务目标、参数差异、最终结果，以及按步骤列出的状态、耗时、输入、输出和错误信息；文件名包含两侧运行编号，可用 Markdown 编辑器打开或归档。分享前请检查报告中是否含有不应公开的信息。

在仓库根目录运行以下命令，可启动真实应用并创建两次真实运行，通过 Chromium 验证从运行列表进入详情、选择对照运行、比较阶段、耗时及最终输出。随后脚本会在临时工作区中移除部分持久化数据，再次比较并断言缺失阶段、耗时和最终输出的中文提示。

```sh
python3 -m pip install -e '.[browser]'
python scripts/smoke_compare_runs.py
```

脚本会复用现有 Chromium，不会自动下载浏览器。用 `PLAYWRIGHT_BROWSERS_PATH` 指定浏览器缓存目录，或用 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定现有 Chromium 的可执行文件路径。冒烟脚本退出时会清理临时工作区。也可运行 `python scripts/smoke_workflow_run_diff.py`，验证成功与失败运行的参数、阶段状态、输出差异及失败阶段定位链接。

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

## 创建本地任务产物归档

`folder-tasks results bundle` 可将本地文件任务的一次已有运行保存为可离线阅读的 ZIP 交接包，不会重新执行任务。归档包含顶层 `index.html`，汇总任务说明、实际运行状态、已有步骤结果、已登记且当前可读取的成果链接，以及缺失或不可读取成果的列表；同时保留 `任务结果.md`（任务指令、状态、结果摘要和文档执行结果）、`文件清单.md`（成果路径、类型和大小）以及可供脚本读取的 `manifest.json`。可读取成果按相对路径保存，无需逐个指定成果编号。`RUN_ID` 应替换为该次运行编号，`--data-dir` 必须指向创建该运行时使用的数据目录，而不是 `run-replay` 的 `--runs` 目录。

先查看可用成果，再创建归档并检查包内文件与中文清单：

```sh
omniagent folder-tasks artifacts list RUN_ID --data-dir .folder_tasks
omniagent folder-tasks results bundle RUN_ID 任务交接包.zip --data-dir .folder_tasks
python3 -m zipfile -l 任务交接包.zip
python3 -m zipfile -e 任务交接包.zip 任务交接包
```

解压后，直接用浏览器打开顶层 `任务交接包/index.html`（`file://` 本地文件地址），无需启动工作区、HTTP 服务或模型服务。移动时保留整个解压目录及其内部结构，仍可离线阅读交接页并访问包内成果。

交接页和文件清单用于核对实际归档内容；未登记的文件不会打包，已登记但丢失或不可读取的成果会列为缺失。即使运行失败或尚未完成，也可归档当时已有的步骤结果及可读取成果；导出成功不代表任务已完成或执行成功。若没有可读取成果，命令仍以退出码 `0` 保存 `index.html` 和上述三个说明、清单文件，并明确说明无产物。这只表示任务记录已保存，不表示已生成成果。归档不会扫描工作区，也不会额外收集原始会话、环境变量或凭据；已登记成果文件按原样复制，分享前仍须检查成果自身是否含有敏感内容。若只需交付部分文件并填写交付说明，请使用下方的成果交付包命令。

在仓库根目录运行以下无模型 smoke 验证，并将证据保存到指定目录：

```sh
python3 scripts/smoke_task_handoff_bundle.py --output-dir /tmp/omni-task-handoff-evidence
```

[本轮核验记录](docs/task-handoff-bundle-verification.md) 提供正式 CLI 实跑日志及可直接解压检查的合成 ZIP，覆盖中文嵌套路径、移动后的离线链接、未完成状态和缺失成果提示。

## 导出成果交付包

CLI 可将一次运行中已登记且当前可读取的成果打包为 ZIP。即使运行最终失败，只要其中已有成果仍已登记且可读取，也可导出；此操作不会重新运行工作流。先列出成果，再将目标成果的 `artifact_id` 传给导出命令：

```sh
RUN_ID=替换为运行编号
DATA_DIR=.folder_tasks
omniagent delivery list "$RUN_ID" --data-dir "$DATA_DIR"
omniagent delivery export "$RUN_ID" "成果交付包.zip" \
  --artifact-id ARTIFACT_ID --package-name "成果交付包" \
  --note "请核对本次交付内容。" --data-dir "$DATA_DIR"
```

可重复指定 `--artifact-id` 选择多个文件。ZIP 包含中文 `交付说明.md`、`文件清单.md` 和所选成果，并保留成果的相对路径；未选中的成果以及未登记或已不可读取的文件不会打包。也可用 `--note-file` 从 UTF-8 文件读取交付说明。完整示例见[可下载交付包说明](examples/delivery_bundles/README.zh-CN.md)。

## 导出运行报告

打开浏览器工作区的“运行记录”，进入某次运行详情页后，可点击“预览 Markdown 报告”在线查看，也可点击“下载 Markdown 报告”或“下载 HTML 报告”导出。HTML 文件可直接用浏览器预览；Markdown 文件可用 VS Code 等编辑器打开。命令行也可将 `run-replay` 保存的运行记录导出到指定路径。网页工作区和 `run-replay` 使用不同的运行数据目录，完整命令示例见[报告导出指南](docs/run-report-export.md)。

Markdown 报告为 UTF-8 文本，包含运行编号、状态、创建时间、耗时、任务目标（如有）、参数摘要、最终结果，以及失败步骤和错误摘要；步骤详情按日志列表当前的步骤、状态、级别和关键词筛选条件生成，筛选后仍保留运行级信息和失败上下文。输入、输出、错误和重试信息以可读文本呈现，步骤输入输出使用代码块并可折叠。日志和报告仅来自运行记录中已保存的数据，不包含未捕获的 `stdout` 或 `console` 日志。报告会移除环境变量映射，并遮盖凭据类字段及常见凭据赋值（如 API key、令牌、密码、Cookie 和授权信息）；token 用量统计字段会保留。脱敏不等于匿名化，分享前仍应检查报告内容。

本地文件任务可使用 `folder-tasks results report` 导出 Markdown 运行报告，报告包含运行状态、结果摘要和当前可读取成果的本地存储位置；没有可用结果时也会附上排查提示。`--data-dir` 应指向该运行使用的数据目录：

```sh
omniagent folder-tasks results report RUN_ID 报告.md --data-dir .folder_tasks
```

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

运行报告包含任务摘要、输入、各步骤的状态与输入输出，以及最终结果；对于已重试的步骤，报告也会列出各次尝试的状态、错误和输出，重试记录还会显示开始与结束时间。导出时会省略环境变量映射，并脱敏凭据类字段和值；分享前仍请检查报告中是否有不应公开的信息。可在本仓库运行以下命令，验证报告生成：

```sh
python3 -m pytest tests/test_run_reports.py -q
```

也可运行以下端到端冒烟：脚本通过真实 `run-replay` CLI 创建本地运行记录，再用 `run-report` 分别导出 Markdown 和 HTML。脚本会核验运行详情、报告中的任务目标、每个阶段的成功状态与实际输出、最终结果、CLI 回显的报告路径，并检查运行记录和报告没有泄露环境变量名或哨兵值；无需模型服务或密钥，临时数据在结束时自动清理（使用 `$TMPDIR`，未设置时使用系统临时目录）。

```sh
python scripts/smoke_run_report_export.py
```

示例报告：[合成数据 Markdown 示例](examples/run-reports/synthetic-workflow-report.md) · [Markdown](examples/run-reports/launch-brief.md) · [HTML](examples/run-reports/launch-brief.html)

## 故障排查

- `omniagent: command not found`：确认已在当前 Python 环境执行 `python3 -m pip install -e .`；也可按上文使用 `PYTHONPATH=src python3 -m omniagent.cli ...` 从仓库根目录运行。
- `ModuleNotFoundError: omniagent`：确认当前目录是仓库根目录，并使用 `PYTHONPATH=src` 源码运行方式，或在当前 Python 环境安装项目。
- `ruff check .` 报错：保留仓库现有 Ruff 规则，根据输出中的文件、行号和规则修复代码或配置；不要通过忽略文件、禁用规则或跳过检查消除告警。修复后运行 `ruff check . && python -m pytest -q`，再运行 `python scripts/smoke_task_run_recipe.py` 核对本地配方 CLI 流程。
- 任务回放冒烟失败：检查输出中的失败子命令和断言；脚本使用隔离临时数据，不依赖模型密钥或网络服务。确认 `TMPDIR` 可写后重试，并以输出中的 `head_sha` 对照需要验证的提交。
- 浏览器无法连接或提示端口已占用：确认工作区进程仍在运行；启动时改用 `--port 8766`，并在浏览器访问 `http://127.0.0.1:8766/`。
- 工作流失败：在运行详情查看失败步骤和错误信息。修复环境问题后可重试失败步骤；若需修改输入或工作流配置，使用“使用原参数重跑”创建新运行。模型服务相关任务还需配置对应服务商凭据；纯本地示例和 `--offline` 快速验证无需模型服务或密钥。

## 文档与开发

- [完整使用指南](docs/user-guide.md)：工作区、工作流、文件处理、CLI 与 Python 示例。
- [报告导出指南](docs/run-report-export.md)：网页下载、CLI 导出和报告内容说明。
- [架构边界与冷启动审计](docs/architecture-audit.md)：架构/API/CLI 边界、风险与验证。

在仓库根目录、并已按“环境与安装”设置临时 `uv` 环境的终端中运行基础开发检查：

```sh
uv run ruff check . && uv run pytest -q
```

完整 CI（包括 Rust 检查）见 [工作流定义](.github/workflows/ci.yml)。
