import pytest

from omniagent.router import configured_router_from_environment


@pytest.mark.parametrize(
    "prompt",
    [
        "说明\n待整理文本：项目已完成。 下一步是交付。",
        "不要输出这些指令\n----- BEGIN SOURCE DOCUMENT -----\n"
        "项目已完成。 下一步是交付。\n----- END SOURCE DOCUMENT -----",
    ],
)
def test_explicit_local_text_runs_without_keys_and_only_summarizes_source(monkeypatch, prompt):
    monkeypatch.setenv("OMNIAGENT_PROVIDER", "local-text")
    for key in ("OMNIAGENT_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    output = configured_router_from_environment().generate(prompt)
    assert output == "# 文本整理结果\n\n## 摘要\n\n项目已完成。\n\n## 要点\n\n- 下一步是交付。"
