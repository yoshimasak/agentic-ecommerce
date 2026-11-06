"""scripts.agent_ask without a model: the closing line, the exit codes and the usage message."""
from __future__ import annotations

from scripts import agent_ask

GOOD_CALLS = [{"tool": "load_skill"}, {"tool": "create_session"},
              {"tool": "execute_sql_readonly"}, {"tool": "execute_sql_readonly"}]


def test_a_good_answer_loaded_the_skill_and_ran_gql():
    line, code = agent_ask.summary({
        "calls": GOOD_CALLS, "answer": "x",
        "responses": [{"tool": "load_skill", "failed": False},
                      {"tool": "execute_sql_readonly", "failed": True},
                      {"tool": "execute_sql_readonly", "failed": False}]})
    assert code == 0
    assert line == ("agent_ask: 4 tool calls (load_skill, create_session, execute_sql_readonly); "
                    "loaded the skill: True; ran GQL: True")


def test_queries_that_all_failed_do_not_pass():
    # The server's refusal comes back as a normal response with isError: calling the tool
    # is not enough.
    line, code = agent_ask.summary({
        "calls": GOOD_CALLS, "answer": "x",
        "responses": [{"tool": "execute_sql_readonly", "failed": True}]})
    assert code == 1 and line.endswith("ran GQL: False")


def test_an_answer_without_gql_fails():
    assert agent_ask.summary({"calls": [{"tool": "load_skill"}], "responses": [],
                              "answer": "x"})[1] == 1
    assert agent_ask.summary({"calls": [], "responses": [], "answer": "x"})[0].endswith(
        "(none); loaded the skill: False; ran GQL: False")


def test_main_prints_the_answer_and_returns_the_code(monkeypatch, capsys):
    async def fake_ask(question):
        assert question == "q?"
        return {"calls": [{"tool": "load_skill"}, {"tool": "execute_sql_readonly"}],
                "responses": [{"tool": "execute_sql_readonly", "failed": False}],
                "answer": "答え"}
    monkeypatch.setattr(agent_ask, "ask", fake_ask)
    assert agent_ask.main(["q?"]) == 0
    out = capsys.readouterr().out
    assert "答え" in out and "ran GQL: True" in out


def test_main_wants_exactly_one_question(capsys):
    assert agent_ask.main([]) == 2
    assert "agent_ask" in capsys.readouterr().err
