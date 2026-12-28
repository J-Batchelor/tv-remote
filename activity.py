"""A record of what the remote did: who asked, which TV, what, and whether it
worked. Kept in memory and written out once a minute, to spare the SD card."""
import json
import time
from collections import deque
from pathlib import Path

KEEP = 1000
SAME_PRESS = 10  # seconds: held or repeated buttons become one line


class ActivityLog:
    def __init__(self, path: Path):
        self.path = path
        self.changed = False
        self.entries: deque = deque(maxlen=KEEP)
        try:
            self.entries.extend(json.loads(path.read_text())[-KEEP:])
        except (OSError, ValueError, TypeError):
            pass

    def add(self, who: str, tv: str, what: str, error: str | None = None):
        now = time.time()
        key = {"who": who, "tv": tv, "what": what[:200],
               "error": error[:200] if error else None}
        last = self.entries[-1] if self.entries else None
        if last and now - last["last"] < SAME_PRESS and \
                all(last.get(k) == v for k, v in key.items()):
            last["last"], last["times"] = now, last["times"] + 1
        else:
            self.entries.append({"at": now, "last": now, "times": 1, **key})
        self.changed = True

    def recent(self, limit: int = 100, tv: str | None = None,
               hours: float | None = None) -> list:
        """Newest first."""
        since = time.time() - hours * 3600 if hours else 0
        found = [e for e in reversed(self.entries)
                 if e["last"] >= since and (not tv or e["tv"] == tv)]
        return found[:limit]

    def save(self) -> None:
        if not self.changed:
            return
        self.changed = False
        draft = self.path.with_suffix(".tmp")
        draft.write_text(json.dumps(list(self.entries)))
        draft.replace(self.path)
