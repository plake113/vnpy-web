"""行情增量入库服务层（1 分钟全历史走 Parquet，不在这里）。"""

from __future__ import annotations

from app.services.history.ingest import HistoryIngestService, IngestResult, SyncReport

__all__ = ["HistoryIngestService", "IngestResult", "SyncReport"]
