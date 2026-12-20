# 运行结果对比复审记录

本记录对应“在任务详情对比两次运行结果，看清输出具体改了什么”第三轮复审，日期为 **2026-12-20**。本轮只补充中文空状态断言、从任务详情完成比较的全页截图和可追溯的交付证据；不重写比较实现、不放宽既有断言或权限边界。

## 一、两个任务提交的完整差异

完整补丁由 `git diff --binary --full-index` 生成，保留所有文件和完整对象标识，不是摘录；可直接与仓库历史逐字节复核。

| 提交 | 比较区间 | 完整差异 | 总计 |
| --- | --- | --- | --- |
| 第一轮 `1c314f28737a7e8d1884251ab3d3caa2bb3bc4d8` | `85b7c6b` → `1c314f2` | [01-1c314f2.patch](evidence/run-result-comparison/01-1c314f2.patch) | 8 个文件，+929 / -62 |
| 第二轮 `ad8dfd3aed09273e099f750cbb6a0e6ae316ee44` | `1c314f2` → `ad8dfd3` | [02-ad8dfd3.patch](evidence/run-result-comparison/02-ad8dfd3.patch) | 6 个文件，+280 / -39 |

全部改动文件及增删行数如下，未省略 CI、既有测试或文档：

| 文件 | 第一轮 + / - | 第二轮 + / - | 改动说明 |
| --- | --- | --- | --- |
| `.github/workflows/ci.yml` | 12 / 1 | 0 / 0 | 安装浏览器依赖、导出 Chromium 路径、接入真实浏览器冒烟 |
| `README.md` | 20 / 1 | 2 / 2 | 使用说明、验证命令、证据索引 |
| `docs/user-guide.md` | 20 / 7 | 2 / 2 | 任务详情操作路径、比较行为、证据说明 |
| `scripts/smoke_run_result_comparison.py` | 494 / 0 | 149 / 26 | 真正执行本地任务并通过浏览器核对输入、输出、产物及只读性 |
| `src/omniagent/folder_tasks/web/result_compare.js` | 46 / 17 | 0 / 0 | 状态、完成时间、已保存输入、中文状态及可展开的逐行差异 |
| `src/omniagent/result_compare/core.py` | 208 / 32 | 3 / 9 | 读取持久化记录、只读 SQLite、保存时请求、路径约束；统一末尾换行差异 |
| `tests/test_result_compare.py` | 101 / 4 | 67 / 0 | 强化既有精确断言，补充换行、历史只读和路径边界回归 |
| `tests/test_result_compare_web.py` | 28 / 0 | 57 / 0 | 强化既有 API 测试，验证二进制下载、跨运行拒绝及原记录不变 |

复核补丁的命令：

```bash
git diff --binary --full-index 85b7c6b 1c314f2 | cmp - docs/evidence/run-result-comparison/01-1c314f2.patch
git diff --binary --full-index 1c314f2 ad8dfd3 | cmp - docs/evidence/run-result-comparison/02-ad8dfd3.patch
```

### CI 的确切变化

第一轮保留原有工作流命令，将 `python -m pip install -e '.[dev]'` 改为 `python -m pip install -e '.[dev,browser]'`，新增：

```bash
python -m playwright install --with-deps chromium
python - <<'PY' >> "$GITHUB_ENV"
from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    print(f"PLAYWRIGHT_CHROMIUM_EXECUTABLE={playwright.chromium.executable_path}")
PY
```

并在既有 `smoke_run_output_compare.py` 后新增 `python scripts/smoke_run_result_comparison.py`。第二轮及本轮没有再修改 CI 配置。

### 既有测试断言如何加强

- `test_path_matching_text_diff_images_and_persisted_choice`：从仅检查 `-old line` / `+new line` 子串，改为精确匹配完整 unified diff（文件头、行号和全部内容）；保留持久化偏好/备注断言，补充交换方向后的左右标识、增删状态及完整反向 diff。
- 原 `test_saved_document_run_includes_original_input_and_only_recorded_metrics` 更名并扩展为 `test_saved_document_run_reads_legacy_and_active_history_without_side_effects`：分别传入/不传入 manager，禁止调用 `get_run`、`result_text`、`_reconcile_approvals`、`_launch`；检查原输入、输出、记录指标、重开结果、六种未完成状态被拒绝，并比较全部运行文件的字节与 `mtime_ns`。
- 既有 `test_workspace_saves_and_reopens_comparison_notes_preference_and_html`：保留备注、偏好、重开、HTML 导出断言，增加上述 manager 禁用检查和原记录快照一致性。
- 既有 `test_workspace_compares_workflow_inputs_outcomes_and_links`：补充两侧保存状态、完成时间的 API 断言，没有删除输入、输出及链接断言。
- 第二轮新增六组末尾换行情形，输出与同路径产物均精确匹配 diff，包括 `\ No newline at end of file`；另覆盖父目录、绝对路径、符号链接逃逸、二进制完整下载内容和响应头、跨运行下载/预览 404。
- 本轮只在浏览器二进制夹具用例增加“**两次运行都没有可比较的文本输出。**”的显式断言，并保存一张完成比较后的全页截图。

## 二、任务详情接入不是本轮新造的入口

以下接线在两个任务提交之前已存在，不将其误报为本轮新实现：

1. `src/omniagent/folder_tasks/web/index.html` 加载 `result_compare.js`，任务详情内有 `#compare-current`（“与其他运行对比”），页面内有 `#comparison-view`。
2. `src/omniagent/folder_tasks/web/app.js` 的详情渲染为按钮写入当前 `run_id`，并按既有状态规则控制可见性。
3. `result_compare.js` 的按钮事件把当前运行预填到左选择框，聚焦右选择框并滚动到比较区域；“比较运行”通过 `POST /api/result-comparisons` 创建比较，再显示结果。

第一轮增强的是这个既有页面内的比较展示及只读数据读取。本轮实跑从真实任务详情点击入口完成比较，未用直接调用 API 代替入口验证。

## 三、同一组真实运行、日志和截图

证据目录：[evidence/run-result-comparison/](evidence/run-result-comparison/)。这组浏览器冒烟在 **2026-12-20 22:36:19–22:37:03 UTC** 成功完成；下列 ID、截图、响应和日志来自同一次调用，未混用后续 CI 重跑的运行标识。

| 角色 | 真实运行标识 | 保存的完成时间（Unix 秒） | 结果 |
| --- | --- | --- | --- |
| 左侧基线 | `c3631ca0f8644e1f` | `1797806179.824074` | completed；4 个产物 |
| 右侧修改版 | `bcc08b81e4074203` | `1797806179.8306208` | completed；2 个产物 |
| 同输入再次执行 | `7e6eadd184904e19` | `1797806180.2069497` | completed；与基线内容相同 |

三次均通过 `FolderTaskManager.start_run(..., execution='local')` 并等待完成，执行本地 CSV 合并，不是写入“成功”状态来冒充执行。`dddddddddddddddd` / `eeeeeeeeeeeeeeee` **仅是单独写入的二进制保存态夹具，不是真实运行**，只验证无法内联预览、空文本输出、下载及跨运行拒绝。

成功日志：[script.log](evidence/run-result-comparison/script.log)；服务请求：[server.log](evidence/run-result-comparison/server.log)；保存态：[run-records.json](evidence/run-result-comparison/run-records.json)；校验结果：[summary.json](evidence/run-result-comparison/summary.json)。日志包含：

```text
Real local run c3631ca0f8644e1f completed at 1797806179.824074
Real local run bcc08b81e4074203 completed at 1797806179.8306208
Opened the real run detail and clicked 与其他运行对比
Task detail completed comparison full-page screenshot saved
Read-only check passed: bytes AND mtime_ns unchanged for all 28 persisted files
Result comparison smoke PASSED
```

以上为日志节选；完整行、时间和后缀见链接文件。

### 从详情完成比较的截图

实际操作：打开基线详情 → 点击“与其他运行对比” → 确认左侧已预填基线 ID → 选择右侧修改版 → 点击“比较运行” → 展开输出与同路径产物的逐行差异。

- [入口处任务详情截图](evidence/run-result-comparison/run-detail.png)
- **[从任务详情完成比较后的全页截图](evidence/run-result-comparison/detail-comparison-forward.png)**（包含任务详情及页面内比较区）

为便于直接读清差异，以下嵌入同一页面的比较区截图；全页图没有替代这张可读裁图：

![从任务详情发起的正向比较，展示真实运行标识、展开的文本差异和产物增删](evidence/run-result-comparison/forward-comparison.png)

补充：[交换方向](evidence/run-result-comparison/reverse-comparison.png)、[重复执行内容不变](evidence/run-result-comparison/unchanged-comparison.png)、[二进制夹具中文空状态](evidence/run-result-comparison/binary-fixture-comparison.png)。共六张截图。

## 四、复审检查结果

### 逐行文本差异与同路径产物

完整响应：[正向](evidence/run-result-comparison/forward-comparison.json)、[反向](evidence/run-result-comparison/reverse-comparison.json)、[内容相同](evidence/run-result-comparison/unchanged-comparison.json)、[二进制夹具](evidence/run-result-comparison/binary-fixture-comparison.json)。脚本先逐字节核对预设 CSV / Markdown 完整内容，再在浏览器断言确切的 `+` / `-` 行，不只断言“有变化”。

输入 `part-a.csv`：

```diff
--- left/part-a.csv
+++ right/part-a.csv
@@ -1,3 +1,3 @@
 item,amount
-Alpha,10
-Beta,20
+Alpha,pending
+Beta,revised
```

同路径产物 `combined.csv`：

```diff
--- left/combined.csv
+++ right/combined.csv
@@ -1,4 +1,4 @@
 item,amount,source_file
-Alpha,10,part-a.csv
-Beta,20,part-a.csv
+Alpha,pending,part-a.csv
+Beta,revised,part-a.csv
 Gamma,5,part-b.csv
```

`summary.md` 的数值汇总由 ``- `amount`：35`` 变为 `- 无`，其 diff 行为 ``-- `amount`：35`` / `+- 无`；文本输出也同时包含上述汇总及 Alpha/Beta 的确切变化。输入 `part-b.csv` 保持不变。

| 逻辑路径 | 正向：基线 → 修改版 | 交换方向后 | 同输入再次执行 |
| --- | --- | --- | --- |
| `combined.csv` | changed，展示逐行差异 | changed，差异正负反转 | unchanged |
| `summary.md` | changed，展示逐行差异 | changed，差异正负反转 | unchanged |
| `chart.svg` | removed，仅左侧存在 | added，仅右侧存在 | unchanged |
| `chart.png` | removed，仅左侧存在 | added，仅右侧存在 | unchanged |

图片预览实际加载成功（`naturalWidth > 0`），不存在一侧显示中文说明。匹配依据是相同逻辑路径，不是不同运行的内部 artifact ID。二进制夹具的 `payload.bin` 为 changed，不伪造文本 diff，下载字节与预设内容一致。

### 中文空状态

本次浏览器显式断言覆盖：

- “两次运行的输入内容相同。”
- “两次运行的文本输出相同。”
- “此运行没有该产物。”
- “此文件格式无法在线预览。”
- “两次运行都没有可比较的文本输出。”

不把未实跑的分支写为已验证：例如“两次运行都没有登记产物。”没有在这组浏览器场景单独覆盖。

### 原始记录不变

比较前后逐文件核对 `runs/` 内 **28 个已保存文件、合计 9,809 字节**，同时比较完整字节和 `mtime_ns`，覆盖三次真实运行及两个明确标注的夹具；`summary.json` 保存逐文件 SHA-256、大小和原始修改时间，结论为 `run_file_bytes_and_mtimes_unchanged: true`。

核心读取使用保存文件及只读 SQLite（`mode=ro`），不调用可能协调/启动运行的 manager 方法。比较结果、备注和偏好允许写入独立的比较存储；“原始记录不变”不等于“服务完全没有写入”。临时浏览器服务最终已停止，退出码 `-15` 为脚本发出 SIGTERM；浏览器无 `console.error`、`pageerror` 或 HTTP 5xx。

### 既有权限边界

- 保持现有**本地单用户工作区/服务**模型；本任务没有新增身份认证、RBAC 或多租户隔离，不能据此声称具备这些能力。
- 保存路径经 `_saved_path` 检查，拒绝父目录、绝对路径和越界符号链接。测试确认比较、列表及重开响应不泄露工作区外文件内容，原文件字节和时间不变。
- 预览/下载沿用已登记的 run/artifact 关联；把另一运行的 artifact ID 拼入当前运行的下载/预览 URL，均返回 **404**。浏览器与 Web 测试均检查这条边界。
- 比较存储仅接受 `completed` / `failed` 终态历史，拒绝运行中等非终态记录，不触发执行或审批协调；详情入口沿用既有可见性规则，本轮未改动。

## 五、逐字执行 CI 与证据脱敏

工作流唯一文件为 `.github/workflows/ci.yml`，SHA-256：

```text
489fa8f7cfa0b19573c772f1f01aadac9112b14442b70a1d4a0b764391e1c64d
```

本地逐字重放工作流每个 `run` 块，保留 `working-directory`、`bash -eo pipefail`、`$GITHUB_ENV` 和成功/失败条件；checkout 与 setup-python 由当前检出及 Python 3.12 虚拟环境提供。此项是**本地验证**，不是 GitHub 托管 CI 的成功声明。最终完整日志与结果在重放结束后归档。

证据仅使用脚本生成的 Alpha/Beta/Gamma 示例，无用户生产数据。`script.log` 的两处机器临时绝对路径统一替换为 `<EVIDENCE_DIR>`；运行 ID、完成时间、文件内容/校验值、请求状态、截图和两个历史补丁不改写。`summary.json` 中的哈希针对原运行文件，而非脱敏后的日志。后续 CI 日志的环境路径替换及密钥检查结果随最终日志记录；不提交虚拟环境、依赖缓存或完整运行目录。
