"""block_id: the innermost conditional block in the same function (master plan C2, spec §5.7)."""

from graph_generator.treesitter_parser import SiteFilters, parse_entities

NO_FILTERS = SiteFilters(frozenset(), frozenset())

BLOCKS = '''try:
    import ujson as json
except ImportError:
    json = fallback()
else:
    ok()
finally:
    done()

if TYPE_CHECKING:
    tc()
elif guard():
    new()
else:
    old()

for item in items():
    each(item)
else:
    after_loop()

while running():
    tick()
else:
    stopped()

with lock() as held_lock:
    held()

match command():
    case "a":
        first()
    case _:
        other()


def f(flag):
    if flag:
        inner_call()
    return plain()


if outer_cond():
    class Holder:
        value = in_class_body()

        def method(self):
            return in_method()

    handler = lambda: in_lambda()
    values = [in_comprehension(v) for v in source()]
'''


def _blocks(src: str) -> dict[str, dict[str, str | None]]:
    rec = parse_entities("pkg/mod.py", src, module="pkg.mod", unit="pkg", origin="package",
                         filters=NO_FILTERS)
    return {m["qualname"]: {s["name"]: s["block_id"] for s in m["sites"]}
            for c in rec["classes"] for m in c["members"]}


def test_block_ids_for_every_block_kind():
    blocks = _blocks(BLOCKS)
    assert blocks["<module>"] == {
        "ujson": "try@1", "fallback": "except@1:0", "ok": "try@1:else", "done": "try@1:finally",
        "tc": "if@10:0", "guard": "if@10:1", "new": "if@10:1", "old": "if@10:else",
        "items": None, "each": "for@17", "after_loop": "for@17:else",
        "running": None, "tick": "while@22", "stopped": "while@22:else",
        "lock": None, "held": "with@27",
        "command": None, "first": "match@30:0", "other": "match@30:1",
        "outer_cond": None, "in_class_body": "if@43:0",
        "in_comprehension": "if@43:0", "source": "if@43:0",
    }


def test_functions_and_lambdas_start_without_a_block():
    blocks = _blocks(BLOCKS)
    assert blocks["f"] == {"inner_call": "if@38:0", "plain": None}
    assert blocks["Holder.method"] == {"in_method": None}
    assert blocks["<lambda@50>"] == {"in_lambda": None}


def test_every_match_subject_is_walked_outside_the_cases():
    src = "match first(), second():\n    case (a, b):\n        inside()\n"
    assert _blocks(src)["<module>"] == {"first": None, "second": None, "inside": "match@1:0"}


def test_nested_blocks_report_the_innermost():
    src = "if a():\n    try:\n        b()\n    except E:\n        c()\n"
    assert _blocks(src)["<module>"] == {"a": None, "b": "try@2", "c": "except@2:0"}
