# 文件收件箱示例

本示例使用本地文本处理器，无需模型服务密钥。工作流读取收件文件内容，整理出重要事实、决定和待办事项，并通过普通工作流运行记录提供成果入口。

## 启动

在仓库根目录执行：

```sh
python3 -m pip install -e '.[dev]'
python3 -m omniagent.cli recipe import examples/folder_inbox/local-text-summary.json \
  --store .folder_tasks/task-recipes
OMNIAGENT_PROVIDER=local-text omniagent folder-tasks web --data-dir .folder_tasks
```

浏览器打开 <http://127.0.0.1:8765/>，进入“文件收件箱”，选择本目录下的 `documents` 文件夹，扩展名设置为 `.txt` 和 `.md`，选择“收件文件文本整理”工作流，并将文件内容映射到“待整理文本”。开启收件箱后，`documents/` 中写入完成的新文件会各自启动一条真实工作流运行。可选中“处理已有文件”在开启时提交现有文件。

示例目录中的 `documents/` 有两份原创文本，可用于查看新文件发现和结果记录。文件收件箱只监听所选目录，不递归处理子目录，也不会修改原文件。停止后放入的新文件不会启动运行。历史记录会跨应用重启保留，可在页面中选择单个文件再次处理。
