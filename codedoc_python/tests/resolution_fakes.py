"""Test helpers for resolution.py: tiny repos, a fake typeshed and a scripted FakeSession."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from graph_generator.lsp_client import LspConnectionError, LspError, LspTimeout
from graph_generator.pipeline import source_hash
from graph_generator.py_model import Discovery, Env, Layout, SessionGroup, Unit
from graph_generator.treesitter_parser import SiteFilters, decode_source, parse_entities

TYPESHED_FILES = {
    "stdlib/VERSIONS": "abc: 3.0-\nbuiltins: 3.0-\ndataclasses: 3.7-\nfunctools: 3.0-\nos: 3.0-\n",
    "stdlib/builtins.pyi": "class object: ...\ndef print(*values: object) -> None: ...\n",
    "stdlib/functools.pyi": "def cache(user_function): ...\ndef wraps(wrapped): ...\n",
    "stdlib/abc.pyi": "class ABCMeta(type): ...\nclass ABC(metaclass=ABCMeta): ...\n",
    "stdlib/dataclasses.pyi": "def dataclass(cls=None, /): ...\n",
}


def write_tree(root: str, files: dict[str, str | bytes]) -> str:
    for rel, content in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(content if isinstance(content, bytes) else content.encode("utf-8"))
    return root


def fake_typeshed(tmp_path) -> str:
    return os.path.realpath(write_tree(str(tmp_path / "typeshed-fallback"), TYPESHED_FILES))


def empty_env(tmp_path) -> Env:
    prefix = tmp_path / "out" / "lsp" / "empty-env-3.12"
    site = prefix / "lib" / "python3.12" / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    (prefix / "pyvenv.cfg").write_text("version = 3.12.0\n", encoding="utf-8")
    return Env(prefix=str(prefix), kind="empty", source="empty", python_version="3.12",
               site_packages=(os.path.realpath(str(site)),))


def module_of(rel: str) -> str:
    mod = rel[:-3].replace("/", ".")
    return mod[: -len(".__init__")] if mod.endswith(".__init__") else mod


def extract(root: str, rels: list[str], unit: str = "app") -> dict[str, dict]:
    """entities.json records for rels, made by the real extractor; sha256 is pipeline.source_hash."""
    out = {}
    empty = SiteFilters(dunders=frozenset(), properties=frozenset())
    for rel in rels:
        with open(os.path.join(root, rel), "rb") as f:
            raw = f.read()
        record = parse_entities(rel, decode_source(raw), module=module_of(rel), unit=unit,
                                origin="package", filters=empty)
        record["sha256"] = source_hash(os.path.join(root, rel))
        out[rel] = record
    return out


def add_site(entities: dict[str, dict], rel: str, qualname: str, kind: str, name: str,
             line: int, col: int, **extra) -> dict:
    """Append a C2 site the extractor gives only with SiteFilters (operators, properties, ...)."""
    member = next(m for c in entities[rel]["classes"] for m in c["members"]
                  if m["qualname"] == qualname)
    site = {"kind": kind, "name": name, "line": line, "col": col,
            "end_col": col + len(name.encode("utf-16-le")) // 2, "dotted": name,
            "receiver": None, "receiver_pos": None, "receiver_shape": None, "operator": None,
            "operands": [], "args_literal": [], "key_literal": None, "access": "load",
            "block_id": None, "callee_shape": None, "result_called": False,
            "class_body": None, "error_region": False, **extra}
    member["sites"].append(site)
    return site


def one_unit_repo(tmp_path, root: str, entities, *, groups=None, env: Env | None = None):
    """Discovery and Layout for a repo whose files (the keys of entities) all belong to unit "app"."""
    env = env or empty_env(tmp_path)
    unit = Unit(key="app", display_name="app", root="", managers=("none",), import_roots=("",),
                is_repo_unit=True)
    disc = Discovery(repo="demo", repo_root=os.path.realpath(root), units=[unit],
                     unit_of_file={rel: "app" for rel in entities}, envs={"app": env},
                     python_version="3.12", python_version_known=True, platform="Linux")
    file_groups = groups or [sorted(entities)]
    layout = Layout(groups=[
        SessionGroup(group_id=f"g{i + 1}", env=env, python_version="3.12",
                     units=["app"] if i == 0 else [], exec_envs=[],
                     config_dir=str(tmp_path / "out" / "lsp" / f"g{i + 1}"), files=files)
        for i, files in enumerate(file_groups)], providers={}, duplicates={})
    return disc, layout


def site_pos(entities: dict[str, dict], rel: str, name: str, kind: str = "call",
             nth: int = 0) -> tuple[int, int]:
    """LSP position (0-based line, UTF-16 col) of the nth site of kind/name in rel."""
    found = sorted((s["line"], s["col"]) for c in entities[rel]["classes"]
                   for m in c["members"] for s in m["sites"]
                   if s["kind"] == kind and s["name"] == name)
    line, col = found[nth]
    return line - 1, col


def decl_loc(root: str, rel: str, keyword: str, name: str, nth: int = 0):
    """Location pyright gives for `def name` / `class name`: realpath and the name range."""
    path = os.path.realpath(os.path.join(root, rel))
    with open(path, "rb") as f:
        lines = decode_source(f.read()).split("\n")
    hits = []
    for i, line in enumerate(lines):
        idx = line.find(f"{keyword} {name}")
        if idx >= 0 and line[idx + len(keyword) + 1 + len(name):][:1] in ("(", ":", " "):
            col = len(line[: idx + len(keyword) + 1].encode("utf-16-le")) // 2
            hits.append((path, i, col, i, col + len(name.encode("utf-16-le")) // 2))
    return hits[nth]


def module_loc(root: str, rel: str):
    return (os.path.realpath(os.path.join(root, rel)), 0, 0, 0, 0)


@dataclass
class FakeScript:
    """Answers by (relpath, line0, col0): a Location list, "timeout", "error", "crash",
    "crash-once", or "exit" (answers nothing, then the server is gone without an error)."""
    root: str
    version: str = "1.1.414"
    definitions: dict = field(default_factory=dict)
    start_errors: list = field(default_factory=list)
    starts: int = 0
    live: int = 0
    max_live: int = 0
    requests: list = field(default_factory=list)
    opened: list = field(default_factory=list)
    texts: dict = field(default_factory=dict)
    crashed: set = field(default_factory=set)
    on_start: object = None
    on_stop: object = None

    def factory(self, group: SessionGroup) -> "FakeSession":
        return FakeSession(group, self)


class FakeSession:
    """PyrightSession stand-in: same methods, answers from a FakeScript."""

    def __init__(self, group: SessionGroup, script: FakeScript) -> None:
        self.group = group
        self.script = script
        self.version: str | None = None
        self._alive = False

    @property
    def is_alive(self) -> bool:
        return self._alive

    async def start(self) -> None:
        self.script.starts += 1
        if self.script.on_start is not None:
            self.script.on_start(self.script.starts)
        if self.script.start_errors:
            error = self.script.start_errors.pop(0)
            if error is not None:
                raise error
        self._alive = True
        self.version = self.script.version
        self.script.live += 1
        self.script.max_live = max(self.script.max_live, self.script.live)

    async def stop(self) -> None:
        if self._alive:
            self._alive = False
            self.script.live -= 1
        if self.script.on_stop is not None:
            self.script.on_stop()

    async def open(self, path: str, text: str) -> None:
        rel = os.path.relpath(path, self.script.root).replace(os.sep, "/")
        self.script.opened.append((self.group.group_id, rel))
        self.script.texts[rel] = text

    async def close(self, path: str) -> None:
        if not self._alive:
            raise LspConnectionError("closed")

    async def definition(self, path: str, line0: int, col0: int):
        key = (os.path.relpath(path, self.script.root).replace(os.sep, "/"), line0, col0)
        self.script.requests.append((self.group.group_id,) + key)
        answer = self.script.definitions.get(key, [])
        if answer == "timeout":
            raise LspTimeout("definition timed out")
        if answer == "error":
            raise LspError(-32603, "internal error")
        if answer == "crash" or (answer == "crash-once" and key not in self.script.crashed):
            self.script.crashed.add(key)
            await self.stop()
            raise LspConnectionError("server closed the stdio channel")
        if answer == "exit":
            await self.stop()
            return []
        return [] if answer == "crash-once" else list(answer)

    async def type_definition(self, path: str, line0: int, col0: int):
        return []

    async def hover(self, path: str, line0: int, col0: int):
        return None


def write_pyright_config(layout: Layout, root: str) -> None:
    """A minimal generated config per group: the repo as the one execution root, the empty env."""
    import json

    for group in layout.groups:
        os.makedirs(group.config_dir, exist_ok=True)
        rel = os.path.relpath(root, group.config_dir)
        config = {"include": [rel], "executionEnvironments": [{"root": rel, "extraPaths": []}],
                  "pythonVersion": "3.12", "pythonPlatform": "Linux",
                  "venvPath": os.path.dirname(group.env.prefix),
                  "venv": os.path.basename(group.env.prefix)}
        with open(os.path.join(group.config_dir, "pyrightconfig.json"), "w", encoding="utf-8") as f:
            json.dump(config, f)
