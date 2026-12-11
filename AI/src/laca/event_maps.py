"""Compact UTC event maps over verified project checkpoints.

Daily, weekly, monthly, and yearly maps are derived navigation views. They keep
references to file anchors and hashes; checkpoint manifests remain the latest
full file-map/integrity baseline.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable


PERIODS = {"day", "week", "month", "year"}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _anchor(path: str) -> str:
    return "file:" + hashlib.sha256(path.replace("\\", "/").strip("/").encode("utf-8")).hexdigest()[:20]


def _event_key(project_id: str, generation: int, kind: str, path: str,
               before: str | None, after: str | None, source: str) -> str:
    return hashlib.sha256(_canonical([project_id, source, generation, kind, path, before, after])).hexdigest()


class EventMapStore:
    """Append observed file changes and query hierarchical time windows."""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            with db:
                db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_key TEXT NOT NULL UNIQUE,
                    project_id TEXT NOT NULL,
                    generation INTEGER NOT NULL,
                    observed_at REAL NOT NULL,
                    kind TEXT NOT NULL,
                    path TEXT NOT NULL,
                    anchor TEXT,
                    before_sha256 TEXT,
                    after_sha256 TEXT,
                    size INTEGER,
                    source TEXT NOT NULL DEFAULT 'checkpoint'
                );
                CREATE INDEX IF NOT EXISTS events_project_time
                    ON events(project_id, observed_at, sequence);
                CREATE INDEX IF NOT EXISTS events_project_generation
                    ON events(project_id, generation, sequence);
                CREATE INDEX IF NOT EXISTS events_project_anchor
                    ON events(project_id, anchor, sequence);
                """)
                columns = {row["name"] for row in db.execute("PRAGMA table_info(events)")}
                if "source" not in columns:
                    db.execute("ALTER TABLE events ADD COLUMN source TEXT NOT NULL DEFAULT 'checkpoint'")

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.db_path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        return db

    def append_checkpoint(self, project_id: str, generation: int,
                          changes: Iterable[dict[str, Any]], observed_at: float | None = None,
                          source: str = "checkpoint"
                          ) -> dict[str, Any]:
        """Append a baseline marker or the file changes observed by a checkpoint.

        Deterministic event keys make a retry of the same generation idempotent.
        """
        stamp = float(observed_at if observed_at is not None else _utc_now().timestamp())
        prepared = list(changes)
        inserted = 0
        with closing(self._connect()) as db:
            with db:
                db.execute("BEGIN IMMEDIATE")
                for item in prepared:
                    kind = str(item["kind"])
                    path = str(item.get("path", ""))
                    before = item.get("before")
                    after = item.get("after")
                    key = _event_key(project_id, generation, kind, path, before, after, source)
                    cursor = db.execute(
                        "INSERT OR IGNORE INTO events(event_key,project_id,generation,observed_at,kind,path,anchor,before_sha256,after_sha256,size,source) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                        (key, project_id, generation, stamp, kind, path, _anchor(path) if path else None,
                         before, after, item.get("size"), source),
                    )
                    inserted += cursor.rowcount
                head = db.execute("SELECT COALESCE(MAX(sequence),0) FROM events WHERE project_id=?", (project_id,)).fetchone()[0]
        return {"inserted": inserted, "event_sequence_head": int(head)}

    @staticmethod
    def _window(period: str, offset: int, now: datetime | None = None) -> tuple[str, datetime, datetime, list[str]]:
        if period not in PERIODS:
            raise ValueError(f"period must be one of: {', '.join(sorted(PERIODS))}")
        if offset < 0:
            raise ValueError("offset must be non-negative")
        current = (now or _utc_now()).astimezone(timezone.utc)
        today = current.date()
        child_ids: list[str] = []
        if period == "day":
            d = today - timedelta(days=offset)
            start = datetime.combine(d, time.min, timezone.utc)
            end = start + timedelta(days=1)
            map_id = f"day:{d.isoformat()}"
            child_ids = []
        elif period == "week":
            monday = today - timedelta(days=today.weekday() + 7 * offset)
            start = datetime.combine(monday, time.min, timezone.utc)
            end = start + timedelta(days=7)
            iso = monday.isocalendar()
            map_id = f"week:{iso.year}-W{iso.week:02d}"
            child_ids = [f"day:{(monday + timedelta(days=i)).isoformat()}" for i in range(7)]
        elif period == "month":
            month_index = today.year * 12 + today.month - 1 - offset
            year, month0 = divmod(month_index, 12)
            month = month0 + 1
            start = datetime(year, month, 1, tzinfo=timezone.utc)
            end = datetime(year + (month == 12), 1 if month == 12 else month + 1, 1, tzinfo=timezone.utc)
            map_id = f"month:{year:04d}-{month:02d}"
            count = (end.date() - start.date()).days
            child_ids = [f"day:{(start.date() + timedelta(days=i)).isoformat()}" for i in range(count)]
        else:
            year = today.year - offset
            start = datetime(year, 1, 1, tzinfo=timezone.utc)
            end = datetime(year + 1, 1, 1, tzinfo=timezone.utc)
            map_id = f"year:{year:04d}"
            child_ids = [f"month:{year:04d}-{month:02d}" for month in range(1, 13)]
        return map_id, start, end, child_ids

    def get_map(self, project_id: str, period: str = "day", offset: int = 0,
                limit: int = 100, page_offset: int = 0,
                now: datetime | None = None) -> dict[str, Any]:
        if not 1 <= limit <= 1000:
            raise ValueError("limit must be between 1 and 1000")
        if page_offset < 0:
            raise ValueError("page_offset must be non-negative")
        map_id, start, end, children = self._window(period, offset, now)
        where = "project_id=? AND observed_at>=? AND observed_at<?"
        params: list[Any] = [project_id, start.timestamp(), end.timestamp()]
        with closing(self._connect()) as db:
            with db:
                total = db.execute(f"SELECT COUNT(*) FROM events WHERE {where}", params).fetchone()[0]
                kinds = {row["kind"]: row["n"] for row in db.execute(
                    f"SELECT kind,COUNT(*) AS n FROM events WHERE {where} GROUP BY kind ORDER BY kind", params
                )}
                rows = db.execute(
                    f"SELECT sequence,event_key,generation,observed_at,kind,path,anchor,before_sha256,after_sha256,size,source "
                    f"FROM events WHERE {where} ORDER BY sequence LIMIT ? OFFSET ?",
                    (*params, limit, page_offset),
                ).fetchall()
        events = []
        for row in rows:
            event = dict(row)
            event["observed_at_utc"] = datetime.fromtimestamp(event.pop("observed_at"), timezone.utc).isoformat()
            events.append(event)
        return {
            "status": "PASS", "map_id": map_id, "period": period,
            "window_start_utc": start.isoformat(), "window_end_utc": end.isoformat(),
            "timezone": "UTC",
            "capture_semantics": "full-checkpoint differences plus metadata-triggered fast-scan differences; same-size/same-mtime edits may be missed until deep scan",
            "child_maps": children, "event_count": int(total),
            "counts_by_kind": kinds, "offset": page_offset, "limit": limit,
            "next_offset": page_offset + len(events) if page_offset + len(events) < total else None,
            "events": events,
        }
