# 任务离线交接包核验记录

核验日期：2026 年 12 月 21 日。

本次修复删除了 Ruff `UP012` 报告的三处冗余 UTF-8 编码参数，并修复冒烟脚本读取任务指令及遍历成果记录的错误。未删除、跳过或放宽现有测试、检查和工作流。

## 合成样例与正式 CLI 日志

仓库内保留以下可直接核验的证据：

- [合成交接 ZIP](evidence/task-handoff-bundle/handoff.zip)：正式归档 CLI 的原始输出，不是手工拼装的压缩包。
- [完整冒烟报告](evidence/task-handoff-bundle/result.json)：包含正式 CLI 参数、退出码、标准输出、浏览器检查和 ZIP 条目。
- [CLI 标准输出](evidence/task-handoff-bundle/cli.stdout.txt)与 [CLI 标准错误](evidence/task-handoff-bundle/cli.stderr.txt)：后者为空。

样例仅使用两份合成 CSV（华北 12、华南 23）。脚本先实际执行本地 CSV 合并任务，再登记中文嵌套成果 `交付资料/项目总结.md`，同时声明但不生成 `交付资料/待补充.pdf`。为验证未完成提示，脚本在保留已有成果后将该合成运行持久化为 `failed`；这不是一次真实业务失败。

实跑命令（复核时请使用尚不存在的输出目录）：

```sh
PATH=/tmp/omni-ci-venv/bin:$PATH TMPDIR=/tmp/oh \
  python scripts/smoke_task_handoff_bundle.py --output-dir /tmp/oh/handoff-r3-final
```

脚本通过子进程调用的正式 CLI：

```text
/tmp/omni-ci-venv/bin/python -m omniagent.cli folder-tasks results bundle 051a696c599b4709 /tmp/oh/handoff-r3-final/handoff.zip --data-dir /tmp/oh/handoff-r3-final/data
退出码：0
标准输出：任务成果归档已导出：/tmp/oh/handoff-r3-final/handoff.zip
标准错误：空
```

报告中的 `/tmp/oh/` 路径为生成证据时的实际临时路径，不是包内链接，也不是阅读 ZIP 的前提。ZIP 和原始日志已另外保存在仓库中，不依赖这些临时目录。

## 解压、移动与离线阅读

在仓库根目录执行：

```sh
python -m zipfile -t docs/evidence/task-handoff-bundle/handoff.zip
python -m zipfile -l docs/evidence/task-handoff-bundle/handoff.zip
python -m zipfile -e docs/evidence/task-handoff-bundle/handoff.zip /tmp/任务交接-原目录
mv /tmp/任务交接-原目录 /tmp/任务交接-已移动
```

然后用浏览器打开 `/tmp/任务交接-已移动/index.html`，无需启动服务或联网。移动时必须保留整个解压目录。包内应有以下九个文件：

```text
index.html
任务结果.md
文件清单.md
manifest.json
summary.md
combined.csv
chart.svg
chart.png
交付资料/项目总结.md
```

核验结果：

- 顶层页面显示运行状态“失败（failed）”及“任务尚未成功完成”，明确区分“归档成功”和“任务完成”。
- 中文嵌套成果保留原始路径和字节；解压目录移动后，真实 Chromium 通过 `file://` 打开索引并逐个访问全部成果链接。
- Chromium 将 CSV 作为下载处理；脚本等待真实下载完成，并验证下载内容与成果原始字节一致，不以空白页代替成功。
- 缺失成果 `交付资料/待补充.pdf` 在页面、任务结果、文件清单及 JSON 清单中明确列出，原因为“已声明，但未生成或未登记可读取的成果文件”；不会伪造文件或下载链接。
- 浏览器外部网络请求、控制台错误和页面脚本异常均为零。
- 合成环境凭据及未登记的诱饵文件没有进入 ZIP；所有样例内容均为合成数据，不含真实客户资料或真实凭据。

冒烟脚本依赖可用的 Chromium 和 Playwright；已有缓存可通过 `PLAYWRIGHT_CHROMIUM_EXECUTABLE` 指定。脚本不会自动安装浏览器，也不调用模型服务。
