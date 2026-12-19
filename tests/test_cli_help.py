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
