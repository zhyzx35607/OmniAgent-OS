import pytest

from omniagent.cli import main as omniagent_main
from omniagent.folder_tasks.cli import main as folder_tasks_main


def test_artifact_cli_help_uses_simplified_chinese(capsys):
    with pytest.raises(SystemExit) as result:
        folder_tasks_main(["artifacts", "preview", "--help"])

    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "用法：" in help_text
    assert "位置参数:" in help_text
    assert "选项:" in help_text
    assert "显示此帮助信息并退出" in help_text
    assert "show this help message and exit" not in help_text


def test_result_export_cli_help_uses_simplified_chinese(capsys):
    with pytest.raises(SystemExit) as result:
        folder_tasks_main(["results", "export", "--help"])

    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "用法：" in help_text
    assert "ZIP 保存路径" in help_text
    assert "运行数据目录" in help_text
    assert "show this help message and exit" not in help_text


def test_result_report_cli_help_uses_simplified_chinese(capsys):
    with pytest.raises(SystemExit) as result:
        folder_tasks_main(["results", "report", "--help"])

    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "用法：" in help_text
    assert "Markdown 报告保存路径" in help_text
    assert "运行数据目录" in help_text
    assert "show this help message and exit" not in help_text


@pytest.mark.parametrize("central_cli", [False, True])
def test_result_bundle_cli_help_describes_offline_and_incomplete_runs(
    central_cli, monkeypatch, capsys
):
    with pytest.raises(SystemExit) as result:
        if central_cli:
            monkeypatch.setattr(
                "sys.argv", ["omniagent", "folder-tasks", "results", "bundle", "--help"]
            )
            omniagent_main()
        else:
            folder_tasks_main(["results", "bundle", "--help"])

    assert result.value.code == 0
    help_text = " ".join(capsys.readouterr().out.split())
    assert "用法： omniagent folder-tasks results bundle" in help_text
    assert "位置参数:" in help_text
    assert "选项:" in help_text
    assert "ZIP路径" in help_text
    assert "--data-dir 数据目录" in help_text
    assert "顶层 index.html" in help_text
    assert "离线查看交接页" in help_text
    assert "缺失或不可读取的成果会明确列出" in help_text
    assert "运行失败或尚未完成" in help_text
    assert "导出成功不代表任务已完成或执行成功" in help_text
    assert "没有可读取成果时仍保存任务记录" in help_text
    assert "显示此帮助信息并退出" in help_text
    assert "show this help message and exit" not in help_text


def test_run_report_cli_help_uses_simplified_chinese(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["omniagent", "run-report", "--help"])

    with pytest.raises(SystemExit) as result:
        omniagent_main()

    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "用法：" in help_text
    assert "--format {markdown,html}" in help_text
    assert "报告格式" in help_text
    assert "show this help message and exit" not in help_text


def test_run_replay_top_level_help_mentions_resume(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["omniagent", "--help"])

    with pytest.raises(SystemExit) as result:
        omniagent_main()

    assert result.value.code == 0
    help_text = capsys.readouterr().out
    assert "run-replay" in help_text
    assert "重放或续跑已保存的工作流运行" in help_text
