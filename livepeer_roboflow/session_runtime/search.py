"""Search index writer -> ``search-index/`` (``livepeer.search_index.v1``).

Search is part of the core product contract (see the spec "Search And Memory Contract").
:class:`SearchIndexWriter` collects :class:`livepeer_roboflow.schemas.SearchDocument`
records (transcript segments, visual context, summaries) and writes:

- ``search-index/index.json``      the :class:`SearchIndex` manifest
- ``search-index/documents.jsonl`` one ``SearchDocument`` per line
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import ids
from ..schemas import SearchDocument, SearchIndex


class SearchIndexWriter:
    """Accumulates search documents and writes the ``search-index/`` directory."""

    def __init__(
        self,
        session_id: str,
        search_dir: Any,
        *,
        embedding_model: Optional[str] = None,
        index_id: Optional[str] = None,
    ) -> None:
        self.session_id = session_id
        self.search_dir = Path(search_dir)
        self.index_id = index_id or ids.index_id()
        self.embedding_model = embedding_model
        self._documents: List[Dict[str, Any]] = []
        self._event_count = 0
        self._artifact_count = 0

    def add_document(self, document: Any) -> Dict[str, Any]:
        """Validate/normalize a ``SearchDocument``-like dict and stage it."""

        if isinstance(document, SearchDocument):
            model = document
        else:
            payload = dict(document)
            payload["session_id"] = self.session_id
            payload.setdefault("doc_id", ids.document_id())
            payload.setdefault("kind", "event")
            model = SearchDocument.model_validate(payload)

        normalized = model.model_dump(mode="json")
        self._documents.append(normalized)
        if normalized.get("source_event_id"):
            self._event_count += 1
        return normalized

    def add_documents(self, documents: Any) -> int:
        """Stage many documents; return the count added."""

        added = 0
        for document in documents or []:
            self.add_document(document)
            added += 1
        return added

    @property
    def count(self) -> int:
        return len(self._documents)

    def documents(self) -> List[Dict[str, Any]]:
        return list(self._documents)

    def build_index(self) -> SearchIndex:
        """Return the :class:`SearchIndex` manifest for the staged documents."""

        return SearchIndex(
            session_id=self.session_id,
            index_id=self.index_id,
            uri=f"memory://{self.session_id}/search/default",
            documents_uri=f"memory://{self.session_id}/search/default/documents.jsonl",
            indexed_event_count=self._event_count or len(self._documents),
            indexed_artifact_count=self._artifact_count,
            embedding_model=self.embedding_model,
            metadata={"document_count": len(self._documents)},
        )

    def write(self) -> Path:
        """Write ``index.json`` + ``documents.jsonl``; return the ``search-index/`` dir."""

        self.search_dir.mkdir(parents=True, exist_ok=True)

        documents_path = self.search_dir / "documents.jsonl"
        with documents_path.open("w", encoding="utf-8") as handle:
            for document in self._documents:
                handle.write(json.dumps(document, sort_keys=False))
                handle.write("\n")

        index = self.build_index()
        index_path = self.search_dir / "index.json"
        index_path.write_text(
            json.dumps(index.model_dump(mode="json"), indent=2) + "\n",
            encoding="utf-8",
        )
        return self.search_dir


__all__ = ["SearchIndexWriter"]
