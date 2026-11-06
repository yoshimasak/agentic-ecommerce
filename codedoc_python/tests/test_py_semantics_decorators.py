import pytest

from graph_generator.py_classify import DeclIndex
from graph_generator.py_model import Target
from graph_generator.py_semantics import decorator_kind
from tests.decl_builders import binding, file_record, klass, member, module_class

SRC = '''import functools
from mylib import wraps


def register(func):
    REGISTRY.append(func)
    return func


def logged(func):
    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        return func(*args, **kwargs)
    return wrapper


def plain_wrap(func):
    def inner(*a):
        print("x")
        return func(*a)
    return inner


def retry(times):
    def deco(func):
        @functools.wraps(func)
        def wrapper(*a):
            return func(*a)
        return wrapper
    return deco


def tag(name):
    def deco(cls):
        return cls
    return deco


def replace(func):
    def other(*a):
        return 1
    return other


def swap(func):
    func = REGISTRY[0]
    return func


def maybe(func):
    if func:
        return func


def never_calls(func):
    def inner(*a):
        return None
    return inner


@functools.cache
def decorated_deco(func):
    return func


def two_args(func, extra):
    return func


def shadow(func):
    @functools.wraps(func)
    def wrapper(func):
        return func()
    return wrapper


def rebinds_later(func):
    def swap():
        nonlocal func
        func = None
    swap()
    return func


async def async_deco(func):
    return func


def gen_deco(func):
    yield func


def async_wrapper(func):
    async def inner(*a):
        return await func(*a)
    return inner


def gen_wrapper(func):
    def inner(*a):
        yield func(*a)
    return inner


def foreign_wraps(func):
    @wraps(func)
    def inner(*a):
        return func(*a)
    return inner


class Registry:
    def register(self, cls):
        self.items.append(cls)
        return cls

    @staticmethod
    def static_register(func):
        return func
'''

FUNCS = ["register", "logged", "plain_wrap", "retry", "tag", "replace", "swap", "maybe",
         "never_calls", "decorated_deco", "two_args", "shadow", "rebinds_later", "async_deco",
         "gen_deco", "async_wrapper", "gen_wrapper", "foreign_wraps"]
FLAGS = {"async_deco": {"is_async": True}, "gen_deco": {"is_generator": True}}
SRC2 = '''from functools import wraps as w
import functools as ft


def short(func):
    @w(func)
    def inner(*a):
        return func(*a)
    return inner


def aliased(func):
    @ft.wraps(func)
    def inner(*a):
        return func(*a)
    return inner
'''


def _def_line(src: str, prefix: str) -> int:
    return next(i for i, text in enumerate(src.splitlines(), 1)
                if text.startswith(prefix) or text.startswith("async " + prefix))


@pytest.fixture
def decls(tmp_path):
    (tmp_path / "deco.py").write_text(SRC, encoding="utf-8")
    (tmp_path / "deco2.py").write_text(SRC2, encoding="utf-8")
    last = len(SRC.splitlines())
    funcs = [member(n, kind="function", start=_def_line(SRC, f"def {n}("), **FLAGS.get(n, {}))
             for n in FUNCS]
    reg = member("Registry.register", start=_def_line(SRC, "    def register(self"))
    static = member("Registry.static_register", kind="staticmethod",
                    start=_def_line(SRC, "    def static_register("))
    funcs2 = [member(n, kind="function", start=_def_line(SRC2, f"def {n}("))
              for n in ("short", "aliased")]
    ents = {
        "deco.py": file_record("deco", "u", [
            module_class(last, funcs),
            klass("Registry", start=_def_line(SRC, "class Registry:"), end=last,
                  members=[reg, static])],
            bindings={"functools": [binding("import", module="functools")],
                      "wraps": [binding("import", from_module="mylib", imported="wraps")]}),
        "deco2.py": file_record("deco2", "u", [module_class(len(SRC2.splitlines()), funcs2)],
                                bindings={"w": [binding("import", from_module="functools",
                                                        imported="wraps")],
                                          "ft": [binding("import", module="functools")]}),
    }
    return DeclIndex.from_entities(ents, root=str(tmp_path))


def _target(decls, qualname, kind="method", repo=None, relpath="deco.py"):
    m = decls.member(relpath, qualname)
    return Target(unit="u", module=relpath[:-3], qualname=qualname, relpath=relpath,
                  line=m["start_line"], kind=kind, repo=repo)


@pytest.mark.parametrize("qualname,called,expected", [
    ("register", False, "identity"),
    ("logged", False, "wrapper"),
    ("plain_wrap", False, "wrapper"),
    ("retry", True, "wrapper"),
    ("retry", False, None),
    ("tag", True, "identity"),
    ("register", True, None),
    ("replace", False, None),
    ("swap", False, None),
    ("maybe", False, None),
    ("never_calls", False, None),
    ("decorated_deco", False, None),
    ("two_args", False, None),
    ("Registry.register", False, "identity"),
    ("Registry.static_register", False, "identity"),
    ("shadow", False, None),
    ("rebinds_later", False, None),
    ("async_deco", False, None),
    ("gen_deco", False, None),
    ("async_wrapper", False, None),
    ("gen_wrapper", False, None),
    ("foreign_wraps", False, None),
])
def test_static_decorator_shapes(decls, qualname, called, expected):
    assert decorator_kind(decls, _target(decls, qualname), called) == expected


@pytest.mark.parametrize("qualname", ["short", "aliased"])
def test_wraps_must_resolve_to_functools(decls, qualname):
    assert decorator_kind(decls, _target(decls, qualname, relpath="deco2.py"), False) == "wrapper"


def test_classes_peers_and_unreadable_sources_are_not_transparent(decls):
    assert decorator_kind(decls, _target(decls, "register", kind="class"), False) is None
    assert decorator_kind(decls, _target(decls, "register", repo="peer"), False) is None
    rootless = DeclIndex.from_entities({"deco.py": decls.file("deco.py")})
    assert decorator_kind(rootless, _target(decls, "register"), False) is None
