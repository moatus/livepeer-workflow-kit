"""Durable event log writer (``events.jsonl``).

The session runtime owns ``events.jsonl`` (one ``livepeer.event.v1`` per line). Events are
validated/normalized through :class:`livepeer_roboflow.schemas.Event` before being written
and are deduplicated on their ``dedupe_key`` (duplicates are ignored). See the spec
"Durable Event Contract" and "Runtime-Owned Persistence".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from ..schemas import Event


class EventLog:
    """Append-only, deduplicating writer for ``events.jsonl``."""

    def __init__(self, path: Any) -> None:
        self.path = Path(path)
        self._events: List[Dict[str, Any]] = []
        self._seen_dedupe_keys: set[str] = set()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def append(self, event: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Validate, dedupe, and append ``event``.

        Returns the normalized event dict that was written, or ``None`` if the event was a
        duplicate (same ``dedupe_key`` as a previously appended event) and ignored.
        """

        model = Event.model_validate(event)
        normalized = model.model_dump(mode="json")

        dedupe_key = normalized.get("dedupe_key")
        if dedupe_key:
            if dedupe_key in self._seen_dedupe_keys:
                return None
            self._seen_dedupe_keys.add(dedupe_key)

        self._events.append(normalized)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(normalized, sort_keys=False))
            handle.write("\n")
        return normalized

    def extend(self, events: Any) -> int:
        """Append many events; return the number actually written (non-duplicates)."""

        written = 0
        for event in events or []:
            if self.append(event) is not None:
                written += 1
        return written

    @property
    def count(self) -> int:
        return len(self._events)

    def all(self) -> List[Dict[str, Any]]:
        """Return a copy of every event written so far (in order)."""

        return list(self._events)

    def __len__(self) -> int:  # pragma: no cover - trivial
        return len(self._events)


__all__ = ["EventLog"]
