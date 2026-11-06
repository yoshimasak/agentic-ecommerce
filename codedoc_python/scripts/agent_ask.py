"""Ask graph_query_agent one question and print every tool call and the answer.

Run from codedoc_python/ (needs Vertex AI Gemini and the Spanner MCP server; settings from the
root .env; billable: one Gemini conversation and a few Spanner reads):
    .venv/bin/python -m scripts.agent_ask "iryo.billing.fee.FeeCalculator.calculate を呼んでいるのは?"

It exits 0 when the agent loaded the gql skill and an execute_sql_readonly call succeeded, else 1:
the check that the model accepts the tools as declared and follows the skill.
"""
from __future__ import annotations

import asyncio
import json
import sys


async def ask(question: str) -> dict:
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    from graph_query_agent import agent

    runner = InMemoryRunner(agent=agent.root_agent, app_name="graph_query_agent")
    session = await runner.session_service.create_session(app_name="graph_query_agent",
                                                          user_id="cli")
    calls, responses, answer = [], [], []
    message = types.Content(role="user", parts=[types.Part(text=question)])
    try:
        async for event in runner.run_async(user_id="cli", session_id=session.id,
                                            new_message=message):
            for part in (event.content.parts if event.content else None) or []:
                if part.function_call:
                    calls.append({"tool": part.function_call.name,
                                  "args": dict(part.function_call.args or {})})
                    print(f"-> {part.function_call.name} "
                          f"{json.dumps(calls[-1]['args'], ensure_ascii=False)[:400]}")
                elif part.function_response:
                    response = part.function_response.response or {}
                    responses.append({"tool": part.function_response.name,
                                      "failed": bool(response.get("isError")
                                                     or response.get("error"))})
                    text = json.dumps(response, ensure_ascii=False, default=str)
                    print(f"<- {part.function_response.name} {text[:300]}")
                elif part.text and not part.thought and event.author == agent.root_agent.name:
                    answer.append(part.text)
    finally:
        await runner.close()
    return {"calls": calls, "responses": responses, "answer": "".join(answer)}


def summary(result: dict) -> tuple[str, int]:
    """The closing line and the exit code for one answer: it passes when the agent loaded the
    skill and at least one execute_sql_readonly call came back without an error."""
    tools = [c["tool"] for c in result["calls"]]
    loaded = "load_skill" in tools
    queried = any(r["tool"] == "execute_sql_readonly" and not r["failed"]
                  for r in result.get("responses", []))
    line = (f"agent_ask: {len(tools)} tool calls ({', '.join(dict.fromkeys(tools)) or 'none'}); "
            f"loaded the skill: {loaded}; ran GQL: {queried}")
    return line, 0 if loaded and queried else 1


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    result = asyncio.run(ask(args[0]))
    line, code = summary(result)
    print("\n" + result["answer"])
    print("\n" + line)
    return code


if __name__ == "__main__":
    sys.exit(main())
