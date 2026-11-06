"""Patch policy for SRE Agent fix PRs.

git's own patch parser is the oracle. The patch goes to ``git apply`` in a fresh,
empty temporary directory, so every path checked here is one that ``git apply``
itself reads, never a second reading of the patch text:

- ``--numstat -z`` lists the file records in patch order, each by its new path (its
  old path when the record deletes the file), and marks binary records;
- ``-R --numstat -z`` reads the same records with old and new swapped, so it names
  each record's old path (its new path when the record creates the file);
- ``--summary`` shows each created or deleted file, with its mode when the patch
  gives one.

No ``-p`` is passed, so the strip level is git's default ``-p1``, as for the later
``git apply --index``: an explicit ``-p1`` would also stop git from guessing the
level of a traditional ``---``/``+++`` patch, and the two would disagree.

Every record whose old and new paths differ is rejected: a rename, a copy, or a
record whose ``---`` and ``+++`` names differ without rename lines. git applies
the last kind by deleting the ``---`` file and writing the ``+++`` file with the
``---`` file's mode unless a ``new mode `` line gives one. SRE Agent patches come
from ``git diff --no-renames``, so a fix never holds such a record.

A parse cannot see every mode change: git compares a record's modes with the real
file only when it applies the patch. For a record that keeps its path, git takes
an existing file's new mode from a ``new mode `` line, else from the file itself or
from an earlier record on the same path. The mode checks are therefore a
conservative superset: every ``old mode ``/``new mode `` line (a fix needs
neither), every path that more than one record touches (a delete and re-create
changes a mode without any mode line), and every created or deleted file that is
not a regular file. A NUL byte anywhere makes the patch binary, since git applies a
text hunk holding one. sre-orchestrator re-checks the staged result on the real
tree before it commits, and its ``git diff --cached --raw`` is the final authority
on modes.
"""

import os
import re
import subprocess
import tempfile
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass

ALLOWED_PREFIXES = ("shop/",)
MAX_FILES = 20
MAX_BYTES = 200_000

_GIT_TIMEOUT_S = 10
_REGULAR_FILE_MODES = ("100644", "100755")
_DIFF_GIT = "diff --git "
_MODE_LINES = ("old mode ", "new mode ")
# A created or deleted file in `git apply --summary`. git prints the name raw: one
# holding a newline is cut short here and can add a line, but never hide one.
_CREATE_DELETE = re.compile(r" (?:create|delete) mode (\d+) (.*)")
_UNKNOWN = "(unknown)"


class _Unparseable(ValueError):
    """git cannot read the patch; the message says why."""


@dataclass(frozen=True)
class _Record:
    """One file record of the patch, as git reads it."""

    new: str  # its new path, or its old path when it deletes the file
    old: str  # its old path, or its new path when it creates the file
    binary: bool


def _git_apply(args: list[str], data: bytes) -> str:
    """Run ``git apply <args> -`` on ``data`` outside any repository; return stdout."""
    try:
        with tempfile.TemporaryDirectory(prefix="patch-policy-") as tmp:
            env = {
                "PATH": os.environ.get("PATH", os.defpath),
                "HOME": tmp,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": "/dev/null",
                # In a repository's subdirectory git would prefix and filter paths;
                # the ceiling stops discovery at tmp even when TMPDIR is in a repo.
                "GIT_CEILING_DIRECTORIES": os.path.dirname(tmp),
                "LC_ALL": "C",
            }
            proc = subprocess.run(
                ["git", "apply", *args, "-"],
                input=data,
                capture_output=True,
                cwd=tmp,
                env=env,
                timeout=_GIT_TIMEOUT_S,
                check=False,
            )
    except subprocess.TimeoutExpired:
        raise _Unparseable(f"git apply timed out after {_GIT_TIMEOUT_S} s") from None
    except OSError as exc:
        raise _Unparseable(f"cannot run git: {exc}") from None
    if proc.returncode != 0:
        lines = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        raise _Unparseable(lines[0] if lines else f"git exited with {proc.returncode}")
    return proc.stdout.decode("utf-8", "replace")


def _numstat(args: list[str], data: bytes) -> list[tuple[str, bool]]:
    """(name, binary) for each record that ``git apply <args> --numstat -z`` lists."""
    records = []
    output = _git_apply([*args, "--numstat", "-z"], data)
    for record in filter(None, output.split("\0")):
        fields = record.split("\t", 2)
        if len(fields) != 3:
            raise _Unparseable(f"unexpected git apply --numstat record: {record!r}")
        added, deleted, name = fields
        records.append((name, added == deleted == "-"))
    return records


def _records(data: bytes) -> list[_Record]:
    """The file records in patch order, each with its new and its old path."""
    forward = _numstat([], data)
    if not forward:
        raise _Unparseable("no file changes")
    # -R swaps each record's old and new side, and lists the records last first.
    reverse = _numstat(["-R"], data)[::-1]
    if len(reverse) != len(forward):
        raise _Unparseable("git apply -R read a different number of file records")
    return [
        _Record(new, old, binary) for (new, binary), (old, _) in zip(forward, reverse)
    ]


def _special_files(data: bytes) -> list[str]:
    """Created or deleted files that are not regular files: symlinks, gitlinks, ..."""
    found = []
    for line in _git_apply(["--summary"], data).split("\n"):
        match = _CREATE_DELETE.fullmatch(line)
        if match and match[1] not in _REGULAR_FILE_MODES:
            found.append(match[2])
    return found


def _owners(
    patch: str, records: list[_Record] | None, picks: Callable[[str], bool]
) -> list[str]:
    """The record of each line that ``picks`` selects, by the record's new path.

    A line belongs to the last ``diff --git`` line before it, and the n-th such line
    starts the n-th record when there is one per record. When there is not (a
    traditional record, a header git skips) or git cannot read the patch, the
    record is (unknown).
    """
    lines = patch.split("\n")
    known = records is not None and len(records) == sum(
        line.startswith(_DIFF_GIT) for line in lines
    )
    owners = []
    header = -1
    for line in lines:
        if line.startswith(_DIFF_GIT):
            header += 1
        if picks(line):
            owners.append(records[header].new if known and header >= 0 else _UNKNOWN)
    return owners


def _touched_twice(records: list[_Record]) -> list[str]:
    """Paths that more than one record touches, on either side, in first-seen order."""
    counts = Counter(path for r in records for path in dict.fromkeys((r.new, r.old)))
    return [path for path, count in counts.items() if count > 1]


def _paths(records: list[_Record]) -> list[str]:
    """Every record's new path, then every old path, without duplicates."""
    return list(dict.fromkeys([r.new for r in records] + [r.old for r in records]))


def _allowed(path: str) -> bool:
    """A relative path under an allowed directory: no '', '.', '..' or backslash."""
    return (
        path.startswith(ALLOWED_PREFIXES)
        and "\\" not in path
        and not any(part in ("", ".", "..") for part in path.split("/"))
    )


def changed_paths(patch: str) -> list[str]:
    """Every path ``git apply`` would touch: each record's new path, then old paths.

    Raises ValueError when git cannot read the patch.
    """
    return _paths(_records(patch.encode("utf-8")))


def check_patch(patch: str) -> list[str]:
    """Return the policy violations of ``patch``; an empty list means it may apply."""
    if not patch.strip():
        return ["empty patch"]
    try:
        data = patch.encode("utf-8")
    except UnicodeEncodeError:
        return ["unparseable patch: not valid UTF-8"]
    if len(data) > MAX_BYTES:
        return [f"patch too large: {len(data)} bytes > {MAX_BYTES}"]
    if b"\0" in data:
        # Rejected whatever git reads; git only names the record holding the byte.
        try:
            records = _records(data)
        except _Unparseable:
            records = None
        [owner, *_] = _owners(patch, records, lambda line: "\0" in line)
        return [f"binary patch: {owner}"]
    try:
        records = _records(data)
        special = _special_files(data)
    except _Unparseable as exc:
        return [f"unparseable patch: {exc}"]
    mode_lines = _owners(patch, records, lambda line: line.startswith(_MODE_LINES))
    found = [f"binary patch: {r.new}" for r in records if r.binary]
    found += [f"path not allowed: {p}" for p in _paths(records) if not _allowed(p)]
    found += [
        f"rename not allowed: {r.old} -> {r.new}" for r in records if r.old != r.new
    ]
    found += [
        f"mode change: {p}" for p in special + mode_lines + _touched_twice(records)
    ]
    if len(records) > MAX_FILES:
        found.append(f"too many files: {len(records)} > {MAX_FILES}")
    return list(dict.fromkeys(found))
