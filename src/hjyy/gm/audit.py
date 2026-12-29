"""Bounded in-memory + JSONL audit log for Web GM actions."""
from collections import deque
import json
import os
from pathlib import Path
import time


AUDIT_WARNING = '本地审计文件写入失败，请补记审计。'


class AuditLog:
    def __init__(self, log_dir: Path | None = None, *, max_memory: int = 200):
        self._entries: deque[dict] = deque(maxlen=max_memory)
        self._path: Path | None = None
        if log_dir is not None:
            log_dir = Path(log_dir)
            self._path = log_dir / 'gm_audit.jsonl'

    def record(self, *, action: str, target_guid: int | None, summary: str,
               ok: bool, elapsed_ms: float, revision: int | None = None,
               error: str | None = None, source: str = 'web',
               batch_id: str | None = None, char_id_hex: str | None = None) -> dict:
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
        if batch_id is not None:
            entry['batch_id'] = batch_id
        if char_id_hex is not None:
            entry['char_id_hex'] = char_id_hex
        self._entries.appendleft(entry)
        if self._path is not None:
            try:
                self._append(entry)
            except (OSError, ValueError, TypeError):
                # Keep the original outcome in memory. Never audit an export failure again.
                entry['audit_warning'] = AUDIT_WARNING
        return entry

    def _append(self, entry):
        self._path.parent.mkdir(parents=True, exist_ok=True)
        line = (json.dumps(entry, ensure_ascii=False, allow_nan=False) + '\n').encode('utf8')
        fd = os.open(self._path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            if os.write(fd, line) != len(line):
                raise OSError('Short audit write')
        finally:
            os.close(fd)

    def recent(self, limit: int = 100) -> list[dict]:
        cap = max(1, min(int(limit), len(self._entries) or 1))
        return list(self._entries)[:cap]

    @property
    def path(self) -> Path | None:
        return self._path
