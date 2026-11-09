"""shop/*/pyproject.toml の依存関係検証とワークスペース専用 venv への PyPI wheel 同期。

Cloud Run Sandbox 内はネットワークが完全遮断されているため、SWE エージェントが新規の
サードパーティパッケージを ``shop/*/pyproject.toml`` に追加した場合は、ホスト側で以下を行う:
1. シンボリックリンク非追跡で ``shop/{common,api,worker,web}/pyproject.toml`` を読み取る
2. ``sre_common.patch_policy.check_pyproject_toml`` で URL / git / file 参照やビルドフック改ざんを拒否する
3. ベース仮想環境（``/opt/shop-venv``）を ``.pth`` で継承する軽量 ``<ws>/venv`` を作成する
4. ``uv pip install --only-binary :all:`` で純粋な PyPI wheel のみを ``<ws>/venv`` に同期する（sdist の任意コード実行を防止）
"""

import logging
import os
import stat
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sre_common.patch_policy import check_pyproject_toml

from swe_agent.sandbox import Workspace

logger = logging.getLogger(__name__)

SHOP_PROJECTS = ("common", "api", "worker", "web")
LOCAL_PACKAGES = frozenset({"shop-common", "shop-scenarios"})
SYNC_TIMEOUT_S = 180


class DependencySyncError(RuntimeError):
    """pyproject.toml ポリシー違反または PyPI wheel 解決失敗を表す例外。"""


@dataclass(frozen=True)
class SyncReport:
    verified_files: list[str]
    external_requirements: list[str]
    installed: bool


def _read_no_symlink(repo_root: Path, subparts: tuple[str, ...]) -> str | None:
    """*repo_root* から各階層を ``O_NOFOLLOW`` で辿り、通常ファイルとして読み取る。"""
    try:
        fd = os.open(repo_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    try:
        try:
            for part in subparts[:-1]:
                next_fd = os.open(
                    part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd
                )
                os.close(fd)
                fd = next_fd
            file_fd = os.open(
                subparts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd
            )
        except FileNotFoundError:
            return None
    finally:
        os.close(fd)

    if not stat.S_ISREG(os.fstat(file_fd).st_mode):
        os.close(file_fd)
        raise DependencySyncError(f"not a regular file: {'/'.join(subparts)}")
    with os.fdopen(file_fd, "rb") as f:
        return f.read().decode("utf-8")


def _pkg_name(req_spec: str) -> str:
    """PEP 508 文字列から正規化したパッケージ名を取り出す。"""
    head = req_spec
    for sep in ("[", "=", "<", ">", "!", "~", ";", " "):
        idx = head.find(sep)
        if idx != -1:
            head = head[:idx]
    return head.strip().lower().replace("_", "-")


def ensure_workspace_venv(
    ws: Workspace,
    *,
    base_venv: Path,
    uv_bin: str = "uv",
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> None:
    """ベース ``/opt/shop-venv`` の site-packages を ``.pth`` で継承する軽量 ``<ws>/venv`` を用意する。"""
    python_bin = ws.venv / "bin" / "python"
    if python_bin.is_file():
        return
    base_python = base_venv / "bin" / "python"
    interpreter = str(base_python) if base_python.is_file() else "python3"
    proc = run(
        [uv_bin, "venv", "--quiet", str(ws.venv), "--python", interpreter],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=60,
    )
    if proc.returncode != 0:
        raise DependencySyncError(
            f"uv venv failed ({proc.returncode}): {(proc.stderr or '').strip()[:500]}"
        )
    # ベース環境の site-packages を .pth で参照させることでコピー無しに pytest / fastapi 等を利用可能にする
    for site_dir in sorted((base_venv / "lib").glob("python*/site-packages")):
        for ws_site in sorted((ws.venv / "lib").glob("python*/site-packages")):
            (ws_site / "_base_shop_venv.pth").write_text(
                f"{site_dir}\n", encoding="utf-8"
            )


def sync_workspace_dependencies(
    ws: Workspace,
    *,
    base_venv: Path,
    uv_bin: str = "uv",
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> SyncReport:
    """全 ``shop/*/pyproject.toml`` を検査し、PyPI wheel を ``<ws>/venv`` に同期する。"""
    ensure_workspace_venv(ws, base_venv=base_venv, uv_bin=uv_bin, run=run)
    verified_files: list[str] = []
    requirements: list[str] = []

    for pkg in SHOP_PROJECTS:
        rel_parts = ("shop", pkg, "pyproject.toml")
        rel_path = "/".join(rel_parts)
        text = _read_no_symlink(ws.repo, rel_parts)
        if text is None:
            continue
        violations = check_pyproject_toml(text, path=rel_path)
        if violations:
            raise DependencySyncError("; ".join(violations))
        verified_files.append(rel_path)
        doc = tomllib.loads(text)
        deps = (doc.get("project") or {}).get("dependencies") or []
        for req in deps:
            spec = str(req).strip()
            if _pkg_name(spec) not in LOCAL_PACKAGES:
                requirements.append(spec)

    unique_reqs = list(dict.fromkeys(requirements))
    if not unique_reqs:
        return SyncReport(verified_files, [], False)

    env = {
        "PATH": os.environ.get("PATH", os.defpath),
        "HOME": str(ws.home),
        "UV_CACHE_DIR": str(ws.scratch / "uv-cache"),
        "LC_ALL": "C.UTF-8",
    }
    cmd = [
        uv_bin,
        "pip",
        "install",
        "--quiet",
        "--python",
        str(ws.venv / "bin" / "python"),
        "--default-index",
        "https://pypi.org/simple",
        "--only-binary",
        ":all:",
        *unique_reqs,
    ]
    proc = run(
        cmd,
        env=env,
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        timeout=SYNC_TIMEOUT_S,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:800]
        raise DependencySyncError(f"uv pip install failed ({proc.returncode}): {detail}")

    logger.info(
        "dependencies_synced",
        extra={"files": verified_files, "count": len(unique_reqs)},
    )
    return SyncReport(verified_files, unique_reqs, True)


def make_sync_dependencies_tool(
    ws: Workspace, *, base_venv: Path
) -> Callable[[], str]:
    """モデルに公開する ``sync_dependencies`` ツール関数を構築する。"""

    def sync_dependencies() -> str:
        try:
            report = sync_workspace_dependencies(ws, base_venv=base_venv)
        except DependencySyncError as exc:
            return f"exit=1\nerror: {exc}"
        return (
            f"exit=0\nverified={','.join(report.verified_files)}\n"
            f"synced_requirements={len(report.external_requirements)}"
        )

    sync_dependencies.__doc__ = (
        "shop/*/pyproject.toml の依存関係を検証し、標準 PyPI の wheel パッケージをワークスペースの "
        "仮想環境へ同期します。shop/*/pyproject.toml にパッケージを追加した直後に呼び出してください。"
    )
    return sync_dependencies
