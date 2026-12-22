"""Read-only, in-memory index of visible Codex messages. Never index tool arguments or reasoning."""
from __future__ import annotations

import json
import re
import threading
from collections import OrderedDict, deque
from pathlib import Path
from uuid import UUID

from .config import Settings

MAX_LINE = 8 * 1024 * 1024
CACHE_BYTES = 48 * 1024 * 1024
QUOTA_ERROR = re.compile(r"usage[_ ]limit[_ ](?:reached|exceeded)|hit your usage limit|insufficient_quota|"
                   r"quota (?:has been )?exceeded|exceeded your current quota|out of credits", re.I)


VISIBLE = re.compile(rb'"type"\s*:\s*"(?:session_meta|message|function_call|custom_tool_call|'
                     rb'function_call_output|custom_tool_call_output|task_started|task_complete|turn_aborted|error)"')


def records(path: Path):
    with path.open("rb") as stream:
        while line := stream.readline(MAX_LINE):
            if not line.endswith(b"\n") and len(line) == MAX_LINE:
                while line and not line.endswith(b"\n"):
                    line = stream.readline(MAX_LINE)
                continue
            # Skip irrelevant records using the fixed Codex envelope before decoding their payloads.
            if not VISIBLE.search(line, 0, 512) and b'"payload"' in line[:512] and b'"type"' in line[:512]:
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(row, dict) and isinstance(row.get("payload"), dict):
                yield row


def message(payload: dict) -> str:
    pieces = []
    if not isinstance(payload.get("content"), list):
        return ""
    for block in payload["content"]:
        if not isinstance(block, dict) or block.get("type") not in ("input_text", "output_text"):
            continue
        text = block.get("text")
        if not isinstance(text, str) or text.startswith(("# AGENTS.md instructions", "<environment_context>",
                                                        '<context from="AgentWebUI">', "<permissions instructions>")):
            continue
        pieces.append(text)
    return "\n".join(pieces).strip()


def inspect_session(path: Path) -> tuple[str, list, list]:
    messages, log = [], deque(maxlen=200)
    for row in records(path):
        kind, data = row.get("type"), row["payload"]
        event, stamp = data.get("type"), str(row.get("timestamp", ""))[:32]
        if kind == "response_item" and event == "message" and data.get("role") in ("user", "assistant"):
            if text := message(data):
                messages.append({"role": data["role"], "text": text, "time": stamp})
        elif kind == "response_item" and event in ("function_call", "custom_tool_call"):
            log.append([stamp, "→ " + str(data.get("name", "tool"))[:100]])
        elif kind == "response_item" and event in ("function_call_output", "custom_tool_call_output"):
            log.append([stamp, "← tool result"])
        elif kind == "event_msg" and event in ("task_started", "task_complete", "turn_aborted", "error"):
            log.append([stamp, event])
    return "\n".join(m["text"] for m in messages).casefold(), messages, list(log)


class History:
    def __init__(self, home: Path, settings: Settings):
        self.home, self.settings = home.resolve(), settings
        self.lock = threading.Lock()
        self.cache = OrderedDict()
        self.size = 0

    def entries(self, wanted=""):
        root = self.home / "sessions"
        if root.is_symlink() or not root.is_dir():
            return
        titles = {}
        index = self.home / "session_index.jsonl"
        if index.is_file() and not index.is_symlink():
            with index.open("rb") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                        titles[str(row["id"])] = str(row["thread_name"])[:160]
                    except (KeyError, ValueError, TypeError):
                        continue
        for path in root.rglob("rollout-*.jsonl"):
            if wanted and not path.stem.endswith(wanted):
                continue
            try:
                if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(root):
                    continue
                head = next(records(path), {})
                if head.get("type") != "session_meta":
                    continue
                data = head["payload"]
                sid, cwd = str(UUID(str(data["id"]))), Path(str(data["cwd"]))
                if not cwd.is_absolute() or not path.stem.endswith("-" + sid) or (wanted and sid != wanted):
                    continue
                if not self.settings.allowed(str(cwd)):
                    continue
                if self.settings.lock_folder and cwd.resolve() != Path(self.settings.agent("codex").cwd).resolve():
                    continue
                stat = path.stat()
                yield path, (stat.st_mtime_ns, stat.st_size), dict(
                    id=sid, cwd=str(cwd), available=cwd.is_dir(), updated=stat.st_mtime,
                    title=titles.get(sid) or sid)
            except (KeyError, ValueError, RuntimeError, OSError):
                continue

    def read(self, path, stamp):
        old = self.cache.pop(path, None)
        if old:
            if old[0] == stamp:
                self.cache[path] = old
                return old[1]
            self.size -= old[2]
        data = inspect_session(path)
        size = len(data[0]) * 8 + len(data[1]) * 512 + len(data[2]) * 256
        if size <= CACHE_BYTES:
            while self.size + size > CACHE_BYTES:
                self.size -= self.cache.popitem(last=False)[1][2]
            self.cache[path] = (stamp, data, size)
            self.size += size
        return data

    def search(self, query):
        needle = query.strip().casefold()
        with self.lock:
            rows = []
            for path, stamp, item in self.entries():
                if needle and not any(needle in item[k].casefold() for k in ("title", "id", "cwd")):
                    try:
                        text = self.read(path, stamp)[0]
                        offset = text.find(needle)
                        if offset < 0:
                            continue
                        item["snippet"] = text[max(0, offset - 45):offset + len(needle) + 60]
                    except OSError:
                        continue
                rows.append(item)
            return sorted(rows, key=lambda x: -x["updated"])

    def detail(self, sid):
        with self.lock:
            for path, stamp, item in self.entries(sid):
                try:
                    _, messages, log = self.read(path, stamp)
                except OSError:
                    return None
                return dict(item, messages=[{**m, "text": m["text"][:6000]} for m in messages[-40:]],
                            count=len(messages), log=log)
