import json
import os
import sys
import textwrap

import pytest

GT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, GT)
sys.dont_write_bytecode = True

CORE = '''\
import functools


def traced(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        return fn(*args, **kwargs)

    return wrapper


class Greeter:
    def __init__(self, name: str = "lib") -> None:
        self.name = name

    def greet(self, who: str) -> str:
        return "hi " + who

    @property
    def title(self) -> str:
        return self.name.title()

    @traced
    def shout(self, text: str) -> str:
        return text.upper()


class Plain:
    pass


class Odd:
    def __new__(cls):
        return super().__new__(cls)
'''

MAIN = '''\
import json

from tinylib.core import Greeter, Odd, Plain


def run() -> list[str]:
    greeter = Greeter()
    out = [greeter.greet("𠮷"), greeter.title, greeter.shout("ok")]
    out.append(json.dumps(len(out)))
    Plain()
    Odd()
    return out


if __name__ == "__main__":
    print(run())
'''

CASES = '''\
LIB = "lib/src/tinylib/core.py"
APP = "app/src/tinyapp/main.py"


def t(fq, kind="method", dist="tiny-lib", file=LIB):
    return {"fq": fq, "distribution": dist, "kind": kind, "file": file}


def ok(*targets, syntactic=None, runtime=()):
    return {"status": "resolved", "targets": list(targets), "candidates": [], "static_target": None,
            "syntactic_target": syntactic, "runtime_targets": list(runtime)}


CASES = [
    {"id": "TWIN-001", "category": "TWIN", "file": APP, "snippet": 'greeter.greet("𠮷")', "token": "greet",
     "occurrence": 1, "site_kind": "call", "expect": ok(t("tinylib.core.Greeter.greet")),
     "why": "method", "entry": "tiny"},
    {"id": "DUN-001", "category": "DUN", "file": APP, "snippet": "greeter.title", "token": "title",
     "occurrence": 1, "site_kind": "attribute_get", "expect": ok(t("tinylib.core.Greeter.title{get}")),
     "why": "property", "entry": "tiny"},
    {"id": "DEC-001", "category": "DEC", "file": APP, "snippet": 'greeter.shout("ok")', "token": "shout",
     "occurrence": 1, "site_kind": "call",
     "expect": ok(t("tinylib.core.Greeter.shout"), syntactic="tinylib.core.traced.<locals>.wrapper"),
     "why": "decorated", "entry": "tiny"},
    {"id": "CLS-001", "category": "CLS", "file": APP, "snippet": "json.dumps(len(out))", "token": "dumps",
     "occurrence": 1, "site_kind": "call",
     "expect": {"status": "external", "targets": [], "candidates": [], "static_target": None,
                "syntactic_target": None, "runtime_targets": [], "external": {"dist": "stdlib"}},
     "why": "stdlib", "entry": "tiny"},
    {"id": "CLS-002", "category": "CLS", "file": APP, "snippet": "json.dumps(len(out))", "token": "len",
     "occurrence": 1, "site_kind": "call",
     "expect": {"status": "builtin", "targets": [], "candidates": [], "static_target": None,
                "syntactic_target": None, "runtime_targets": []},
     "why": "builtin", "entry": "tiny"},
    {"id": "CTOR-001", "category": "CTOR", "file": APP, "snippet": "greeter = Greeter()", "token": "Greeter",
     "occurrence": 1, "site_kind": "call", "expect": ok(t("tinylib.core.Greeter.__init__")),
     "why": "init", "entry": "tiny"},
    {"id": "CTOR-002", "category": "CTOR", "file": APP, "snippet": "Plain()", "token": "Plain",
     "occurrence": 1, "site_kind": "call", "expect": ok(t("tinylib.core.Plain", kind="class")),
     "why": "class target", "entry": "tiny"},
    {"id": "CTOR-003", "category": "CTOR", "file": APP, "snippet": "Odd()", "token": "Odd",
     "occurrence": 1, "site_kind": "call",
     "expect": ok(t("tinylib.core.Odd", kind="class"), runtime=[t("tinylib.core.Odd.__new__")]),
     "why": "__new__", "entry": "tiny"},
    {"id": "IMP-001", "category": "IMP", "file": APP, "snippet": "from tinylib.core import", "token": "core",
     "occurrence": 1, "site_kind": "import",
     "expect": ok(t("tinylib.core", kind="module")), "why": "module", "entry": "tiny"},
]
DECL_PINS = [
    {"fq": "tinylib.core.Greeter", "kind": "class", "file": LIB},
    {"fq": "tinylib.core.traced.<locals>.wrapper", "kind": "method", "file": LIB},
]
'''

ENTRIES = [{"id": "tiny", "repo": ".", "cwd": "app", "argv": ["-m", "tinyapp.main"],
            "pythonpath": ["app/src", "lib/src"]}]


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def build_tiny(base):
    root = os.path.join(str(base), "tiny")
    write(root, "app/pyproject.toml",
          '[project]\nname = "tiny-app"\nversion = "1.0"\ndependencies = ["tiny-lib"]\n')
    write(root, "app/src/tinyapp/__init__.py", "")
    write(root, "app/src/tinyapp/main.py", MAIN)
    write(root, "lib/pyproject.toml", '[project]\nname = "tiny-lib"\nversion = "1.0"\n')
    write(root, "lib/src/tinylib/__init__.py", "")
    write(root, "lib/src/tinylib/core.py", CORE)
    write(root, "ground_truth/cases.py", CASES)
    write(root, "ground_truth/oracle_entries.json", json.dumps(ENTRIES))
    return root


@pytest.fixture
def tiny(tmp_path):
    return build_tiny(tmp_path)


def dedent(text):
    return textwrap.dedent(text).lstrip("\n")


TWO_REPO_CASES = '''\
REPOS = [{"name": "lib", "dir": "lib"}, {"name": "app", "dir": "app"}]
CORE = "lib/src/libpkg/core.py"


def peer(fq, kind, runtime=()):
    return {"status": "external",
            "targets": [{"fq": fq, "distribution": "tiny-lib", "kind": kind, "file": CORE, "repo": "lib"}],
            "candidates": [], "static_target": None, "syntactic_target": None,
            "runtime_targets": list(runtime), "external": {"dist": "tiny-lib"}}


INIT = {"fq": "libpkg.core.Thing.__init__", "distribution": "tiny-lib", "kind": "method", "file": CORE}
CASES = [
    {"id": "XRP-001", "category": "XRP", "file": "app/src/apppkg/main.py", "snippet": "from libpkg.core import Thing",
     "token": "core", "occurrence": 1, "site_kind": "import", "expect": peer("libpkg.core", "module"),
     "why": "import", "entry": "app"},
    {"id": "XRP-002", "category": "XRP", "file": "app/src/apppkg/main.py", "snippet": "thing = Thing()",
     "token": "Thing", "occurrence": 1, "site_kind": "call", "expect": peer("libpkg.core.Thing", "class", [INIT]),
     "why": "new", "entry": "app"},
    {"id": "XRP-003", "category": "XRP", "file": "app/src/apppkg/main.py", "snippet": "thing.go()",
     "token": "go", "occurrence": 1, "site_kind": "call", "expect": peer("libpkg.core.Thing.go", "method"),
     "why": "call", "entry": "app"},
    {"id": "NEG-001", "category": "NEG", "file": "app/src/apppkg/main.py", "snippet": "calendar.isleap(2028)",
     "token": "isleap", "occurrence": 1, "site_kind": "call",
     "expect": {"status": "external", "targets": [], "candidates": [], "static_target": None,
                "syntactic_target": None, "runtime_targets": [], "external": {"dist": "stdlib"}},
     "why": "stdlib wins over the peer calendar", "entry": "app"},
]
DECL_PINS = []
CROSS_REPO_EDGES = [
    {"table": "CrossRepoRef", "kind": "import", "source": "app:src/apppkg/main.py:<module>",
     "target": "lib:src/libpkg/core.py:<module>"},
    {"table": "CrossRepoRef", "kind": "new", "source": "app:src/apppkg/main.py:<module>",
     "target": "lib:src/libpkg/core.py:Thing"},
    {"table": "CrossRepoCalls", "kind": None, "source": "app:src/apppkg/main.py:run",
     "target": "lib:src/libpkg/core.py:Thing.go"},
]
'''


def build_two_repos(base):
    root = os.path.join(str(base), "two")
    write(root, "lib/pyproject.toml", '[project]\nname = "tiny-lib"\nversion = "1.0"\n')
    write(root, "lib/src/libpkg/__init__.py", "")
    write(root, "lib/src/libpkg/core.py",
          "class Thing:\n    def __init__(self) -> None:\n        self.n = 1\n\n    def go(self) -> int:\n        return self.n\n")
    write(root, "lib/src/calendar/__init__.py", "def isleap(year: int) -> bool:\n    return False\n")
    write(root, "app/pyproject.toml", '[project]\nname = "tiny-app"\nversion = "1.0"\ndependencies = ["tiny-lib"]\n')
    write(root, "app/src/apppkg/__init__.py", "")
    write(root, "app/src/apppkg/main.py",
          "import calendar\n\nfrom libpkg.core import Thing\n\n\ndef run() -> int:\n    thing = Thing()\n"
          "    assert calendar.isleap(2028)\n    return thing.go()\n\n\nif __name__ == \"__main__\":\n    print(run())\n")
    write(root, "ground_truth/cases.py", TWO_REPO_CASES)
    write(root, "ground_truth/oracle_entries.json", json.dumps(
        [{"id": "app", "repo": "app", "cwd": "app", "argv": ["-m", "apppkg.main"],
          "pythonpath": ["app/src"], "sitepath": ["lib/src"]}]))
    return root


@pytest.fixture
def two_repos(tmp_path):
    return build_two_repos(tmp_path)
