"""Small builders for C2 entity records, used by the sub-plan 06 tests."""
from __future__ import annotations


def member(qualname: str, *, kind: str = "method", name: str | None = None,
           start: int = 1, end: int | None = None, ranges=(), decorators=(),
           is_abstract: bool = False, is_async: bool = False, is_generator: bool = False,
           local_names=(), single_bindings=None, sites=(), definitions: int = 1) -> dict:
    if name is None:
        name = qualname.rsplit(".", 1)[-1].split("{", 1)[0]
    return {"name": name, "qualname": qualname, "member_kind": kind,
            "decorators": [dict(d) for d in decorators], "is_async": is_async,
            "is_generator": is_generator, "is_abstract": is_abstract, "overloads": 0,
            "params": [], "returns": None, "name_ranges": [list(r) for r in ranges],
            "definitions": definitions, "start_line": start, "end_line": end or start,
            "sites": [dict(s) for s in sites], "local_names": list(local_names),
            "single_bindings": dict(single_bindings or {})}


def klass(qualname: str, *, kind: str = "class", start: int = 1, end: int | None = None,
          bases=(), metaclass: str | None = None, decorators=(), defines=(), members=(),
          name_ranges=(), assigned=(), variants_differ: bool = False) -> dict:
    return {"name": qualname.rsplit(".", 1)[-1], "qualname": qualname, "kind": kind,
            "class_decorators": [dict(d) for d in decorators],
            "bases": [{"text": b, "line": start, "col": 0} for b in bases],
            "metaclass": {"text": metaclass, "line": start, "col": 0} if metaclass else None,
            "defines": list(defines), "assigned": list(assigned),
            "name_ranges": [list(r) for r in name_ranges], "definitions": 1,
            "variants_differ": variants_differ,
            "start_line": start, "end_line": end or start, "members": list(members)}


def module_class(end: int, members=(), local_names=()) -> dict:
    body = member("<module>", kind="module_body", name="<module>", start=1, end=end,
                  local_names=local_names)
    return klass("<module>", kind="module", start=1, end=end, members=[body, *members])


def binding(kind: str = "assign", *, line: int = 1, module: str | None = None,
            from_module: str | None = None, imported: str | None = None) -> dict:
    return {"kind": kind, "line": line, "condition": None, "block_id": None,
            "from_module": from_module, "module": module, "imported": imported,
            "star": kind == "star_import"}


def file_record(module: str, unit: str, classes, *, bindings=None) -> dict:
    return {"sha256": "0", "module": module, "unit": unit, "origin": "package",
            "syntax_errors": [], "classes": list(classes), "imports": [],
            "bindings": dict(bindings or {}), "exports": [], "attribute_names": []}
