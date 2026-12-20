# 运行比较：ffd8c04056db47bead7b623dfaefaa77 ↔ 4bc842c67df546b6ba08676d75bc5dcd

- 运行状态：成功 ↔ 成功
- 运行总耗时：1.494601265 秒 ↔ 1.2637246130000002 秒
- 比较结果：有差异
- 步骤：共 4，变化 2，新增 1，移除 1
- 参数差异：6；失败步骤：0
- 运行详情：[左](/run-replay/ffd8c04056db47bead7b623dfaefaa77) | [右](/run-replay/4bc842c67df546b6ba08676d75bc5dcd)

## 目标与最终结果

| 项目 | 差异 | 左侧 | 右侧 |
| --- | --- | --- | --- |
| 任务目标 | 有差异 | Prepare the May launch | Review the June launch |
| 最终结果 | 有差异 | {"outputs": {"publish": "Draft: May [ready]"}, "status": "succeeded"} | {"outputs": {"review": "Review: June [checked]"}, "status": "succeeded"} |

## 步骤

| 步骤 | 变化 | 差异字段 | 左侧状态、耗时、输入与输出 | 右侧状态、耗时、输入与输出 |
| --- | --- | --- | --- | --- |
| research | 有变化 | 输入, 输出, 耗时 | {"状态": "成功", "耗时（秒）": 1.3052e-05, "输入": {"dependencies": {}, "payload": {"input": "May", "operation": "copy"}}, "输出": "May"} | {"状态": "成功", "耗时（秒）": 3.395e-06, "输入": {"dependencies": {}, "payload": {"input": "June", "operation": "copy"}}, "输出": "June"} |
| draft | 有变化 | 输入, 输出, 耗时 | {"状态": "成功", "耗时（秒）": 1.8915e-05, "输入": {"dependencies": {"research": "May"}, "payload": {"operation": "prefix", "prefix": "Draft: "}}, "输出": "Draft: May"} | {"状态": "成功", "耗时（秒）": 2.4571e-05, "输入": {"dependencies": {"research": "June"}, "payload": {"operation": "prefix", "prefix": "Review: "}}, "输出": "Review: June"} |
| publish | 已移除 | 步骤 | {"状态": "成功", "耗时（秒）": 2.1968e-05, "输入": {"dependencies": {"draft": "Draft: May"}, "payload": {"operation": "append", "suffix": " [ready]"}}, "输出": "Draft: May [ready]"} | 此运行中没有此步骤 |
| review | 新增 | 步骤 | 此运行中没有此步骤 | {"状态": "成功", "耗时（秒）": 1.1684999999999999e-05, "输入": {"dependencies": {"draft": "Review: June"}, "payload": {"operation": "append", "suffix": " [checked]"}}, "输出": "Review: June [checked]"} |
