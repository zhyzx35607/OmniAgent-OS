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

浏览器打开 <http://127.0.0.1:8765/>，进入“文件收件箱”，选择本目录下的 `documents` 文件夹，扩展名设置为 `.txt` 和 `.md`，选择“收件文件文本整理”工作流，并将文件内容映射到“待整理文本”。开启时选择“处理已有文件”，目录中的 `用户访谈.md` 和 `项目同步.txt` 会各自启动一条真实工作流运行。打开每条记录的运行详情，可查看状态并进入已有成果页面。

文件收件箱只监听所选目录，不递归处理子目录，也不会修改原文件。处理完成后重启应用并重新打开收件箱，历史记录仍会显示，原有文件不会自动再次运行。需要重新生成成果时，可在记录中明确选择 `用户访谈.md` 再次处理。停止收件箱后再放入新文件，不会启动运行。若运行失败，修正工作流或输入映射后，可从失败记录手动重试。
