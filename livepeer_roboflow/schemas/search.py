"""Search/memory contract (``livepeer.search_index.v1``).

Search is part of the core product contract. The runtime indexes transcript segments,
visual summaries, events, and meeting summaries so agents can query the session. See the
spec "Search And Memory Contract".
"""

from __future__ import annotations

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field


class SearchDocument(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.search_document.v1"] = "livepeer.search_document.v1"
    doc_id: str
    session_id: str
    kind: str  # transcript | visual | event | summary
    text: str = ""
    media_start_seconds: Optional[float] = None
    media_end_seconds: Optional[float] = None
    source_event_id: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class SearchIndex(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: Literal["livepeer.search_index.v1"] = "livepeer.search_index.v1"
    session_id: str
    index_id: str
    uri: Optional[str] = None
    indexed_event_count: int = 0
    indexed_artifact_count: int = 0
    embedding_model: Optional[str] = None
    documents_uri: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


__all__ = ["SearchDocument", "SearchIndex"]
