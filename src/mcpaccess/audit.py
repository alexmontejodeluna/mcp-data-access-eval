"""An append-only log of every tool call: who asked for what, and whether it was served.

Each line carries an HMAC of its content and of the previous line's HMAC, so editing, removing or reordering a line
breaks the chain. The log keeps the query and the number of rows returned, never the rows. Cutting lines off the end
cannot be seen from the file alone: compare the last sequence number with one kept elsewhere.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
from pathlib import Path


def _mac(key: bytes, previous: str, body: dict) -> str:
    text = previous + json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hmac.new(key, text.encode(), hashlib.sha256).hexdigest()


class AuditLog:
    def __init__(self, path: Path | None, key: bytes):
        self.path, self.key = path, key
        self._lock = threading.Lock()
        self.seq, self.last = 0, ""
        self.entries: list[dict] = []
        if path is not None and path.exists():
            ok, self.seq, self.last = verify(path, key)
            if not ok:
                raise ValueError(f"{path}: the audit log was altered after line {self.seq}")

    def write(self, **body) -> None:
        with self._lock:
            body = {"seq": self.seq + 1, "time": round(time.time(), 3), **body}
            mac = _mac(self.key, self.last, body)
            if self.path is not None:
                with open(self.path, "a", encoding="utf-8") as f:
                    f.write(json.dumps({**body, "mac": mac}, ensure_ascii=False) + "\n")
            else:
                self.entries.append({**body, "mac": mac})
            self.seq, self.last = body["seq"], mac


def verify(path: Path, key: bytes) -> tuple[bool, int, str]:
    """(intact, number of good lines, last good HMAC)."""
    last, seq = "", 0
    with open(path, encoding="utf-8") as f:
        for line in f:
            try:
                body = json.loads(line)
                mac = body.pop("mac")
            except (json.JSONDecodeError, KeyError, AttributeError):
                return False, seq, last
            if body.get("seq") != seq + 1 or not hmac.compare_digest(mac, _mac(key, last, body)):
                return False, seq, last
            seq, last = seq + 1, mac
    return True, seq, last
