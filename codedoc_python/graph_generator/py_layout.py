"""Providers, duplicates, peers, session groups, execution environments,
filtered views and the generated pyright config (spec §3.3, §3.6, §3.8, §7.2).

Provider ids: "unit:<key>" (this repo), "peer:<repo>:<key>", "site:<abs dir>"
(an env's site-packages or PEP 582 lib dir, plus the editable roots it adds),
and "stub:<top-level name>" (pyright's bundled third-party stubs; only next to
a peer path, spec §7.2 rule 3). Module paths are dotted: a top-level module, a
regular package, or a module/regular package inside a PEP 420 namespace portion.
"""
from __future__ import annotations

import bisect
import hashlib
import json
import os
import re
import shutil
from urllib.parse import unquote, urlparse

from . import config
from .py_envs import discovery_json, editable_roots, make_empty_env, unit_python_version
from .py_model import (
    Discovery, Dist, Env, ExecEnv, Layout, Peer, SessionGroup, Unit, normalize_dist)
from .py_units import dependency_closure

_RUNTIME_SUFFIXES = (".py", ".so", ".pyd")


# ---------------------------------------------------------------- module paths

def _file_module(name: str, suffixes: tuple[str, ...]) -> str | None:
    if not name.endswith(suffixes):
        return None
    stem = name.split(".", 1)[0]
    return stem if stem.isidentifier() and stem != "__init__" else None


def _module_paths(root: str, skip: frozenset[str], stop: frozenset[str]) -> dict[str, str]:
    """Module path -> representative file or package dir for everything importable from root."""
    out: dict[str, str] = {}
    seen: set[str] = set()

    def walk(d: str, prefix: str) -> None:
        real = os.path.realpath(d)
        if real in seen:
            return
        seen.add(real)
        try:
            names = sorted(os.listdir(d))
        except OSError:
            return
        for name in names:
            if name.startswith(".") or name in skip or name == "__pycache__":
                continue
            p = os.path.join(d, name)
            if os.path.isdir(p):
                if not name.isidentifier() or os.path.realpath(p) in stop:
                    continue
                if os.path.isfile(os.path.join(p, "__init__.py")) or os.path.isfile(
                        os.path.join(p, "__init__.pyi")):
                    out.setdefault(prefix + name, p)
                else:
                    walk(p, prefix + name + ".")
            else:
                mod = _file_module(name, _RUNTIME_SUFFIXES)
                if mod:
                    out.setdefault(prefix + mod, p)

    if os.path.isdir(root):
        walk(root, "")
    return out


def _file_url_path(url: object) -> str | None:
    if not isinstance(url, str) or not url.startswith("file:"):
        return None
    return os.path.realpath(unquote(urlparse(url).path))


def _under(path: str, root: str) -> bool:
    root = os.path.realpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


class _Index:
    """Cached enumerations shared by every unit of one layout."""

    def __init__(self, disc: Discovery, peers: list[Peer], dists: dict[str, list[Dist]],
                 skip: frozenset[str]) -> None:
        self.disc, self.peers, self.skip = disc, peers, skip
        self.repo_root = os.path.abspath(disc.repo_root)
        self.local_stop = frozenset(
            os.path.realpath(os.path.join(self.repo_root, r))
            for u in disc.units for r in (u.root, *u.import_roots))
        self.peer_stop = {p.name: frozenset(os.path.realpath(os.path.join(p.root, r))
                                            for u in p.units for r in (u.root, *u.import_roots))
                          for p in peers}
        self.root_owner: dict[str, str] = {}
        for u in disc.units:
            for r in u.import_roots:
                self.root_owner.setdefault(os.path.realpath(os.path.join(self.repo_root, r)),
                                           f"unit:{u.key}")
        for p in peers:
            for u in p.units:
                for r in u.import_roots:
                    self.root_owner.setdefault(os.path.realpath(os.path.join(p.root, r)),
                                               f"peer:{p.name}:{u.key}")
        self.file_owner: dict[str, Dist] = {}
        for ds in dists.values():
            for d in ds:
                for f in d.files:
                    self.file_owner.setdefault(f, d)
        self.unit_dirs = sorted(((os.path.realpath(os.path.join(self.repo_root, u.root)), u)
                                 for u in disc.units), key=lambda x: -len(x[0]))
        self.peer_dirs = {p.name: sorted(((os.path.realpath(os.path.join(p.root, u.root)), u)
                                          for u in p.units), key=lambda x: -len(x[0]))
                          for p in peers}
        self._editables: dict[str, list[str]] = {}
        self.editable_site: dict[str, str] = {}
        for env in {e.prefix: e for e in disc.envs.values()}.values():
            for sp in self.site_dirs(env):
                for r in self.editables(sp):
                    self.editable_site.setdefault(r, sp)
        self._cache: dict[tuple[str, str], dict[str, str]] = {}

    def editables(self, site_dir: str) -> list[str]:
        if site_dir not in self._editables:
            self._editables[site_dir] = editable_roots(site_dir)
        return self._editables[site_dir]

    def paths(self, root: str, kind: str) -> dict[str, str]:
        """kind: 'local' (this repo), 'peer:<name>', 'site', 'editable'."""
        key = (os.path.realpath(root), kind)
        if key not in self._cache:
            if kind == "local":
                found = _module_paths(root, self.skip, self.local_stop)
            elif kind.startswith("peer:"):
                found = _module_paths(root, self.skip, self.peer_stop[kind[5:]])
            elif kind == "site":
                found = _module_paths(root, frozenset(), frozenset())
            else:
                found = _module_paths(root, self.skip, frozenset())
            self._cache[key] = found
        return self._cache[key]

    def site_provider(self, rep: str, site_dir: str) -> str:
        """unit:/peer: for a site-packages copy with direct_url.json evidence (spec §5.3 row 4).

        dir_info: the unit whose root holds the URL path, if its name is the dist's.
        archive_info (a built wheel): the one unit with the dist's name; two or more
        same-named units leave the copy a site: provider, so G5 sees the duplicate.
        """
        f = rep if os.path.isfile(rep) else os.path.join(rep, "__init__.py")
        dist = self.file_owner.get(os.path.realpath(f))
        direct = (dist.direct_url or {}) if dist is not None else {}
        url = _file_url_path(direct.get("url"))
        if dist is None or url is None:
            return f"site:{site_dir}"
        scopes = [("unit:", self.repo_root, self.unit_dirs)] + [
            (f"peer:{p.name}:", p.root, self.peer_dirs[p.name]) for p in self.peers]
        for prefix, base, dirs in scopes:
            if not _under(url, base):
                continue
            named = [u for _, u in dirs if normalize_dist(u.display_name) == dist.key]
            hit = None
            if "dir_info" in direct:
                owner = next((u for d, u in dirs if _under(url, d)), None)
                hit = owner if owner is not None and owner in named else None
            elif "archive_info" in direct and len(named) == 1:
                hit = named[0]
            if hit is not None:
                return prefix + hit.key
        return f"site:{site_dir}"

    def site_dirs(self, env: Env) -> list[str]:
        return list(env.site_packages) + (list(env.extra_paths) if env.kind == "pep582" else [])

    def extra_provider(self, root: str, env: Env) -> tuple[str, str]:
        """(provider id, enumeration kind) for one Env.extra_paths entry."""
        if env.kind == "pep582" and root in env.extra_paths:
            return f"site:{root}", "site"
        real = os.path.realpath(root)
        pid = self.root_owner.get(real) or f"site:{self.editable_site.get(real, root)}"
        if pid.startswith("unit:"):
            return pid, "local"
        if pid.startswith("peer:"):
            return pid, f"peer:{pid.split(':')[1]}"
        return pid, "editable"


# ---------------------------------------------------------------- providers

def visible_peers(disc: Discovery, peers: list[Peer]) -> dict[str, list[tuple[str, str]]]:
    """unit key -> [(peer repo, peer unit key)] for peer units whose distribution it declares.

    A declared name counts in either list discovery filed it under: an in-repo
    unit with the same key (a fork) puts it in in_repo_deps (spec §7.2 rule 2)."""
    return {u.key: [(p.name, pu.key) for p in peers for pu in p.units
                    if pu.key in u.declared_deps or pu.key in u.in_repo_deps]
            for u in disc.units}


def _provider_map(disc: Discovery, peers: list[Peer], dists: dict[str, list[Dist]], *,
                  skip: frozenset[str], stdlib: frozenset[str],
                  stub_names: frozenset[str]) -> dict[str, dict[str, list[str]]]:
    idx = _Index(disc, peers, dists, skip)
    closure = dependency_closure(disc.units)
    by_key = {u.key: u for u in disc.units}
    vis = visible_peers(disc, peers)
    peer_units = {(p.name, u.key): (p, u) for p in peers for u in p.units}
    out: dict[str, dict[str, list[str]]] = {}
    for u in disc.units:
        mp: dict[str, list[str]] = {}

        def add(module: str, pid: str) -> None:
            ids = mp.setdefault(module, [])
            if pid not in ids:
                ids.append(pid)

        for key in (u.key, *closure[u.key]):
            for r in by_key[key].import_roots:
                for m in idx.paths(os.path.join(idx.repo_root, r), "local"):
                    add(m, f"unit:{key}")
        for repo, key in vis[u.key]:
            peer, pu = peer_units[(repo, key)]
            for r in pu.import_roots:
                for m in idx.paths(os.path.join(peer.root, r), f"peer:{repo}"):
                    if m.split(".")[0] in stdlib:
                        continue                   # CPython finds the stdlib first: hidden
                    add(m, f"peer:{repo}:{key}")
                    if m.split(".")[0] in stub_names:
                        add(m, f"stub:{m.split('.')[0]}")
        for sp in idx.site_dirs(disc.envs[u.key]):
            for m, rep in idx.paths(sp, "site").items():
                if m.split(".")[0] not in stdlib:
                    add(m, idx.site_provider(rep, sp))
            for root in idx.editables(sp):
                pid = idx.root_owner.get(root, f"site:{sp}")
                kind = "local" if pid.startswith("unit:") else (
                    f"peer:{pid.split(':')[1]}" if pid.startswith("peer:") else "editable")
                for m in idx.paths(root, kind):
                    if pid.startswith("unit:") or m.split(".")[0] not in stdlib:
                        add(m, pid)
        out[u.key] = mp
    return out


def provider_map(disc: Discovery, peers: list[Peer],
                 dists: dict[str, list[Dist]]) -> dict[str, dict[str, list[str]]]:
    """unit key -> module path -> provider ids, without stdlib or stub filtering (config.SKIP_DIRS)."""
    return _provider_map(disc, peers, dists, skip=frozenset(config.SKIP_DIRS),
                         stdlib=frozenset(), stub_names=frozenset())


def find_duplicates(providers: dict[str, dict[str, list[str]]]) -> dict[str, dict[str, list[str]]]:
    """Per unit, module paths that two or more distinct providers ship.

    A path also counts when another provider ships something under it or above
    it (a regular package in one provider, namespace content in another).
    """
    out: dict[str, dict[str, list[str]]] = {}
    for unit, mp in providers.items():
        keys = sorted(mp)
        dups: dict[str, list[str]] = {}
        for m in keys:
            ids = list(mp[m])
            i = bisect.bisect_right(keys, m)
            while i < len(keys) and keys[i].startswith(m + "."):
                ids += [x for x in mp[keys[i]] if x not in ids]
                i += 1
            parts = m.split(".")
            for n in range(1, len(parts)):
                ids += [x for x in mp.get(".".join(parts[:n]), []) if x not in ids]
            if len(ids) >= 2:
                dups[m] = ids
        if dups:
            out[unit] = dups
    return out


def _hidden_peer_entries(disc: Discovery, peers: list[Peer], idx: _Index,
                         dups: dict[str, dict[str, list[str]]],
                         stdlib: frozenset[str]) -> list[dict]:
    """Peer module paths hidden from an importing unit: stdlib names and duplicates (spec §7.2)."""
    out: list[dict] = []
    vis = visible_peers(disc, peers)
    peer_units = {(p.name, u.key): (p, u) for p in peers for u in p.units}
    for u in disc.units:
        for repo, key in vis[u.key]:
            peer, pu = peer_units[(repo, key)]
            for r in pu.import_roots:
                for m in idx.paths(os.path.join(peer.root, r), f"peer:{repo}"):
                    why = "stdlib" if m.split(".")[0] in stdlib else (
                        "duplicate" if m in dups.get(u.key, {}) else None)
                    if why:
                        out.append({"unit": u.key, "peer": f"{repo}:{key}", "module": m, "why": why})
    return out


def build_layout(disc: Discovery, peers: list[Peer], out_dir: str, *,
                 dists: dict[str, list[Dist]], stdlib: frozenset[str],
                 stub_names: frozenset[str], skip_dirs: set[str]) -> Layout:
    """Providers, duplicates, hidden peer entries, groups, execution environments and views."""
    skip = frozenset(skip_dirs)
    providers = _provider_map(disc, peers, dists, skip=skip, stdlib=stdlib, stub_names=stub_names)
    dups = find_duplicates(providers)
    idx = _Index(disc, peers, dists, skip)
    builder = _Builder(disc, peers, idx, dups, stdlib)
    groups = _groups(disc, out_dir)
    for g in groups:
        g.exec_envs = builder.exec_envs(g)
    return Layout(groups=groups, providers=providers, duplicates=dups,
                  hidden_peer_entries=_hidden_peer_entries(disc, peers, idx, dups, stdlib),
                  views=builder.views)


# ---------------------------------------------------------------- groups and environments

def _depth_sort(envs: list[ExecEnv]) -> list[ExecEnv]:
    seen: set[str] = set()
    unique = []
    for e in envs:
        if e.root not in seen:
            seen.add(e.root)
            unique.append(e)
    return sorted(unique, key=lambda e: (-len(os.path.normpath(e.root).split(os.sep)), e.root))


def _contains_rel(root: str, relpath: str) -> bool:
    return root == "" or relpath.startswith(root + "/")


class _Builder:
    """Execution environments and filtered views of one layout (spec §3.6)."""

    def __init__(self, disc: Discovery, peers: list[Peer], idx: _Index,
                 dups: dict[str, dict[str, list[str]]], stdlib: frozenset[str]) -> None:
        self.disc, self.peers, self.idx, self.dups, self.stdlib = disc, peers, idx, dups, stdlib
        self.root = idx.repo_root
        self.by_key = {u.key: u for u in disc.units}
        self.closure = dependency_closure(disc.units)
        self.vis = visible_peers(disc, peers)
        self.peer_units = {(p.name, u.key): (p, u) for p in peers for u in p.units}
        self.peer_closure = {p.name: dependency_closure(list(p.units)) for p in peers}
        self.views: list[dict] = []

    def abs_roots(self, unit: Unit, base: str) -> list[str]:
        return [os.path.join(base, r) if r else base for r in unit.import_roots]

    def offer(self, group: SessionGroup, unit_key: str, pid: str, root: str, kind: str) -> str:
        """The root itself, or a filtered view when some entry under it is hidden from unit_key."""
        dups = self.dups.get(unit_key, {})
        hidden = sorted(m for m in self.idx.paths(root, kind) if _hidden(m, pid, dups, self.stdlib))
        if not hidden:
            return root
        view_dir = os.path.join(group.config_dir, "views", _slug(unit_key), _slug(pid),
                                hashlib.sha256(root.encode()).hexdigest()[:8])
        if not any(v["dir"] == view_dir for v in self.views):
            self.views.append({"unit": unit_key, "provider": pid, "dir": view_dir, "root": root,
                               "group": group.group_id, "hidden": hidden})
        return view_dir

    def context(self, group: SessionGroup, key: str, env: Env) -> list[str]:
        """extraPaths after the unit's own roots: dependencies, peers, editable roots (spec §3.6)."""
        out: list[str] = []
        for dep in self.closure[key]:
            for r in self.abs_roots(self.by_key[dep], self.root):
                out.append(self.offer(group, key, f"unit:{dep}", r, "local"))
        for repo, pkey in self.vis[key]:
            peer, pu = self.peer_units[(repo, pkey)]
            for r in self.abs_roots(pu, peer.root):
                out.append(self.offer(group, key, f"peer:{repo}:{pkey}", r, f"peer:{repo}"))
        for r in env.extra_paths:
            pid, kind = self.idx.extra_provider(r, env)
            out.append(self.offer(group, key, pid, r, kind))
        return list(dict.fromkeys(out))

    def peer_context(self, peer: Peer, unit: Unit) -> list[str]:
        by_key = {u.key: u for u in peer.units}
        out: list[str] = []
        for dep in self.peer_closure[peer.name][unit.key]:
            out += self.abs_roots(by_key[dep], peer.root)
        return out

    def exec_envs(self, group: SessionGroup) -> list[ExecEnv]:
        members = list(group.units)
        local: list[str] = []
        for k in members:
            for x in (k, *self.closure[k]):
                if x not in local:
                    local.append(x)
        envs: list[ExecEnv] = []
        peer_seen: list[tuple[str, str]] = []
        for key in local:
            unit = self.by_key[key]
            ctx = self.context(group, key, self.disc.envs[key] if key in members else group.env)
            roots = self.abs_roots(unit, self.root)
            owner = f"{self.disc.repo}:{key}"
            for r in roots:
                envs.append(ExecEnv(r, tuple([x for x in roots if x != r] + ctx), owner))
            loose = sorted({os.path.dirname(f) for f, k in self.disc.unit_of_file.items()
                            if k == key and not any(_contains_rel(r, f) for r in unit.import_roots)})
            for d in loose:
                envs.append(ExecEnv(os.path.join(self.root, d) if d else self.root,
                                    tuple(roots + ctx), owner))
            for repo, pkey in self.vis[key]:
                for dep in (pkey, *self.peer_closure[repo][pkey]):
                    if (repo, dep) not in peer_seen:
                        peer_seen.append((repo, dep))
        for repo, pkey in peer_seen:
            peer, pu = self.peer_units[(repo, pkey)]
            roots = self.abs_roots(pu, peer.root)
            ctx = self.peer_context(peer, pu)
            for r in roots:
                envs.append(ExecEnv(r, tuple([x for x in roots if x != r] + ctx), f"{repo}:{pkey}"))
        done = 0
        while True:                            # a provider's own context may add more views
            pending = [v for v in self.views if v["group"] == group.group_id]
            if done == len(pending):
                break
            v = pending[done]
            done += 1
            envs.append(ExecEnv(v["dir"], tuple(self.provider_context(group, v)),
                                self.provider_owner(v["provider"])))
        return _depth_sort(envs)

    def provider_owner(self, pid: str) -> str:
        if pid.startswith("unit:"):
            return f"{self.disc.repo}:{pid[5:]}"
        if pid.startswith("peer:"):
            return pid[5:]
        return pid

    def provider_context(self, group: SessionGroup, view: dict) -> list[str]:
        """The provider's own import context: the mirrored root first, then its other roots."""
        pid, root = view["provider"], view["root"]
        if pid.startswith("unit:"):
            key = pid[5:]
            roots = self.abs_roots(self.by_key[key], self.root)
            env = self.disc.envs[key] if key in group.units else group.env
            return list(dict.fromkeys([root] + roots + self.context(group, key, env)))
        if pid.startswith("peer:"):
            repo, key = pid[5:].split(":", 1)
            peer, pu = self.peer_units[(repo, key)]
            roots = self.abs_roots(pu, peer.root)
            return list(dict.fromkeys([root] + roots + self.peer_context(peer, pu)))
        return [root]


def _groups(disc: Discovery, out_dir: str) -> list[SessionGroup]:
    groups: list[SessionGroup] = []
    index: dict[tuple[str, str], SessionGroup] = {}
    for u in disc.units:
        env = disc.envs[u.key]
        version = unit_python_version(disc, u.key)
        gk = (os.path.realpath(env.prefix), version)
        if gk not in index:
            gid = f"g{len(groups) + 1}"
            lsp_dir = os.path.join(os.path.abspath(out_dir), "lsp")
            index[gk] = SessionGroup(group_id=gid, env=env, python_version=version, units=[],
                                     exec_envs=[], config_dir=os.path.join(lsp_dir, gid), files=[])
            groups.append(index[gk])
            if env.kind == "pep582":                # pyright's venv for this group (pyright_config)
                make_empty_env(lsp_dir, version)
        index[gk].units.append(u.key)
    for g in groups:
        g.files = sorted(f for f, k in disc.unit_of_file.items() if k in g.units)
    return groups


def _slug(text: str) -> str:
    if text.startswith("site:"):
        return "site-" + hashlib.sha256(text.encode()).hexdigest()[:10]
    return re.sub(r"[^A-Za-z0-9._-]+", "_", text)


def _hidden(m: str, pid: str, dups: dict[str, list[str]], stdlib: frozenset[str]) -> bool:
    if m in dups:
        return True
    return not pid.startswith("unit:") and m.split(".")[0] in stdlib


# ---------------------------------------------------------------- config and files

_STUB_OR_RUNTIME = (".py", ".pyi", ".so", ".pyd")


def _rel(path: str, base: str) -> str:
    return os.path.relpath(path, base).replace(os.sep, "/")


def pyright_config(group: SessionGroup, repo_root: str, skip_dirs: set[str],
                   platform: str) -> dict:
    """pyrightconfig.json content for one group; include/exclude relative to config_dir (spec §3.6)."""
    repo = os.path.abspath(repo_root)
    lsp_dir = os.path.dirname(os.path.abspath(group.config_dir))
    members = set(group.units)
    roots: list[str] = []
    for e in group.exec_envs:
        key = e.owner.split(":", 1)[1]
        inside = e.root == repo or e.root.startswith(repo.rstrip(os.sep) + os.sep)
        if key in members and inside and not e.root.startswith(lsp_dir + os.sep):
            roots.append(e.root)
    roots = [r for r in roots if not any(o != r and r.startswith(o.rstrip(os.sep) + os.sep)
                                         for o in roots)]
    rel_repo = _rel(repo, group.config_dir)
    prefix = os.path.normpath(group.env.prefix)
    if group.env.kind == "pep582":            # __pypackages__ has no venv layout: use the empty env
        prefix = os.path.join(lsp_dir, f"empty-env-{group.python_version}")
    return {
        "include": sorted({_rel(r, group.config_dir) for r in roots}),
        "exclude": [f"{rel_repo}/**/{d}" for d in sorted(skip_dirs)] + [f"{rel_repo}/**/.*"],
        "pythonVersion": group.python_version,
        "pythonPlatform": platform,
        "venvPath": os.path.dirname(prefix),
        "venv": os.path.basename(prefix),
        "executionEnvironments": [{"root": e.root, "extraPaths": list(e.extra_paths)}
                                  for e in group.exec_envs],
    }


def _mirror(src: str, dst: str, hidden: set[str], prefix: str) -> None:
    os.makedirs(dst, exist_ok=True)
    for name in sorted(os.listdir(src)):
        if name == "__pycache__":
            continue
        p = os.path.join(src, name)
        if os.path.isdir(p):
            m = prefix + name
            is_pkg = os.path.isfile(os.path.join(p, "__init__.py")) or os.path.isfile(
                os.path.join(p, "__init__.pyi"))
            if m in hidden:
                continue
            if not is_pkg and any(h.startswith(m + ".") for h in hidden):
                _mirror(p, os.path.join(dst, name), hidden, m + ".")
                continue
        else:
            mod = _file_module(name, _STUB_OR_RUNTIME)
            if mod and prefix + mod in hidden:
                continue
        os.symlink(os.path.abspath(p), os.path.join(dst, name))


def write_layout(layout: Layout, disc: Discovery, skip_dirs: set[str]) -> None:
    """Create every view (symlinks, real dirs for namespace levels) and one pyrightconfig.json per group."""
    for g in layout.groups:
        views_root = os.path.join(g.config_dir, "views")
        if os.path.isdir(views_root):
            shutil.rmtree(views_root)
        os.makedirs(g.config_dir, exist_ok=True)
    for v in layout.views:
        _mirror(v["root"], v["dir"], set(v["hidden"]), "")
    for g in layout.groups:
        cfg = pyright_config(g, disc.repo_root, skip_dirs, disc.platform)
        tmp = os.path.join(g.config_dir, "pyrightconfig.json.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
        os.replace(tmp, os.path.join(g.config_dir, "pyrightconfig.json"))


def units_json(disc: Discovery, layout: Layout, peers: list[Peer]) -> dict:
    """units.json v1 (spec §3.8, master C3): discovery plus groups, environments, peers, views."""
    doc = discovery_json(disc)
    repo = os.path.abspath(disc.repo_root)

    def show(path: str) -> str:
        if path == repo:
            return ""
        if path.startswith(repo.rstrip(os.sep) + os.sep):
            return _rel(path, repo)
        return path

    group_of = {k: g.group_id for g in layout.groups for k in g.units}
    for u in doc["units"]:
        u["group"] = group_of.get(u["key"])
    doc["execution_environments"] = [
        {"group": g.group_id, "root": show(e.root), "extra_paths": [show(p) for p in e.extra_paths],
         "owner": e.owner} for g in layout.groups for e in g.exec_envs]
    doc["peers"] = [{"name": p.name, "root": p.root, "units": [u.key for u in p.units]}
                    for p in peers]
    doc["hidden_peer_entries"] = list(layout.hidden_peer_entries)
    doc["duplicate_packages"] = [{"unit": k, "module": m, "providers": list(ids)}
                                 for k in sorted(layout.duplicates)
                                 for m, ids in sorted(layout.duplicates[k].items())]
    doc["views"] = [{**v, "root": show(v["root"])} for v in layout.views]
    return doc
