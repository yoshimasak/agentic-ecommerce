"""U1 iface-impl: the receiver's subtree decides (spec §5.6)."""
from rule_worlds import MIX, mixin_world
from rules_support import FakeSession, World, file_rec, klass, member, method, module_class, run, site

from graph_generator.py_model import SiteRecord
from graph_generator.py_rules import apply_upgrade

REPO = "app/repo.py"


def repo_world(tmp_path, *, second_impl=False, protocol=False, opaque=False):
    """Repo(ABC) with abstract save; ReadOnlyRepo(Repo) keeps it abstract; SqlRepo(Repo)
    implements it. f(x: ReadOnlyRepo) calls x.save() on line 14; g(y: Repo) on line 16."""
    classes = [
        module_class([member("f", line=13, params=("x",), end_line=14),
                      member("g", line=15, params=("y",), end_line=16)]),
        klass("Repo", line=1, end_line=3, kind="protocol" if protocol else "abc",
              bases=["Protocol" if protocol else "ABC"],
              members=[method("Repo.save", line=3, is_abstract=True,
                              decorators=("abstractmethod",))]),
        klass("ReadOnlyRepo", line=5, end_line=5, bases=["Repo"]),
        klass("SqlRepo", line=7, end_line=8, bases=["Repo"], members=[method("SqlRepo.save", line=8)])]
    bases = {(REPO, "Repo"): ["ext:typing.Protocol" if protocol else "ext:abc.ABC"],
             (REPO, "ReadOnlyRepo"): [(REPO, "Repo")], (REPO, "SqlRepo"): [(REPO, "Repo")]}
    if second_impl:
        classes.append(klass("FileRepo", line=10, end_line=11, bases=["Repo"],
                             members=[method("FileRepo.save", line=11)]))
        bases[(REPO, "FileRepo")] = [(REPO, "Repo")]
    if opaque:
        classes.append(klass("Weird", line=10, end_line=11, bases=["Base", "Repo"],
                             members=[method("Weird.other", line=11)]))
        bases[(REPO, "Weird")] = ["ext:lib.Base", (REPO, "Repo")]
    w = World(tmp_path, {REPO: file_rec("app.repo", classes=classes)}, bases=bases)
    sess = FakeSession(hover={(14, 4): "(parameter) x: ReadOnlyRepo", (16, 4): "(parameter) y: Repo"},
                       type_definition={(14, 4): [w.loc(REPO, 5, 6)], (16, 4): [w.loc(REPO, 1, 6)]})
    return w, sess


def upgrade(w, sess, caller, line, via="lsp"):
    recv = "x" if line == 14 else "y"
    s = site(name="save", line=line, col=6, dotted=f"{recv}.save", receiver=recv,
             receiver_pos=[line, 4], receiver_shape="name", callee_shape="attribute")
    abstract = w.decls.target(w.decls.at(REPO, 2, 8))
    rec = SiteRecord(site={"caller": f"app.repo.{caller}", "kind": "call", "name": "save",
                           "line": line, "col": 6}, status="resolved", via=via, target=abstract)
    return run(apply_upgrade(w.rule_ctx(sess, REPO, caller), s, rec)), abstract


def test_u1_single_implementation_in_the_receiver_subtree(tmp_path):
    w, sess = repo_world(tmp_path)
    rec, abstract = upgrade(w, sess, "g", 16)
    assert (rec.status, rec.via, rec.target.qualname, rec.static_target) == (
        "resolved", "iface-impl", "SqlRepo.save", abstract)


def test_u1_read_only_repo_receiver_has_no_override(tmp_path):
    w, sess = repo_world(tmp_path)
    rec, abstract = upgrade(w, sess, "f", 14)
    assert (rec.via, rec.target, rec.static_target) == ("lsp", abstract, None)


def test_u1_two_implementations_give_override_candidates(tmp_path):
    w, sess = repo_world(tmp_path, second_impl=True)
    rec, abstract = upgrade(w, sess, "g", 16)
    assert (rec.status, rec.target, rec.reason) == ("resolved", abstract, "override")
    assert sorted(t.qualname for t in rec.candidates) == ["FileRepo.save", "SqlRepo.save"]


def test_u1_skips_protocols_unknown_lookups_and_convention_records(tmp_path):
    w, sess = repo_world(tmp_path, protocol=True)
    rec, abstract = upgrade(w, sess, "g", 16)
    assert (rec.via, rec.target) == ("lsp", abstract)
    w2, sess2 = repo_world(tmp_path / "opaque", opaque=True)
    rec2, abstract2 = upgrade(w2, sess2, "g", 16)
    assert (rec2.via, rec2.target, rec2.candidates) == ("lsp", abstract2, [])
    w3, sess3 = repo_world(tmp_path / "alias")
    rec3, abstract3 = upgrade(w3, sess3, "g", 16, via="convention:alias")
    assert (rec3.via, rec3.target) == ("convention:alias", abstract3)


def test_u1_needs_a_complete_subclass_index(tmp_path):
    s = site(name="save", line=29, col=6, dotted="y.save", receiver="y", receiver_pos=[29, 4],
             receiver_shape="name", callee_shape="attribute")
    out = {}
    for dynamic in (False, True):
        w = mixin_world(tmp_path / str(dynamic), dynamic=dynamic)
        sess = FakeSession(hover={(29, 4): "(parameter) y: Repo"},
                           type_definition={(29, 4): [w.loc(MIX, 17, 6)]})
        abstract = w.decls.target(w.decls.at(MIX, 18, 8))
        rec = SiteRecord(site={"caller": "app.mix.g", "kind": "call", "name": "save",
                               "line": 29, "col": 6}, status="resolved", via="lsp", target=abstract)
        up = run(apply_upgrade(w.rule_ctx(sess, MIX, "g"), s, rec))
        out[dynamic] = (up.via, up.target.qualname)
    assert out[False] == ("iface-impl", "SqlRepo.save")
    assert out[True] == ("lsp", "Repo.save")
