# 工作流运行比较（共 3 次）

- 基准运行：56944e5d90004815a2518881c3289148（所有差异均相对首个运行）

## 运行概览

| 项目 | 56944e5d90004815a2518881c3289148（基准） | 2bad6c8d40e54e6fa38e690e3d83a0a3 | e53726c9e4184bafbe701599d0aea21d |
| --- | --- | --- | --- |
| 运行状态 | 成功 | 成功 | 成功 |
| 总耗时（秒） | 1.5 | 2.5 | 3.5 |
| 任务目标 | Baseline objective | Candidate one objective | Candidate two objective |
| 最终结果 | {"outputs": {"changed": "before", "removed": "gone", "stable": "same"}, "status": "succeeded"} | {"outputs": {"added": "new", "changed": "after", "stable": "same"}, "status": "succeeded"} | {"outputs": {"changed": "final", "stable": "same", "third-only": "extra"}, "status": "succeeded"} |
| 运行详情 | /run-replay/56944e5d90004815a2518881c3289148 | /run-replay/2bad6c8d40e54e6fa38e690e3d83a0a3 | /run-replay/e53726c9e4184bafbe701599d0aea21d |
| 比较摘要 | 基准运行 | 有差异 | 有差异 |
| 步骤差异 | 基准运行 | 有变化：1，新增：1，移除：1 | 有变化：1，新增：1，移除：1 |
| 任务目标差异 | 基准运行 | 有差异 | 有差异 |
| 最终结果差异 | 基准运行 | 有差异 | 有差异 |
| 参数差异 | 基准运行 | 5 | 5 |
| 失败步骤 | 基准运行 | 0 | 0 |

## 按步骤对齐（相对基准）

| 步骤 | 56944e5d90004815a2518881c3289148（基准） | 2bad6c8d40e54e6fa38e690e3d83a0a3 | e53726c9e4184bafbe701599d0aea21d |
| --- | --- | --- | --- |
| changed | {"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "before", "operation": "copy"}}, "输出": "before"} | 有变化；差异字段：输入, 输出<br>{"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "after", "operation": "copy"}}, "输出": "after"} | 有变化；差异字段：输入, 输出<br>{"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "final", "operation": "copy"}}, "输出": "final"} |
| removed | {"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "gone", "operation": "copy"}}, "输出": "gone"} | 已移除；差异字段：步骤<br>此运行中没有此步骤 | 已移除；差异字段：步骤<br>此运行中没有此步骤 |
| stable | {"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "same", "operation": "copy"}}, "输出": "same"} | 未变化；差异字段：无<br>{"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "same", "operation": "copy"}}, "输出": "same"} | 未变化；差异字段：无<br>{"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "same", "operation": "copy"}}, "输出": "same"} |
| added | 此运行中没有此步骤 | 新增；差异字段：步骤<br>{"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "new", "operation": "copy"}}, "输出": "new"} | 此运行中没有此步骤 |
| third-only | 此运行中没有此步骤 | 此运行中没有此步骤 | 新增；差异字段：步骤<br>{"状态": "成功", "耗时（秒）": 1.0, "输入": {"dependencies": {}, "payload": {"input": "extra", "operation": "copy"}}, "输出": "extra"} |
