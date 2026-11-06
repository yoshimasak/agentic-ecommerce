"""A small LangGraph, FastAPI and Cloud Tasks repo for the framework layer
(Phase 1.7), and helpers that scan it and run extract_frameworks on it."""

from graph_generator.pipeline import (PipelineData, _relpath, phase1_scan,
                                      phase1b_treesitter_entities)
from graph_generator.py_frameworks import extract_frameworks
from graph_generator.py_model import FrameworkFacts
from graph_generator.treesitter_parser import decode_source
from tests.conftest import write_tree

STATE = '''import operator
from typing import Annotated, TypedDict


class SubState(TypedDict, total=False):
    query: str
    chunks: list
    answer: str
    fallback_reason: str


class MainState(TypedDict, total=False):
    user_message: str
    intent: str
    answer: str
    fallback_reason: str
    reply: str
    path: Annotated[list, operator.add]
'''

GRAPH = '''from langgraph.graph import END, START, StateGraph

from mini_agent.state import MainState, SubState


def build_sub_graph(search):
    def retrieve(state: SubState) -> dict:
        return {"chunks": search(state["query"])}

    def rank(state: SubState) -> dict:
        chunks = state.get("chunks")
        if not chunks:
            return {"fallback_reason": "no_docs"}
        return {"chunks": chunks[:3]}

    def answer(state: SubState) -> dict:
        out = {"answer": state["chunks"][0]}
        out["fallback_reason"] = ""
        return out

    def after_rank(state: SubState) -> str:
        return END if state.get("fallback_reason") else "answer"

    g = StateGraph(SubState)
    g.add_node("retrieve", retrieve)
    g.add_node("rank", rank)
    g.add_node(answer)
    g.add_edge(START, "retrieve")
    g.add_edge("retrieve", "rank")
    g.add_conditional_edges("rank", after_rank)
    g.add_edge("answer", END)
    return g.compile()


def classify(state: MainState) -> dict:
    return {"intent": "plan" if "plan" in state["user_message"] else "other"}


def route_intent(state: MainState) -> str:
    return state["intent"]


def fallback(state: MainState) -> dict:
    return {"answer": "sorry"}


def build_main_graph(search, checkpointer=None):
    sub = build_sub_graph(search)

    def brain(state: MainState, config) -> dict:
        result = sub.invoke({"query": state["user_message"]}, config)
        return {"answer": result.get("answer"), "fallback_reason": result.get("fallback_reason")}

    def compose(state: MainState) -> dict:
        return {"reply": state["answer"], "path": ["compose"]}

    g = StateGraph(MainState)
    g.add_node("classify", classify)
    g.add_node("brain", brain)
    g.add_node("fallback", fallback)
    g.add_node("compose", compose)
    g.set_entry_point("classify")
    g.add_conditional_edges("classify", route_intent, {"plan": "brain", "other": "fallback"})
    g.add_conditional_edges("brain", lambda s: "fallback" if s.get("fallback_reason") else "compose")
    g.add_edge("fallback", "compose")
    g.set_finish_point("compose")
    return g.compile(checkpointer=checkpointer, name="main")
'''

DYNAMIC = '''from langgraph.graph import StateGraph

from mini_agent.state import SubState


def make_node():
    return lambda state: {}


def build_dynamic():
    g = StateGraph(SubState)
    g.add_node("x", make_node())
    for name in ("y", "z"):
        g.add_node(name, make_node())
    g.add_edge("x", "missing")
    return g.compile()
'''

KWARGS_GRAPH = '''from langgraph.graph import START, StateGraph

from mini_agent.graph import fallback
from mini_agent.state import MainState


def build_kw():
    builder = StateGraph(state_schema=MainState)
    builder.add_node(node="only", action=fallback)
    builder.add_edge(start_key=START, end_key="only")
    return builder.compile()
'''

FAKE_GRAPH = '''class StateGraph:
    def __init__(self, schema):
        self.schema = schema

    def add_node(self, name, action):
        return self


def build():
    return StateGraph(dict).add_node("n", build)
'''

API = '''from fastapi import APIRouter, FastAPI


def health() -> dict:
    return {"status": "ok"}


def create_app(enqueuer):
    app = FastAPI()
    internal = APIRouter(prefix="/internal")

    @app.post("/v1/chat", status_code=202)
    def chat(body: dict) -> dict:
        enqueuer.enqueue(body["request_id"])
        return {"request_id": body["request_id"]}

    @app.get("/v1/turns/{request_id}")
    def get_turn(request_id: str) -> dict:
        return {"request_id": request_id}

    @internal.post("/complete")
    def complete(body: dict) -> None:
        return None

    @app.api_route("/ping", methods=["GET", "HEAD"])
    def ping() -> dict:
        return {}

    app.include_router(internal)
    app.add_api_route("/health", health, methods=["GET"])
    return app
'''

WORKER = '''from fastapi import FastAPI


def create_worker():
    app = FastAPI()

    @app.post("/invoke")
    def invoke(body: dict) -> dict:
        return {"status": "done"}

    return app
'''

TASKS = '''from google.cloud import tasks_v2


class Enqueuer:
    def __init__(self, client, project: str, url: str) -> None:
        self._client = client
        self._url = url
        self._queue = tasks_v2.CloudTasksClient.queue_path(project, "asia-northeast1", "inference")

    def enqueue(self, request_id: str) -> None:
        task = tasks_v2.Task(
            name=f"{self._queue}/tasks/{request_id}",
            http_request=tasks_v2.HttpRequest(
                http_method=tasks_v2.HttpMethod.POST,
                url=f"{self._url}/invoke",
                body=b"",
            ),
        )
        self._client.create_task(parent=self._queue, task=task)

    def enqueue_report(self) -> None:
        self._client.create_task(
            parent=self._queue, task={"http_request": {"url": self._url + "/reports"}})
'''

STORE = '''from google.cloud import firestore


class Store:
    def __init__(self, client, path: str = "ops/faults") -> None:
        self._client = client
        self._path = path

    def _turn(self, request_id: str):
        return self._client.collection("turns").document(request_id)

    def _messages(self, cid: str):
        return self._client.collection("conversations").document(cid).collection("messages")

    def faults(self):
        return self._client.document(self._path).get()

    def checkpoints(self):
        return self._client.collection_group("checkpoints").stream()

    def ops(self):
        return self._client.document("ops/faults").get()

    def _conv(self, cid: str):
        return self._client.collection("conversations").document(cid)

    def _events(self, cid: str):
        return self._conv(cid).collection("events")

    def latest(self, cid: str):
        msgs = self._client.collection("conversations").document(cid).collection("messages")
        return msgs.document().get()
'''

PROMPTS = '''from langfuse import get_client

ANSWER_PROMPT = "answer-prompt"


def load_answer_prompt():
    return get_client().get_prompt(ANSWER_PROMPT, label="production")


def publish(text: str):
    return get_client().create_prompt(name="answer-prompt", prompt=text, labels=["staging"])
'''

ADMIN = '''from langfuse import get_client

from mini_agent.prompts import ANSWER_PROMPT


def refresh():
    return get_client().get_prompt(ANSWER_PROMPT)
'''

CONFIG = '''import os

SERVING_CONFIG = "projects/123/locations/global/collections/default_collection/engines/faq-search/servingConfigs/default_search"
PROJECT = "123"
ENGINE_CONFIG = (
    f"projects/{PROJECT}/locations/global/collections/default_collection"
    "/engines/faq-engine/servingConfigs/default_search"
)


def load() -> tuple:
    env = os.environ
    return (env["WORKER_URL"], env.get("TASKS_QUEUE", "inference"),
            os.getenv("SEARCH_SERVING_CONFIG", SERVING_CONFIG))
'''

SEARCH = '''from google.cloud import discoveryengine_v1 as discoveryengine


def serving_config() -> str:
    return discoveryengine.SearchServiceClient.serving_config_path(
        "123", "global", "faq-store", "default_config")
'''

REPORT = '''def report(db):
    return db.collection("reports").get()
'''

FRAMEWORK_TREE: dict[str, str] = {
    "pyproject.toml": '[project]\nname = "mini-agent"\n',
    "mini_agent/__init__.py": "",
    "mini_agent/state.py": STATE,
    "mini_agent/graph.py": GRAPH,
    "mini_agent/dynamic.py": DYNAMIC,
    "mini_agent/kwargs_graph.py": KWARGS_GRAPH,
    "mini_agent/fake_graph.py": FAKE_GRAPH,
    "mini_agent/api.py": API,
    "mini_agent/worker.py": WORKER,
    "mini_agent/tasks.py": TASKS,
    "mini_agent/store.py": STORE,
    "mini_agent/prompts.py": PROMPTS,
    "mini_agent/admin.py": ADMIN,
    "mini_agent/config.py": CONFIG,
    "mini_agent/search.py": SEARCH,
    "tools/pyproject.toml": '[project]\nname = "mini-tools"\n',
    "tools/mini_tools/report.py": REPORT,
}


def scan_sample(tmp_path, tree: dict[str, str] = FRAMEWORK_TREE) -> PipelineData:
    """Phases 1 and 1.5 on the sample tree written to tmp_path/"mini" (needs out_dir)."""
    root = write_tree(tmp_path / "mini", tree)
    data = PipelineData(target_dir=root, repo="mini")
    phase1_scan(data)
    phase1b_treesitter_entities(data)
    return data


def extract_sample(data: PipelineData) -> FrameworkFacts:
    """extract_frameworks on the scanned files, their FileRecords and their unique modules."""
    files: dict[str, str] = {}
    for path in data.file_list:
        with open(path, "rb") as f:
            files[_relpath(data, path)] = decode_source(f.read())
    owners: dict[str, list[str]] = {}
    for rel, record in data.extracted_entities.items():
        if record.get("module"):
            owners.setdefault(record["module"], []).append(rel)
    modules = {module: rels[0] for module, rels in owners.items() if len(rels) == 1}
    return extract_frameworks(files, data.extracted_entities, modules)


def line_of(text: str, needle: str) -> int:
    """1-based line of the first line of text that contains needle."""
    for number, line in enumerate(text.splitlines(), start=1):
        if needle in line:
            return number
    raise ValueError(f"{needle!r} not found")
