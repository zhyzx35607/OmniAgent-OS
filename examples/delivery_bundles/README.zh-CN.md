# 可下载交付包示例

`scripts/smoke_artifact_packet.py` 会启动真实的本地文件任务服务，使用没有密钥的 `local-text` 文本整理器和本地 CSV 合并器运行两组示例。脚本从运行登记的产物中选择文件，先请求预览与下载，再用网页 API 和 CLI 共用的打包实现导出 ZIP。

```bash
python3 scripts/smoke_artifact_packet.py --output-dir .smoke/delivery-bundles
```

`--output-dir` 会保留 `workspace/`、四个 ZIP 和 `verification.json`，便于继续打开网页查看运行详情。`verification.json` 记录了运行编号、选中的相对路径、排除的文件、SHA-256 和 ZIP 清单；其中文本示例使用 `results/报告/项目进展.md.result.md`，可以确认中文嵌套目录在 ZIP 中保持不变。

CLI 也可以直接查看和导出登记产物：

```bash
python3 -m omniagent.cli delivery list RUN_ID --data-dir .smoke/delivery-bundles/workspace
python3 -m omniagent.cli delivery export RUN_ID .smoke/delivery.zip \
  --artifact-id ARTIFACT_ID --package-name "项目进展交付包" \
  --note-file .smoke/delivery-bundles/文本交付说明.txt \
  --data-dir .smoke/delivery-bundles/workspace
```

导出的 ZIP 含中文 `交付说明.md` 和 `文件清单.md`，清单只列用户选择的成果；成果文件的路径都是相对路径。
