"""Bounded in-memory + JSONL audit log for Web GM actions."""
from collections import deque
import json
import os
from pathlib import Path
import time


class AuditLog:
    def __init__(self, log_dir: Path | None = None, *, max_memory: int = 200):
        self._entries: deque[dict] = deque(maxlen=max_memory)
        self._path: Path | None = None
        if log_dir is not None:
            log_dir = Path(log_dir)
            log_dir.mkdir(parents=True, exist_ok=True)
            self._path = log_dir / 'gm_audit.jsonl'

    def record(self, *, action: str, target_guid: int | None, summary: str,
               ok: bool, elapsed_ms: float, revision: int | None = None,
               error: str | None = None, source: str = 'web') -> dict:
        entry = {
            'ts': int(time.time() * 1000),
            'source': source,
            'action': str(action)[:48],
            'target_guid': target_guid if type(target_guid) is int else None,
            'summary': str(summary)[:160],
            'ok': bool(ok),
            'revision': revision if type(revision) is int else None,
            'error': str(error)[:160] if error else None,
            'elapsed_ms': round(float(elapsed_ms), 2),
        }
        self._entries.appendleft(entry)
        if self._path is not None:
            line = (json.dumps(entry, ensure_ascii=False, allow_nan=False) + '\n').encode('utf8')
            fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        return entry

    def recent(self, limit: int = 100) -> list[dict]:
        cap = max(1, min(int(limit), len(self._entries) or 1))
        return list(self._entries)[:cap]

    @property
    def path(self) -> Path | None:
        return self._path
