from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Protocol, Sequence

VERSION = "1.0.0-dev"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text or "")
    text = text.replace("\x00", " ")
    return re.sub(r"\s+", " ", text).strip()


def normalized_key(text: str) -> str:
    return normalize_text(text).casefold()


def hash_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(slots=True)
class EvidenceRecord:
    record_id: str
    content: str
    source_id: str
    record_type: str = "document"
    language: str = "und"
    source_uri_or_path: str = ""
    source_hash: str = ""
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    valid_from: str | None = None
    valid_until: str | None = None
    status: str = "active"
    provenance: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class EvidenceQuery:
    text: str
    query_id: str = ""
    language: str = "und"
    requested_types: list[str] = field(default_factory=list)
    filters: dict[str, Any] = field(default_factory=dict)
    maximum_results: int = 10
    minimum_score: float = 0.0
    allow_vector: bool = True
    allow_graph: bool = True


@dataclass(slots=True)
class EvidenceResult:
    result_id: str
    record_id: str
    source_id: str
    content: str
    exact_score: float = 0.0
    lexical_score: float = 0.0
    vector_score: float = 0.0
    relation_score: float = 0.0
    freshness_score: float = 1.0
    contradiction_penalty: float = 0.0
    duplicate_penalty: float = 0.0
    final_score: float = 0.0
    eligible: bool = True
    rejection_reason: str = ""
    provenance: dict[str, Any] = field(default_factory=dict)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class EvidenceResponse:
    query: EvidenceQuery
    results: list[EvidenceResult]
    status: str
    abstention_reason: str = ""
    health: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)


class EmbeddingBackend(Protocol):
    @property
    def model_id(self) -> str: ...

    @property
    def model_hash(self) -> str: ...

    @property
    def dimension(self) -> int: ...

    def encode_documents(self, texts: Sequence[str]) -> list[list[float]]: ...

    def encode_queries(self, texts: Sequence[str]) -> list[list[float]]: ...

    def health_check(self) -> dict[str, Any]: ...


class DeterministicTestEmbeddingBackend:
    """Deterministic vector plumbing backend. It is not a semantic model."""

    def __init__(self, dimension: int = 64):
        if dimension <= 0:
            raise ValueError("dimension must be positive")
        self._dimension = dimension

    @property
    def model_id(self) -> str:
        return "laca-deterministic-test-backend"

    @property
    def model_hash(self) -> str:
        return hash_text(f"{self.model_id}:{self._dimension}")

    @property
    def dimension(self) -> int:
        return self._dimension

    def _encode(self, text: str) -> list[float]:
        vector = [0.0] * self._dimension
        for token in re.findall(r"\w+", normalized_key(text), flags=re.UNICODE):
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=16).digest()
            index = int.from_bytes(digest[:4], "little") % self._dimension
            sign = 1.0 if digest[4] % 2 == 0 else -1.0
            vector[index] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector] if norm else vector

    def encode_documents(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._encode(text) for text in texts]

    def encode_queries(self, texts: Sequence[str]) -> list[list[float]]:
        return [self._encode(text) for text in texts]

    def health_check(self) -> dict[str, Any]:
        return {
            "status": "HEALTHY",
            "model_id": self.model_id,
            "model_hash": self.model_hash,
            "dimension": self.dimension,
            "semantic_quality_validated": False,
            "warning": "DETERMINISTIC_TEST_BACKEND_NOT_A_SEMANTIC_MODEL",
        }


class EvidenceStore:
    SCHEMA_VERSION = "1"

    def __init__(self, path: str | Path):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path)
        self.conn.row_factory = sqlite3.Row
        self.fts_enabled = False
        self._init_schema()

    def _init_schema(self) -> None:
        self.conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS evidence_records (
                record_id TEXT PRIMARY KEY,
                record_type TEXT NOT NULL,
                content TEXT NOT NULL,
                normalized_content TEXT NOT NULL,
                language TEXT NOT NULL,
                source_id TEXT NOT NULL,
                source_uri_or_path TEXT NOT NULL,
                source_hash TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                valid_from TEXT,
                valid_until TEXT,
                status TEXT NOT NULL,
                provenance_json TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                tombstone INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS evidence_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_evidence_source
                ON evidence_records(source_id);
            CREATE INDEX IF NOT EXISTS idx_evidence_status
                ON evidence_records(status, tombstone);
            """
        )
        try:
            self.conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS evidence_fts
                USING fts5(record_id UNINDEXED, content, normalized_content)
                """
            )
            self.fts_enabled = True
        except sqlite3.OperationalError:
            self.fts_enabled = False
        self.set_meta("schema_version", self.SCHEMA_VERSION)
        self.conn.commit()

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            """
            INSERT INTO evidence_meta(key, value) VALUES(?, ?)
            ON CONFLICT(key) DO UPDATE SET value=excluded.value
            """,
            (key, value),
        )

    def get_meta(self, key: str, default: str = "") -> str:
        row = self.conn.execute(
            "SELECT value FROM evidence_meta WHERE key=?", (key,)
        ).fetchone()
        return row["value"] if row else default

    def add_records(self, records: Iterable[EvidenceRecord]) -> int:
        count = 0
        for record in records:
            content = normalize_text(record.content)
            source_hash = record.source_hash or hash_text(content)
            self.conn.execute(
                """
                INSERT INTO evidence_records(
                    record_id, record_type, content, normalized_content,
                    language, source_id, source_uri_or_path, source_hash,
                    created_at, updated_at, valid_from, valid_until, status,
                    provenance_json, metadata_json, tombstone
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,0)
                ON CONFLICT(record_id) DO UPDATE SET
                    record_type=excluded.record_type,
                    content=excluded.content,
                    normalized_content=excluded.normalized_content,
                    language=excluded.language,
                    source_id=excluded.source_id,
                    source_uri_or_path=excluded.source_uri_or_path,
                    source_hash=excluded.source_hash,
                    updated_at=excluded.updated_at,
                    valid_from=excluded.valid_from,
                    valid_until=excluded.valid_until,
                    status=excluded.status,
                    provenance_json=excluded.provenance_json,
                    metadata_json=excluded.metadata_json,
                    tombstone=0
                """,
                (
                    record.record_id,
                    record.record_type,
                    content,
                    normalized_key(content),
                    record.language,
                    record.source_id,
                    record.source_uri_or_path,
                    source_hash,
                    record.created_at,
                    record.updated_at,
                    record.valid_from,
                    record.valid_until,
                    record.status,
                    json.dumps(record.provenance, ensure_ascii=False, sort_keys=True),
                    json.dumps(record.metadata, ensure_ascii=False, sort_keys=True),
                ),
            )
            if self.fts_enabled:
                self.conn.execute(
                    "DELETE FROM evidence_fts WHERE record_id=?", (record.record_id,)
                )
                self.conn.execute(
                    """
                    INSERT INTO evidence_fts(record_id, content, normalized_content)
                    VALUES(?,?,?)
                    """,
                    (record.record_id, content, normalized_key(content)),
                )
            count += 1
        self.conn.commit()
        return count

    def tombstone(self, record_id: str) -> bool:
        cursor = self.conn.execute(
            """
            UPDATE evidence_records
            SET tombstone=1, status='deleted'
            WHERE record_id=?
            """,
            (record_id,),
        )
        if self.fts_enabled:
            self.conn.execute(
                "DELETE FROM evidence_fts WHERE record_id=?", (record_id,)
            )
        self.conn.commit()
        return cursor.rowcount > 0

    def get_record(self, record_id: str) -> EvidenceRecord | None:
        row = self.conn.execute(
            """
            SELECT * FROM evidence_records
            WHERE record_id=? AND tombstone=0
            """,
            (record_id,),
        ).fetchone()
        return self._row_to_record(row) if row else None

    def exact_phrase(self, phrase: str, limit: int = 20) -> list[EvidenceRecord]:
        key = f"%{normalized_key(phrase)}%"
        rows = self.conn.execute(
            """
            SELECT * FROM evidence_records
            WHERE tombstone=0 AND normalized_content LIKE ?
            LIMIT ?
            """,
            (key, limit),
        ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def search_fts(
        self, query: str, limit: int = 20
    ) -> list[tuple[EvidenceRecord, float]]:
        if not query.strip():
            return []
        if self.fts_enabled:
            try:
                rows = self.conn.execute(
                    """
                    SELECT r.*, bm25(evidence_fts) AS rank
                    FROM evidence_fts
                    JOIN evidence_records r
                      ON r.record_id=evidence_fts.record_id
                    WHERE evidence_fts MATCH ? AND r.tombstone=0
                    ORDER BY rank ASC
                    LIMIT ?
                    """,
                    (query, limit),
                ).fetchall()
                return [
                    (
                        self._row_to_record(row),
                        1.0 / (1.0 + abs(float(row["rank"]))),
                    )
                    for row in rows
                ]
            except sqlite3.OperationalError:
                pass
        tokens = [token for token in normalized_key(query).split() if token]
        if not tokens:
            return []
        where = " AND ".join(["normalized_content LIKE ?" for _ in tokens])
        parameters = [f"%{token}%" for token in tokens] + [limit]
        rows = self.conn.execute(
            f"""
            SELECT * FROM evidence_records
            WHERE tombstone=0 AND {where}
            LIMIT ?
            """,
            parameters,
        ).fetchall()
        return [(self._row_to_record(row), 1.0) for row in rows]

    def list_active(self, limit: int = 100_000) -> list[EvidenceRecord]:
        rows = self.conn.execute(
            """
            SELECT * FROM evidence_records
            WHERE tombstone=0
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [self._row_to_record(row) for row in rows]

    def count(self) -> int:
        row = self.conn.execute(
            """
            SELECT COUNT(*) AS count
            FROM evidence_records
            WHERE tombstone=0
            """
        ).fetchone()
        return int(row["count"])

    def verify(self) -> dict[str, Any]:
        integrity = self.conn.execute("PRAGMA integrity_check").fetchone()[0]
        return {
            "status": "HEALTHY" if integrity == "ok" else "CORRUPT_INDEX",
            "integrity": integrity,
            "record_count": self.count(),
            "fts_enabled": self.fts_enabled,
            "schema_version": self.get_meta("schema_version"),
        }

    def close(self) -> None:
        self.conn.close()

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> EvidenceRecord:
        return EvidenceRecord(
            record_id=row["record_id"],
            record_type=row["record_type"],
            content=row["content"],
            language=row["language"],
            source_id=row["source_id"],
            source_uri_or_path=row["source_uri_or_path"],
            source_hash=row["source_hash"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            valid_from=row["valid_from"],
            valid_until=row["valid_until"],
            status=row["status"],
            provenance=json.loads(row["provenance_json"]),
            metadata=json.loads(row["metadata_json"]),
        )


def cosine(left: list[float], right: list[float]) -> float:
    if len(left) != len(right):
        raise ValueError("vector dimensions differ")
    left_norm = math.sqrt(sum(value * value for value in left))
    right_norm = math.sqrt(sum(value * value for value in right))
    if left_norm == 0.0 or right_norm == 0.0:
        return 0.0
    return sum(a * b for a, b in zip(left, right)) / (left_norm * right_norm)


class LocalVectorIndex:
    def __init__(self, backend: EmbeddingBackend):
        self.backend = backend
        self.entries: dict[str, tuple[EvidenceRecord, list[float]]] = {}

    def rebuild(self, records: Iterable[EvidenceRecord]) -> None:
        records = list(records)
        vectors = self.backend.encode_documents([record.content for record in records])
        self.entries = {
            record.record_id: (record, vector)
            for record, vector in zip(records, vectors)
        }

    def search(
        self, query: str, limit: int = 20
    ) -> list[tuple[EvidenceRecord, float]]:
        query_vector = self.backend.encode_queries([query])[0]
        scored = [
            (record, cosine(query_vector, vector))
            for record, vector in self.entries.values()
        ]
        scored.sort(key=lambda item: item[1], reverse=True)
        return scored[:limit]


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def freshness(record: EvidenceRecord) -> tuple[str, float]:
    now = datetime.now(timezone.utc)
    if record.status in {"deleted", "expired", "superseded", "archived", "rejected"}:
        return record.status.upper(), 0.0
    valid_from = _parse_time(record.valid_from)
    valid_until = _parse_time(record.valid_until)
    if valid_from and now < valid_from:
        return "NOT_YET_VALID", 0.0
    if valid_until and now > valid_until:
        return "EXPIRED", 0.0
    return "FRESH", 1.0


def eligibility(
    record: EvidenceRecord, filters: dict[str, Any] | None = None
) -> tuple[bool, str]:
    filters = filters or {}
    state, _ = freshness(record)
    if state != "FRESH":
        return False, state
    if not record.source_id:
        return False, "PROVENANCE_INSUFFICIENT"
    for key, expected in filters.items():
        actual = (
            getattr(record, key)
            if hasattr(record, key)
            else record.metadata.get(key)
        )
        if actual != expected:
            return False, f"FILTER_MISMATCH:{key}"
    return True, ""


NEGATIONS = {
    "not", "no", "never", "without",
    "не", "ні", "без",
    "ոչ", "առանց",
    "non", "haud", "sine",
}


@dataclass(slots=True)
class Contradiction:
    left_id: str
    right_id: str
    kind: str
    status: str = "UNRESOLVED"


def _numbers(text: str) -> list[str]:
    return re.findall(r"(?<!\w)-?\d+(?:\.\d+)?", text)


def detect_contradiction(
    left: EvidenceRecord, right: EvidenceRecord
) -> Contradiction | None:
    left_text = normalized_key(left.content)
    right_text = normalized_key(right.content)
    left_tokens = set(left_text.split())
    right_tokens = set(right_text.split())
    overlap = len(left_tokens & right_tokens) / max(
        1, len(left_tokens | right_tokens)
    )
    left_negation = bool(left_tokens & NEGATIONS)
    right_negation = bool(right_tokens & NEGATIONS)
    if overlap >= 0.5 and left_negation != right_negation:
        return Contradiction(left.record_id, right.record_id, "DIRECT_VALUE")
    left_numbers = _numbers(left_text)
    right_numbers = _numbers(right_text)
    if overlap >= 0.35 and left_numbers and right_numbers:
        if left_numbers != right_numbers:
            return Contradiction(left.record_id, right.record_id, "NUMERIC")
    return None


def find_contradictions(
    records: list[EvidenceRecord],
) -> list[Contradiction]:
    contradictions: list[Contradiction] = []
    for index, left in enumerate(records):
        for right in records[index + 1 :]:
            item = detect_contradiction(left, right)
            if item:
                contradictions.append(item)
    return contradictions


def authority_key(result: EvidenceResult) -> str:
    payload = "|".join(
        [
            result.record_id,
            result.source_id,
            normalized_key(result.content),
            str(result.provenance.get("proof_id", "")),
        ]
    )
    return hash_text(payload)


def reciprocal_rank_fusion(
    ranked_lists: list[list[EvidenceResult]], k: int = 60
) -> list[EvidenceResult]:
    scores: dict[str, float] = {}
    best: dict[str, EvidenceResult] = {}
    for ranked_list in ranked_lists:
        seen_in_channel: set[str] = set()
        for rank, item in enumerate(ranked_list, start=1):
            if not item.eligible:
                continue
            key = authority_key(item)
            if key in seen_in_channel:
                continue
            seen_in_channel.add(key)
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
            if key not in best or item.final_score > best[key].final_score:
                best[key] = item
    output: list[EvidenceResult] = []
    for key, score in scores.items():
        item = best[key]
        item.final_score = score
        output.append(item)
    output.sort(key=lambda item: item.final_score, reverse=True)
    return output


def abstention(
    eligible_count: int,
    hard_contradictions: int = 0,
    backend_status: str = "HEALTHY",
    top_score: float = 0.0,
    minimum_score: float = 0.0,
) -> tuple[bool, str]:
    if backend_status in {"CORRUPT_INDEX", "UNAVAILABLE", "MODEL_MISMATCH"}:
        return True, backend_status
    if hard_contradictions > 0:
        return True, "HARD_CONTRADICTION"
    if eligible_count == 0:
        return True, "NO_ELIGIBLE_RESULTS"
    if top_score < minimum_score:
        return True, "CONFIDENCE_LOW"
    return False, ""


@dataclass(slots=True)
class RerankerPolicy:
    enabled: bool = False
    benchmark_required: bool = True
    minimum_quality_gain: float = 0.02
    maximum_latency_multiplier: float = 2.0

    def may_enable(
        self, quality_gain: float, latency_multiplier: float, model_hash: str
    ) -> bool:
        if not model_hash:
            return False
        return (
            quality_gain >= self.minimum_quality_gain
            and latency_multiplier <= self.maximum_latency_multiplier
        )


class LACAEvidenceIndex:
    def __init__(
        self,
        store: EvidenceStore,
        vector_backend: EmbeddingBackend | None = None,
    ):
        self.store = store
        self.vector_backend = vector_backend
        self.vector_index = (
            LocalVectorIndex(vector_backend) if vector_backend else None
        )

    @classmethod
    def open(
        cls,
        path: str | Path,
        vector_backend: EmbeddingBackend | None = None,
    ) -> "LACAEvidenceIndex":
        return cls(EvidenceStore(path), vector_backend=vector_backend)

    def add_records(self, records: list[EvidenceRecord]) -> int:
        count = self.store.add_records(records)
        if self.vector_index:
            self.vector_index.rebuild(self.store.list_active())
        return count

    def rebuild_vectors(self) -> None:
        if not self.vector_index:
            raise RuntimeError("vector backend is not configured")
        self.vector_index.rebuild(self.store.list_active())

    def search(self, query: EvidenceQuery) -> EvidenceResponse:
        health = self.status()
        if health["status"] not in {"HEALTHY", "DEGRADED"}:
            return EvidenceResponse(
                query=query,
                results=[],
                status="ABSTAIN",
                abstention_reason=health["status"],
                health=health,
            )

        exact_results: list[EvidenceResult] = []
        exact = self.store.get_record(query.text)
        if exact:
            exact_results.append(
                self._result(exact, exact_score=1.0, final_score=1.0)
            )
        for record in self.store.exact_phrase(
            query.text, query.maximum_results
        ):
            exact_results.append(
                self._result(record, exact_score=0.9, final_score=0.9)
            )

        lexical_results = [
            self._result(record, lexical_score=score, final_score=score)
            for record, score in self.store.search_fts(
                query.text, query.maximum_results * 2
            )
        ]

        vector_results: list[EvidenceResult] = []
        if query.allow_vector and self.vector_index:
            vector_results = [
                self._result(record, vector_score=score, final_score=score)
                for record, score in self.vector_index.search(
                    query.text, query.maximum_results * 2
                )
            ]

        records = self.store.list_active()
        all_contradictions = find_contradictions(records)
        candidate_ids = {
            item.record_id
            for ranked_list in (
                exact_results,
                lexical_results,
                vector_results,
            )
            for item in ranked_list
        }
        contradictions = [
            item
            for item in all_contradictions
            if item.left_id in candidate_ids
            or item.right_id in candidate_ids
        ]
        contradiction_ids = {
            item.left_id for item in contradictions
        } | {
            item.right_id for item in contradictions
        }

        for ranked_list in (
            exact_results,
            lexical_results,
            vector_results,
        ):
            for item in ranked_list:
                record = self.store.get_record(item.record_id)
                is_eligible, reason = (
                    eligibility(record, query.filters)
                    if record
                    else (False, "MISSING_RECORD")
                )
                item.eligible = is_eligible
                item.rejection_reason = reason
                if item.record_id in contradiction_ids:
                    item.contradiction_penalty = 1.0
                    item.eligible = False
                    item.rejection_reason = "HARD_CONTRADICTION"

        fused = reciprocal_rank_fusion(
            [exact_results, lexical_results, vector_results]
        )
        fused = [
            item
            for item in fused
            if item.eligible and item.final_score >= query.minimum_score
        ][: query.maximum_results]

        should_abstain, reason = abstention(
            eligible_count=len(fused),
            hard_contradictions=sum(
                1 for item in contradictions if item.status == "UNRESOLVED"
            ),
            backend_status=health["status"],
            top_score=fused[0].final_score if fused else 0.0,
            minimum_score=query.minimum_score,
        )
        if should_abstain:
            return EvidenceResponse(
                query=query,
                results=[],
                status="ABSTAIN",
                abstention_reason=reason,
                health=health,
                diagnostics={"contradiction_count": len(contradictions)},
            )
        return EvidenceResponse(
            query=query,
            results=fused,
            status="OK",
            health=health,
            diagnostics={"contradiction_count": len(contradictions)},
        )

    def status(self) -> dict[str, Any]:
        details = self.store.verify()
        if details["status"] != "HEALTHY":
            return details
        if self.vector_backend:
            vector_status = self.vector_backend.health_check()
            details["vector"] = vector_status
            if vector_status.get("status") != "HEALTHY":
                details["status"] = "DEGRADED"
        return details

    def close(self) -> None:
        self.store.close()

    @staticmethod
    def _result(
        record: EvidenceRecord,
        exact_score: float = 0.0,
        lexical_score: float = 0.0,
        vector_score: float = 0.0,
        final_score: float = 0.0,
    ) -> EvidenceResult:
        result_id = hash_text(
            f"{record.record_id}:{exact_score}:{lexical_score}:{vector_score}"
        )[:16]
        return EvidenceResult(
            result_id=result_id,
            record_id=record.record_id,
            source_id=record.source_id,
            content=record.content,
            exact_score=exact_score,
            lexical_score=lexical_score,
            vector_score=vector_score,
            final_score=final_score,
            provenance=record.provenance,
            metadata=record.metadata,
        )


def load_records_json(path: str | Path) -> list[EvidenceRecord]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError("records JSON must contain a list")
    return [EvidenceRecord(**item) for item in payload]


def response_to_dict(response: EvidenceResponse) -> dict[str, Any]:
    return {
        "query": asdict(response.query),
        "results": [asdict(item) for item in response.results],
        "status": response.status,
        "abstention_reason": response.abstention_reason,
        "health": response.health,
        "diagnostics": response.diagnostics,
    }
