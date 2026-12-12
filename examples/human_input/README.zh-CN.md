# 本地人工输入工作流

本例使用现有工作区和本地工作流步骤，演示“生成初稿 → 等待用户修改 → 写出最终稿”的人工输入流程。它不调用模型服务，也不需要 API 密钥。

## 启动工作区

需要 Python 3.12 或更高版本。在仓库根目录安装项目后启动本地工作区：

```sh
python3 -m pip install -e .
omniagent folder-tasks web --host 127.0.0.1 --port 8765 \
  --data-dir .tmp/human-input-workspace
```

若不想安装项目，也可以直接从源码运行：

```sh
PYTHONPATH=src python3 -m omniagent.cli folder-tasks web \
  --host 127.0.0.1 --port 8765 --data-dir .tmp/human-input-workspace
```

保持终端运行，在浏览器打开 <http://127.0.0.1:8765/workflow-templates>。

## 导入并运行

1. 点击“导入模板”，选择本目录中的 `local-human-input-template.json`。
2. 在导入后的模板卡片上点击“创建工作流副本”。
3. 打开“工作流”，选择“本地人工修改初稿”，然后运行工作流。
4. 运行详情进入“等待填写”后，修改多行文本框中的初稿并点击“提交并继续”。
5. 工作流完成后，详情页会显示提交正文和最终文件；文件保存在 `.tmp/human-input-workspace/workflow-output/<运行编号>/最终稿.md`。

模板依次使用 `copy`、`human_input` 和 `write_file` 操作。运行等待人工输入时，最终文件尚未创建；提交后，第三步才会将正文写入文件。工作区会持久化待填写运行，因此刷新页面或重启应用后仍可从“运行记录”继续提交。

如果需要自动验证等待、重启恢复和提交后的文件内容，可在仓库根目录运行现有端到端冒烟脚本：

```sh
python3 scripts/smoke_human_input.py
```

脚本在临时数据目录中启动真实工作区入口，不会使用上面的 `.tmp/human-input-workspace`，也不需要模型服务。
