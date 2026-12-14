# 修改输入并重放已保存的运行

本地示例先执行并保存一个三步工作流，再预览修改输入后的重放计划，最后重新执行已保存的配置。重放会创建关联原记录的新运行，各步骤生成独立产物，不会覆盖原运行。示例的任务目标是“整理产品发布信息，生成可发布的简报。”，仅使用本地操作，无需模型服务或密钥。

在仓库根目录安装 CLI 并运行示例，临时数据写入 `$TMPDIR`（未设置时使用 `/tmp`）：

```sh
set -eu
python3 -m pip install -e .
DEMO_DIR=$(mktemp -d "${TMPDIR:-/tmp}/omniagent-replay.XXXXXX")
RUNS="$DEMO_DIR/run-replay"
ARTIFACTS="$DEMO_DIR/run-replay-artifacts"
SOURCE_JSON=$(omniagent run-replay create \
  --workflow examples/run-replay/workflow.json \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
SOURCE_RUN_ID=$(printf '%s' "$SOURCE_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')

omniagent run-replay show "$SOURCE_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
omniagent run-replay plan "$SOURCE_RUN_ID" \
  --input 'research="The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS"

REPLAY_JSON=$(omniagent run-replay replay "$SOURCE_RUN_ID" \
  --input 'research="The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS")
printf '%s\n' "$REPLAY_JSON"
REPLAY_RUN_ID=$(printf '%s' "$REPLAY_JSON" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])')
omniagent run-replay show "$REPLAY_RUN_ID" --runs "$RUNS" --artifacts "$ARTIFACTS"
```

`plan` 会在执行前显示已保存的工作流配置与拟修改的 `research` 输入。重放结果中的 `run_id` 标识新运行，`source_run_id` 关联原运行。修改后的输入会传递到 `draft` 和 `publish`；新的 `draft` 输出为 `Launch update: The launch moves to 25 June.`，最终 `publish` 输出为 `Launch update: The launch moves to 25 June. [ready]`。

如果只需从某个步骤及其下游开始重放，仍可使用 `--step STEP --input JSON` 边界模式：

```sh
omniagent run-replay replay "$SOURCE_RUN_ID" \
  --step research --input '"The launch moves to 25 June."' \
  --runs "$RUNS" --artifacts "$ARTIFACTS"
```

如需在浏览器并排比较任务目标与最终结果，参阅根目录 README 的“并排比较工作流运行”。使用同一个 `--data-dir "$DEMO_DIR"` 启动工作区后，打开原运行详情，在“比较其他运行”面板选择新运行并点击“比较运行”。本例重放保留任务目标，但最终结果不同；失败运行则可能没有最终结果。
