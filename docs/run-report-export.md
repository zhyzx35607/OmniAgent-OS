# 导出工作流运行报告

OmniAgent-OS 可将已保存的工作流运行详情导出为 Markdown 或 HTML 文件。Markdown 适合放入仓库、知识库或归档目录；HTML 可用浏览器打开，也便于作为独立文件分享。

## 从网页工作区下载

打开本地工作区的运行详情页，在页面操作区选择“下载 Markdown 报告”“下载 HTML 报告”或“下载交接报告”。普通报告记录该次运行的输入、最终结果，以及各步骤的状态、耗时和输入输出；失败时也会显示可用的失败说明。HTML 中每个步骤的输入和输出可以展开或折叠查看。交接报告是供接手者阅读的精简 Markdown 摘要。

浏览器工作区的交接报告下载路由为 `/api/run-replay/{运行编号}/handoff.md`。下载后可直接在浏览器中打开 HTML 文件，或使用 Markdown 文件进行文本归档。网页工作区运行和 `run-replay` CLI 运行使用不同的数据目录。

## 从命令行导出

`omniagent run-report` 导出由 `omniagent run-replay` 保存的运行记录。下面的完整示例使用仓库自带的三步本地工作流创建一条运行记录，再导出 Markdown 和 HTML 报告；该工作流不调用外部模型服务。

先在仓库根目录安装命令行工具：

```sh
python3 -m pip install -e .
```

接着运行示例：

```sh
set -eu
: "${TMPDIR:?请先设置 TMPDIR，并将临时文件保存在该目录中}"

DEMO_DIR="$TMPDIR/omniagent-run-report-demo"
RUNS="$DEMO_DIR/runs"
ARTIFACTS="$DEMO_DIR/artifacts"
mkdir -p "$DEMO_DIR"

RUN_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" \
  --artifacts "$ARTIFACTS")
RUN_ID=$(printf '%s' "$RUN_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

omniagent run-report "$RUN_ID" \
  --format markdown \
  --output "$DEMO_DIR/$RUN_ID.md" \
  --runs "$RUNS" \
  --artifacts "$ARTIFACTS"

omniagent run-report "$RUN_ID" \
  --format html \
  --output "$DEMO_DIR/$RUN_ID.html" \
  --runs "$RUNS" \
  --artifacts "$ARTIFACTS"
```

报告会写入 `$DEMO_DIR`，命令也会在终端输出运行编号、格式和报告文件路径。导出某次已有运行时，将 `$RUN_ID` 替换为该运行的编号，并让 `--runs`、`--artifacts` 指向创建该记录时使用的目录。

`--format` 支持 `markdown` 和 `html`，默认格式为 Markdown；不提供 `--output` 时，文件名默认为 `omniagent-run-<运行编号>.md` 或 `omniagent-run-<运行编号>.html`。如果运行记录和产物保存在默认目录 `omniagent-runs/`、`omniagent-artifacts/`，可省略对应目录参数。

> 注意：`run-report` 的 `--runs` 与 `--artifacts` 面向 `run-replay` 的记录目录；它们不是网页工作区的 `--data-dir`。对于网页工作区中的运行，请从运行详情页下载报告。

## 导出交接报告

`--handoff` 将已保存的运行导出为交接用 Markdown。报告适用于成功、失败或超时的运行，导出过程仅读取运行记录，不会重试或重新执行工作流。下面的示例创建一次三步本地运行，再保存交接报告；工作流不调用外部模型服务。

```sh
set -eu
DEMO_DIR=$(mktemp -d "${TMPDIR:-/tmp}/omniagent-run-handoff.XXXXXX")
RUNS="$DEMO_DIR/runs"
ARTIFACTS="$DEMO_DIR/artifacts"
REPO_ROOT=$PWD
export PYTHONPATH="$REPO_ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

RUN_JSON=$(python3 -m omniagent.cli run-replay create \
  --workflow "$REPO_ROOT/examples/run-replay/workflow.json" \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
RUN_ID=$(printf '%s' "$RUN_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

python3 -m omniagent.cli run-report "$RUN_ID" --handoff \
  --runs "$RUNS" --artifacts "$ARTIFACTS" \
  --output "$DEMO_DIR/$RUN_ID-handoff.md"
```

若要导出已有运行，将 `$RUN_ID` 替换为运行编号，并让 `--runs`、`--artifacts` 指向创建该运行时使用的目录。省略 `--output` 时，交接报告写入当前目录。

交接报告包含任务目标、成功步骤的输出摘要、实际执行时间线、失败或超时步骤、错误摘要，以及当前可读取的文件产物路径。时间线只列出有实际开始记录的步骤，未执行的步骤不会显示为已执行。报告省略步骤输入、提示词、日志和环境变量映射，常见凭据字段及凭据赋值会脱敏。报告仍可能包含任务目标、输出摘要、错误文本、文件名和相对路径；脱敏不等于匿名化，分享前请检查这些内容，并确认所列文件适合接收者访问。

在仓库根目录安装工具后，可运行端到端冒烟脚本，验证成功和失败运行的 CLI 导出及报告内容。脚本无需模型服务或密钥：

```sh
python scripts/smoke_run_handoff_report.py
```

## 查看报告示例

- [Markdown 报告示例](../examples/run-reports/launch-brief.md)
- [HTML 报告示例](../examples/run-reports/launch-brief.html)

报告会包含本次运行输入、步骤输入输出和最终结果。分享前请检查内容，并移除不应公开的敏感信息。
