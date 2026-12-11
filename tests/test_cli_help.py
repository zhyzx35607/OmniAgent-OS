import pytest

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
