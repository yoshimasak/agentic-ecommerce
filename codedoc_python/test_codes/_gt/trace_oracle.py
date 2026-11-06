#!/usr/bin/env python3
"""Runtime oracle for a fixture's ground truth (stdlib only).

Usage: uv run --python 3.12 python trace_oracle.py <fixture-dir>

Runs every entry of ground_truth/oracle_entries.json in a child interpreter
under sys.monitoring (CALL, PY_START, LINE). An entry's "pythonpath" goes in
front of sys.path (the unit's own and in-repo roots); its "sitepath" goes just
before site-packages, after the standard library, where spec §3.3 puts peer
roots. Each case of ground_truth/manifest.json is checked against what CPython
executed:
  resolved   the expected target is the called object at the site, or starts
             within three frames of it (decorator wrappers, context managers);
             in-fixture code that starts directly from the site must be a
             target, the static or syntactic target, or a runtime_target
  external   with targets (a peer repo of the fixture): judged like resolved;
             without targets: the called object lives outside the fixture in
             the expected distribution ("stdlib" for the standard library)
  ambiguous  some candidate or runtime_target runs; nothing undocumented
             starts directly from the site
  builtin    the called object comes from builtins
  dynamic, unresolved  every in-fixture function that starts directly from
             the site is a runtime_target (spec Appendix B A5)
Every runtime_target of a case must be observed at its site (master C5).
base and import cases are checked after the run through __bases__ and
sys.modules. Code objects map to qualified names through ast; a decorated
function starts at its first decorator line. Cases that name an entry must be
executed by it; cases without an entry are listed as unexecuted. The output has
one line per entry, one line per case (OK, MISS, NOT-RUN or UNEXEC) and a
summary. Exit code 0 means no miss and no failed entry.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL_ID = 4
MAX_DEPTH = 3


# ═══════════════════════════════════════════════════════════════════ child

def _child(spec_path: str, out_path: str) -> int:
    import dis
    import importlib.metadata
    import importlib.util
    import runpy
    import sysconfig

    with open(spec_path, encoding="utf-8") as handle:
        spec = json.load(handle)
    fixture = os.path.realpath(spec["fixture"])
    entry = spec["entry"]
    prefix = fixture + os.sep
    sys.dont_write_bytecode = True
    sys.path[:] = [p for p in sys.path if os.path.realpath(p or ".") != os.path.realpath(HERE)]
    site_index = next((i for i, p in enumerate(sys.path) if os.path.basename(p) in ("site-packages", "dist-packages")),
                      len(sys.path))
    for item in reversed(entry.get("sitepath", [])):
        sys.path.insert(site_index, os.path.join(fixture, item))
    for item in reversed(entry.get("pythonpath", [])):
        sys.path.insert(0, os.path.join(fixture, item))
    os.chdir(os.path.join(fixture, entry["cwd"]))
    argv = list(entry["argv"])

    in_fixture: dict[str, str | None] = {}

    def rel_of(filename: str) -> str | None:
        if filename not in in_fixture:
            real = os.path.realpath(filename) if not filename.startswith("<") else filename
            in_fixture[filename] = os.path.relpath(real, fixture).replace(os.sep, "/") \
                if real.startswith(prefix) else None
        return in_fixture[filename]

    positions: dict[object, list] = {}
    owners: dict[object, list[tuple[str, int]]] = {}

    def where(code, offset: int) -> list:
        if code not in positions:
            positions[code] = list(code.co_positions())
            table = {ins.offset: ins.opname for ins in dis.get_instructions(code)}
            current = ("?", 0)
            owners[code] = []
            for unit in range(len(positions[code])):
                if unit * 2 in table:
                    current = (table[unit * 2], unit * 2)
                owners[code].append(current)
        line, end_line, col, end_col = positions[code][offset // 2]
        opname, start = owners[code][offset // 2]
        return [rel_of(code.co_filename), line, col, end_line, end_col, opname, id(code), start]

    def module_name(glb: dict, filename: str) -> str:
        found = glb.get("__spec__")
        if found is not None and getattr(found, "name", None):
            return found.name
        name = glb.get("__name__", "")
        return name if name != "__main__" else os.path.splitext(os.path.basename(filename))[0]

    def code_identity(code, glb: dict | None) -> dict:
        rel = rel_of(code.co_filename)
        return {"kind": "code", "file": rel if rel else code.co_filename, "in_fixture": rel is not None,
                "line": code.co_firstlineno, "name": code.co_name, "co_qualname": code.co_qualname,
                "module": module_name(glb or {}, code.co_filename)}

    def object_identity(obj) -> dict:
        func = getattr(obj, "__func__", obj)
        code = getattr(func, "__code__", None)
        if code is not None:
            return code_identity(code, getattr(func, "__globals__", None))
        if isinstance(obj, type):
            mod = sys.modules.get(obj.__module__)
            filename = getattr(mod, "__file__", None) or ""
            rel = rel_of(filename) if filename else None
            name = module_name(vars(mod), filename) if mod is not None else obj.__module__
            return {"kind": "class", "module": name, "qualname": obj.__qualname__,
                    "file": rel if rel else filename, "in_fixture": rel is not None}
        owner = getattr(obj, "__objclass__", None) or getattr(getattr(obj, "__self__", None), "__class__", None)
        module = getattr(obj, "__module__", None) or getattr(owner, "__module__", None) or ""
        return {"kind": "native", "module": module, "qualname": getattr(obj, "__qualname__", type(obj).__qualname__),
                "type": type(obj).__module__ + "." + type(obj).__qualname__, "in_fixture": False}

    calls: list = []
    starts: list = []
    lines: dict[str, set[int]] = {}
    seen: set = set()
    mon = sys.monitoring

    def on_call(code, offset, callable_obj, arg0):
        if rel_of(code.co_filename) is None:
            return mon.DISABLE
        site = where(code, offset)
        ident = object_identity(callable_obj)
        key = ("C", tuple(site), json.dumps(ident, sort_keys=True))
        if key not in seen:
            seen.add(key)
            calls.append({"site": site, "callee": ident})
        return None

    def on_start(code, offset):
        frame = sys._getframe(1)
        callee = None
        via = []
        current = frame
        for depth in range(1, MAX_DEPTH + 1):
            parent = current.f_back
            if parent is None:
                break
            if rel_of(parent.f_code.co_filename) is not None:
                if callee is None:
                    callee = code_identity(code, frame.f_globals)
                site = where(parent.f_code, parent.f_lasti)
                key = ("S", tuple(site), depth, callee["file"], callee["line"], callee["name"],
                       tuple(v["line"] for v in via))
                if key not in seen:
                    seen.add(key)
                    starts.append({"site": site, "depth": depth, "callee": callee, "via": list(via)})
            via.append(code_identity(parent.f_code, parent.f_globals))
            current = parent
        return None

    module_globals: dict[str, dict] = {}

    def on_line(code, line):
        rel = rel_of(code.co_filename)
        if rel is None:
            return mon.DISABLE
        lines.setdefault(rel, set()).add(line)
        if code.co_name == "<module>" and rel not in module_globals:
            module_globals[rel] = sys._getframe(1).f_globals
        return None

    mon.use_tool_id(TOOL_ID, "trace_oracle")
    mon.register_callback(TOOL_ID, mon.events.CALL, on_call)
    mon.register_callback(TOOL_ID, mon.events.PY_START, on_start)
    mon.register_callback(TOOL_ID, mon.events.LINE, on_line)
    error = None
    exit_code = 0
    mon.set_events(TOOL_ID, mon.events.CALL | mon.events.PY_START | mon.events.LINE)
    try:
        if argv[0] == "-m":
            sys.argv = [argv[1]] + argv[2:]
            runpy.run_module(argv[1], run_name="__main__", alter_sys=True)
        else:
            script = os.path.abspath(argv[0])
            sys.argv = [script] + argv[1:]
            sys.path.insert(0, os.path.dirname(script))
            runpy.run_path(script, run_name="__main__")
    except SystemExit as exc:
        exit_code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
    except BaseException as exc:
        error = f"{type(exc).__name__}: {exc}"
        exit_code = 1
    finally:
        mon.set_events(TOOL_ID, 0)
        mon.free_tool_id(TOOL_ID)

    stdlib_dirs = [os.path.realpath(sysconfig.get_paths()[k]) for k in ("stdlib", "platstdlib")]
    owners_of: dict[str, str] = {}
    for dist in importlib.metadata.distributions():
        for item in dist.files or []:
            owners_of[os.path.realpath(str(dist.locate_file(item)))] = dist.metadata["Name"]

    def distribution(identity: dict) -> str | None:
        if identity.get("in_fixture"):
            return None
        top = (identity.get("module") or "").split(".")[0]
        if top == "builtins":
            return "builtins"
        if identity["kind"] == "native":
            return "stdlib" if top in sys.stdlib_module_names else None
        filename = identity.get("file") or ""
        if filename.startswith("<frozen"):
            return "stdlib"
        real = os.path.realpath(filename) if filename and not filename.startswith("<") else ""
        if real in owners_of:
            return owners_of[real]
        if real and any(real.startswith(d + os.sep) for d in stdlib_dirs) and "site-packages" not in real:
            return "stdlib"
        if identity["kind"] == "class" and top in sys.stdlib_module_names:
            return "stdlib"
        return None

    for record in calls + starts:
        record["callee"]["dist"] = distribution(record["callee"])

    for mod in list(sys.modules.values()):
        filename = getattr(mod, "__file__", None)
        if filename and rel_of(filename) and rel_of(filename) not in module_globals:
            module_globals[rel_of(filename)] = vars(mod)
    probes = {}
    for probe in spec.get("probes", []):
        glb = module_globals.get(probe["file"])
        result = None
        if glb is not None and probe["kind"] == "base":
            first, *rest = probe["qualname"].split(".")
            obj = glb.get(first)
            for part in rest:
                obj = getattr(obj, part, None)
            bases = getattr(obj, "__bases__", None)
            if bases is not None and probe["index"] < len(bases):
                result = object_identity(bases[probe["index"]])
        elif glb is not None and probe["kind"] == "import":
            found = glb.get("__spec__")
            package = found.parent if found is not None else glb.get("__package__")
            try:
                name = importlib.util.resolve_name("." * probe["level"] + probe["module"], package)
            except (ImportError, ValueError):
                name = None
            target = sys.modules.get(name) if name else None
            filename = getattr(target, "__file__", None)
            if target is not None:
                rel = rel_of(filename) if filename else None
                result = {"kind": "module", "module": name, "file": rel if rel else (filename or ""),
                          "in_fixture": rel is not None}
        if result is not None:
            result["dist"] = distribution(result) if result["kind"] != "module" else (
                None if result["in_fixture"] else
                owners_of.get(os.path.realpath(result["file"])) or
                ("stdlib" if result["module"].split(".")[0] in sys.stdlib_module_names else None))
        probes[probe["id"]] = result

    with open(out_path, "w", encoding="utf-8") as handle:
        json.dump({"exit_code": exit_code, "error": error, "calls": calls, "starts": starts,
                   "lines": {k: sorted(v) for k, v in lines.items()}, "probes": probes}, handle)
    return 0


# ═══════════════════════════════════════════════════════════════════ parent

def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class Oracle:
    def __init__(self, fixture_dir: str, printer=print) -> None:
        sys.dont_write_bytecode = True
        sys.path.insert(0, HERE)
        import gt_lib
        self.gt = gt_lib
        self.root = os.path.realpath(fixture_dir)
        self.printer = printer
        with open(os.path.join(self.root, "ground_truth", "manifest.json"), encoding="utf-8") as handle:
            self.manifest = json.load(handle)
        with open(os.path.join(self.root, "ground_truth", "oracle_entries.json"), encoding="utf-8") as handle:
            self.entries = {e["id"]: e for e in json.load(handle)}
        self._locators: dict[str, object] = {}
        self._defs: dict[str, object] = {}

    def locator(self, rel: str):
        if rel not in self._locators:
            self._locators[rel] = self.gt.SiteLocator(self.gt.read_source(os.path.join(self.root, rel)), rel)
        return self._locators[rel]

    def defs(self, rel: str):
        if rel not in self._defs:
            self._defs[rel] = self.gt.DefIndex(self.gt.read_source(os.path.join(self.root, rel)), rel)
        return self._defs[rel]

    def node_of(self, case: dict):
        return self.locator(case["file"]).find(case["site_kind"], case["line"], case["col"])

    def probes_for(self, entry_id: str) -> list[dict]:
        import ast
        out = []
        for case in self.manifest["cases"]:
            if case.get("entry") != entry_id or case["site_kind"] not in ("base", "import"):
                continue
            node = self.node_of(case)
            if node is None:
                continue
            loc = self.locator(case["file"])
            if case["site_kind"] == "base":
                cls = loc.parent(node)
                qual = next((q for q, entries in self.defs(case["file"]).defs.items()
                             if any(k == "class" and line == cls.lineno for k, line, _ in entries)), None)
                if qual and "<locals>" not in qual:
                    out.append({"id": case["id"], "kind": "base", "file": case["file"],
                                "qualname": qual, "index": cls.bases.index(node)})
            elif isinstance(node, ast.ImportFrom) and node.module:
                out.append({"id": case["id"], "kind": "import", "file": case["file"],
                            "module": node.module, "level": node.level})
            else:
                text = self.gt.split_lines(self.gt.read_source(os.path.join(self.root, case["file"])))[case["line"] - 1]
                alias = [a for a in node.names if self.gt.utf8_to_utf16(text, a.col_offset) <= case["col"]][-1]
                out.append({"id": case["id"], "kind": "import", "file": case["file"], "module": alias.name,
                            "level": node.level if isinstance(node, ast.ImportFrom) else 0})
        return out

    def run_entry(self, entry: dict) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            spec_path = os.path.join(tmp, "spec.json")
            out_path = os.path.join(tmp, "trace.json")
            with open(spec_path, "w", encoding="utf-8") as handle:
                json.dump({"fixture": self.root, "entry": entry, "probes": self.probes_for(entry["id"])}, handle)
            script = os.path.join(HERE, "trace_oracle.py")
            if entry.get("requirements"):
                command = ["uv", "run", "--no-project", "--python", "3.12"]
                for req in entry["requirements"]:
                    command += ["--with", req]
                command += ["python", script, "--child", spec_path, out_path]
            else:
                command = [sys.executable, script, "--child", spec_path, out_path]
            env = {k: v for k, v in os.environ.items()
                   if k not in ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "VIRTUAL_ENV")}
            env["PYTHONDONTWRITEBYTECODE"] = "1"
            proc = subprocess.run(command, env=env, capture_output=True, text=True, timeout=600)
            if proc.returncode != 0 or not os.path.isfile(out_path):
                return {"exit_code": proc.returncode or 1, "error": proc.stderr.strip()[-2000:],
                        "calls": [], "starts": [], "lines": {}, "probes": {}}
            with open(out_path, encoding="utf-8") as handle:
                trace = json.load(handle)
            trace["stdout"] = proc.stdout
            return trace

    # ----------------------------------------------------------- judging
    def target_matches(self, target: dict, identity: dict) -> bool:
        if not identity.get("in_fixture") or identity.get("file") != target["file"]:
            return False
        if identity["kind"] == "class":
            return target["kind"] == "class" and identity["qualname"] == target["qualname"]
        if identity["kind"] != "code":
            return False
        qual = self.defs(target["file"]).by_first_line.get((identity["line"], identity["name"]))
        return qual == target["qualname"]

    def fq_of(self, identity: dict) -> str | None:
        if identity["kind"] == "class":
            return identity["module"] + "." + identity["qualname"]
        if identity["kind"] != "code":
            return identity.get("module", "") + "." + identity.get("qualname", "")
        if identity.get("in_fixture"):
            qual = self.defs(identity["file"]).by_first_line.get((identity["line"], identity["name"]))
            if qual:
                return identity["module"] + "." + qual
        return identity["module"] + "." + identity["co_qualname"]

    def label(self, identity: dict) -> str:
        where = identity.get("file", "") if identity.get("in_fixture") else identity.get("dist") or "?"
        return f"{self.fq_of(identity)} ({where})"

    def site_events(self, case: dict, trace: dict):
        import ast
        node = self.node_of(case)
        if node is None:
            return None
        loc = self.locator(case["file"])
        spans = {loc.span(node)}
        parent = loc.parent(node)
        if case["site_kind"] == "call":
            if isinstance(parent, ast.Call) and parent.func is node:
                spans.add(loc.span(parent))
            if isinstance(parent, ast.Await):
                spans.add(loc.span(parent))
        rel = case["file"]

        def at(site: list) -> bool:
            return site[0] == rel and (site[1], site[2], site[3], site[4]) in spans

        calls = [c for c in trace["calls"] if at(c["site"])]
        starts = [s for s in trace["starts"] if at(s["site"])]
        with_offsets = {(s["site"][6], s["site"][7]) for s in starts if s["site"][5] == "BEFORE_WITH"}
        with_offsets |= {(c["site"][6], c["site"][7]) for c in calls if c["site"][5] == "BEFORE_WITH"}
        first_with = {code: off for code, off in sorted(with_offsets, key=lambda t: -t[1])}

        def own(site: list) -> bool:
            limit = first_with.get(site[6])
            if case["site_kind"] == "with":
                return limit is not None and site[7] >= limit
            if case["site_kind"] == "call":
                return limit is None or site[7] < limit
            return True

        direct = [s for s in starts if s["depth"] == 1 and own(s["site"])]
        return calls, starts, direct

    def judge(self, case: dict, trace: dict) -> tuple[str, str]:
        expect = case["expect"]
        status = expect["status"]
        if case["site_kind"] in ("base", "import"):
            if case["line"] not in trace["lines"].get(case["file"], []):
                return "UNEXEC", "line not executed"
            found = trace["probes"].get(case["id"])
            if found is None:
                return "MISS", "runtime object not found"
            return self.judge_object(expect, found)
        events = self.site_events(case, trace)
        if events is None:
            return "MISS", "no site of this kind at the case position"
        calls, starts, direct = events
        executed = bool(calls or starts) or (
            case["site_kind"] not in ("call", "decorator", "with")
            and case["line"] in trace["lines"].get(case["file"], []))
        if not executed:
            return "UNEXEC", "site not reached"
        observed = [c["callee"] for c in calls] + [s["callee"] for s in starts]
        seen = ", ".join(sorted({self.label(i) for i in observed if i.get("in_fixture")})) or "-"
        unseen = [t["fq"] for t in expect.get("runtime_targets") or []
                  if not any(self.target_matches(t, i) for i in observed)]
        if unseen:
            return "MISS", f"runtime target {', '.join(unseen)} not observed at the site; observed {seen}"
        if status in ("dynamic", "unresolved"):
            documented = expect.get("runtime_targets") or []
            stray = [s["callee"] for s in direct if s["callee"].get("in_fixture")
                     and not any(self.target_matches(t, s["callee"]) for t in documented)]
            if stray:
                return "MISS", "undocumented runtime target " + ", ".join(sorted({self.label(i) for i in stray}))
            return "OK", f"observed {seen}"
        if status in ("builtin", "external") and not expect.get("targets"):
            want = "builtins" if status == "builtin" else (expect.get("external") or {}).get("dist")
            native = [c["callee"] for c in calls if not c["callee"].get("in_fixture")]
            if case["site_kind"] != "call":
                native += [s["callee"] for s in direct if not s["callee"].get("in_fixture")]
            dists = {_normalize(i["dist"]) if i.get("dist") not in (None, "stdlib", "builtins") else i.get("dist")
                     for i in native}
            if want is None:
                return ("OK", f"observed {dists}") if native else ("MISS", "no external callee observed")
            if _normalize(want) in dists or want in dists:
                return "OK", f"{status} {want}"
            return "MISS", f"expected {status} {want}, observed {sorted(map(str, dists)) or seen}"
        targets = expect.get("targets") or []
        candidates = expect.get("candidates") or []
        documented = list(expect.get("runtime_targets") or [])
        if expect.get("static_target"):
            documented.append(expect["static_target"])
        definite = status in ("resolved", "external")
        primary = targets if definite else candidates
        if definite and candidates:
            primary = targets + candidates
        allowed = targets + candidates + documented
        reached = [t for t in primary + documented if any(self.target_matches(t, i) for i in observed)]
        if definite and not candidates:
            reached_primary = [t for t in targets if any(self.target_matches(t, i) for i in observed)]
            if not reached_primary and not (documented and reached):
                return "MISS", f"expected {[t['fq'] for t in targets]}, observed {seen}"
        elif not reached:
            return "MISS", f"expected one of {[t['fq'] for t in primary + documented]}, observed {seen}"
        syntactic = expect.get("syntactic_target")
        if status == "resolved" and syntactic and case["site_kind"] == "call":
            if not any(self.fq_of(s["callee"]) == syntactic for s in direct):
                return "MISS", f"syntactic target {syntactic} not entered first; observed {seen}"
        stray = [s["callee"] for s in direct if s["callee"].get("in_fixture")
                 and not any(self.target_matches(t, s["callee"]) for t in allowed)
                 and self.fq_of(s["callee"]) != syntactic]
        if stray:
            return "MISS", "undocumented runtime target " + ", ".join(sorted({self.label(i) for i in stray}))
        return "OK", ", ".join(t["fq"] for t in reached) or seen

    def judge_object(self, expect: dict, found: dict) -> tuple[str, str]:
        status = expect["status"]
        if status == "builtin":
            ok = found.get("dist") == "builtins"
            return ("OK", "builtin") if ok else ("MISS", f"expected builtin, got {found}")
        if status == "external" and not expect.get("targets"):
            want = (expect.get("external") or {}).get("dist")
            got = found.get("dist")
            ok = not found.get("in_fixture") and (want is None or (got and (got == want or _normalize(got) == _normalize(want))))
            return ("OK", f"external {got}") if ok else ("MISS", f"expected external {want}, got {found}")
        for target in (expect.get("targets") or []) + (expect.get("candidates") or []):
            if found.get("in_fixture") and found.get("file") == target["file"] and (
                    target["kind"] == "module" or found.get("qualname") == target["qualname"]):
                return "OK", target["fq"]
        if status in ("dynamic", "unresolved"):
            return "OK", f"observed {found}"
        return "MISS", f"expected {[t['fq'] for t in expect.get('targets') or []]}, got {found}"

    def run(self) -> int:
        fixture = self.manifest["fixture"]
        self.printer(f"trace_oracle: {fixture} (Python {sys.version.split()[0]})")
        traces = {}
        failed = False
        for eid, entry in self.entries.items():
            trace = self.run_entry(entry)
            traces[eid] = trace
            if trace["exit_code"] != 0 or trace.get("error"):
                failed = True
                self.printer(f"  entry {eid}: FAILED (exit {trace['exit_code']}): {trace.get('error')}")
            else:
                self.printer(f"  entry {eid}: ok ({len(trace['calls'])} calls, {len(trace['starts'])} starts)")
        counts = {"OK": 0, "MISS": 0, "UNEXEC": 0, "NOT-RUN": 0}
        unexecuted = []
        for case in self.manifest["cases"]:
            eid = case.get("entry")
            if eid is None:
                counts["UNEXEC"] += 1
                unexecuted.append(f"{case['id']} (no entry)")
                continue
            verdict, detail = self.judge(case, traces[eid])
            if verdict == "UNEXEC":
                verdict = "NOT-RUN"
            counts[verdict] += 1
            self.printer(f"  {verdict:7} {case['id']:9} {detail}")
        for item in unexecuted:
            self.printer(f"  UNEXEC  {item}")
        total = len(self.manifest["cases"])
        self.printer(f"summary: {total} cases: {counts['OK']} confirmed, {counts['MISS']} missed, "
                     f"{counts['NOT-RUN']} not run by their entry, {counts['UNEXEC']} without entry")
        return 1 if failed or counts["MISS"] or counts["NOT-RUN"] else 0


def main(argv: list[str]) -> int:
    if len(argv) == 4 and argv[1] == "--child":
        return _child(argv[2], argv[3])
    if len(argv) != 2:
        print("usage: trace_oracle.py <fixture-dir>", file=sys.stderr)
        return 2
    if sys.version_info[:2] != (3, 12):
        print(f"trace_oracle needs Python 3.12 (got {sys.version.split()[0]}); "
              "run it with: uv run --python 3.12 python trace_oracle.py <fixture-dir>", file=sys.stderr)
        return 2
    return Oracle(argv[1]).run()


if __name__ == "__main__":
    sys.exit(main(sys.argv))
