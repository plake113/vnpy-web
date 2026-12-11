"""历史行情服务层。"""

from __future__ import annotations

from app.services.history.ingest import HistoryIngestService, IngestResult, SyncReport

__all__ = ["HistoryIngestService", "IngestResult", "SyncReport"]
