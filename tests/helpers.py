"""Shared helpers for the test suite (stdlib only).

All fixtures are synthetic. Tests never read ~/.claude or write ~/.claude-tree:
SandboxTestCase points both at a temporary directory.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from typing import Iterable, List, Optional
from unittest import mock

from claude_tree import segment, store, transcript

FIXTURES = Path(__file__).resolve().parent / "fixtures"
ANSI_RE = re.compile(r"\033\[[0-9;?]*[A-Za-z]")


def fixture(name: str) -> Path:
    return FIXTURES / name


def strip_ansi(s: str) -> str:
    return ANSI_RE.sub("", s)


def write_jsonl(path: Path, records: Iterable[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return path


def user(uuid: str, parent: Optional[str], text, ts: str, **extra) -> dict:
    rec = {"type": "user", "uuid": uuid, "parentUuid": parent, "timestamp": ts,
           "cwd": "/work/demo", "message": {"role": "user", "content": text}}
    rec.update(extra)
    return rec


def assistant(uuid: str, parent: Optional[str], blocks: List[dict], ts: str) -> dict:
    return {"type": "assistant", "uuid": uuid, "parentUuid": parent, "timestamp": ts,
            "cwd": "/work/demo", "message": {"role": "assistant", "content": blocks}}


def text(s: str) -> dict:
    return {"type": "text", "text": s}


def tool(name: str, **inp) -> dict:
    return {"type": "tool_use", "id": "t", "name": name, "input": inp}


def chain(blocks: List[dict], parent: str, prefix: str, ts: str) -> List[dict]:
    """One assistant record per block, each a child of the previous one."""
    out = []
    for i, b in enumerate(blocks):
        uid = f"{prefix}{i}"
        out.append(assistant(uid, parent, [b], ts))
        parent = uid
    return out


def haiku_reply(nodes: List[dict], title: str = "Session") -> dict:
    return {"session_title": title, "nodes": nodes}


def node(depth: int, start: int, title: str, status: str = "done", summary: str = "") -> dict:
    return {"depth": depth, "start_turn": start, "title": title, "summary": summary, "status": status}


class SandboxTestCase(unittest.TestCase):
    """Redirects PROJECTS_DIR and the cache directory to a temp dir, pins TZ to UTC
    and makes sure Haiku is never called for real."""

    def setUp(self):
        super().setUp()
        self.tmp = Path(tempfile.mkdtemp(prefix="claude-tree-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.projects = self.tmp / "projects"
        self.projects.mkdir()
        self.home = self.tmp / "claude-tree-home"
        self._patch(transcript, "PROJECTS_DIR", self.projects)
        self._patch(store, "HOME", self.home)
        self.call_haiku = self._patch(segment, "call_haiku", mock.Mock(
            side_effect=AssertionError("unexpected Haiku call")))
        self._set_tz("UTC")

    def _patch(self, target, attr, value):
        p = mock.patch.object(target, attr, value)
        self.addCleanup(p.stop)
        return p.start()

    def _set_tz(self, tz: str):
        if not hasattr(time, "tzset"):
            self.skipTest("time.tzset is unavailable")
        old = os.environ.get("TZ")
        os.environ["TZ"] = tz
        time.tzset()

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.addCleanup(restore)

    def install(self, name: str, cwd: str = "/work/demo", sid: Optional[str] = None) -> Path:
        """Copy a fixture into the sandboxed projects dir as <sid>.jsonl."""
        d = transcript.project_dir_for(cwd)
        d.mkdir(parents=True, exist_ok=True)
        dest = d / f"{sid or Path(name).stem}.jsonl"
        shutil.copyfile(fixture(name), dest)
        return dest
