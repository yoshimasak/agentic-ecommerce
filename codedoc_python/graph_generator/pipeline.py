"""Pipeline orchestrator and phase functions using Google Gen AI SDK."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from google.cloud import spanner

from google import genai
from google.genai import types

from . import config
from .py_envs import discover, discovery_json
from .py_model import ENTITIES_VERSION, ID_SCHEME, Discovery, Layout, Peer, fq
from .prompts import (
    FILE_SUMMARY_PROMPT,
    FILE_CHUNK_SUMMARY_PROMPT,
    FILE_MERGE_SUMMARY_PROMPT,
    DIR_SUMMARY_PROMPT,
    TOPIC_EXTRACTION_PROMPT,
    TOPIC_SUMMARY_PROMPT,
    TOPIC_MERGE_PROMPT,
)


# ===================================================================
# Data model
# ===================================================================


@dataclass
class PipelineData:
    target_dir: str
    # Phase 1
    file_list: list[str] = field(default_factory=list)
    dir_tree: dict[str, Any] = field(default_factory=dict)
    dir_queue: list[str] = field(default_factory=list)
    # relpath → SHA-256 of the file bytes (spec §2.6). The pickle and
    # entities.json carry it so stale extractions are caught on every run.
    file_hashes: dict[str, str] = field(default_factory=dict)
    # Units and environments (Phase 1) and the pyright session layout (Phase 1.6)
    discovery: Discovery | None = None
    layout: Layout | None = None
    # --peer / PEER_REPOS and --provision-env
    peers: list[Peer] = field(default_factory=list)
    provision: bool = False

    # Phase 2
    file_summaries: dict[str, str] = field(default_factory=dict)

    # Phase 3
    dir_summaries: dict[str, str] = field(default_factory=dict)

    # Phase 4
    topics: list[dict] = field(default_factory=list)

    # Phase 5
    topic_summaries: dict[str, str] = field(default_factory=dict)

    # Phase 1.5: relpath → entities.json FileRecord (master C2)
    extracted_entities: dict[str, Any] = field(default_factory=dict)

    # Phase 1.6: the resolutions.json artifact (master C4)
    resolutions: dict[str, Any] = field(default_factory=dict)

    # Phase 1.7: the framework layer, FrameworkFacts.to_json() (frameworks.json). Empty
    # when Phase 1.7 did not run (evaluate): then no framework rows are written.
    frameworks: dict = field(default_factory=dict)

    # Multi-repo: the repository this run belongs to. Every node ID is scoped by
    # it so identical relpath+FQCN in different repos stay distinct nodes in one
    # shared graph. Defaults to the target directory basename (set in phase1_scan).
    repo: str = ""

    # Phase 8-10 (graph ID maps)
    file_id_map: dict[str, str] = field(default_factory=dict)
    class_id_map: dict[str, str] = field(default_factory=dict)
    method_id_map: dict[str, str] = field(default_factory=dict)
    module_id_map: dict[str, str] = field(default_factory=dict)
    dir_id_map: dict[str, str] = field(default_factory=dict)

    # Timing
    timings: dict[str, float] = field(default_factory=dict)


# ===================================================================
# Helpers
# ===================================================================

# Shared generation config
_GEN_CONFIG = types.GenerateContentConfig(
    temperature=0.2,
    max_output_tokens=config.MAX_OUTPUT_TOKENS,
)


def _print(msg: str):
    print(msg, flush=True)


async def _sleep(seconds: float) -> None:
    """Every async wait (backoff, cooldown, circuit pause) goes through here."""
    await asyncio.sleep(seconds)


def _sync_sleep(seconds: float) -> None:
    """Blocking twin of _sleep for the Spanner and embedding retries."""
    time.sleep(seconds)


def _fmt_elapsed(seconds: float) -> str:
    """Format seconds into human readable elapsed time."""
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h}h{m:02d}m{s:02d}s"
    return f"{m}m{s:02d}s"


def _log_error(msg: str):
    """Append an error line to the error log file."""
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    os.makedirs(out_root, exist_ok=True)
    log_path = os.path.join(out_root, "error_log.txt")
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"[{ts}] {msg}\n")


_CHUNK_CHARS = 800_000  # ~200K tokens normal code, ~267K for data-dense — safe under 1M


def _read_source_file(file_path: str) -> str:
    """Read a source file as text, decoded per PEP 263 with the cp932 fallback."""
    from .treesitter_parser import decode_source
    with open(file_path, "rb") as f:
        return decode_source(f.read())


def _chunk_content(content: str, chunk_size: int = _CHUNK_CHARS) -> list[str]:
    """Split content into chunks. Prefers line boundaries but will hard-cut if needed."""
    if len(content) <= chunk_size:
        return [content]
    chunks = []
    start = 0
    while start < len(content):
        end = start + chunk_size
        if end < len(content):
            # Try to break at a newline
            nl = content.rfind("\n", start, end)
            if nl > start:
                end = nl + 1
            # else: hard-cut (file has lines > chunk_size, e.g. 100K hex lines)
        chunks.append(content[start:end])
        start = end
    return chunks


def _truncate(text: str, limit: int, marker: str = " ...[TRUNCATED]") -> str:
    """Truncate text to *limit* chars, appending *marker* if cut."""
    if len(text) <= limit:
        return text
    return text[: limit - len(marker)] + marker


class _AdaptiveThrottle:
    """Global adaptive throttle — TCP congestion-control style.

    Ramps up delay quickly on rate-limit errors, ramps down slowly on successes.
    Includes a circuit breaker: if >80% of last 50 calls fail, pauses for 60s.
    """

    _WINDOW = 50
    _OPEN_THRESHOLD = 0.8
    _OPEN_PAUSE = 60.0

    def __init__(self, min_delay: float = 0.0, max_delay: float = 5.0):
        self._delay = 0.0
        self._min = min_delay
        self._max = max_delay
        self._lock = asyncio.Lock()
        # Circuit breaker state
        self._results: list[bool] = []  # True=success, False=failure
        self._circuit_open = False
        self._circuit_reopen_at: float = 0.0

    def reset(self):
        """Reset throttle state between phases."""
        self._delay = 0.0
        self._results.clear()
        self._circuit_open = False
        self._circuit_reopen_at = 0.0

    def _record(self, success: bool):
        self._results.append(success)
        if len(self._results) > self._WINDOW:
            self._results = self._results[-self._WINDOW:]

    async def on_success(self):
        async with self._lock:
            self._delay = max(self._min, self._delay - 0.1)
            self._record(True)
            if self._circuit_open:
                self._circuit_open = False
                _print("  [Throttle] Circuit breaker CLOSED — probe succeeded")

    async def on_rate_limit(self):
        async with self._lock:
            self._delay = min(self._max, self._delay + 0.5)
            self._record(False)
            if not self._circuit_open and len(self._results) >= self._WINDOW:
                fail_rate = self._results.count(False) / len(self._results)
                if fail_rate >= self._OPEN_THRESHOLD:
                    self._circuit_open = True
                    self._circuit_reopen_at = time.perf_counter() + self._OPEN_PAUSE
                    _print(f"  [Throttle] Circuit breaker OPEN — {fail_rate:.0%} failure rate, pausing {self._OPEN_PAUSE:.0f}s")

    async def wait(self):
        if self._circuit_open:
            now = time.perf_counter()
            if now < self._circuit_reopen_at:
                wait = self._circuit_reopen_at - now
                _print(f"  [Throttle] Circuit open — waiting {wait:.0f}s before probe")
                await _sleep(wait)
            self._circuit_open = False
            _print("  [Throttle] Circuit breaker probing...")
        d = self._delay
        if d > 0:
            await _sleep(d + random.uniform(0, 0.2))

    @property
    def current_delay(self) -> float:
        return self._delay


# Global throttle instance — shared across all phases
_throttle = _AdaptiveThrottle()


def _load_summaries_from_disk(data: PipelineData):
    """Load existing file/dir/topic summaries from the output directory.

    This allows 'generate graph' to work standalone by picking up
    summaries written by a previous 'generate wiki' run.
    """
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    files_dir = os.path.join(out_root, "summaries", "files")
    dirs_dir = os.path.join(out_root, "summaries", "dirs")
    topics_dir = os.path.join(out_root, "topics")

    # Build reverse map: doc filename → source path
    rel_to_fp = {}
    for fp in data.file_list:
        rel = os.path.relpath(fp, data.target_dir)
        doc_name = rel.replace(os.sep, "_") + ".md"
        rel_to_fp[doc_name] = fp

    if os.path.isdir(files_dir):
        for fname in os.listdir(files_dir):
            fp = rel_to_fp.get(fname)
            if fp and fp not in data.file_summaries:
                path = os.path.join(files_dir, fname)
                with open(path, "r", encoding="utf-8") as f:
                    content = f.read()
                if content.strip():  # skip blank files so they get regenerated
                    data.file_summaries[fp] = content

    # Dir summaries are keyed by dir path, as in _load_checkpoint.
    doc_to_dir = {
        os.path.relpath(dp, os.path.dirname(data.target_dir)).replace(os.sep, "_") + ".md": dp
        for dp in data.dir_queue}
    if os.path.isdir(dirs_dir):
        for fname in os.listdir(dirs_dir):
            dp = doc_to_dir.get(fname)
            if not dp or dp in data.dir_summaries:
                continue
            with open(os.path.join(dirs_dir, fname), "r", encoding="utf-8") as f:
                content = f.read()
            if content.strip():  # skip blank files so they get regenerated
                data.dir_summaries[dp] = content

    # Topics: phase 6 writes them under "topic_tree".
    index_path = os.path.join(out_root, "reasoning_index.json")
    if os.path.exists(index_path) and not data.topics:
        with open(index_path, "r", encoding="utf-8") as f:
            topics = json.load(f).get("topic_tree", [])
        data.topics = topics if isinstance(topics, list) else []

    # Topic summaries are keyed by topic name (the .md file uses a safe name).
    if os.path.isdir(topics_dir):
        for t in data.topics:
            tname = t.get("name", "") if isinstance(t, dict) else ""
            if not tname or tname in data.topic_summaries:
                continue
            safe_name = tname.lower().replace(" ", "_")
            safe_name = "".join(c for c in safe_name if c.isalnum() or c == "_")
            md_path = os.path.join(topics_dir, f"{safe_name}.md")
            if os.path.isfile(md_path):
                with open(md_path, "r", encoding="utf-8") as f:
                    content = f.read()
                if content.strip():  # skip blank files so they get regenerated
                    data.topic_summaries[tname] = content

    loaded = len(data.file_summaries)
    _print(f"  Loaded {loaded} file summaries, {len(data.dir_summaries)} dir summaries, "
           f"{len(data.topic_summaries)} topic summaries from disk")


async def _generate(client: genai.Client, prompt: str, max_retries: int = 5) -> str:
    """Single async Gemini call with adaptive throttle + per-call backoff.

    An empty model response (e.g. MAX_TOKENS exhausted by thinking, or a safety
    block) is treated as a retryable failure and ultimately raised — so callers
    never silently accept/write blank output.
    """
    for attempt in range(max_retries):
        await _throttle.wait()
        try:
            response = await client.aio.models.generate_content(
                model=config.MODEL,
                contents=prompt,
                config=_GEN_CONFIG,
            )
            await _throttle.on_success()
        except Exception as e:
            err_str = str(e).lower()
            is_rate_limit = "429" in str(e) or "rate" in err_str or "quota" in err_str or "resource" in err_str
            if is_rate_limit:
                await _throttle.on_rate_limit()
            if attempt < max_retries - 1 and is_rate_limit:
                wait_time = min(1.0 + attempt * 0.5, 3.0) + random.uniform(0, 0.5)
                await _sleep(wait_time)
                continue
            raise

        try:
            text = response.text or ""
        except Exception:
            text = ""
        if text.strip():
            return text

        # Empty text: capture finish_reason, retry a few times (handles transient
        # blanks), then fail loudly so the caller logs it and queues a retry
        # instead of writing an empty file.
        finish_reason = None
        try:
            if response.candidates:
                finish_reason = response.candidates[0].finish_reason
        except Exception:
            pass
        if attempt < max_retries - 1:
            await _sleep(min(1.0 + attempt * 0.5, 3.0) + random.uniform(0, 0.5))
            continue
        raise RuntimeError(
            f"empty model response after {max_retries} attempts "
            f"(finish_reason={finish_reason}); consider raising MAX_OUTPUT_TOKENS"
        )


def _strip_markdown_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = "\n".join(text.split("\n")[1:])
    if text.endswith("```"):
        text = "\n".join(text.split("\n")[:-1])
    return text.strip()


def _extract_json_substring(text: str):
    for open_ch, close_ch in [("[", "]"), ("{", "}")]:
        start = text.find(open_ch)
        if start == -1:
            continue
        depth = 0
        in_string = False
        escape = False
        for i in range(start, len(text)):
            c = text[i]
            if escape:
                escape = False
                continue
            if c == "\\":
                escape = True
                continue
            if c == '"':
                in_string = not in_string
                continue
            if in_string:
                continue
            if c == open_ch:
                depth += 1
            elif c == close_ch:
                depth -= 1
                if depth == 0:
                    return json.loads(text[start:i + 1])
    raise json.JSONDecodeError("No JSON array/object found", text, 0)


async def _parse_json_response(text: str, client: genai.Client | None = None):
    """Parse JSON from LLM response: strip fences -> bracket extract -> LLM repair."""
    cleaned = _strip_markdown_fences(text)

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    try:
        return _extract_json_substring(cleaned)
    except (json.JSONDecodeError, ValueError):
        pass

    if client is not None:
        repair_prompt = (
            "The following text was supposed to be valid JSON but has syntax errors. "
            "Return ONLY the corrected valid JSON, nothing else:\n\n" + cleaned[:50000]
        )
        try:
            repaired = await _generate(client, repair_prompt)
            return json.loads(_strip_markdown_fences(repaired))
        except Exception:
            pass

    raise json.JSONDecodeError("All JSON parse attempts failed", text, 0)


def _save_summaries(target_dir: str, file_summaries: dict, dir_summaries: dict | None = None):
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)

    if file_summaries:
        files_dir = os.path.join(out_root, "summaries", "files")
        os.makedirs(files_dir, exist_ok=True)
        for fp, s in file_summaries.items():
            rel = os.path.relpath(fp, target_dir)
            doc_name = rel.replace(os.sep, "_") + ".md"
            with open(os.path.join(files_dir, doc_name), "w", encoding="utf-8") as f:
                f.write(s)

    if dir_summaries:
        dirs_dir = os.path.join(out_root, "summaries", "dirs")
        os.makedirs(dirs_dir, exist_ok=True)
        for dp, s in dir_summaries.items():
            rel = os.path.relpath(dp, os.path.dirname(target_dir))
            doc_name = rel.replace(os.sep, "_") + ".md"
            with open(os.path.join(dirs_dir, doc_name), "w", encoding="utf-8") as f:
                f.write(s)


# ===================================================================
# Resume / Checkpoint
# ===================================================================


def _load_checkpoint(data: PipelineData):
    """Load existing output from a previous (possibly interrupted) run."""
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    abs_path = data.target_dir
    resumed = {"files": 0, "dirs": 0, "topics": 0, "topic_summaries": 0, "entities": 0}

    # -- File summaries --
    files_dir = os.path.join(out_root, "summaries", "files")
    if os.path.isdir(files_dir):
        expected_map: dict[str, str] = {}
        for fp in data.file_list:
            doc_name = os.path.relpath(fp, abs_path).replace(os.sep, "_") + ".md"
            expected_map[doc_name] = fp
        for fn in os.listdir(files_dir):
            if fn.endswith(".md") and fn in expected_map:
                fp = expected_map[fn]
                try:
                    with open(os.path.join(files_dir, fn), "r", encoding="utf-8") as f:
                        content = f.read()
                    if content.strip():  # skip blank files so they get regenerated
                        data.file_summaries[fp] = content
                        resumed["files"] += 1
                except Exception:
                    pass

    # -- Dir summaries --
    dirs_dir = os.path.join(out_root, "summaries", "dirs")
    if os.path.isdir(dirs_dir):
        expected_map = {}
        for dp in data.dir_queue:
            doc_name = os.path.relpath(dp, os.path.dirname(abs_path)).replace(os.sep, "_") + ".md"
            expected_map[doc_name] = dp
        for fn in os.listdir(dirs_dir):
            if fn.endswith(".md") and fn in expected_map:
                dp = expected_map[fn]
                try:
                    with open(os.path.join(dirs_dir, fn), "r", encoding="utf-8") as f:
                        content = f.read()
                    if content.strip():  # skip blank files so they get regenerated
                        data.dir_summaries[dp] = content
                        resumed["dirs"] += 1
                except Exception:
                    pass

    # -- Topics --
    topics_dir = os.path.join(out_root, "topics")
    topic_tree_path = os.path.join(topics_dir, "topic_tree.json")
    if os.path.isfile(topic_tree_path):
        try:
            with open(topic_tree_path, "r", encoding="utf-8") as f:
                loaded_topics = json.load(f)
            # Tolerate a stale/malformed topic_tree.json (e.g. an empty object)
            # — only accept a list so downstream phases don't choke.
            data.topics = loaded_topics if isinstance(loaded_topics, list) else []
            resumed["topics"] = len(data.topics)
        except Exception:
            pass

    # -- Topic summaries --
    if data.topics and os.path.isdir(topics_dir):
        for t in data.topics:
            tname = t.get("name", "")
            safe_name = tname.lower().replace(" ", "_")
            safe_name = "".join(c for c in safe_name if c.isalnum() or c == "_")
            md_path = os.path.join(topics_dir, f"{safe_name}.md")
            if os.path.isfile(md_path):
                try:
                    with open(md_path, "r", encoding="utf-8") as f:
                        content = f.read()
                    if content.strip():  # skip blank files so they get regenerated
                        data.topic_summaries[tname] = content
                        resumed["topic_summaries"] += 1
                except Exception:
                    pass

    # -- Entities -- (relpath keys; ensure_fresh drops records whose file changed)
    entities_path = os.path.join(out_root, "entities.json")
    if os.path.isfile(entities_path):
        try:
            with open(entities_path, "r", encoding="utf-8") as f:
                payload = json.load(f)
            from .treesitter_parser import EXTRACTOR_REVISION

            if (isinstance(payload, dict) and payload.get("version") == ENTITIES_VERSION
                    and payload.get("repo") == data.repo
                    and payload.get("extractor_revision") == EXTRACTOR_REVISION):
                data.extracted_entities = payload.get("entities", {})
                resumed["entities"] = len(data.extracted_entities)
            else:
                _print("  [Resume] entities.json is from another version or repo — "
                       "re-extracting in Phase 1.5")
        except Exception:
            pass

    if any(v > 0 for v in resumed.values()):
        _print(f"[Resume] Loaded checkpoint: {resumed['files']} file summaries, "
               f"{resumed['dirs']} dir summaries, {resumed['topics']} topics, "
               f"{resumed['topic_summaries']} topic summaries, {resumed['entities']} entities")


def _save_entities(data: PipelineData):
    """Write entities.json (master C2) atomically: version, repo, and the
    relpath-keyed FileRecords, each carrying its file's sha256. ASCII-only
    JSON, so no file name can make the write fail."""
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    os.makedirs(out_root, exist_ok=True)
    entities_path = os.path.join(out_root, "entities.json")
    tmp_path = entities_path + ".tmp"
    from .treesitter_parser import EXTRACTOR_REVISION

    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump({"version": ENTITIES_VERSION, "repo": data.repo,
                   "extractor_revision": EXTRACTOR_REVISION,
                   "entities": data.extracted_entities}, f, ensure_ascii=True)
    os.replace(tmp_path, entities_path)
    _print(f"  [Checkpoint] Saved {len(data.extracted_entities)} entities to {entities_path}")


def ensure_fresh(data: PipelineData) -> list[str]:
    """Spec §2.6 rule 3: drop the entity records of deleted files and of files
    whose sha256 differs from this scan's hash.

    Returns the relpaths that need (re-)extraction, sorted: changed files and
    files that never had a record.
    """
    changed = deleted = 0
    for rel in list(data.extracted_entities):
        current = data.file_hashes.get(rel)
        if current is None:
            del data.extracted_entities[rel]
            deleted += 1
        elif data.extracted_entities[rel].get("sha256") != current:
            del data.extracted_entities[rel]
            changed += 1
    if changed or deleted:
        _print(f"  [Freshness] dropped entities of {changed} changed and "
               f"{deleted} deleted files")
    return sorted(rel for rel in data.file_hashes if rel not in data.extracted_entities)


def _save_graph_checkpoint(data: PipelineData, phase: str):
    """Save graph ID maps after each phase for resume support."""
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    os.makedirs(out_root, exist_ok=True)
    cp_path = os.path.join(out_root, "graph_checkpoint.json")
    cp = {
        "completed_phase": phase,
        "id_scheme": ID_SCHEME,
        **_graph_fingerprint(data),
        "file_id_map": data.file_id_map,
        "class_id_map": data.class_id_map,
        "method_id_map": data.method_id_map,
        "module_id_map": data.module_id_map,
        "dir_id_map": data.dir_id_map,
    }
    with open(cp_path, "w", encoding="utf-8") as f:
        json.dump(cp, f)
    total_ids = (len(data.file_id_map) + len(data.class_id_map) +
                 len(data.method_id_map) + len(data.module_id_map) + len(data.dir_id_map))
    _print(f"  [Checkpoint] Saved graph state after {phase} ({total_ids} IDs) to {cp_path}")


def _graph_fingerprint(data: PipelineData) -> dict[str, str]:
    """Hashes of what Phases 8-10 are built from: the resolutions.json artifact
    (resolution.resolutions_hash), the scanned files' sha256 map and the framework
    facts of Phase 1.7 (frameworks.json)."""
    from .resolution import resolutions_hash
    sources = json.dumps(data.file_hashes, sort_keys=True).encode("utf-8")
    frameworks = json.dumps(data.frameworks or {}, sort_keys=True).encode("utf-8")
    return {"resolutions_hash": resolutions_hash(data.resolutions or {}),
            "sources_hash": hashlib.sha256(sources).hexdigest(),
            "frameworks_hash": hashlib.sha256(frameworks).hexdigest()}


def _load_graph_checkpoint(data: PipelineData) -> str | None:
    """Load graph checkpoint. Returns the last completed phase or None."""
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    cp_path = os.path.join(out_root, "graph_checkpoint.json")
    if not os.path.isfile(cp_path):
        return None
    try:
        with open(cp_path, "r", encoding="utf-8") as f:
            cp = json.load(f)
        # ID scheme changed (relative-path hashing + FQCN keys) — a checkpoint
        # from an older scheme holds incompatible IDs; discard and rebuild from
        # Phase 8 so we never mix ID formats in one graph.
        if cp.get("id_scheme") != ID_SCHEME:
            _print("[Resume] graph_checkpoint.json uses an old ID scheme — "
                   "rebuilding nodes/edges from Phase 8")
            return None
        # Java behaviour: when resolutions.json, the framework facts or the scanned
        # sources changed, nodes (extracted positions) and edges (resolution records)
        # are rewritten from Phase 8.
        if any(cp.get(key) != value for key, value in _graph_fingerprint(data).items()):
            _print("[Resume] resolutions.json, frameworks.json or the sources changed since "
                   "graph_checkpoint.json — rewriting nodes and edges from Phase 8")
            return None
        data.file_id_map = cp.get("file_id_map", {})
        data.class_id_map = cp.get("class_id_map", {})
        data.method_id_map = cp.get("method_id_map", {})
        data.module_id_map = cp.get("module_id_map", {})
        data.dir_id_map = cp.get("dir_id_map", {})
        phase = cp.get("completed_phase", "")
        total_ids = (len(data.file_id_map) + len(data.class_id_map) +
                     len(data.method_id_map) + len(data.module_id_map) + len(data.dir_id_map))
        _print(f"[Resume] Loaded graph checkpoint: {phase} completed ({total_ids} IDs)")
        return phase
    except Exception:
        return None


# ===================================================================
# Phase 1: Scanner
# ===================================================================


def source_hash(path: str) -> str:
    """SHA-256 of a file's bytes: the freshness key of spec §2.6."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def _is_env_dir(path: str) -> bool:
    """A virtualenv (pyvenv.cfg) or a Conda/pixi prefix (conda-meta/)."""
    return (os.path.isfile(os.path.join(path, "pyvenv.cfg"))
            or os.path.isdir(os.path.join(path, "conda-meta")))


def _scan_sources(root: str) -> list[str]:
    """Absolute paths of the source files under *root* (a realpath).

    Skip-named and environment directories are not entered. Symlinks are
    never followed: a linked file or directory inside the repo is reached
    once, through its real path, and a link that points outside the repo
    reaches nothing.
    """
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames
            if not config.is_skip_dir(d)
            and not os.path.islink(os.path.join(dirpath, d))
            and not _is_env_dir(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if (os.path.splitext(name)[1] in config.SOURCE_EXTENSIONS
                    and not os.path.islink(full) and os.path.isfile(full)):
                found.append(full)
    return found


def _readable_sources(root: str, paths: list[str]) -> tuple[list[str], int]:
    """Drop, with one warning each, files whose path relative to *root* is not
    valid UTF-8 (surrogate-escaped bytes) or that cannot be opened. They never
    reach entities, IDs or Spanner. Returns the kept paths and the skipped count."""
    kept: list[str] = []
    for fp in paths:
        rel = os.path.relpath(fp, root).replace(os.sep, "/")
        try:
            rel.encode("utf-8")
            with open(fp, "rb"):
                pass
        except UnicodeEncodeError:
            _print(f"  [Phase 1] warning: skipped {ascii(rel)}: the path is not valid UTF-8")
            continue
        except OSError as exc:
            _print(f"  [Phase 1] warning: skipped {rel}: {exc.strerror or exc}")
            continue
        kept.append(fp)
    return kept, len(paths) - len(kept)


def scan_source_files(root: str) -> list[str]:
    """Sorted repo-relative POSIX paths of the source files under *root*, with
    the rules of phase1_scan (skip dirs, environments, no symlinks, non-UTF-8
    or unreadable files skipped with a warning). Used for peer repos."""
    real = os.path.realpath(root)
    kept, _skipped = _readable_sources(real, _scan_sources(real))
    return sorted(os.path.relpath(fp, real).replace(os.sep, "/") for fp in kept)


def _discover(data: PipelineData) -> None:
    """Phase 1 discovery (spec §3): units, environments and a discovery-only units.json."""
    out_dir = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    data.discovery = discover(
        data.target_dir, sorted(data.file_hashes), data.repo, out_dir=out_dir,
        interpreter=config.PY_ENV_INTERPRETER or None,
        units_manifest=config.PY_ENV_UNITS or None,
        python_version=config.PY_LSP_PYTHON_VERSION or None,
        platform=config.PY_LSP_PLATFORM or "Linux")
    os.makedirs(out_dir, exist_ok=True)
    tmp = os.path.join(out_dir, "units.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(discovery_json(data.discovery), f, ensure_ascii=True, indent=1)
    os.replace(tmp, os.path.join(out_dir, "units.json"))
    disc = data.discovery
    for warning in disc.warnings:
        _print(f"[Phase 1] warning: {warning}")
    _print(f"[Phase 1] Discovered {len(disc.units)} units, "
           f"{len({e.prefix for e in disc.envs.values()})} environments, Python "
           f"{disc.python_version} ({'known' if disc.python_version_known else 'assumed'})")


def phase1_scan(data: PipelineData):
    t0 = time.perf_counter()
    if not data.repo:
        data.repo = os.path.basename(os.path.abspath(data.target_dir).rstrip(os.sep)) or "repo"
    # The root is resolved once, so a repo reached through a symlink shares its
    # prefix with pyright's realpath'd locations (spec §5.2).
    abs_path = os.path.realpath(data.target_dir)
    data.target_dir = abs_path

    source_files, skipped = _readable_sources(abs_path, _scan_sources(abs_path))
    data.file_hashes = {_relpath(data, fp): source_hash(fp) for fp in source_files}
    _discover(data)

    # Build directory tree
    dir_children = defaultdict(lambda: {"files": [], "subdirs": set()})
    all_dirs = {abs_path}

    for fp in source_files:
        parent = os.path.dirname(fp)
        dir_children[parent]["files"].append(fp)
        all_dirs.add(parent)
        current = parent
        while current != abs_path and current != os.path.dirname(current):
            parent_of_current = os.path.dirname(current)
            dir_children[parent_of_current]["subdirs"].add(current)
            all_dirs.add(parent_of_current)
            current = parent_of_current

    dir_tree = {}
    for d in all_dirs:
        dir_tree[d] = {
            "files": dir_children[d]["files"],
            "subdirs": sorted(dir_children[d]["subdirs"]),
        }

    # Bottom-up order
    dir_queue: list[str] = []
    processed: set[str] = set()

    def visit(d):
        if d in processed:
            return
        for sub in dir_tree.get(d, {}).get("subdirs", []):
            visit(sub)
        dir_queue.append(d)
        processed.add(d)

    for d in sorted(all_dirs):
        visit(d)

    data.file_list = source_files
    data.dir_tree = dir_tree
    data.dir_queue = dir_queue

    # --- RESUME: load existing output from previous runs ---
    _load_checkpoint(data)
    ensure_fresh(data)

    elapsed = time.perf_counter() - t0
    data.timings["phase1_scan"] = elapsed
    _print(f"[Phase 1] Scanned {len(source_files)} files, {len(dir_queue)} dirs in {elapsed:.1f}s"
           + (f" ({skipped} unreadable or non-UTF-8 paths skipped)" if skipped else ""))


# ===================================================================
# Phase 1.5: Tree-sitter Entity Extraction (local, instant)
# ===================================================================


def _filters_hash(filters) -> str:
    """Hash of the extractor revision and the SiteFilters a record was extracted
    with, stored as FileRecord["filters_hash"]. The revision is part of it so a
    record of another revision is never reused, not even from the pickle."""
    from .treesitter_parser import EXTRACTOR_REVISION
    payload = json.dumps({"revision": EXTRACTOR_REVISION, "dunders": sorted(filters.dunders),
                          "properties": sorted(filters.properties)})
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _file_identity(data: PipelineData, rel: str) -> tuple[str | None, str, str]:
    """(module, unit key, origin) of a scanned file, from discovery (spec §4.1)."""
    disc = data.discovery
    key = disc.unit_of_file.get(rel) if disc is not None else None
    if key is None:
        return None, "", "package"
    from .py_units import module_name, origin_of, script_module_name
    unit = disc.unit(key)
    return module_name(rel, unit) or script_module_name(rel), key, origin_of(rel, unit)


def phase1b_treesitter_entities(data: PipelineData):
    """Phase 1.5: extract entities in two passes into the entities.json store.

    Pass 1 reads every scanned file once: decode_source gives the text, and
    the union of scan_definitions over all texts gives SiteFilters, because
    operator, subscript, with and property sites in one file depend on
    classes in others. A file that cannot be read loses its record and
    leaves data.file_list. A record is reused only when it was extracted
    by this extractor revision under the same filters (filters_hash) and its
    module, unit and origin still match discovery (master C2); ensure_fresh
    has dropped records whose sha256 differs, and _load_checkpoint a store
    of another extractor revision.
    Pass 2 extracts the relpaths ensure_fresh returns. A record's sha256 is
    data.file_hashes[relpath], which Phase 1 (and sub-plan 08) own: this
    phase never writes data.file_hashes. The store is then saved.
    """
    from .treesitter_parser import SiteFilters, decode_source, parse_entities, scan_definitions

    t0 = time.perf_counter()
    texts: dict[str, str] = {}
    unreadable: set[str] = set()
    dunders: set[str] = set()
    properties: set[str] = set()
    for path in data.file_list:
        rel = _relpath(data, path)
        try:
            with open(path, "rb") as f:
                texts[rel] = decode_source(f.read())
        except OSError as exc:
            unreadable.add(path)
            data.extracted_entities.pop(rel, None)
            _log_error(f"[Phase 1.5] cannot read {rel}: {exc}")
            continue
        try:
            found_dunders, found_properties = scan_definitions(texts[rel])
        except Exception as exc:  # one bad file must not stop the phase
            _log_error(f"[Phase 1.5] definition scan failed for {rel}: {exc!r}")
            continue
        dunders |= found_dunders
        properties |= found_properties
    if unreadable:
        data.file_list = [path for path in data.file_list if path not in unreadable]
    filters = SiteFilters(frozenset(dunders), frozenset(properties))
    stamp = _filters_hash(filters)
    identity = {rel: _file_identity(data, rel) for rel in texts}
    for rel, record in list(data.extracted_entities.items()):
        if rel not in identity or record.get("filters_hash") != stamp or (
                record.get("module"), record.get("unit"), record.get("origin")) != identity[rel]:
            del data.extracted_entities[rel]
    parsed = 0
    for rel in ensure_fresh(data):
        if rel not in texts:
            continue
        module, unit, origin = identity[rel]
        try:
            record = parse_entities(rel, texts[rel], module=module, unit=unit, origin=origin,
                                    filters=filters)
        except Exception as exc:  # one bad file must not stop the phase
            _log_error(f"[Phase 1.5] extraction failed for {rel}: {exc!r}")
            continue
        record["sha256"] = data.file_hashes[rel]
        record["filters_hash"] = stamp
        data.extracted_entities[rel] = record
        parsed += 1
    _save_entities(data)
    elapsed = time.perf_counter() - t0
    data.timings["phase1b_treesitter"] = elapsed
    _print(f"[Phase 1.5] Parsed {parsed} files, reused "
           f"{len(data.extracted_entities) - parsed} in {elapsed:.1f}s")


def phase1c_lsp_resolution(data: PipelineData) -> None:
    """Phase 1.6: fresh entities, optional provisioning, session layout, units.json, resolution.

    Spec §2.6 rule 4: every scanned file is hashed again and changed files are
    re-extracted before any request. run_resolution refuses entities that
    still differ from the disk; they get one more refresh, then the run stops.
    """
    from . import py_envs, py_layout, py_provision
    from .resolution import (ResolutionConfig, StaleEntitiesError, lsp_command,
                             run_resolution, write_json_atomic)

    t0 = time.perf_counter()
    discovered = data.discovery is None
    if discovered:
        _discover(data)
    _refresh_entities(data, identities=discovered)
    disc = data.discovery
    out_dir = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    if data.provision:
        py_provision.provision_envs(disc, data.peers, out_dir, printer=_print)
    typeshed = py_envs.typeshed_dir()
    stdlib = py_envs.stdlib_modules(disc.python_version, typeshed)
    stub_names = frozenset(name for names in py_envs.stub_distributions(typeshed).values()
                           for name in names)
    skip = set(config.SKIP_DIRS)
    layout = py_layout.build_layout(disc, data.peers, out_dir, dists=_env_dists(disc),
                                    stdlib=stdlib, stub_names=stub_names, skip_dirs=skip)
    py_layout.write_layout(layout, disc, skip)
    data.layout = layout
    write_json_atomic(py_layout.units_json(disc, layout, data.peers),
                      os.path.join(out_dir, "units.json"))
    cfg = ResolutionConfig(command=lsp_command(config.PY_LSP_COMMAND),
                           index_timeout=float(config.PY_LSP_INDEX_TIMEOUT),
                           request_timeout=float(config.PY_LSP_REQUEST_TIMEOUT),
                           max_sessions=int(config.PY_LSP_MAX_SESSIONS))
    try:
        artifact = run_resolution(data.extracted_entities, disc, layout, data.peers, out_dir, cfg)
    except StaleEntitiesError as e:
        _print(f"[Phase 1.6] {e}; re-extracting once")
        _refresh_entities(data)
        artifact = run_resolution(data.extracted_entities, disc, layout, data.peers, out_dir, cfg)
    data.resolutions = artifact
    elapsed = time.perf_counter() - t0
    data.timings["phase1c_lsp_resolution"] = elapsed
    stats = artifact["stats"]
    engine = artifact["engine"]
    _print(f"[Phase 1.6] Resolution ({engine['mode']}, pyright {engine['version']}): "
           f"{stats['sites_total']} sites {stats['by_status']}, {stats['timeouts']} timeouts, "
           f"in {_fmt_elapsed(elapsed)}")


def _refresh_entities(data: PipelineData, *, identities: bool = False) -> list[str]:
    """Spec §2.6 rule 4 at the start of Phase 1.6: hash every scanned file again.

    A deleted file leaves data.file_list, data.file_hashes and the entities. A
    changed file is re-extracted by phase1b_treesitter_entities, which also
    re-extracts every record whose module, unit or origin no longer matches
    discovery (run even with nothing changed when identities=True, after a
    late discovery). A file created after Phase 1 is not in
    data.file_list; it waits for the next run. A file that never had a record
    (its extraction failed in Phase 1.5) is tried again and may stay without
    one. Raises StaleEntitiesError when a file that had a record lost it
    because its re-extraction failed. Returns the relpaths given to phase1b.
    """
    from .resolution import StaleEntitiesError

    had = set(data.extracted_entities)
    kept = []
    for path in data.file_list:
        rel = _relpath(data, path)
        try:
            data.file_hashes[rel] = source_hash(path)
        except OSError:
            data.file_hashes.pop(rel, None)
            continue
        kept.append(path)
    data.file_list = kept
    pending = ensure_fresh(data)
    if pending:
        _print(f"[Phase 1.6] {len(pending)} file(s) changed since Phase 1 or have no entities; "
               "re-extracting them")
    if pending or identities:
        phase1b_treesitter_entities(data)
    failed = [rel for rel in pending if rel in had and rel in data.file_hashes
              and rel not in data.extracted_entities]
    if failed:
        raise StaleEntitiesError(failed)
    return pending


def _env_dists(disc: Discovery) -> dict[str, list]:
    """build_layout's dists: every distinct env's distributions, keyed by Env.prefix.

    Two envs that share a prefix (a PEP 582 unit beside the empty env) are
    merged by distribution key instead of the first one winning.
    """
    from . import py_envs

    dists: dict[str, list] = {}
    seen = set()
    for env in disc.envs.values():
        if env in seen:
            continue
        seen.add(env)
        merged = {dist.key: dist for dist in dists.get(env.prefix, [])}
        for dist in py_envs.read_dists(env):
            merged.setdefault(dist.key, dist)
        dists[env.prefix] = list(merged.values())
    return dists


# ===================================================================
# Phase 1.7: Framework Layer (local, tree-sitter)
# ===================================================================


def phase1d_frameworks(data: PipelineData) -> None:
    """Phase 1.7: the framework layer. py_frameworks.extract_frameworks reads the literal
    LangGraph, FastAPI, Cloud Tasks and external-resource facts of the scanned files that
    have an entities.json record; data.frameworks and frameworks.json get
    FrameworkFacts.to_json(). A file whose bytes no longer match its record's sha256 (it
    changed since Phase 1.5) is skipped, so record lines are never paired with other text."""
    from .py_frameworks import extract_frameworks
    from .resolution import write_json_atomic
    from .treesitter_parser import decode_source

    t0 = time.perf_counter()
    files: dict[str, str] = {}
    for path in data.file_list:
        rel = _relpath(data, path)
        record = data.extracted_entities.get(rel)
        if record is None:
            continue
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as exc:
            _log_error(f"[Phase 1.7] cannot read {rel}: {exc}")
            continue
        if record.get("sha256") and hashlib.sha256(raw).hexdigest() != record["sha256"]:
            _log_error(f"[Phase 1.7] skipped {rel}: it changed since Phase 1.5")
            _print(f"  [Phase 1.7] warning: skipped {rel}: it changed since Phase 1.5")
            continue
        files[rel] = decode_source(raw)
    owners: dict[str, list[str]] = {}
    for rel, record in data.extracted_entities.items():
        if record.get("module"):
            owners.setdefault(record["module"], []).append(rel)
    modules = {module: rels[0] for module, rels in owners.items() if len(rels) == 1}
    facts = extract_frameworks(files, data.extracted_entities, modules)
    data.frameworks = facts.to_json()
    write_json_atomic(data.frameworks,
                      os.path.join(os.getcwd(), config.OUTPUT_DIR, "frameworks.json"))
    for error in facts.errors:
        _log_error(f"[Phase 1.7] {error}")
    data.timings["phase1d_frameworks"] = time.perf_counter() - t0
    not_linked = {name: count for name, count in facts.stats.items() if count}
    _print(f"[Phase 1.7] Framework layer: graphs={len(facts.graphs)} lg_nodes={len(facts.nodes)} "
           f"lg_edges={len(facts.edges)} state_keys={len(facts.state_keys)} "
           f"routes={len(facts.routes)} task_sites={len(facts.task_sites)} "
           f"resources={len(facts.resources)}; not linked: {not_linked}")


# ===================================================================
# Phase 2: File Summaries (concurrent, summary-only)
# ===================================================================


async def phase2_file_summaries(data: PipelineData, client: genai.Client):
    """Generate file summaries via Gemini LLM (summary-only, entities handled by tree-sitter).

    - Saves each file summary to disk immediately (no memory buildup)
    - Processes in batches of BATCH_SIZE to limit concurrent memory
    - Retries failed files up to MAX_PHASE_RETRIES rounds with cooldown
    """
    BATCH_SIZE = 500
    MAX_PHASE_RETRIES = 3
    RETRY_COOLDOWNS = [30, 90, 180]  # escalating cooldowns between retry rounds

    t0 = time.perf_counter()
    _throttle.reset()
    total = len(data.file_list)

    pending = [fp for fp in data.file_list if fp not in data.file_summaries]

    if not pending:
        _print(f"[Phase 2] All {total} files already summarized (resumed), skipping")
        data.timings["phase2_file_summaries"] = 0.0
        return

    _print(f"[Phase 2] Summarizing {len(pending)}/{total} files (concurrency={config.GEMINI_CONCURRENCY}, batch={BATCH_SIZE})")

    sem = asyncio.Semaphore(config.GEMINI_CONCURRENCY)
    phase_start = time.perf_counter()

    # Progress tracking — separate counters for main pass and retries
    progress_done = 0
    progress_total = len(pending)
    progress_lock = asyncio.Lock()

    # Prepare output dirs once
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    files_dir = os.path.join(out_root, "summaries", "files")
    os.makedirs(files_dir, exist_ok=True)

    # Track failed files for retry
    failed_files: list[str] = []
    failed_lock = asyncio.Lock()

    def _save_one_summary(fp: str, summary: str):
        """Save a single file summary to disk immediately."""
        rel = os.path.relpath(fp, data.target_dir)
        doc_name = rel.replace(os.sep, "_") + ".md"
        with open(os.path.join(files_dir, doc_name), "w", encoding="utf-8") as f:
            f.write(summary)

    async def _chunked_summarize(fp: str, content: str) -> str | None:
        """Map-reduce summarization for files too large for a single call.

        Splits at top-level def/class boundaries (chunk_by_structure) and
        adaptively re-splits chunks that still fail.
        """
        from .treesitter_parser import chunk_by_structure

        chunks = chunk_by_structure(content, _CHUNK_CHARS)
        fname = os.path.basename(fp)
        total_lines = content.count("\n") + 1

        chunk_summaries = []
        for i, chunk in enumerate(chunks):
            cp = FILE_CHUNK_SUMMARY_PROMPT.format(
                file_name=fname, chunk_index=i + 1,
                total_chunks=len(chunks), content=chunk)
            try:
                cs = await _generate(client, cp)
                chunk_summaries.append(f"### チャンク {i+1}/{len(chunks)}\n{cs}")
            except Exception as e:
                if "400" in str(e) and "INVALID_ARGUMENT" in str(e):
                    # Chunk still too large — split it again
                    sub_chunks = chunk_by_structure(chunk, len(chunk) // 3 + 1)
                    sub_parts = []
                    for j, sc in enumerate(sub_chunks):
                        scp = FILE_CHUNK_SUMMARY_PROMPT.format(
                            file_name=fname, chunk_index=f"{i+1}.{j+1}",
                            total_chunks=f"{len(chunks)}(sub)", content=sc)
                        sub_parts.append(await _generate(client, scp))
                    chunk_summaries.append(f"### チャンク {i+1}/{len(chunks)}\n" + "\n".join(sub_parts))
                else:
                    raise

        merged_text = "\n\n".join(chunk_summaries)
        merge_prompt = FILE_MERGE_SUMMARY_PROMPT.format(
            file_name=fname, total_chunks=len(chunks),
            total_lines=total_lines, chunk_summaries=merged_text)
        return await _generate(client, merge_prompt)

    async def summarize_one(fp: str):
        """Summarize one file via LLM and save to disk immediately.

        Tries full file first. Falls back to map-reduce chunking on 400 errors.
        """
        nonlocal progress_done
        async with sem:
            content = _read_source_file(fp)
            if not content.strip():
                async with progress_lock:
                    progress_done += 1
                return

            fname = os.path.basename(fp)
            summary = None

            try:
                # Try full file — Gemini 3 Flash supports up to 50MB input
                prompt = FILE_SUMMARY_PROMPT.format(file_name=fname, content=content)
                summary = await _generate(client, prompt)
            except Exception as e:
                err_str = str(e)
                if "400" in err_str and "INVALID_ARGUMENT" in err_str:
                    # File too large for single call — fall back to map-reduce
                    try:
                        summary = await _chunked_summarize(fp, content)
                    except Exception as e2:
                        rel_path = os.path.relpath(fp, data.target_dir)
                        _log_error(f"[Phase 2] chunked summary also failed: {rel_path}: {e2}")
                        async with failed_lock:
                            failed_files.append(fp)
                else:
                    rel_path = os.path.relpath(fp, data.target_dir)
                    _log_error(f"[Phase 2] summary failed: {rel_path}: {e}")
                    async with failed_lock:
                        failed_files.append(fp)

            if summary:
                data.file_summaries[fp] = summary
                _save_one_summary(fp, summary)

            async with progress_lock:
                progress_done += 1
                elapsed = time.perf_counter() - phase_start
                bar_len = 30
                filled = int(bar_len * progress_done / progress_total)
                bar = "█" * filled + "░" * (bar_len - filled)
                pct = progress_done / progress_total * 100
                rel = os.path.relpath(fp, data.target_dir)
                if len(rel) > 55:
                    rel = "..." + rel[-52:]
                throttle_info = f" t={_throttle.current_delay:.1f}s" if _throttle.current_delay > 0 else ""
                print(f"\r  {bar} {pct:5.1f}% ({progress_done}/{progress_total}) {_fmt_elapsed(elapsed)}{throttle_info} | {rel}          ", end="", flush=True)

    # Process in batches to limit memory
    for batch_start in range(0, len(pending), BATCH_SIZE):
        batch = pending[batch_start : batch_start + BATCH_SIZE]
        await asyncio.gather(*[summarize_one(fp) for fp in batch])

    # Retry failed files with cooldown between rounds
    for retry_round in range(1, MAX_PHASE_RETRIES + 1):
        if not failed_files:
            break
        retry_batch = failed_files.copy()
        failed_files.clear()
        cooldown = RETRY_COOLDOWNS[min(retry_round - 1, len(RETRY_COOLDOWNS) - 1)]
        print()
        _print(f"  [Phase 2] Waiting {cooldown}s for rate limit recovery...")
        await _sleep(cooldown)
        # Reset progress for retry round
        progress_done = 0
        progress_total = len(retry_batch)
        _print(f"  [Phase 2] Retry round {retry_round}: {len(retry_batch)} files")
        for batch_start in range(0, len(retry_batch), BATCH_SIZE):
            batch = retry_batch[batch_start : batch_start + BATCH_SIZE]
            await asyncio.gather(*[summarize_one(fp) for fp in batch])

    remaining_failures = len(failed_files)

    print()  # newline after progress bar
    elapsed = time.perf_counter() - t0
    data.timings["phase2_file_summaries"] = elapsed
    msg = f"[Phase 2] Completed: {len(data.file_summaries)} summaries in {_fmt_elapsed(elapsed)}"
    if remaining_failures:
        msg += f" ({remaining_failures} failed — see error_log.txt)"
    _print(msg)


# ===================================================================
# Phase 3: Dir Summaries (parallel by depth level, bottom-up)
# ===================================================================


async def phase3_dir_summaries(data: PipelineData, client: genai.Client):
    MAX_PHASE_RETRIES = 3
    RETRY_COOLDOWNS = [30, 90, 180]
    t0 = time.perf_counter()
    _throttle.reset()
    total = len(data.dir_queue)
    skipped = len(data.dir_summaries)

    if skipped == total:
        _print(f"[Phase 3] All {total} dirs already summarized (resumed), skipping")
        data.timings["phase3_dir_summaries"] = 0.0
        return

    if skipped > 0:
        _print(f"[Phase 3] Resuming: {skipped}/{total} dirs already done")

    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    dirs_out = os.path.join(out_root, "summaries", "dirs")
    os.makedirs(dirs_out, exist_ok=True)
    done = skipped
    failed_dirs: list[str] = []
    failed_lock = asyncio.Lock()
    progress_lock = asyncio.Lock()
    sem = asyncio.Semaphore(config.GEMINI_CONCURRENCY)

    async def _summarize_dir(dp: str) -> None:
        nonlocal done
        if dp in data.dir_summaries:
            return

        async with sem:
            node = data.dir_tree.get(dp, {"files": [], "subdirs": []})

            child_file_parts = []
            for fp in node["files"]:
                s = data.file_summaries.get(fp, "")
                if s:
                    child_file_parts.append(f"**{os.path.basename(fp)}**: {_truncate(s, 1500)}")

            child_dir_parts = []
            for sdp in node["subdirs"]:
                s = data.dir_summaries.get(sdp, "")
                if s:
                    child_dir_parts.append(f"**{os.path.basename(sdp)}**: {_truncate(s, 1500)}")

            if not child_file_parts and not child_dir_parts:
                async with progress_lock:
                    done += 1
                return

            prompt = DIR_SUMMARY_PROMPT.format(
                dir_name=os.path.relpath(dp, os.path.dirname(data.target_dir)),
                child_file_summaries="\n\n".join(child_file_parts) or "(なし)",
                child_dir_summaries="\n\n".join(child_dir_parts) or "(なし)",
            )

            try:
                summary = await _generate(client, prompt)
                data.dir_summaries[dp] = summary
                rel = os.path.relpath(dp, os.path.dirname(data.target_dir))
                doc_name = rel.replace(os.sep, "_") + ".md"
                with open(os.path.join(dirs_out, doc_name), "w", encoding="utf-8") as f:
                    f.write(summary)
            except Exception as e:
                _log_error(f"[Phase 3] dir summary failed: {os.path.basename(dp)}: {e}")
                async with failed_lock:
                    failed_dirs.append(dp)

            async with progress_lock:
                done += 1
                elapsed = time.perf_counter() - t0
                pct = done / total * 100
                print(f"\r  [Phase 3] {pct:5.1f}% ({done}/{total}) {_fmt_elapsed(elapsed)} | {os.path.basename(dp)}          ", end="", flush=True)

    # Group dirs by depth level — same depth can run in parallel
    depth_levels: list[list[str]] = []
    dir_depth: dict[str, int] = {}
    for dp in data.dir_queue:
        rel = os.path.relpath(dp, data.target_dir)
        depth = rel.count(os.sep)
        dir_depth[dp] = depth

    max_depth = max(dir_depth.values()) if dir_depth else 0
    for d in range(max_depth, -1, -1):  # bottom-up: deepest first
        level = [dp for dp in data.dir_queue if dir_depth.get(dp) == d]
        if level:
            depth_levels.append(level)

    _print(f"[Phase 3] Summarizing {total - skipped} dirs across {len(depth_levels)} depth levels (concurrency={config.GEMINI_CONCURRENCY})")

    for level_idx, level_dirs in enumerate(depth_levels):
        pending = [dp for dp in level_dirs if dp not in data.dir_summaries]
        if not pending:
            continue
        await asyncio.gather(*[_summarize_dir(dp) for dp in pending])

    # Retry failed dirs with cooldown
    for retry_round in range(1, MAX_PHASE_RETRIES + 1):
        if not failed_dirs:
            break
        retry_batch = failed_dirs.copy()
        failed_dirs.clear()
        print()
        cooldown = RETRY_COOLDOWNS[min(retry_round - 1, len(RETRY_COOLDOWNS) - 1)]
        _print(f"  [Phase 3] Waiting {cooldown}s for rate limit recovery...")
        await _sleep(cooldown)
        _print(f"  [Phase 3] Retry round {retry_round}: {len(retry_batch)} dirs")
        await asyncio.gather(*[_summarize_dir(dp) for dp in retry_batch])

    print()
    elapsed = time.perf_counter() - t0
    data.timings["phase3_dir_summaries"] = elapsed
    msg = f"[Phase 3] Completed: {len(data.dir_summaries)}/{total} dirs in {_fmt_elapsed(elapsed)}"
    if failed_dirs:
        msg += f" ({len(failed_dirs)} failed — see error_log.txt)"
    _print(msg)


# ===================================================================
# Phase 4: Topic Extraction (concurrent fan-out + merge)
# ===================================================================


def _collect_subtree_files(
    dir_path: str,
    dir_tree: dict,
    file_summaries: dict[str, str],
    result: list[str],
):
    node = dir_tree.get(dir_path, {"files": [], "subdirs": []})
    for fp in node["files"]:
        s = file_summaries.get(fp, "")
        if s:
            result.append(f"**{os.path.basename(fp)}**: {s[:300]}")
    for sub in node["subdirs"]:
        _collect_subtree_files(sub, dir_tree, file_summaries, result)


def _coerce_topic_list(parsed: Any) -> list[dict]:
    """Normalize an LLM topic-JSON response into a list of topic dicts.

    Tolerates the model returning a bare list, a wrapper object such as
    {"topics": [...]} / {"modules": [...]}, or a single topic object. Returns
    [] for anything unusable — this prevents a malformed (non-array) response
    from silently wiping out the topic list.
    """
    if isinstance(parsed, list):
        return [t for t in parsed if isinstance(t, dict)]
    if isinstance(parsed, dict):
        if "name" in parsed:  # a single topic object
            return [parsed]
        for value in parsed.values():  # a wrapper like {"topics": [...]}
            if isinstance(value, list):
                return [t for t in value if isinstance(t, dict)]
    return []


def _dedup_topics(topics: list[dict], limit: int | None = None) -> list[dict]:
    """Dedupe topics by name (order-preserving); optionally cap to *limit*."""
    seen: set[str] = set()
    out: list[dict] = []
    for t in topics:
        name = t.get("name", "") if isinstance(t, dict) else ""
        if name and name not in seen:
            seen.add(name)
            out.append(t)
    return out[:limit] if limit else out


async def phase4_topics(data: PipelineData, client: genai.Client):
    t0 = time.perf_counter()
    _throttle.reset()

    if data.topics:
        _print(f"[Phase 4] {len(data.topics)} topics already extracted (resumed), skipping")
        data.timings["phase4_topics"] = 0.0
        return

    # Get top-level dirs
    root_node = data.dir_tree.get(data.target_dir, {"subdirs": []})
    top_dirs = root_node.get("subdirs", [data.target_dir])

    # Build per-dir summary texts
    chunks: list[tuple[str, str]] = []  # (chunk_dir, summaries_text)
    for td in top_dirs:
        subtree_summaries: list[str] = []
        _collect_subtree_files(td, data.dir_tree, data.file_summaries, subtree_summaries)
        if not subtree_summaries:
            continue
        summaries_text = "\n\n".join(subtree_summaries)
        if len(summaries_text) > 200000:
            summaries_text = summaries_text[:200000] + "\n\n... [TRUNCATED]"
        chunks.append((td, summaries_text))

    # If no subdirs, process root as single chunk
    if not chunks:
        all_summaries = [
            f"**{os.path.basename(fp)}**: {s[:300]}"
            for fp, s in data.file_summaries.items() if s
        ]
        chunks.append((data.target_dir, "\n\n".join(all_summaries)))

    _print(f"[Phase 4] Fan-out: {len(chunks)} topic extraction chunks")

    sem = asyncio.Semaphore(config.GEMINI_CONCURRENCY)

    async def extract_chunk(chunk_dir: str, summaries_text: str) -> list[dict]:
        async with sem:
            prompt = TOPIC_EXTRACTION_PROMPT.format(summaries=summaries_text)
            try:
                text = await _generate(client, prompt)
                return await _parse_json_response(text, client=client)
            except Exception as e:
                _log_error(f"[Phase 4] topic extraction failed: {os.path.basename(chunk_dir)}: {e}")
                return []

    chunk_results = await asyncio.gather(*[
        extract_chunk(cd, st) for cd, st in chunks
    ])

    # Flatten (tolerate chunks that returned a wrapper object instead of a list)
    all_chunk_topics: list[dict] = []
    for topics in chunk_results:
        all_chunk_topics.extend(_coerce_topic_list(topics))

    # Merge
    if not all_chunk_topics:
        data.topics = []
    elif len(all_chunk_topics) <= 15:
        data.topics = _dedup_topics(all_chunk_topics)
    else:
        topics_json = json.dumps(all_chunk_topics, ensure_ascii=False, indent=2)
        merge_prompt = TOPIC_MERGE_PROMPT.format(topics_json=topics_json[:100000])
        merged_topics: list[dict] = []
        try:
            text = await _generate(client, merge_prompt)
            merged_topics = _coerce_topic_list(await _parse_json_response(text, client=client))
        except Exception as e:
            _log_error(f"[Phase 4] topic merge failed: {e}")
        if not merged_topics:
            # Merge produced no usable list (e.g. the model emitted a non-array
            # object). Fall back to deterministic dedup so topics are never
            # silently lost — this is what zeroed out topics before.
            _log_error("[Phase 4] topic merge produced no usable list; "
                       "falling back to deduped chunk topics")
            merged_topics = _dedup_topics(all_chunk_topics, limit=15)
        data.topics = merged_topics

    # Final guard: downstream phases require data.topics to be a list.
    if not isinstance(data.topics, list):
        data.topics = _dedup_topics(all_chunk_topics, limit=15)

    # Save topics immediately for resume
    if data.topics:
        out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
        topics_dir = os.path.join(out_root, "topics")
        os.makedirs(topics_dir, exist_ok=True)
        with open(os.path.join(topics_dir, "topic_tree.json"), "w", encoding="utf-8") as f:
            json.dump(data.topics, f, indent=2, ensure_ascii=False)

    elapsed = time.perf_counter() - t0
    data.timings["phase4_topics"] = elapsed
    _print(f"[Phase 4] Extracted {len(data.topics)} topics in {elapsed:.1f}s")


# ===================================================================
# Phase 5: Topic Summaries (concurrent)
# ===================================================================


async def phase5_topic_summaries(data: PipelineData, client: genai.Client):
    MAX_PHASE_RETRIES = 3
    RETRY_COOLDOWNS = [30, 90, 180]
    t0 = time.perf_counter()
    _throttle.reset()

    if not data.topics:
        _print("[Phase 5] No topics to summarize")
        data.timings["phase5_topic_summaries"] = 0.0
        return

    pending = [t for t in data.topics if t.get("name", "") not in data.topic_summaries]
    if not pending:
        _print(f"[Phase 5] All {len(data.topics)} topic summaries already written (resumed), skipping")
        data.timings["phase5_topic_summaries"] = 0.0
        return

    _print(f"[Phase 5] Writing {len(pending)}/{len(data.topics)} topic summaries")

    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    topics_dir = os.path.join(out_root, "topics")
    os.makedirs(topics_dir, exist_ok=True)

    sem = asyncio.Semaphore(config.GEMINI_CONCURRENCY)
    p5_done = 0
    p5_total = len(pending)
    failed_topics: list[dict] = []
    failed_lock = asyncio.Lock()

    # Build lookup dict to avoid O(n*m) file search
    basename_to_path: dict[str, str] = {}
    for fp in data.file_list:
        basename_to_path.setdefault(os.path.basename(fp), fp)

    async def write_one_summary(topic: dict) -> None:
        nonlocal p5_done
        async with sem:
            tname = topic.get("name", "")
            linked = set(topic.get("linked_files", []))
            for sub in topic.get("subtopics", []):
                linked.update(sub.get("linked_files", []))

            file_contents_parts = []
            file_summary_parts = []
            for fname in sorted(linked):
                matched = basename_to_path.get(fname)
                if matched and os.path.isfile(matched):
                    try:
                        content = _read_source_file(matched)
                        file_contents_parts.append(f"### {fname}\n```\n{content[:15000]}\n```")
                    except Exception:
                        pass
                s = data.file_summaries.get(matched, "") if matched else ""
                if s:
                    file_summary_parts.append(f"**{fname}**: {_truncate(s, 500)}")

            prompt = TOPIC_SUMMARY_PROMPT.format(
                topic_name=tname,
                file_contents="\n\n".join(file_contents_parts)[:200000],
                file_summaries="\n\n".join(file_summary_parts),
            )
            try:
                summary = await _generate(client, prompt)
                data.topic_summaries[tname] = summary
                safe_name = tname.lower().replace(" ", "_")
                safe_name = "".join(c for c in safe_name if c.isalnum() or c == "_")
                with open(os.path.join(topics_dir, f"{safe_name}.md"), "w", encoding="utf-8") as f:
                    f.write(summary)
                p5_done += 1
                elapsed = time.perf_counter() - t0
                print(f"\r  [Phase 5] {p5_done}/{p5_total} {_fmt_elapsed(elapsed)} | {tname}          ", end="", flush=True)
            except Exception as e:
                p5_done += 1
                _log_error(f"[Phase 5] topic summary failed: {tname}: {e}")
                async with failed_lock:
                    failed_topics.append(topic)

    await asyncio.gather(*[write_one_summary(t) for t in pending])

    # Retry failed topics with cooldown
    for retry_round in range(1, MAX_PHASE_RETRIES + 1):
        if not failed_topics:
            break
        retry_batch = failed_topics.copy()
        failed_topics.clear()
        print()
        cooldown = RETRY_COOLDOWNS[min(retry_round - 1, len(RETRY_COOLDOWNS) - 1)]
        _print(f"  [Phase 5] Waiting {cooldown}s for rate limit recovery...")
        await _sleep(cooldown)
        _print(f"  [Phase 5] Retry round {retry_round}: {len(retry_batch)} topics")
        await asyncio.gather(*[write_one_summary(t) for t in retry_batch])

    print()
    elapsed = time.perf_counter() - t0
    data.timings["phase5_topic_summaries"] = elapsed
    msg = f"[Phase 5] Completed: {len(data.topic_summaries)}/{len(data.topics)} topics in {_fmt_elapsed(elapsed)}"
    if failed_topics:
        msg += f" ({len(failed_topics)} failed — see error_log.txt)"
    _print(msg)


# ===================================================================
# Phase 6: Index Assembly
# ===================================================================


def phase6_index(data: PipelineData):
    t0 = time.perf_counter()
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)

    # Save file summaries
    _save_summaries(data.target_dir, data.file_summaries, data.dir_summaries)

    # Save topics
    topics_dir = os.path.join(out_root, "topics")
    os.makedirs(topics_dir, exist_ok=True)
    with open(os.path.join(topics_dir, "topic_tree.json"), "w", encoding="utf-8") as f:
        json.dump(data.topics, f, indent=2, ensure_ascii=False)

    for t in data.topics:
        tname = t.get("name", "")
        summary = data.topic_summaries.get(tname, "")
        if summary:
            safe_name = tname.lower().replace(" ", "_")
            safe_name = "".join(c for c in safe_name if c.isalnum() or c == "_")
            with open(os.path.join(topics_dir, f"{safe_name}.md"), "w", encoding="utf-8") as f:
                f.write(summary)

    # Build reasoning_index.json
    def build_node(path):
        node_info = data.dir_tree.get(path, {"files": [], "subdirs": []})
        children = []
        for fp in node_info["files"]:
            children.append({
                "path": os.path.relpath(fp, data.target_dir),
                "type": "file",
                "name": os.path.basename(fp),
                "summary": data.file_summaries.get(fp, "")[:500],
            })
        for dp in node_info["subdirs"]:
            children.append(build_node(dp))
        return {
            "path": os.path.relpath(path, os.path.dirname(data.target_dir)),
            "type": "directory",
            "name": os.path.basename(path),
            "summary": data.dir_summaries.get(path, "")[:500],
            "children": children,
        }

    summary_tree = build_node(data.target_dir)

    topic_tree = []
    for t in data.topics:
        entry = {
            "name": t.get("name", ""),
            "summary": data.topic_summaries.get(t.get("name", ""), "")[:500],
            "linked_files": t.get("linked_files", []),
            "subtopics": t.get("subtopics", []),
        }
        topic_tree.append(entry)

    index_data = {"summary_tree": summary_tree, "topic_tree": topic_tree}
    json_path = os.path.join(out_root, "reasoning_index.json")
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(index_data, f, indent=2, ensure_ascii=False)

    # Build index.md
    repo_name = os.path.basename(data.target_dir)
    md_lines = [f"# {repo_name} ドキュメント\n"]
    md_lines.append("## はじめに\n")
    md_lines.append(f"{summary_tree.get('summary', '')}\n")
    md_lines.append("## モジュールドキュメント\n")
    for t in topic_tree:
        safe_name = t["name"].lower().replace(" ", "_")
        safe_name = "".join(c for c in safe_name if c.isalnum() or c == "_")
        first_line = t.get("summary", "")[:150].split("\n")[0]
        md_lines.append(f"*   **[{t['name']}](topics/{safe_name}.md)**: {first_line}")
    md_lines.append("")

    # Component table
    md_lines.append("## コンポーネント一覧\n")
    md_lines.append("| ファイル | 概要 |")
    md_lines.append("|------|---------|")
    count = 0
    for fp, s in data.file_summaries.items():
        if count >= 200:
            md_lines.append(f"| ... | 他 {len(data.file_summaries) - 200} ファイル |")
            break
        name = os.path.relpath(fp, data.target_dir)
        first_line = s.split("\n")[0][:80] if s else ""
        md_lines.append(f"| {name} | {first_line} |")
        count += 1

    index_md_path = os.path.join(out_root, "index.md")
    with open(index_md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))

    # Metadata
    metadata = {
        "generation_info": {
            "timestamp": datetime.now().isoformat(),
            "model": config.MODEL,
            "generator": "pipeline_v2 (google-genai)",
            "repo_path": data.target_dir,
        },
        "statistics": {
            "total_files": len(data.file_summaries),
            "total_directories": len(data.dir_summaries),
            "total_topics": len(data.topics),
        },
    }
    metadata_path = os.path.join(out_root, "metadata.json")
    with open(metadata_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)

    elapsed = time.perf_counter() - t0
    data.timings["phase6_index"] = elapsed
    _print(f"[Phase 6] Index assembled in {elapsed:.1f}s")


# ===================================================================
# Spanner Graph Helpers
# ===================================================================


def _make_id(kind: str, repo: str, relpath: str, qualname: str) -> str:
    """Node ID (spec §6.4): ID_PREFIX + 16 hex chars of sha256 over
    (kind, repo, repo-relative path, qualified name). The parts are joined
    with NUL, which no path or name contains, so distinct inputs never hash
    the same text. The distribution is a column, never an ID input.
    surrogateescape is a safety net: Phase 1 already skips non-UTF-8 paths."""
    raw = "\x00".join((kind, repo, relpath, qualname))
    h = hashlib.sha256(raw.encode("utf-8", "surrogateescape")).hexdigest()[:16]
    return f"{config.ID_PREFIX}_{h}"


def _edge_id(table: str, source: str, target: str) -> str:
    """Edge ID: a hash of (table, source node ID, target node ID) (spec §6.3)."""
    return _make_id("edge", table, source, target)


def _relpath(data: PipelineData, path: str) -> str:
    """Repo-relative POSIX path of *path*; "" for the repo root itself."""
    rel = os.path.relpath(path, data.target_dir)
    return "" if rel == "." else rel.replace(os.sep, "/")


def _get_spanner_db():
    """Return a Spanner database handle."""
    client = spanner.Client(project=config.GCP_PROJECT, disable_builtin_metrics=True)
    instance = client.instance(config.SPANNER_INSTANCE)
    return instance.database(config.SPANNER_DATABASE)


def _batch_insert(db, table: str, columns: list[str], rows: list[list], max_retries: int = 5):
    """Insert rows in batches via mutations with retry on transient errors."""
    from google.api_core.exceptions import Aborted, ServiceUnavailable, DeadlineExceeded

    for i in range(0, len(rows), config.SPANNER_BATCH_SIZE):
        batch = rows[i : i + config.SPANNER_BATCH_SIZE]
        for attempt in range(max_retries):
            try:
                with db.batch() as txn:
                    txn.insert_or_update(table=table, columns=columns, values=batch)
                break
            except (Aborted, ServiceUnavailable, DeadlineExceeded) as e:
                if attempt == max_retries - 1:
                    _log_error(f"[Spanner] {table} batch {i} failed after {max_retries} attempts: {e}")
                    raise
                _sync_sleep(2 ** attempt + random.uniform(0, 1))


# ===================================================================
# Phase 8: Write Graph Nodes
# ===================================================================


# Column lists are derived from the Spanner schema spec so Phase 8/9 inserts
# always match the DDL. CrossRepo* rows are written by `crossref`.
from .setup_spanner_graph import write_columns as _write_columns

NODE_COLUMNS = {t: _write_columns(t)
                for t in ("Files", "Classes", "Methods", "Modules", "Directories",
                          "LgGraphs", "LgNodes", "LgStateKeys", "ApiRoutes", "Resources")}


def _row(columns: list[str], values: dict[str, Any]) -> list[Any]:
    """A row in the spec's column order; a missing column raises KeyError."""
    return [values[c] for c in columns]


def _distribution(data: PipelineData, rel: str, ent: dict) -> str:
    """The owning unit's key (PEP 503): the entity record's `unit`, else discovery's."""
    if ent.get("unit"):
        return ent["unit"]
    return data.discovery.unit_of_file.get(rel, "") if data.discovery else ""


_CALLABLE_KINDS = frozenset({"function", "method", "classmethod", "staticmethod"})


def _text(value: Any) -> str:
    """Display text of an entity field that is a string or {"text": ...}."""
    if isinstance(value, dict):
        return value.get("text") or ""
    return value or ""


def _decorators(items: list[dict]) -> str:
    """Decorator texts as a JSON list, e.g. '["dataclass(eq=False)"]'."""
    return json.dumps([d.get("text", "") for d in items], ensure_ascii=False)


def _signature(member: dict) -> str:
    """Display signature, e.g. `async def fetch(self, key: str = ...) -> bytes`."""
    params = []
    for p in member.get("params", []):
        text = p.get("name", "")
        if p.get("annotation"):
            text += f": {p['annotation']}"
        if p.get("has_default"):
            text += " = ..."
        params.append(text)
    kind = member.get("member_kind", "")
    if kind == "module_body":
        return "<module>"
    if kind == "lambda":
        return f"lambda {', '.join(params)}".rstrip()
    head = "async def" if member.get("is_async") else "def"
    returns = f" -> {member['returns']}" if member.get("returns") else ""
    return f"{head} {member.get('name', '')}({', '.join(params)}){returns}"


def _fq_name(module: str | None, qualname: str) -> str:
    """py_model.fq, or the bare qualname for a file that has no module name."""
    return fq(module, qualname) if module else qualname


def _claim_id(owners: dict[str, tuple], node_id: str, owner: tuple) -> bool:
    """Record that *owner* holds *node_id* (the Java `_claim_id` guard, spec §4.4).

    False for a repeat of the same owner (that record is written once); a
    different owner with the same ID is a collision and raises.
    """
    previous = owners.get(node_id)
    if previous is None:
        owners[node_id] = owner
        return True
    if previous != owner:
        raise RuntimeError(f"node ID collision: {previous} and {owner} map to {node_id}")
    return False


def _entry_points(disc: Discovery | None) -> dict[tuple[str, str, str], list[str]]:
    """(unit key, module, qualname) → the [project.scripts] and
    [project.gui-scripts] names that point at it (spec §6.1)."""
    out: dict[tuple[str, str, str], list[str]] = {}
    for unit in (disc.units if disc else []):
        for name, target in unit.entry_points:
            module, sep, qualname = target.partition(":")
            qualname = qualname.split("[", 1)[0].strip()
            if sep and qualname:
                out.setdefault((unit.key, module.strip(), qualname), []).append(name)
    return out


def _node_index(data: PipelineData) -> dict[str, Any]:
    """Every node ID of this repo, plus the lookups edge derivation needs.

    Files come from the scan; classes and members from the entities.json
    records of scanned files (master C2). Keys: files by relpath, dirs by
    repo-relative dir ("" = root), topics by name, classes and methods by
    (relpath, qualname), callers by (relpath, module.qualname) — the form of
    a resolutions.json site's `caller`.
    """
    repo = data.repo
    owners: dict[str, tuple] = {}
    idx: dict[str, Any] = {
        "files": {}, "dirs": {}, "topics": {}, "classes": {}, "methods": {},
        "callers": {}, "callables_by_name": defaultdict(list),
        "method_class": {}, "class_list": [], "member_list": [],
    }
    for fp in data.file_list:
        rel = _relpath(data, fp)
        fid = _make_id("file", repo, rel, "")
        _claim_id(owners, fid, ("file", rel))
        idx["files"][rel] = fid
    for dp in data.dir_queue:
        rel_dir = _relpath(data, dp)
        idx["dirs"][rel_dir] = _make_id("dir", repo, rel_dir, "")
    for topic in data.topics:
        tname = topic.get("name", "") if isinstance(topic, dict) else ""
        if tname:
            idx["topics"][tname] = _make_id("module", repo, tname, "")

    for rel in sorted(data.extracted_entities):
        if rel not in idx["files"]:
            continue  # a record for a file this scan did not see
        ent = data.extracted_entities[rel]
        module = ent.get("module")
        for cls in ent.get("classes", []):
            cq = cls.get("qualname") or cls.get("name") or ""
            if not cq:
                continue
            cid = _make_id("class", repo, rel, cq)
            if not _claim_id(owners, cid, ("class", rel, cq)):
                continue
            idx["classes"][(rel, cq)] = cid
            idx["class_list"].append((rel, cls, cid))
            for member in cls.get("members", []):
                mq = member.get("qualname") or ""
                if not mq:
                    continue
                mid = _make_id("method", repo, rel, mq)
                if not _claim_id(owners, mid, ("method", rel, mq)):
                    continue
                idx["methods"][(rel, mq)] = mid
                idx["callers"][(rel, _fq_name(module, mq))] = mid
                idx["method_class"][mid] = cid
                idx["member_list"].append((rel, member, cid, mid))
                if member.get("member_kind") in _CALLABLE_KINDS and member.get("name"):
                    idx["callables_by_name"][member["name"]].append(mid)
    return idx


def _framework_index(data: PipelineData, idx: dict[str, Any]) -> dict[str, Any]:
    """The framework layer's node rows from data.frameworks (FrameworkFacts.to_json() of
    Phase 1.7), one row per ID, and the IDs edge derivation looks up: graphs by graph key
    (with their schema Ref), nodes by (graph key, name), state keys by (schema relpath,
    schema qualname, name), routes by route key, resources by (kind, name). No facts (the
    evaluate path) give empty tables.

    IDs: lg_graph (relpath, "<holder>|<var>"), lg_node (graph key, name), state_key (schema
    relpath, "<schema qualname>.<name>"), api_route (relpath, the route key after
    "<relpath>|"), resource (kind, name)."""
    repo, facts = data.repo, data.frameworks or {}
    rows: dict[str, list[list]] = {t: [] for t in (
        "LgGraphs", "LgNodes", "LgStateKeys", "ApiRoutes", "Resources")}
    out: dict[str, Any] = {"rows": rows, "graphs": {}, "schemas": {}, "nodes": {}, "keys": {},
                           "routes": {}, "resources": {}}

    def module(rel: str) -> str | None:
        return data.extracted_entities.get(rel, {}).get("module")

    for g in facts.get("graphs", []):
        rel = g["relpath"]
        if g["key"] in out["graphs"]:
            continue
        gid = _make_id("lg_graph", repo, rel, g["key"][len(rel) + 1:])
        out["graphs"][g["key"]] = (gid, rel)
        if g.get("schema"):
            out["schemas"][g["key"]] = tuple(g["schema"])
        rows["LgGraphs"].append(_row(NODE_COLUMNS["LgGraphs"], {
            "graph_id": gid, "name": g["name"], "holder": g["holder"],
            "state_schema": g["state_schema"], "file_id": idx["files"].get(rel, ""),
            "line": g["line"], "repo": repo}))
    for n in facts.get("nodes", []):
        key = (n["graph"], n["name"])
        if n["graph"] not in out["graphs"] or key in out["nodes"]:
            continue
        gid, rel = out["graphs"][n["graph"]]
        nid = out["nodes"][key] = _make_id("lg_node", repo, n["graph"], n["name"])
        rows["LgNodes"].append(_row(NODE_COLUMNS["LgNodes"], {
            "lg_node_id": nid, "name": n["name"], "path": n["path"], "kind": n["kind"],
            "graph_id": gid, "file_id": idx["files"].get(rel, ""), "line": n["line"],
            "repo": repo}))
    for k in facts.get("state_keys", []):
        rel, qualname = k["schema"]
        if (rel, qualname, k["name"]) in out["keys"]:
            continue
        kid = out["keys"][(rel, qualname, k["name"])] = _make_id(
            "state_key", repo, rel, f"{qualname}.{k['name']}")
        rows["LgStateKeys"].append(_row(NODE_COLUMNS["LgStateKeys"], {
            "state_key_id": kid, "name": k["name"], "schema_class": _fq_name(module(rel), qualname),
            "type": k["type"], "reducer": k["reducer"], "file_id": idx["files"].get(rel, ""),
            "repo": repo}))
    for r in facts.get("routes", []):
        rel = r["relpath"]
        if r["key"] in out["routes"]:
            continue
        rid = out["routes"][r["key"]] = _make_id("api_route", repo, rel, r["key"][len(rel) + 1:])
        rows["ApiRoutes"].append(_row(NODE_COLUMNS["ApiRoutes"], {
            "route_id": rid, "method": r["method"], "path": r["path"], "app": r["app"],
            "file_id": idx["files"].get(rel, ""), "line": r["line"],
            "distribution": _distribution(data, rel, data.extracted_entities.get(rel, {})),
            "repo": repo}))
    for res in facts.get("resources", []):
        key = (res["kind"], res["name"])
        if key in out["resources"]:
            continue
        rid = out["resources"][key] = _make_id("resource", repo, *key)
        rows["Resources"].append(_row(NODE_COLUMNS["Resources"], {
            "resource_id": rid, "kind": res["kind"], "name": res["name"], "repo": repo}))
    return out


def build_node_rows(data: PipelineData) -> dict[str, Any]:
    """Pure derivation of node rows + ID maps (no Spanner access), spec §6.1.

    IDs are _make_id over repo-relative paths and qualified names (spec §6.4).
    ID-map keys: files by relpath, directories by repo-relative dir ("" for
    the root), topics by name; classes and methods by "relpath|qualname".
    The framework layer's node tables come from data.frameworks (_framework_index).
    """
    repo = data.repo
    idx = _node_index(data)
    eps = _entry_points(data.discovery)
    rows: dict[str, list[list]] = {t: [] for t in NODE_COLUMNS}

    for fp in data.file_list:
        rel = _relpath(data, fp)
        ent = data.extracted_entities.get(rel, {})
        rows["Files"].append(_row(NODE_COLUMNS["Files"], {
            "file_id": idx["files"][rel], "file_name": os.path.basename(fp),
            "extension": os.path.splitext(fp)[1], "directory": rel.rpartition("/")[0],
            "path": rel, "origin": ent.get("origin") or "", "module": ent.get("module") or "",
            "distribution": _distribution(data, rel, ent),
            "summary": data.file_summaries.get(fp, "")[:4000], "repo": repo}))

    for rel, cls, cid in idx["class_list"]:
        ent = data.extracted_entities[rel]
        qualname = cls.get("qualname") or cls.get("name") or ""
        fqcn = _fq_name(ent.get("module"), qualname)
        kind = cls.get("kind", "class")
        rows["Classes"].append(_row(NODE_COLUMNS["Classes"], {
            "class_id": cid, "name": cls.get("name") or qualname, "qualname": qualname,
            "module": ent.get("module") or "", "fqcn": fqcn, "file_id": idx["files"][rel],
            "kind": kind, "decorators": _decorators(cls.get("class_decorators", [])),
            "metaclass": _text(cls.get("metaclass")),
            "start_line": cls.get("start_line", 0), "end_line": cls.get("end_line", 0),
            "origin": ent.get("origin") or "", "distribution": _distribution(data, rel, ent),
            "summary": f"{fqcn}: {kind}", "repo": repo}))

    for rel, member, cid, mid in idx["member_list"]:
        ent = data.extracted_entities[rel]
        qualname = member["qualname"]
        fqmn = _fq_name(ent.get("module"), qualname)
        distribution = _distribution(data, rel, ent)
        rows["Methods"].append(_row(NODE_COLUMNS["Methods"], {
            "method_id": mid, "name": member.get("name") or qualname, "class_id": cid,
            "file_id": idx["files"][rel], "qualname": qualname, "fqmn": fqmn,
            "signature": _signature(member), "member_kind": member.get("member_kind", ""),
            "decorators": _decorators(member.get("decorators", [])),
            "return_type": member.get("returns") or "",
            "start_line": member.get("start_line", 0), "end_line": member.get("end_line", 0),
            "origin": ent.get("origin") or "", "distribution": distribution,
            "entry_points": json.dumps(sorted(eps.get(
                (distribution, ent.get("module") or "", qualname), [])), ensure_ascii=False),
            "summary": fqmn, "repo": repo}))

    for tname, tid in idx["topics"].items():
        rows["Modules"].append(_row(NODE_COLUMNS["Modules"], {
            "module_id": tid, "name": tname,
            "summary": data.topic_summaries.get(tname, "")[:4000], "repo": repo}))

    for dp in data.dir_queue:
        rel_dir = _relpath(data, dp)
        rows["Directories"].append(_row(NODE_COLUMNS["Directories"], {
            "dir_id": idx["dirs"][rel_dir], "name": os.path.basename(dp),
            "summary": data.dir_summaries.get(dp, "")[:4000], "repo": repo}))

    rows.update(_framework_index(data, idx)["rows"])

    return {
        "rows": rows,
        "file_id_map": dict(idx["files"]),
        "class_id_map": {f"{rel}|{q}": cid for (rel, q), cid in idx["classes"].items()},
        "method_id_map": {f"{rel}|{q}": mid for (rel, q), mid in idx["methods"].items()},
        "module_id_map": dict(idx["topics"]),
        "dir_id_map": dict(idx["dirs"]),
    }


def phase8_write_nodes(data: PipelineData):
    t0 = time.perf_counter()

    if not data.file_list and not data.extracted_entities:
        _print("[Phase 8] No data to write, skipping")
        data.timings["phase8_write_nodes"] = 0.0
        return

    built = build_node_rows(data)
    db = _get_spanner_db()

    counts = {}
    for table, columns in NODE_COLUMNS.items():
        rows = built["rows"][table]
        counts[table] = len(rows)
        if rows:
            _batch_insert(db, table, columns, rows)
            _print(f"  [Phase 8] Wrote {len(rows)} {table} nodes")

    data.file_id_map = built["file_id_map"]
    data.class_id_map = built["class_id_map"]
    data.method_id_map = built["method_id_map"]
    data.module_id_map = built["module_id_map"]
    data.dir_id_map = built["dir_id_map"]

    _write_graph_meta(data)  # lets `crossref` recompute this repo's node IDs

    elapsed = time.perf_counter() - t0
    data.timings["phase8_write_nodes"] = elapsed
    _print(f"[Phase 8] Wrote nodes in {elapsed:.1f}s: {counts}")


def _write_graph_meta(data: PipelineData):
    """Persist the repo→target_dir mapping (+ ID scheme) so the cross-repo
    `crossref` step can reconstruct this repo's deterministic node IDs from its
    committed entities.json without re-scanning."""
    out_root = os.path.join(os.getcwd(), config.OUTPUT_DIR)
    os.makedirs(out_root, exist_ok=True)
    meta = {
        "repo": data.repo,
        "target_dir": data.target_dir,
        "id_scheme": ID_SCHEME,
        "id_prefix": config.ID_PREFIX,
    }
    with open(os.path.join(out_root, "graph_meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f)


# ===================================================================
# Phase 9: Write Graph Edges
# ===================================================================


EDGE_COLUMNS = {t: _write_columns(t) for t in (
    "FileImports", "FileDependsOn", "ClassInherits", "MethodCalls",
    "PossiblyCalls", "FileDefinesClass", "ClassDefinesMethod",
    "FileBelongsToModule", "DirContainsFile",
    "LgGraphHasNode", "LgEdges", "LgNodeRuns", "LgNodeInvokesGraph", "LgNodeReadsKey",
    "LgNodeWritesKey", "RouteHandledBy", "MethodEnqueuesTo", "MethodUsesResource")}


class _EdgeSink:
    """Edge rows under construction: one row per (table, source, target), the
    first site wins (spec §6.3); `stats` counts what was not edged. A caller
    may pass its own `edge_id` to keep several rows of one pair (LgEdges)."""

    def __init__(self):
        self.rows: dict[str, list[list]] = {t: [] for t in EDGE_COLUMNS}
        self.stats: defaultdict[str, int] = defaultdict(int)
        self._seen: set[str] = set()

    def emit(self, table: str, src: str, dst: str, values: dict[str, Any],
             edge_id: str | None = None) -> None:
        eid = edge_id or _edge_id(table, src, dst)
        if eid not in self._seen:
            self._seen.add(eid)
            self.rows[table].append(_row(EDGE_COLUMNS[table], {"edge_id": eid, **values}))

    def result(self) -> dict[str, Any]:
        return {"rows": self.rows, "stats": dict(self.stats)}


def _structural_edges(data: PipelineData, idx: dict[str, Any], sink: _EdgeSink) -> None:
    """FileDefinesClass, ClassDefinesMethod, FileBelongsToModule, DirContainsFile."""
    for (rel, _qualname), cid in idx["classes"].items():
        fid = idx["files"][rel]
        sink.emit("FileDefinesClass", fid, cid, {"file_id": fid, "class_id": cid})
    for mid, cid in idx["method_class"].items():
        sink.emit("ClassDefinesMethod", cid, mid, {"class_id": cid, "method_id": mid})
    # Topics list file basenames; a basename shared by two files is never guessed.
    rel_by_stem: dict[str, str] = {}
    stem_count: defaultdict[str, int] = defaultdict(int)
    for rel in idx["files"]:
        stem = os.path.splitext(rel.rpartition("/")[2])[0]
        stem_count[stem] += 1
        rel_by_stem[stem] = rel
    for topic in data.topics:
        tid = idx["topics"].get(topic.get("name", "") if isinstance(topic, dict) else "")
        for fname in (topic.get("linked_files", []) if tid else []):
            stem = os.path.splitext(os.path.basename(fname))[0]
            if stem_count[stem] == 1:
                fid = idx["files"][rel_by_stem[stem]]
                sink.emit("FileBelongsToModule", fid, tid, {"file_id": fid, "module_id": tid})
    for dp, info in data.dir_tree.items():
        did = idx["dirs"].get(_relpath(data, dp))
        for fp in info.get("files", []):
            fid = idx["files"].get(_relpath(data, fp))
            if did and fid:
                sink.emit("DirContainsFile", did, fid, {"dir_id": did, "file_id": fid})


def _by_position(records: list[dict]) -> list[dict]:
    """Records in source order, so the first site of a pair is the earliest."""
    return sorted(records, key=lambda r: (r.get("site", {}).get("line", 0),
                                          r.get("site", {}).get("col", 0)))


def _method_target(idx: dict[str, Any], target: dict | None) -> str | None:
    """The Methods node of an in-repo method target, else None."""
    if not target or target.get("repo") or target.get("kind", "method") != "method":
        return None
    return idx["methods"].get((target.get("relpath", ""), target.get("qualname", "")))


def _possibly(sink: _EdgeSink, caller: str | None, callee_ids: list[str],
              name: str, reason: str) -> None:
    """PossiblyCalls rows for one site — none at all above the cap (spec §6.3)."""
    callee_ids = list(dict.fromkeys(callee_ids))
    if not caller:
        sink.stats["possibly_unmapped_caller"] += 1
    elif not callee_ids:
        sink.stats["possibly_no_candidates"] += 1
    elif len(callee_ids) > config.POSSIBLY_CALLS_MAX_CANDIDATES:
        sink.stats["possibly_capped"] += 1
    else:
        for callee in callee_ids:
            sink.emit("PossiblyCalls", caller, callee, {
                "caller_method": caller, "callee_method": callee, "callee_name": name,
                "reason": reason, "candidate_count": len(callee_ids)})
        sink.stats[f"possibly_{reason}"] += 1


def _call_edges(rel: str, records: list[dict], idx: dict[str, Any], sink: _EdgeSink) -> list[str]:
    """MethodCalls and PossiblyCalls from one file's `calls` records; returns
    the relpaths the MethodCalls rows reach (for FileDependsOn)."""
    reached: list[str] = []
    for r in _by_position(records):
        site, status = r.get("site", {}), r.get("status")
        caller = idx["callers"].get((rel, site.get("caller", "")))
        name, kind = site.get("name", ""), site.get("kind", "call")
        target = r.get("target") or {}
        candidates = [m for m in (_method_target(idx, c) for c in r.get("candidates", [])) if m]
        if target.get("repo"):
            sink.stats["peer_targets"] += 1  # left to crossref
        elif status == "resolved":
            callee = _method_target(idx, target)
            if target.get("kind") == "class":
                sink.stats["calls_class_target"] += 1  # constructor without an __init__ edge
            elif not caller or not callee:
                sink.stats["calls_unmapped"] += 1
            else:
                pairs = [(callee, target, r.get("via") or "lsp")]
                static = r.get("static_target")
                static_id = _method_target(idx, static)
                if static_id:
                    pairs.append((static_id, static, "lsp"))  # U1: the abstract method too
                for callee_id, t, via in pairs:
                    sink.emit("MethodCalls", caller, callee_id, {
                        "caller_method": caller, "callee_method": callee_id,
                        "callee_name": name, "resolution": via, "site_kind": kind,
                        "call_line": site.get("line", 0)})
                    reached.append(t["relpath"])
                sink.stats["calls_resolved"] += 1
            if r.get("candidates") and r.get("reason") == "override":
                _possibly(sink, caller, candidates, name, "override")
        elif status == "ambiguous":
            _possibly(sink, caller, candidates, name, r.get("reason") or "ambiguous")
        elif status == "unresolved" and kind == "call":
            same_name = [m for m in idx["callables_by_name"].get(name, []) if m != caller]
            _possibly(sink, caller, same_name, name, "name-heuristic")
        else:
            sink.stats[f"calls_{status}"] += 1  # external, builtin, dynamic: counted only
    return reached


def _depends_on(rel: str, reached: list[str], idx: dict[str, Any], sink: _EdgeSink) -> None:
    """FileDependsOn: the files this file's MethodCalls, ClassInherits and
    FileImports rows reach, not the file itself."""
    src = idx["files"][rel]
    for tgt_rel in reached:
        tgt = idx["files"].get(tgt_rel)
        if tgt and tgt != src:
            sink.emit("FileDependsOn", src, tgt,
                      {"source_file": src, "target_file": tgt, "resolution": "resolved"})


def _utf16_len(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def _child_class(file_record: dict, site: dict) -> str | None:
    """Qualname of the class whose base list holds a `base` site.

    A base expression runs in the enclosing scope (spec §4.3), so the site's
    caller is not the child; the `bases` entry on the site's line whose text
    spans the site's column (UTF-16) is.
    """
    line, col = site.get("line"), site.get("col", -1)
    for cls in file_record.get("classes", []):
        for base in cls.get("bases", []):
            start = base.get("col", 0)
            if base.get("line") == line and start <= col < start + _utf16_len(base.get("text", "")):
                return cls.get("qualname")
    return None


def _holding_import(file_record: dict, site: dict) -> dict | None:
    """The `imports` entry of the statement holding an `import` site: the last
    entry that starts at or before the site's position."""
    position = (site.get("line", 0), site.get("col", 0))
    best: tuple[tuple[int, int], dict] | None = None
    for imp in file_record.get("imports", []):
        start = (imp.get("line", 0), imp.get("col", 0))
        if start <= position and (best is None or start >= best[0]):
            best = (start, imp)
    return best[1] if best else None


def _inheritance_edges(rel: str, ent: dict, records: list[dict], idx: dict[str, Any],
                       sink: _EdgeSink) -> list[str]:
    """ClassInherits from one file's `bases` records; returns reached relpaths."""
    reached: list[str] = []
    for r in _by_position(records):
        target = r.get("target") or {}
        if target.get("repo"):
            sink.stats["peer_targets"] += 1  # left to crossref
            continue
        if r.get("status") != "resolved":
            sink.stats[f"bases_{r.get('status')}"] += 1
            continue
        if target.get("kind") != "class":
            sink.stats["bases_unmapped"] += 1  # a base is a class, never a function
            continue
        parent = idx["classes"].get((target.get("relpath", ""), target.get("qualname", "")))
        child_q = _child_class(ent, r.get("site", {}))
        child = idx["classes"].get((rel, child_q)) if child_q else None
        if not parent or not child or parent == child:
            sink.stats["bases_unmapped"] += 1
            continue
        sink.emit("ClassInherits", child, parent, {
            "child_class": child, "parent_class": parent, "kind": "extends",
            "resolution": r.get("via") or "lsp"})
        reached.append(target["relpath"])
    return reached


def _import_edges(rel: str, ent: dict, records: list[dict], idx: dict[str, Any],
                  sink: _EdgeSink) -> list[str]:
    """FileImports from one file's `imports` records. An import whose holding
    entry has `type_checking: true` (C2: a TYPE_CHECKING-only branch at any
    depth, inside a def too) never runs and is counted instead. Returns
    reached relpaths."""
    reached: list[str] = []
    src = idx["files"][rel]
    for r in _by_position(records):
        target = r.get("target") or {}
        if target.get("repo"):
            sink.stats["peer_targets"] += 1  # left to crossref
            continue
        if r.get("status") != "resolved":
            sink.stats[f"imports_{r.get('status')}"] += 1
            continue
        imp = _holding_import(ent, r.get("site", {})) or {}
        if imp.get("type_checking"):
            sink.stats["imports_type_checking"] += 1
            continue
        tgt = idx["files"].get(target.get("relpath", ""))
        if not tgt or tgt == src:
            sink.stats["imports_unmapped"] += 1
            continue
        sink.emit("FileImports", src, tgt, {
            "source_file": src, "target": tgt, "import": target.get("module") or "",
            "resolution": r.get("via") or "lsp"})
        reached.append(target["relpath"])
    return reached


def _framework_edges(data: PipelineData, idx: dict[str, Any], sink: _EdgeSink) -> None:
    """The framework layer's 9 edge tables from data.frameworks; nothing without facts.

    LgNodeRuns joins a node to the function it runs (`action`) and the source node of a
    conditional edge to its router (`router`). LgEdges keeps one row per (source, target,
    kind, branch): its edge_id hashes the target with kind and branch. A fact whose method
    (or another end) is not a node of this run writes no row and counts framework_unmapped."""
    facts = data.frameworks or {}
    if not facts:
        return
    frame = _framework_index(data, idx)
    graphs, nodes, methods = frame["graphs"], frame["nodes"], idx["methods"]

    def method(ref: list | None) -> str | None:
        return methods.get(tuple(ref)) if ref else None

    def emit(table: str, src: str | None, dst: str | None, values: dict[str, Any],
             edge_id: str | None = None) -> None:
        if src and dst:
            sink.emit(table, src, dst, values, edge_id)
        else:
            sink.stats["framework_unmapped"] += 1

    for n in facts.get("nodes", []):
        nid = nodes.get((n["graph"], n["name"]))
        gid = graphs.get(n["graph"], (None, ""))[0]
        emit("LgGraphHasNode", gid, nid, {"graph_id": gid, "lg_node_id": nid})
        if n.get("action"):
            mid = method(n["action"])
            emit("LgNodeRuns", nid, mid, {"lg_node_id": nid, "method_id": mid, "role": "action"})
        if n.get("invokes"):
            target = graphs.get(n["invokes"], (None, ""))[0]
            emit("LgNodeInvokesGraph", nid, target, {"lg_node_id": nid, "graph_id": target})
    for e in facts.get("edges", []):
        src, dst = nodes.get((e["graph"], e["source"])), nodes.get((e["graph"], e["target"]))
        router = method(e.get("router"))
        fqmn = _fq_name(data.extracted_entities[e["router"][0]].get("module"),
                        e["router"][1]) if router else ""
        emit("LgEdges", src, dst, {
            "source_node": src, "target_node": dst, "kind": e["kind"], "branch": e["branch"],
            "router": fqmn, "line": e["line"]},
            edge_id=_make_id("edge", "LgEdges", src or "", f"{dst}|{e['kind']}|{e['branch']}"))
        if e.get("router"):
            emit("LgNodeRuns", src, router, {"lg_node_id": src, "method_id": router,
                                             "role": "router"})
    for a in facts.get("state_access", []):
        schema = frame["schemas"].get(a["graph"])
        kid = frame["keys"].get((*schema, a["key"])) if schema else None
        nid = nodes.get((a["graph"], a["node"]))
        emit("LgNodeReadsKey" if a["access"] == "read" else "LgNodeWritesKey", nid, kid,
             {"lg_node_id": nid, "state_key_id": kid, "line": a["line"]})
    for r in facts.get("routes", []):
        if r.get("handler"):
            rid, mid = frame["routes"].get(r["key"]), method(r["handler"])
            emit("RouteHandledBy", rid, mid, {"route_id": rid, "method_id": mid})
    for s in facts.get("task_sites", []):
        if s.get("route"):
            mid, rid = methods.get((s["relpath"], s["caller"])), frame["routes"].get(s["route"])
            emit("MethodEnqueuesTo", mid, rid, {
                "method_id": mid, "route_id": rid, "http_method": s["http_method"],
                "url_path": s["url_path"], "queue": s["queue"], "call_line": s["line"]})
    for res in facts.get("resources", []):
        mid = methods.get((res["relpath"], res["caller"]))
        rid = frame["resources"].get((res["kind"], res["name"]))
        emit("MethodUsesResource", mid, rid, {
            "method_id": mid, "resource_id": rid, "api": res["api"], "call_line": res["line"]})


def derive_edge_rows(data: PipelineData) -> dict[str, Any]:
    """Pure edge derivation from resolutions.json (no Spanner access), spec §6.3.

    MethodCalls, ClassInherits and FileImports rows come only from `resolved`
    records whose target is a node of this repo; FileDependsOn is the set of
    files they reach. External, builtin and dynamic records, constructor class
    targets, peer targets and TYPE_CHECKING-only imports are counted, never
    edged. PossiblyCalls rows come from ambiguous records, U1's override
    candidates and, for unresolved `call` sites, same-named callables — and
    none at all for a site with more than POSSIBLY_CALLS_MAX_CANDIDATES.
    Rows are deduplicated per (table, source, target); the earliest site keeps
    its call_line and site_kind. The framework layer's edges come from
    data.frameworks alone (_framework_edges) and never touch the tables above.
    """
    idx = _node_index(data)
    sink = _EdgeSink()
    _structural_edges(data, idx, sink)
    _framework_edges(data, idx, sink)
    res_files = (data.resolutions or {}).get("files", {})
    for rel in sorted(res_files):
        if rel not in idx["files"]:
            sink.stats["files_not_scanned"] += 1
            continue
        frec, ent = res_files[rel], data.extracted_entities.get(rel, {})
        reached = _call_edges(rel, frec.get("calls", []), idx, sink)
        reached += _inheritance_edges(rel, ent, frec.get("bases", []), idx, sink)
        reached += _import_edges(rel, ent, frec.get("imports", []), idx, sink)
        _depends_on(rel, reached, idx, sink)
    return sink.result()


def phase9_write_edges(data: PipelineData):
    t0 = time.perf_counter()

    if not data.file_id_map:
        _print("[Phase 9] No nodes written, skipping edges")
        data.timings["phase9_write_edges"] = 0.0
        return

    derived = derive_edge_rows(data)
    db = _get_spanner_db()

    from concurrent.futures import ThreadPoolExecutor

    edge_writes = [(table, EDGE_COLUMNS[table], derived["rows"][table])
                   for table in EDGE_COLUMNS]

    def _write_edge(args):
        table, columns, rows = args
        if rows:
            _batch_insert(db, table, columns, rows)
            _print(f"  [Phase 9] Wrote {len(rows)} {table} edges")

    with ThreadPoolExecutor(max_workers=len(edge_writes)) as pool:
        list(pool.map(_write_edge, edge_writes))

    counts = {t: len(derived["rows"][t]) for t in EDGE_COLUMNS if derived["rows"][t]}
    elapsed = time.perf_counter() - t0
    data.timings["phase9_write_edges"] = elapsed
    total_edges = sum(counts.values())
    _print(f"[Phase 9] Wrote {total_edges} edges in {elapsed:.1f}s: {counts}")
    _print(f"  [Phase 9] Resolution stats: {derived['stats']}")


# ===================================================================
# Phase 10: Generate Embeddings
# ===================================================================


def phase10_generate_embeddings(data: PipelineData):
    t0 = time.perf_counter()

    if not data.file_id_map:
        _print("[Phase 10] No nodes to embed, skipping")
        data.timings["phase10_embeddings"] = 0.0
        return

    import vertexai
    from vertexai.language_models import TextEmbeddingModel

    vertexai.init(project=config.GCP_PROJECT, location=config.EMBED_LOCATION)
    model = TextEmbeddingModel.from_pretrained(config.EMBED_MODEL)
    db = _get_spanner_db()

    from concurrent.futures import ThreadPoolExecutor, as_completed
    import threading

    embed_lock = threading.Lock()

    def _embed_and_write(items: list[tuple[str, str]], table: str, id_col: str, label: str) -> int:
        """Embed items in concurrent batches with retry. Reports failed IDs."""
        total_batches = (len(items) + config.EMBED_BATCH_SIZE - 1) // config.EMBED_BATCH_SIZE
        embedded = 0
        all_failed: list[str] = []
        failed_lock_inner = threading.Lock()

        def _do_batch(batch_items: list[tuple[str, str]], batch_idx: int) -> tuple[int, list[str]]:
            texts = [item[1] for item in batch_items]
            for attempt in range(5):
                try:
                    embeddings = model.get_embeddings(texts)
                    rows = [[item_id, emb.values] for (item_id, _), emb in zip(batch_items, embeddings)]
                    with db.batch() as txn:
                        txn.update(table=table, columns=[id_col, "embedding"], values=rows)
                    return len(batch_items), []
                except Exception as e:
                    err_str = str(e)
                    if ("429" in err_str or "Resource exhausted" in err_str) and attempt < 4:
                        _sync_sleep(2 ** attempt * 2 + random.uniform(0, 1))
                        continue
                    _log_error(f"[Phase 10] {label} batch {batch_idx} failed after {attempt+1} attempts: {e}")
                    return 0, [item_id for item_id, _ in batch_items]
            return 0, [item_id for item_id, _ in batch_items]

        with ThreadPoolExecutor(max_workers=config.EMBED_CONCURRENCY) as pool:
            futures = {}
            for i in range(0, len(items), config.EMBED_BATCH_SIZE):
                batch = items[i : i + config.EMBED_BATCH_SIZE]
                futures[pool.submit(_do_batch, batch, i)] = i

            done_count = 0
            for future in as_completed(futures):
                count, failed_ids = future.result()
                with embed_lock:
                    embedded += count
                    if failed_ids:
                        all_failed.extend(failed_ids)
                    done_count += 1
                    if done_count % 100 == 0 or done_count == total_batches:
                        elapsed = time.perf_counter() - t0
                        print(f"\r  [Phase 10] {label}: {done_count}/{total_batches} batches ({embedded} embedded) {_fmt_elapsed(elapsed)}          ", end="", flush=True)

        print()
        if all_failed:
            _log_error(f"[Phase 10] {label}: {len(all_failed)} items failed embedding: {all_failed[:20]}")
            _print(f"  [Phase 10] WARNING: {len(all_failed)} {label} failed embedding — see error_log.txt")
        return embedded

    # -- File embeddings --
    file_items = []
    for fp, summary in data.file_summaries.items():
        fid = data.file_id_map.get(_relpath(data, fp), "")
        if fid and summary:
            file_items.append((fid, _truncate(summary, 2000)))

    updated_files = _embed_and_write(file_items, "Files", "file_id", "files")
    _print(f"  [Phase 10] Embedded {updated_files}/{len(file_items)} files")

    # -- Class embeddings --
    class_items = []
    for rel, ent in data.extracted_entities.items():
        file_summary = data.file_summaries.get(os.path.join(data.target_dir, rel), "")
        for cls in ent.get("classes", []):
            qualname = cls.get("qualname", "")
            cid = data.class_id_map.get(f"{rel}|{qualname}", "")
            if not cid:
                continue
            member_names = [m.get("name", "") for m in cls.get("members", [])]
            text = (f"{qualname} ({cls.get('kind', 'class')}): "
                    f"members={', '.join(member_names)}. {file_summary[:500]}")
            class_items.append((cid, _truncate(text, 2000)))

    updated_classes = _embed_and_write(class_items, "Classes", "class_id", "classes")
    _print(f"  [Phase 10] Embedded {updated_classes}/{len(class_items)} classes")

    # -- Module embeddings --
    module_items = []
    for tname, summary in data.topic_summaries.items():
        mid = data.module_id_map.get(tname, "")
        if mid and summary:
            module_items.append((mid, _truncate(summary, 2000)))

    updated_modules = _embed_and_write(module_items, "Modules", "module_id", "modules")

    _print(f"  [Phase 10] Embedded {updated_modules}/{len(module_items)} modules")

    elapsed = time.perf_counter() - t0
    data.timings["phase10_embeddings"] = elapsed
    total_embedded = updated_files + updated_classes + updated_modules
    _print(f"[Phase 10] Generated {total_embedded} embeddings in {_fmt_elapsed(elapsed)}")


# ===================================================================
# Orchestrator
# ===================================================================


async def run_docs_pipeline(target_dir: str, repo: str = "") -> PipelineData:
    """Run documentation generation pipeline (Phases 1-6)."""
    client = genai.Client(
        vertexai=True,
        project=config.GCP_PROJECT,
        location=config.GCP_REGION,
    )
    data = PipelineData(target_dir=os.path.abspath(target_dir), repo=repo)

    phase1_scan(data)
    phase1b_treesitter_entities(data)
    await phase2_file_summaries(data, client)
    await phase3_dir_summaries(data, client)
    await phase4_topics(data, client)
    await phase5_topic_summaries(data, client)
    phase6_index(data)

    return data


def run_graph_pipeline(data: PipelineData):
    """Run the graph track: Phases 1.6 and 1.7, then Phases 8-10 with checkpointing."""
    phase1c_lsp_resolution(data)
    phase1d_frameworks(data)
    last_phase = _load_graph_checkpoint(data)

    if last_phase not in ("phase8", "phase9", "phase10"):
        phase8_write_nodes(data)
        _save_graph_checkpoint(data, "phase8")
    else:
        _print(f"[Resume] Skipping Phase 8 (already completed)")

    if last_phase not in ("phase9", "phase10"):
        phase9_write_edges(data)
        _save_graph_checkpoint(data, "phase9")
    else:
        _print(f"[Resume] Skipping Phase 9 (already completed)")

    if last_phase != "phase10":
        phase10_generate_embeddings(data)
        _save_graph_checkpoint(data, "phase10")
    else:
        _print(f"[Resume] Skipping Phase 10 (already completed)")
