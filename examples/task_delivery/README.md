# 从 CSV 任务到交付 ZIP

用两份合成 CSV 运行一个任务，在网页预览成果，再只选择摘要和合并表导出交付包。全部生成文件保存在临时目录，不改动示例输入。

前提：在仓库根目录使用 Bash，Python 3.12+，并已按主 README 的安装步骤设置临时环境、安装本项目，可以运行 `uv run omniagent --help`。后续命令继续在同一终端执行。本例无需模型密钥。

## 1. 运行任务

```bash
OUTPUT="$(mktemp -d "${TMPDIR:-/tmp}/omniagent-task-delivery.XXXXXX")"
export OUTPUT
uv run omniagent file-tasks run \
  --file examples/task_delivery/一月.csv \
  --file examples/task_delivery/二月.csv \
  --instruction-file examples/task_delivery/instruction.md \
  --out "$OUTPUT" --execution local
RUN_ID="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))["run_id"])' "$OUTPUT/manifest.json")"
export RUN_ID
printf '临时输出目录：%s\n运行编号：%s\n' "$OUTPUT" "$RUN_ID"
```

成功时命令输出 `"status": "completed"`。`$OUTPUT` 中应有 `summary.md`、`combined.csv`、`chart.svg`、`chart.png`。摘要应显示合并总行数 **3**、数量合计 **6**、金额合计 **35**；合并表含 `商品,数量,金额,source_file` 四列。

## 2. 在网页预览并选择交付成果

继续在同一终端启动正式网页入口：

```bash
printf '详情页后缀：/folder-tasks?run_id=%s\n' "$RUN_ID"
uv run omniagent folder-tasks web --data-dir "$OUTPUT/.runtime" --port 0
```

启动后终端会打印带**实际端口**的网址。保留该端口，将路径换成上方打印的详情页后缀，打开 `http://127.0.0.1:实际端口/folder-tasks?run_id=实际运行编号`。不要直接复制这里的占位文字，也不要使用固定端口。

1. 在本次运行的成果区展开 `summary.md`、`combined.csv`，核对摘要和三条记录；还可查看 `chart.svg`、`chart.png` 的图片预览。
2. 在“整理交付包”点击“清空选择”，只勾选 `summary.md`、`combined.csv`，不选两张图。
3. “压缩包名称”填写 `商品汇总交付包`，“交付说明”填写 `三条合成商品记录，金额合计35。`。
4. 核对“包内文件预览”，点击“下载 ZIP 交付包”。将浏览器下载位置设为第一步打印的临时输出目录，或启用下载前询问保存位置并另存至该目录。

下载的 `商品汇总交付包.zip` 应只包含 `summary.md`、`combined.csv`、`交付说明.md`、`文件清单.md`，不含图表。网页服务可在终端按 Ctrl+C 停止。任务自动生成的 `results.zip` 包含全部成果，不是这里选择两份成果后的交付包。

## 不开网页时：使用 CLI 导出相同交付包

在保留 `OUTPUT`、`RUN_ID` 的同一终端执行。先列出本次运行的成果，再按路径取得两个真实的 `artifact_id`，无需手填占位编号：

```bash
uv run omniagent delivery list "$RUN_ID" --data-dir "$OUTPUT/.runtime" > "$OUTPUT/artifacts.json"
cat "$OUTPUT/artifacts.json"
mapfile -t ARTIFACT_IDS < <(python3 - "$OUTPUT/artifacts.json" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    artifacts = json.load(source)
for path in ("summary.md", "combined.csv"):
    print(next(item["artifact_id"] for item in artifacts if item["path"] == path))
PY
)
SUMMARY_ID="${ARTIFACT_IDS[0]}"
COMBINED_ID="${ARTIFACT_IDS[1]}"
printf 'summary.md: %s\ncombined.csv: %s\n' "$SUMMARY_ID" "$COMBINED_ID"
uv run omniagent delivery export "$RUN_ID" "$OUTPUT/商品汇总交付包.zip" \
  --artifact-id "$SUMMARY_ID" --artifact-id "$COMBINED_ID" \
  --package-name "商品汇总交付包" --note "三条合成商品记录，金额合计35。" \
  --data-dir "$OUTPUT/.runtime"
python3 -m zipfile -l "$OUTPUT/商品汇总交付包.zip"
```

`--execution local` 是固定的本地 CSV 合并、数值汇总和图表生成能力，不会调用外部模型，也不解释任意自然语言任务。`instruction.md` 用于记录本例目标；修改其中的文字不会扩展本地执行能力。本例验证的是任务到成果选择和 ZIP 交付的闭环，不代表外部模型能力验证。
