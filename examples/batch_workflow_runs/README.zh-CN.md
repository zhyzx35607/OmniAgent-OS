# CSV 批量运行：本地文本整理示例

此示例将 CSV 中的每条文本分别提交给已保存的工作流，执行确定性的本地文本操作，并为每行保留真实运行详情链接。无需模型服务、API 密钥或外部账号。

## 示例文件

- `local-text-template.json`：可导入的工作流模板，包含必填输入“待整理文本”。
- `records.csv`：三条中文输入记录，列 `text` 是正文，列 `id` 是行标识。

模板中的两步任务定义如下。步骤编号是工作流内部标识；面向使用者的输入名称、说明和结果前缀均为中文。

```json
[
  {
    "id": "prepare",
    "payload": {
      "operation": "copy",
      "input": "在这里填写待整理文本"
    }
  },
  {
    "id": "result",
    "depends_on": ["prepare"],
    "payload": {
      "operation": "prefix",
      "prefix": "整理结果："
    }
  }
]
```

第一步将传入文本原样复制，第二步添加固定前缀，因此相同输入始终得到相同输出。CSV 中的 `text` 映射到工作流输入 `document`（显示名称“待整理文本”），`id` 用作逐行标识。

## 浏览器运行

从仓库根目录启动本地工作区：

```sh
omniagent folder-tasks web --host 127.0.0.1 --port 8765 --data-dir .folder_tasks
```

打开 <http://127.0.0.1:8765/workflow-templates>，导入 `local-text-template.json`，再选择“创建工作流副本”。打开新建工作流的启动页，点击“从 CSV 批量运行”，上传 `records.csv`，将 `text` 映射到“待整理文本”，并选择 `id` 作为行标识，然后预览并启动批次。

每行完成后，批次详情提供对应真实运行的链接。点击“下载结果 CSV”可导出原始输入、运行编号、运行链接、运行状态、失败说明和工作流输出。示例数据全部有效；若要检查失败导出，可在 CSV 中留空一条必填文本，失败行仍会保留在结果表中并包含验证说明。

## 真实入口冒烟

在仓库根目录运行：

```sh
python3 scripts/smoke_batch_workflow_runs.py
```

脚本启动正式工作区应用入口，在临时数据目录中创建此示例工作流，通过 HTTP 提交两条成功记录和一条必填字段为空的失败记录，并从真实导出接口下载结果 CSV。它验证成功行的详情链接可打开、导出链接与运行编号对应、结果包含“整理结果：”及原文，同时失败行导出状态和“失败说明”与 API 返回的错误一致。脚本会隔离数据目录并清除常见模型 API 密钥，不需要浏览器或模型服务。

也可运行覆盖同一 API 流程的 pytest 验收：

```sh
python3 -m pytest tests/test_table_runs_acceptance.py -q
```
