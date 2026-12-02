"""结题签收 / 发送簿 / 勘误补验 / 归档申请的持久化仓库。

与通用模块仓库（``app.store.Store`` 的 modules JSON 快照）共用同一个
SQLite 数据库文件，但流程数据使用独立的关系表：

- ``flow_cases``           结题案卷（以原结题号 case_no 为唯一键）
- ``flow_versions``        成果版本快照（原版不可变，勘误产生后续版本）
- ``flow_ledger``          研究成果端发送簿（发送 / 实收 / 正式签收）
- ``flow_receipts``        结题签收回执（一个原结题号至多一份有效回执）
- ``flow_errata``          勘误单与补验任务（含当前补验负责人）
- ``flow_archive_apps``    归档申请（断线时按原号登记，可续办）
- ``flow_archive_records`` 实际归档记录（锁定原版凭据）
- ``flow_events``          发往合作项目工作台的确认事件（可被拦截）
- ``flow_meta``            通道开关等键值状态

写操作走 ``BEGIN IMMEDIATE`` 事务；若调用方已持有 ``app.store`` 的编辑连接
（通用动作接口在 modules 事务内分派），可通过 ``unit(conn=...)`` 复用同一连接，
保证流程表与模块快照在同一事务内提交。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from app.store import store as module_store


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    return datetime.now().strftime("%Y%m%d")


SCHEMA = """
CREATE TABLE IF NOT EXISTS flow_meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_cases (
    case_no TEXT PRIMARY KEY,
    project_id INTEGER,
    project_name TEXT,
    partner TEXT,
    output_id INTEGER,
    output_title TEXT,
    original_version_uid TEXT,
    status TEXT,
    archive_status TEXT,
    confirmation_received INTEGER NOT NULL DEFAULT 0,
    created_by TEXT,
    created_at TEXT,
    updated_at TEXT,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_versions (
    version_uid TEXT PRIMARY KEY,
    output_id INTEGER NOT NULL,
    version_no TEXT,
    kind TEXT,
    title TEXT,
    content_fingerprint TEXT,
    based_on TEXT,
    errata_id TEXT,
    issued_by TEXT,
    created_at TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flow_versions_output ON flow_versions(output_id);

CREATE TABLE IF NOT EXISTS flow_ledger (
    ledger_id TEXT PRIMARY KEY,
    case_no TEXT NOT NULL,
    output_id INTEGER,
    version_uid TEXT NOT NULL,
    partner TEXT,
    stage TEXT NOT NULL,
    sent_at TEXT,
    received_at TEXT,
    signed_at TEXT,
    signer TEXT,
    receipt_id TEXT,
    created_at TEXT,
    updated_at TEXT,
    data TEXT NOT NULL,
    UNIQUE(case_no, version_uid)
);
CREATE INDEX IF NOT EXISTS idx_flow_ledger_case ON flow_ledger(case_no);

CREATE TABLE IF NOT EXISTS flow_receipts (
    receipt_id TEXT PRIMARY KEY,
    case_no TEXT NOT NULL UNIQUE,
    ledger_id TEXT,
    output_id INTEGER,
    version_uid TEXT NOT NULL,
    version_label TEXT,
    version_fingerprint TEXT,
    partner TEXT,
    signer TEXT,
    signed_at TEXT,
    statement TEXT,
    adopted_errata TEXT NOT NULL DEFAULT '[]',
    pending_errata TEXT NOT NULL DEFAULT '[]',
    valid INTEGER NOT NULL DEFAULT 1,
    created_at TEXT,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_errata (
    errata_id TEXT PRIMARY KEY,
    case_no TEXT NOT NULL,
    output_id INTEGER,
    base_version_uid TEXT,
    revision_version_uid TEXT,
    title TEXT,
    sections TEXT NOT NULL DEFAULT '[]',
    issued_by TEXT,
    issued_at TEXT,
    status TEXT,
    assignee TEXT,
    verification_result TEXT,
    verifier TEXT,
    verified_at TEXT,
    editor_registered_by TEXT,
    editor_registered_at TEXT,
    confirmed INTEGER,
    note TEXT,
    created_at TEXT,
    updated_at TEXT,
    data TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flow_errata_case ON flow_errata(case_no);
CREATE INDEX IF NOT EXISTS idx_flow_errata_assignee ON flow_errata(assignee);

CREATE TABLE IF NOT EXISTS flow_archive_apps (
    app_id TEXT PRIMARY KEY,
    case_no TEXT NOT NULL UNIQUE,
    project_id INTEGER,
    requested_by TEXT,
    status TEXT,
    resume_count INTEGER NOT NULL DEFAULT 0,
    created_at TEXT,
    updated_at TEXT,
    archive_record_id TEXT,
    last_check TEXT,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_archive_records (
    archive_record_id TEXT PRIMARY KEY,
    case_no TEXT NOT NULL UNIQUE,
    app_id TEXT,
    project_id INTEGER,
    archived_version_uid TEXT NOT NULL,
    archived_version_label TEXT,
    receipt_id TEXT,
    credential_summary TEXT,
    pending_errata TEXT NOT NULL DEFAULT '[]',
    completed_errata TEXT NOT NULL DEFAULT '[]',
    archivist TEXT,
    archived_at TEXT,
    data TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS flow_events (
    event_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    case_no TEXT NOT NULL,
    state TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    created_at TEXT,
    updated_at TEXT,
    data TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_flow_events_state ON flow_events(state);
CREATE INDEX IF NOT EXISTS idx_flow_events_case ON flow_events(case_no);
"""

# 每张表可作为查询条件的标量列（其余字段保存在 data JSON 中）。
TABLE_KEYS: dict[str, str] = {
    "flow_cases": "case_no",
    "flow_versions": "version_uid",
    "flow_ledger": "ledger_id",
    "flow_receipts": "receipt_id",
    "flow_errata": "errata_id",
    "flow_archive_apps": "app_id",
    "flow_archive_records": "archive_record_id",
    "flow_events": "event_id",
}

TABLE_COLUMNS: dict[str, list[str]] = {
    "flow_cases": ["case_no", "project_id", "project_name", "partner", "output_id",
                   "output_title", "original_version_uid", "status", "archive_status",
                   "confirmation_received", "created_by", "created_at", "updated_at"],
    "flow_versions": ["version_uid", "output_id", "version_no", "kind", "title",
                      "content_fingerprint", "based_on", "errata_id", "issued_by", "created_at"],
    "flow_ledger": ["ledger_id", "case_no", "output_id", "version_uid", "partner", "stage",
                    "sent_at", "received_at", "signed_at", "signer", "receipt_id",
                    "created_at", "updated_at"],
    "flow_receipts": ["receipt_id", "case_no", "ledger_id", "output_id", "version_uid",
                      "version_label", "version_fingerprint", "partner", "signer", "signed_at",
                      "statement", "adopted_errata", "pending_errata", "valid", "created_at"],
    "flow_errata": ["errata_id", "case_no", "output_id", "base_version_uid",
                    "revision_version_uid", "title", "sections", "issued_by", "issued_at",
                    "status", "assignee", "verification_result", "verifier", "verified_at",
                    "editor_registered_by", "editor_registered_at", "confirmed", "note",
                    "created_at", "updated_at"],
    "flow_archive_apps": ["app_id", "case_no", "project_id", "requested_by", "status",
                          "resume_count", "created_at", "updated_at", "archive_record_id",
                          "last_check"],
    "flow_archive_records": ["archive_record_id", "case_no", "app_id", "project_id",
                             "archived_version_uid", "archived_version_label", "receipt_id",
                             "credential_summary", "pending_errata", "completed_errata",
                             "archivist", "archived_at"],
    "flow_events": ["event_id", "kind", "case_no", "state", "payload", "created_at", "updated_at"],
}

JSON_COLUMNS: dict[str, set[str]] = {
    "flow_receipts": {"adopted_errata", "pending_errata"},
    "flow_errata": {"sections"},
    "flow_archive_records": {"pending_errata", "completed_errata"},
    "flow_events": {"payload"},
    "flow_archive_apps": {"last_check"},
}


class FlowStore:
    """流程表仓库；所有方法接受可选 conn 以加入外部事务。"""

    def __init__(self) -> None:
        self.path = Path(module_store.path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.executescript(SCHEMA)
            db.commit()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        return conn

    def borrow_active_conn(self) -> sqlite3.Connection | None:
        """若当前正处于 app.store 的模块编辑事务中，返回其连接以复用。"""
        active = module_store.active.get()
        if active is None:
            return None
        db, _module, _records = active
        return db

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def unit(self, conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
        """有外部连接时复用（不提交）；否则开一个新事务。"""
        if conn is not None:
            yield conn
        else:
            with self.transaction() as owned:
                yield owned

    # ── 元数据开关 ──
    def get_meta(self, key: str, default: str | None = None) -> str | None:
        with closing(self.connect()) as db:
            row = db.execute("SELECT value FROM flow_meta WHERE key=?", (key,)).fetchone()
            return row["value"] if row else default

    def get_meta_bool(self, key: str, default: bool = False) -> bool:
        value = self.get_meta(key)
        if value is None:
            return default
        return value in ("1", "true", "True", "on", "yes")

    def set_meta(self, key: str, value: Any) -> None:
        text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO flow_meta(key, value) VALUES(?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, text),
            )

    # ── 通用 JSON 表读写 ──
    @staticmethod
    def _encode(table: str, record: dict[str, Any]) -> dict[str, Any]:
        encoded = dict(record)
        for col in JSON_COLUMNS.get(table, set()):
            if col in encoded and not isinstance(encoded[col], str):
                encoded[col] = json.dumps(encoded[col], ensure_ascii=False)
        encoded["data"] = json.dumps(record, ensure_ascii=False, default=str)
        return encoded

    @staticmethod
    def _decode(row: sqlite3.Row) -> dict[str, Any]:
        record = json.loads(row["data"])
        return record

    def save(self, conn: sqlite3.Connection, table: str, record: dict[str, Any]) -> dict[str, Any]:
        key = TABLE_KEYS[table]
        cols = TABLE_COLUMNS[table]
        encoded = self._encode(table, record)
        values = []
        for col in cols:
            val = encoded.get(col)
            if col in JSON_COLUMNS.get(table, set()) and val is not None and not isinstance(val, str):
                val = json.dumps(val, ensure_ascii=False)
            values.append(val)
        placeholders = ", ".join("?" for _ in cols)
        update_cols = [c for c in cols if c != key]
        update_sql = ", ".join(f"{c}=excluded.{c}" for c in update_cols)
        sql = (
            f"INSERT INTO {table} ({', '.join(cols)}, data) VALUES ({placeholders}, ?) "
            f"ON CONFLICT({key}) DO UPDATE SET {update_sql}, data=excluded.data"
        )
        conn.execute(sql, [*values, encoded["data"]])
        return record

    def get(self, table: str, key_value: Any, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
        key = TABLE_KEYS[table]
        own = conn is None
        db = conn or self.connect()
        try:
            row = db.execute(f"SELECT data FROM {table} WHERE {key}=?", (key_value,)).fetchone()
            return self._decode(row) if row else None
        finally:
            if own:
                db.close()

    def find(self, table: str, **filters: Any) -> list[dict[str, Any]]:
        if not filters:
            return self.all(table)
        where = " AND ".join(f"{col}=?" for col in filters)
        params = list(filters.values())
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT data FROM {table} WHERE {where}", params).fetchall()
            return [self._decode(r) for r in rows]

    def all(self, table: str, order_by: str | None = None) -> list[dict[str, Any]]:
        order = order_by or TABLE_KEYS[table]
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT data FROM {table} ORDER BY {order}").fetchall()
            return [self._decode(r) for r in rows]

    def next_seq(self, table: str, key_column: str, prefix: str) -> int:
        """根据已有主键生成下一个序号（主键形如 PREFIX-001）。"""
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT {key_column} AS k FROM {table}").fetchall()
        best = 0
        for row in rows:
            k = str(row["k"] or "")
            if k.startswith(prefix):
                tail = k[len(prefix):].split("-")[0]
                if tail.isdigit():
                    best = max(best, int(tail))
        return best + 1

    def count(self, table: str, **filters: Any) -> int:
        where = " AND ".join(f"{col}=?" for col in filters) if filters else "1=1"
        params = list(filters.values())
        with closing(self.connect()) as db:
            return int(db.execute(f"SELECT COUNT(*) AS c FROM {table} WHERE {where}", params).fetchone()["c"])


flow_store = FlowStore()
