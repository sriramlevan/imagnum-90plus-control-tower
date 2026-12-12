"""Database layer and deterministic enterprise seed for iMagnum 90+ AR Control Tower."""

from __future__ import annotations

import os
import random
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "control_tower.db"

AGING_BUCKETS = ["0-30", "31-60", "61-90", "91-120", "121-180", "181-365", "365+"]
BUCKETS_90_PLUS = ("91-120", "121-180", "181-365", "365+")

ROLES = [
    "Administrator",
    "Operations Manager",
    "Supervisor",
    "AR Analyst",
    "Leadership",
]

PAYERS = [
    "UnitedHealthcare",
    "BlueCross BlueShield",
    "Aetna",
    "Medicare Part B",
    "Cigna",
    "Humana",
    "Medicaid",
    "Tricare",
    "Molina Healthcare",
    "Centene",
]

STATUS_CODES = [
    "CO-50 Med Necessity",
    "CO-16 Missing Info",
    "CO-197 Pre-Auth",
    "CO-29 Time Limit",
    "PR-1 Deductible",
    "OA-23 Prior Payer",
    "CO-97 Bundled Service",
    "PEND-REVIEW",
    "NO-RESPONSE",
    "CLEAN-IN-PROCESS",
    "Yet to address",
]

ACTION_CODES = [
    "REBILL",
    "APPEAL_L1",
    "AUTH_RETRO",
    "PAYER_CALL",
    "ESC_PAYER",
    "CLIENT_INFO",
    "EOB_VERIFY",
    "WRITE_OFF_REV",
    "CODING_AUDIT",
]

INVENTORY_STATUSES = [
    "No Touch",
    "In Progress",
    "Pending Payer",
    "Escalated",
    "Appeal Filed",
    "Resolved",
]


def get_db_path() -> Path:
    env_path = os.environ.get("CONTROL_TOWER_DB")
    return Path(env_path) if env_path else DEFAULT_DB_PATH


def get_database_url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def _translate_qmarks(sql: str) -> str:
    """Convert SQLite '?' placeholders to psycopg '%s' outside single-quoted literals."""
    out: List[str] = []
    in_quote = False
    i = 0
    while i < len(sql):
        ch = sql[i]
        if ch == "'":
            out.append(ch)
            if in_quote and i + 1 < len(sql) and sql[i + 1] == "'":
                out.append("'")
                i += 1
            else:
                in_quote = not in_quote
        elif ch == "?" and not in_quote:
            out.append("%s")
        else:
            out.append(ch)
        i += 1
    return "".join(out)


class CompatRow(dict):
    """Dict row that also supports integer indexing like sqlite3.Row."""

    def __init__(self, keys: List[str], values: Tuple[Any, ...]) -> None:
        super().__init__(zip(keys, values))
        self._vals = values

    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            return self._vals[key]
        return super().__getitem__(key)


class PGCursor:
    def __init__(self, cur: Any) -> None:
        self._cur = cur
        self._keys = [d.name for d in cur.description] if cur.description else []

    def fetchone(self) -> Optional[CompatRow]:
        row = self._cur.fetchone()
        if row is None:
            return None
        return CompatRow(self._keys, tuple(row))

    def fetchall(self) -> List[CompatRow]:
        rows = self._cur.fetchall()
        return [CompatRow(self._keys, tuple(r)) for r in rows]

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


class PGConnection:
    """Minimal sqlite3.Connection-compatible wrapper around psycopg."""

    is_postgres = True

    def __init__(self, raw_conn: Any) -> None:
        self._conn = raw_conn

    def execute(self, sql: str, params: Any = ()) -> PGCursor:
        pg_sql = _translate_qmarks(sql)
        cur = self._conn.cursor()
        cur.execute(pg_sql, tuple(params) if params else None)
        return PGCursor(cur)

    def executemany(self, sql: str, seq_of_params: Any) -> None:
        items = list(seq_of_params)
        if not items:
            return
        pg_sql = _translate_qmarks(sql)
        cur = self._conn.cursor()
        cur.executemany(pg_sql, items)

    def commit(self) -> None:
        self._conn.commit()

    def rollback(self) -> None:
        self._conn.rollback()

    def close(self) -> None:
        self._conn.close()


@contextmanager
def get_conn(db_path: Optional[Path] = None) -> Iterator[Any]:
    db_url = get_database_url() if db_path is None else ""
    if db_url.startswith(("postgres://", "postgresql://")):
        import psycopg

        raw = psycopg.connect(db_url)
        conn: Any = PGConnection(raw)
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        return

    path = db_path or get_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    sconn = sqlite3.connect(str(path), check_same_thread=False)
    sconn.row_factory = sqlite3.Row
    sconn.execute("PRAGMA foreign_keys = ON")
    sconn.execute("PRAGMA journal_mode = WAL")
    try:
        yield sconn
        sconn.commit()
    except Exception:
        sconn.rollback()
        raise
    finally:
        sconn.close()


def parse_dos_date(dos_str: str) -> Optional[date]:
    s = (dos_str or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%m-%d-%Y", "%Y/%m/%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    try:
        serial = float(s)
        if 25000 <= serial <= 75000:
            return date(1899, 12, 30) + timedelta(days=int(serial))
    except ValueError:
        pass
    return None


def is_yet_to_address(status_code: str) -> bool:
    return (status_code or "").strip().lower() == "yet to address"


def classify_tfl(
    dos_str: str,
    tfl_limit: int,
    status_code: str,
    fallback_aging_days: int = 0,
    ref_today: Optional[date] = None,
) -> Dict[str, Any]:
    """
    Auto-calculate Nearing TFL (within 15 days), TFL Exceeded (<0 days remaining),
    and whether followup has happened based on Status Code == 'Yet to address'.
    """
    today_d = ref_today or date.today()
    dos_d = parse_dos_date(dos_str)
    days_elapsed = max(0, (today_d - dos_d).days) if dos_d else max(0, int(fallback_aging_days or 0))
    limit_val = max(1, int(tfl_limit or 180))
    remaining = limit_val - days_elapsed
    yet_to_addr = is_yet_to_address(status_code)

    if remaining < 0:
        return {
            "tfl_limit": limit_val,
            "tfl_days_remaining": remaining,
            "nearing_tfl": 0,
            "exceeding_tfl": 1,
            "tfl_status": "TFL Exceeded (No followup happen)" if yet_to_addr else "TFL Exceeded (Already followup happen)",
        }
    if remaining <= 15:
        return {
            "tfl_limit": limit_val,
            "tfl_days_remaining": remaining,
            "nearing_tfl": 1,
            "exceeding_tfl": 0,
            "tfl_status": "Nearing TFL (No followup happen)" if yet_to_addr else "Nearing TFL (Already followup happen)",
        }
    return {
        "tfl_limit": limit_val,
        "tfl_days_remaining": remaining,
        "nearing_tfl": 0,
        "exceeding_tfl": 0,
        "tfl_status": "Within TFL",
    }


def bucket_from_days(aging_days: int) -> str:
    if aging_days <= 30:
        return "0-30"
    if aging_days <= 60:
        return "31-60"
    if aging_days <= 90:
        return "61-90"
    if aging_days <= 120:
        return "91-120"
    if aging_days <= 180:
        return "121-180"
    if aging_days <= 365:
        return "181-365"
    return "365+"


def _migrate_legacy_180_buckets(conn: Any) -> None:
    """Split legacy '180+' aging_bucket rows into '181-365' and '365+' based on aging_days."""
    conn.execute(
        "UPDATE claims SET aging_bucket = CASE WHEN aging_days > 365 THEN '365+' ELSE '181-365' END WHERE aging_bucket = '180+'"
    )
    conn.execute(
        "UPDATE upload_claim_snapshots SET aging_bucket = CASE WHEN aging_days > 365 THEN '365+' ELSE '181-365' END WHERE aging_bucket = '180+'"
    )


def _init_postgres_schema(conn: Any) -> None:
    stmts = [
        """CREATE TABLE IF NOT EXISTS clients (
            id SERIAL PRIMARY KEY,
            client_code TEXT NOT NULL UNIQUE,
            client_name TEXT NOT NULL,
            specialty TEXT NOT NULL,
            region TEXT NOT NULL,
            ops_manager TEXT NOT NULL,
            supervisor TEXT NOT NULL,
            target_90_pct DOUBLE PRECISION NOT NULL DEFAULT 5.0,
            high_dollar_threshold DOUBLE PRECISION NOT NULL DEFAULT 5000.0,
            tfl_warning_days INTEGER NOT NULL DEFAULT 30,
            status TEXT NOT NULL DEFAULT 'Active',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS users (
            id SERIAL PRIMARY KEY,
            username TEXT NOT NULL UNIQUE,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL,
            password_hash TEXT NOT NULL DEFAULT '',
            assigned_clients TEXT NOT NULL DEFAULT 'ALL',
            is_active SMALLINT NOT NULL DEFAULT 1,
            last_login_at TEXT DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at TEXT DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS aging_uploads (
            id SERIAL PRIMARY KEY,
            batch_code TEXT NOT NULL UNIQUE,
            file_name TEXT NOT NULL,
            client_id INTEGER REFERENCES clients(id),
            uploaded_by TEXT NOT NULL,
            total_rows INTEGER NOT NULL DEFAULT 0,
            inserted_rows INTEGER NOT NULL DEFAULT 0,
            updated_rows INTEGER NOT NULL DEFAULT 0,
            rejected_rows INTEGER NOT NULL DEFAULT 0,
            total_ar_amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            ar_90_plus_amount DOUBLE PRECISION NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Completed',
            notes TEXT DEFAULT '',
            uploaded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS claims (
            id SERIAL PRIMARY KEY,
            claim_id TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            mrn_chart TEXT NOT NULL DEFAULT '',
            payer TEXT NOT NULL,
            provider TEXT NOT NULL,
            location TEXT NOT NULL,
            dos TEXT NOT NULL,
            cpt_code TEXT NOT NULL DEFAULT '',
            billed_amount DOUBLE PRECISION NOT NULL,
            claim_balance DOUBLE PRECISION NOT NULL,
            aging_days INTEGER NOT NULL,
            aging_bucket TEXT NOT NULL,
            worked_by TEXT NOT NULL DEFAULT '',
            last_touch_date TEXT DEFAULT '',
            priority TEXT NOT NULL DEFAULT 'Medium',
            inventory_status TEXT NOT NULL DEFAULT 'No Touch',
            action_code TEXT NOT NULL DEFAULT '',
            status_code TEXT NOT NULL DEFAULT '',
            nearing_tfl SMALLINT NOT NULL DEFAULT 0,
            exceeding_tfl SMALLINT NOT NULL DEFAULT 0,
            tfl_limit INTEGER NOT NULL DEFAULT 180,
            tfl_days_remaining INTEGER NOT NULL DEFAULT 90,
            tfl_status TEXT NOT NULL DEFAULT 'Within TFL',
            upload_batch_id INTEGER REFERENCES aging_uploads(id),
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS mrn_chart TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS cpt_code TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS tfl_limit INTEGER NOT NULL DEFAULT 180",
        "ALTER TABLE claims ADD COLUMN IF NOT EXISTS tfl_status TEXT NOT NULL DEFAULT 'Within TFL'",
        "CREATE INDEX IF NOT EXISTS idx_claims_client ON claims(client_id)",
        "CREATE INDEX IF NOT EXISTS idx_claims_bucket ON claims(aging_bucket)",
        "CREATE INDEX IF NOT EXISTS idx_claims_payer ON claims(payer)",
        "CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(inventory_status)",
        "CREATE INDEX IF NOT EXISTS idx_claims_tfl ON claims(nearing_tfl, exceeding_tfl)",
        """CREATE TABLE IF NOT EXISTS upload_claim_snapshots (
            id SERIAL PRIMARY KEY,
            upload_batch_id INTEGER NOT NULL REFERENCES aging_uploads(id),
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT NOT NULL,
            mrn_chart TEXT NOT NULL DEFAULT '',
            payer TEXT NOT NULL,
            aging_days INTEGER NOT NULL,
            aging_bucket TEXT NOT NULL,
            claim_balance DOUBLE PRECISION NOT NULL,
            inventory_status TEXT NOT NULL DEFAULT 'No Touch',
            UNIQUE(upload_batch_id, claim_id)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_snap_batch_client ON upload_claim_snapshots(upload_batch_id, client_id)",
        "ALTER TABLE upload_claim_snapshots ADD COLUMN IF NOT EXISTS mrn_chart TEXT NOT NULL DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS findings (
            id SERIAL PRIMARY KEY,
            finding_code TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT DEFAULT '',
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            severity TEXT NOT NULL,
            ar_impact DOUBLE PRECISION NOT NULL DEFAULT 0,
            owner TEXT NOT NULL,
            team_leader TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Open',
            description TEXT DEFAULT '',
            email_subject TEXT NOT NULL DEFAULT '',
            email_body TEXT NOT NULL DEFAULT '',
            email_triggered_date TEXT NOT NULL DEFAULT '',
            reminder_count INTEGER NOT NULL DEFAULT 0,
            last_reminder_date TEXT NOT NULL DEFAULT '',
            completed_at TEXT NOT NULL DEFAULT '',
            completed_by TEXT NOT NULL DEFAULT '',
            ai_generated SMALLINT NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL,
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS team_leader TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS email_subject TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS email_body TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS email_triggered_date TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS reminder_count INTEGER NOT NULL DEFAULT 0",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS last_reminder_date TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS completed_at TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE findings ADD COLUMN IF NOT EXISTS completed_by TEXT NOT NULL DEFAULT ''",
        """CREATE TABLE IF NOT EXISTS finding_claims (
            id SERIAL PRIMARY KEY,
            finding_id INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
            claim_id TEXT NOT NULL,
            added_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(finding_id, claim_id)
        )""",
        "CREATE INDEX IF NOT EXISTS idx_finding_claims_cid ON finding_claims(claim_id)",
        """CREATE TABLE IF NOT EXISTS rcas (
            id SERIAL PRIMARY KEY,
            rca_code TEXT NOT NULL UNIQUE,
            finding_id INTEGER REFERENCES findings(id),
            client_id INTEGER NOT NULL REFERENCES clients(id),
            payer TEXT NOT NULL,
            root_cause_category TEXT NOT NULL,
            why_summary TEXT NOT NULL,
            corrective_plan TEXT NOT NULL,
            preventive_control TEXT DEFAULT '',
            owner TEXT NOT NULL,
            target_date TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'In Review',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS actions (
            id SERIAL PRIMARY KEY,
            action_code_ref TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            finding_id INTEGER REFERENCES findings(id),
            rca_id INTEGER REFERENCES rcas(id),
            claim_id TEXT DEFAULT '',
            title TEXT NOT NULL,
            action_type TEXT NOT NULL,
            priority TEXT NOT NULL,
            owner TEXT NOT NULL,
            due_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Open',
            expected_recovery DOUBLE PRECISION NOT NULL DEFAULT 0,
            notes TEXT DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS recoveries (
            id SERIAL PRIMARY KEY,
            recovery_code TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT DEFAULT '',
            payer TEXT NOT NULL,
            collector TEXT NOT NULL,
            recovery_date TEXT NOT NULL,
            expected_amount DOUBLE PRECISION NOT NULL,
            recovered_amount DOUBLE PRECISION NOT NULL,
            recovery_channel TEXT NOT NULL,
            notes TEXT DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS escalations (
            id SERIAL PRIMARY KEY,
            escalation_code TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT DEFAULT '',
            payer TEXT NOT NULL,
            recipient_email TEXT NOT NULL,
            recipient_role TEXT NOT NULL,
            subject TEXT NOT NULL,
            email_body TEXT NOT NULL,
            escalation_level TEXT NOT NULL,
            ar_at_risk DOUBLE PRECISION NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Sent',
            sla_due_date TEXT DEFAULT '',
            sent_by TEXT NOT NULL,
            sent_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
        """CREATE TABLE IF NOT EXISTS monthly_trends (
            id SERIAL PRIMARY KEY,
            month_label TEXT NOT NULL,
            client_id INTEGER REFERENCES clients(id),
            total_ar DOUBLE PRECISION NOT NULL,
            ar_90_plus DOUBLE PRECISION NOT NULL,
            pct_90_plus DOUBLE PRECISION NOT NULL,
            recovered_amount DOUBLE PRECISION NOT NULL
        )""",
        """CREATE TABLE IF NOT EXISTS audit_logs (
            id SERIAL PRIMARY KEY,
            actor_name TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            module TEXT NOT NULL,
            action TEXT NOT NULL,
            entity_ref TEXT DEFAULT '',
            details TEXT DEFAULT '',
            created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
        )""",
    ]
    for s in stmts:
        conn.execute(s)
    _migrate_legacy_180_buckets(conn)


def init_schema(conn: Any) -> None:
    if getattr(conn, "is_postgres", False):
        _init_postgres_schema(conn)
        return
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_code TEXT NOT NULL UNIQUE,
            client_name TEXT NOT NULL,
            specialty TEXT NOT NULL,
            region TEXT NOT NULL,
            ops_manager TEXT NOT NULL,
            supervisor TEXT NOT NULL,
            target_90_pct REAL NOT NULL DEFAULT 5.0,
            high_dollar_threshold REAL NOT NULL DEFAULT 5000.0,
            tfl_warning_days INTEGER NOT NULL DEFAULT 30,
            status TEXT NOT NULL DEFAULT 'Active',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL UNIQUE,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            role TEXT NOT NULL,
            password_hash TEXT NOT NULL DEFAULT '',
            assigned_clients TEXT NOT NULL DEFAULT 'ALL',
            is_active INTEGER NOT NULL DEFAULT 1,
            last_login_at TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS aging_uploads (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            batch_code TEXT NOT NULL UNIQUE,
            file_name TEXT NOT NULL,
            client_id INTEGER REFERENCES clients(id),
            uploaded_by TEXT NOT NULL,
            total_rows INTEGER NOT NULL DEFAULT 0,
            inserted_rows INTEGER NOT NULL DEFAULT 0,
            updated_rows INTEGER NOT NULL DEFAULT 0,
            rejected_rows INTEGER NOT NULL DEFAULT 0,
            total_ar_amount REAL NOT NULL DEFAULT 0,
            ar_90_plus_amount REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Completed',
            notes TEXT DEFAULT '',
            uploaded_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            claim_id TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            mrn_chart TEXT NOT NULL DEFAULT '',
            payer TEXT NOT NULL,
            provider TEXT NOT NULL,
            location TEXT NOT NULL,
            dos TEXT NOT NULL,
            cpt_code TEXT NOT NULL DEFAULT '',
            billed_amount REAL NOT NULL,
            claim_balance REAL NOT NULL,
            aging_days INTEGER NOT NULL,
            aging_bucket TEXT NOT NULL,
            worked_by TEXT NOT NULL DEFAULT '',
            last_touch_date TEXT DEFAULT '',
            priority TEXT NOT NULL DEFAULT 'Medium',
            inventory_status TEXT NOT NULL DEFAULT 'No Touch',
            action_code TEXT NOT NULL DEFAULT '',
            status_code TEXT NOT NULL DEFAULT '',
            nearing_tfl INTEGER NOT NULL DEFAULT 0,
            exceeding_tfl INTEGER NOT NULL DEFAULT 0,
            tfl_limit INTEGER NOT NULL DEFAULT 180,
            tfl_days_remaining INTEGER NOT NULL DEFAULT 90,
            tfl_status TEXT NOT NULL DEFAULT 'Within TFL',
            upload_batch_id INTEGER REFERENCES aging_uploads(id),
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE INDEX IF NOT EXISTS idx_claims_client ON claims(client_id);
        CREATE INDEX IF NOT EXISTS idx_claims_bucket ON claims(aging_bucket);
        CREATE INDEX IF NOT EXISTS idx_claims_payer ON claims(payer);
        CREATE INDEX IF NOT EXISTS idx_claims_status ON claims(inventory_status);
        CREATE INDEX IF NOT EXISTS idx_claims_tfl ON claims(nearing_tfl, exceeding_tfl);

        CREATE TABLE IF NOT EXISTS upload_claim_snapshots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            upload_batch_id INTEGER NOT NULL REFERENCES aging_uploads(id),
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT NOT NULL,
            mrn_chart TEXT NOT NULL DEFAULT '',
            payer TEXT NOT NULL,
            aging_days INTEGER NOT NULL,
            aging_bucket TEXT NOT NULL,
            claim_balance REAL NOT NULL,
            inventory_status TEXT NOT NULL DEFAULT 'No Touch',
            UNIQUE(upload_batch_id, claim_id)
        );
        CREATE INDEX IF NOT EXISTS idx_snap_batch_client ON upload_claim_snapshots(upload_batch_id, client_id);

        CREATE TABLE IF NOT EXISTS findings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            finding_code TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT DEFAULT '',
            title TEXT NOT NULL,
            category TEXT NOT NULL,
            severity TEXT NOT NULL,
            ar_impact REAL NOT NULL DEFAULT 0,
            owner TEXT NOT NULL,
            team_leader TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'Open',
            description TEXT DEFAULT '',
            email_subject TEXT NOT NULL DEFAULT '',
            email_body TEXT NOT NULL DEFAULT '',
            email_triggered_date TEXT NOT NULL DEFAULT '',
            reminder_count INTEGER NOT NULL DEFAULT 0,
            last_reminder_date TEXT NOT NULL DEFAULT '',
            completed_at TEXT NOT NULL DEFAULT '',
            completed_by TEXT NOT NULL DEFAULT '',
            ai_generated INTEGER NOT NULL DEFAULT 0,
            created_by TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS finding_claims (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            finding_id INTEGER NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
            claim_id TEXT NOT NULL,
            added_at TEXT NOT NULL DEFAULT (datetime('now')),
            UNIQUE(finding_id, claim_id)
        );
        CREATE INDEX IF NOT EXISTS idx_finding_claims_cid ON finding_claims(claim_id);

        CREATE TABLE IF NOT EXISTS rcas (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            rca_code TEXT NOT NULL UNIQUE,
            finding_id INTEGER REFERENCES findings(id),
            client_id INTEGER NOT NULL REFERENCES clients(id),
            payer TEXT NOT NULL,
            root_cause_category TEXT NOT NULL,
            why_summary TEXT NOT NULL,
            corrective_plan TEXT NOT NULL,
            preventive_control TEXT DEFAULT '',
            owner TEXT NOT NULL,
            target_date TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'In Review',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS actions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action_code_ref TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            finding_id INTEGER REFERENCES findings(id),
            rca_id INTEGER REFERENCES rcas(id),
            claim_id TEXT DEFAULT '',
            title TEXT NOT NULL,
            action_type TEXT NOT NULL,
            priority TEXT NOT NULL,
            owner TEXT NOT NULL,
            due_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Open',
            expected_recovery REAL NOT NULL DEFAULT 0,
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS recoveries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recovery_code TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT DEFAULT '',
            payer TEXT NOT NULL,
            collector TEXT NOT NULL,
            recovery_date TEXT NOT NULL,
            expected_amount REAL NOT NULL,
            recovered_amount REAL NOT NULL,
            recovery_channel TEXT NOT NULL,
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS escalations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            escalation_code TEXT NOT NULL UNIQUE,
            client_id INTEGER NOT NULL REFERENCES clients(id),
            claim_id TEXT DEFAULT '',
            payer TEXT NOT NULL,
            recipient_email TEXT NOT NULL,
            recipient_role TEXT NOT NULL,
            subject TEXT NOT NULL,
            email_body TEXT NOT NULL,
            escalation_level TEXT NOT NULL,
            ar_at_risk REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Sent',
            sla_due_date TEXT DEFAULT '',
            sent_by TEXT NOT NULL,
            sent_at TEXT NOT NULL DEFAULT (datetime('now'))
        );

        CREATE TABLE IF NOT EXISTS monthly_trends (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            month_label TEXT NOT NULL,
            client_id INTEGER REFERENCES clients(id),
            total_ar REAL NOT NULL,
            ar_90_plus REAL NOT NULL,
            pct_90_plus REAL NOT NULL,
            recovered_amount REAL NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            actor_name TEXT NOT NULL,
            actor_role TEXT NOT NULL,
            module TEXT NOT NULL,
            action TEXT NOT NULL,
            entity_ref TEXT DEFAULT '',
            details TEXT DEFAULT '',
            created_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        """
    )


    # Safe migrations for pre-existing SQLite databases
    u_cols = {r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()}
    if "password_hash" not in u_cols:
        conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT NOT NULL DEFAULT ''")
    if "last_login_at" not in u_cols:
        conn.execute("ALTER TABLE users ADD COLUMN last_login_at TEXT DEFAULT ''")
    c_cols = {r[1] for r in conn.execute("PRAGMA table_info(claims)").fetchall()}
    if "mrn_chart" not in c_cols:
        conn.execute("ALTER TABLE claims ADD COLUMN mrn_chart TEXT NOT NULL DEFAULT ''")
    if "cpt_code" not in c_cols:
        conn.execute("ALTER TABLE claims ADD COLUMN cpt_code TEXT NOT NULL DEFAULT ''")
    if "tfl_limit" not in c_cols:
        conn.execute("ALTER TABLE claims ADD COLUMN tfl_limit INTEGER NOT NULL DEFAULT 180")
    if "tfl_status" not in c_cols:
        conn.execute("ALTER TABLE claims ADD COLUMN tfl_status TEXT NOT NULL DEFAULT 'Within TFL'")
    s_cols = {r[1] for r in conn.execute("PRAGMA table_info(upload_claim_snapshots)").fetchall()}
    if "mrn_chart" not in s_cols:
        conn.execute("ALTER TABLE upload_claim_snapshots ADD COLUMN mrn_chart TEXT NOT NULL DEFAULT ''")
    f_cols = {r[1] for r in conn.execute("PRAGMA table_info(findings)").fetchall()}
    for col_name, col_def in (
        ("team_leader", "TEXT NOT NULL DEFAULT ''"),
        ("email_subject", "TEXT NOT NULL DEFAULT ''"),
        ("email_body", "TEXT NOT NULL DEFAULT ''"),
        ("email_triggered_date", "TEXT NOT NULL DEFAULT ''"),
        ("reminder_count", "INTEGER NOT NULL DEFAULT 0"),
        ("last_reminder_date", "TEXT NOT NULL DEFAULT ''"),
        ("completed_at", "TEXT NOT NULL DEFAULT ''"),
        ("completed_by", "TEXT NOT NULL DEFAULT ''"),
    ):
        if col_name not in f_cols:
            conn.execute(f"ALTER TABLE findings ADD COLUMN {col_name} {col_def}")
    _migrate_legacy_180_buckets(conn)


def log_audit(
    conn: sqlite3.Connection,
    actor_name: str,
    actor_role: str,
    module: str,
    action: str,
    entity_ref: str = "",
    details: str = "",
) -> None:
    conn.execute(
        """
        INSERT INTO audit_logs (actor_name, actor_role, module, action, entity_ref, details)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (actor_name, actor_role, module, action, entity_ref, details),
    )


def get_app_env() -> str:
    env = (os.environ.get("APP_ENV") or "uat").strip().lower()
    return "live" if env in ("live", "prod", "production") else "uat"


def seed_database(conn: sqlite3.Connection) -> None:
    app_env = get_app_env()
    user_count = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    client_count = conn.execute("SELECT COUNT(*) FROM clients").fetchone()[0]

    from backend.rbac import hash_password
    admin_pw = os.environ.get("ADMIN_PASSWORD") or "Admin@123"

    if user_count == 0:
        if app_env == "live":
            conn.execute(
                "INSERT INTO users (username, full_name, email, role, password_hash, assigned_clients) VALUES (?, ?, ?, ?, ?, ?)",
                ("admin.sriram", "Sriram Levan", "sriram.levan@imagnumhealth.com", "Administrator", hash_password(admin_pw), "ALL"),
            )
            log_audit(conn, "System", "Administrator", "System", "LIVE_INITIALIZED", "Admin Only", "Initialized clean Live environment with Administrator login only")
            return
        users = [
            ("admin.sriram", "Sriram Levan", "sriram.levan@imagnumhealth.com", "Administrator", hash_password(admin_pw), "ALL"),
            ("ops.maya", "Maya Patel", "maya.patel@imagnumhealth.com", "Operations Manager", hash_password("Ops@123"), "ALL"),
            ("sup.derek", "Derek Vance", "derek.vance@imagnumhealth.com", "Supervisor", hash_password("Sup@123"), "ALL"),
            ("ar.priya", "Priya Nair", "priya.nair@imagnumhealth.com", "AR Analyst", hash_password("Analyst@123"), "ALL"),
            ("exec.robert", "Robert Sterling", "robert.sterling@imagnumhealth.com", "Leadership", hash_password("Exec@123"), "ALL"),
        ]
        conn.executemany(
            "INSERT INTO users (username, full_name, email, role, password_hash, assigned_clients) VALUES (?, ?, ?, ?, ?, ?)",
            users,
        )

    if app_env == "live" or client_count > 0:
        return

    rng = random.Random(9050)
    today = date(2026, 12, 8)

    # 2. Seed 105 Clients (enterprise 100+ client support)
    specialties = [
        "Orthopedics",
        "Cardiology",
        "Oncology",
        "Multi-Specialty",
        "Radiology",
        "Ambulatory Surgery",
        "Gastroenterology",
        "Urgent Care",
        "Nephrology",
        "Behavioral Health",
    ]
    regions = ["Southwest", "Northeast", "Midwest", "Southeast", "West Coast"]
    ops_managers = ["Maya Patel", "Carlos Mendez", "Hannah Brooks", "Vikram Rao"]
    supervisors = ["Derek Vance", "Nisha Kapoor", "Trevor Hayes", "Elena Gomez", "Jordan Cole"]

    flagship_names = [
        "Apex Orthopedic & Spine Institute",
        "Heartland Cardiovascular Partners",
        "Summit Oncology & Infusion Network",
        "MetroHealth Multi-Specialty Group",
        "Pacific Coast Diagnostic Radiology",
        "LoneStar Ambulatory Surgery Center",
        "Beacon Gastroenterology Associates",
        "ClearView Urgent Care Alliance",
        "RenalCare Nephrology Specialists",
        "Harborview Behavioral Health Clinic",
        "Pinnacle Surgical & Trauma Group",
        "Vanguard Regional Medical Associates",
        "Crestline Women's Health Partners",
        "Meridian Neurology & Pain Center",
        "SilverOak Pulmonary & Sleep Clinic",
    ]

    prefixes = [
        "Cedar", "Oakridge", "Valley", "Horizon", "Lakeside", "Riverbend", "Sierra",
        "Keystone", "Prairie", "Liberty", "Atlantic", "Cascade", "Redwood", "BlueRidge",
        "Sunbelt", "Founders", "Cornerstone", "Unity", "Trinity", "MidState",
        "Bayside", "Highland", "Heritage", "Crossroads", "Evergreen", "NorthStar",
        "Bayshore", "Oakwood", "Ridgeview", "Westfield",
    ]
    suffixes = [
        "Medical Group", "Health Partners", "Care Network", "Specialty Clinic",
        "Physicians Alliance", "Surgery Center", "Diagnostics",
    ]

    client_rows = []
    for idx in range(1, 106):
        code = f"CLT-{idx:03d}"
        if idx <= len(flagship_names):
            name = flagship_names[idx - 1]
        else:
            p = prefixes[(idx - 1) % len(prefixes)]
            s = suffixes[((idx - 1) // len(prefixes)) % len(suffixes)]
            sp = specialties[(idx - 1) % len(specialties)]
            name = f"{p} {sp.split()[0]} {s}"
        specialty = specialties[(idx - 1) % len(specialties)]
        region = regions[(idx - 1) % len(regions)]
        ops_mgr = ops_managers[(idx - 1) % len(ops_managers)]
        sup = supervisors[(idx - 1) % len(supervisors)]
        high_dollar = 5000.0 if idx % 3 != 0 else 7500.0
        status = "Active" if idx <= 102 else "Onboarding"
        client_rows.append(
            (code, name, specialty, region, ops_mgr, sup, 5.0, high_dollar, 30, status)
        )

    conn.executemany(
        """
        INSERT INTO clients (
            client_code, client_name, specialty, region, ops_manager, supervisor,
            target_90_pct, high_dollar_threshold, tfl_warning_days, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        client_rows,
    )

    client_ids = [r[0] for r in conn.execute("SELECT id FROM clients ORDER BY id").fetchall()]

    # Seed initial aging upload batches (including Week-1 baseline for CLT-001 weekly comparison)
    batches = [
        ("BATCH-20261128-00", "Apex_Ortho_Week1_Prior_Aging.csv", client_ids[0], "Priya Nair", 38, 38, 0, 0, 215400.0, 46200.0, "Completed", "Week 1 prior baseline snapshot"),
        ("BATCH-20261201-01", "December_Enterprise_Master_Aging.xlsx", None, "Maya Patel", 860, 860, 0, 0, 0.0, 0.0, "Completed", "Initial monthly enterprise snapshot"),
        ("BATCH-20261205-02", "Apex_Ortho_Week2_Recent_Aging.csv", client_ids[0], "Priya Nair", 33, 33, 0, 0, 0.0, 0.0, "Completed", "Week 2 recent refresh"),
        ("BATCH-20261207-03", "Summit_Oncology_TFL_Audit.csv", client_ids[2], "Derek Vance", 36, 36, 0, 0, 0.0, 0.0, "Completed", "Pre-TFL targeted upload"),
    ]
    conn.executemany(
        """
        INSERT INTO aging_uploads (
            batch_code, file_name, client_id, uploaded_by, total_rows,
            inserted_rows, updated_rows, rejected_rows, total_ar_amount, ar_90_plus_amount, status, notes
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        batches,
    )
    batch_ids = [r[0] for r in conn.execute("SELECT id FROM aging_uploads ORDER BY id").fetchall()]

    # 3. Seed Claims across all 105 clients
    # Assign each client a risk profile so we get a realistic mix:
    # ~35% compliant (<=5%), ~35% watch (5-8%), ~30% critical (>8%)
    providers = [
        "Dr. Elena Vance", "Dr. Marcus Thorne", "Dr. Aisha Rahman",
        "Dr. Kevin O'Connor", "Dr. Sofia Morales", "Dr. Daniel Kim",
        "Dr. Rachel Foster", "Dr. Sanjay Gupta",
    ]
    locations = [
        "Main Campus Clinic", "North Surgical Pavilion", "Downtown Outpatient",
        "Westside Imaging Center", "South Regional Campus",
    ]
    collectors = [
        "Priya Nair", "Liam Carter", "Sofia Alvarez", "Noah Jenkins",
        "Ananya Sharma", "Ethan Brooks", "Chloe Bennett", "Marcus Wright",
    ]

    claims_to_insert: List[Tuple[Any, ...]] = []
    claim_seq = 10001
    client_totals: Dict[int, Tuple[float, float]] = {}

    for idx, cid in enumerate(client_ids):
        # Flagship clients get 28-36 claims; others get 8-12 claims
        num_claims = rng.randint(28, 36) if idx < 15 else rng.randint(8, 12)
        profile_mod = idx % 10
        if profile_mod in (0, 5):  # Critical > 7.5%
            prob_90_plus = 0.13
        elif profile_mod in (1, 3, 6, 8):  # Watch 5.1% - 7.4%
            prob_90_plus = 0.08
        else:  # Compliant <= 5%
            prob_90_plus = 0.035

        tot_ar = 0.0
        ar_90 = 0.0

        for c_i in range(num_claims):
            claim_id = f"CLM-26-{claim_seq}"
            mrn_chart = f"MRN-{100000 + claim_seq}"
            claim_seq += 1
            payer = PAYERS[(idx + c_i + rng.randint(0, 3)) % len(PAYERS)]
            provider = providers[(idx + c_i) % len(providers)]
            location = locations[(idx + c_i) % len(locations)]

            is_90_plus = rng.random() < prob_90_plus
            if is_90_plus:
                r_bucket = rng.random()
                if r_bucket < 0.52:
                    aging_days = rng.randint(91, 120)
                elif r_bucket < 0.84:
                    aging_days = rng.randint(121, 180)
                else:
                    aging_days = rng.randint(181, 295)
            else:
                r_cur = rng.random()
                if r_cur < 0.58:
                    aging_days = rng.randint(4, 30)
                elif r_cur < 0.84:
                    aging_days = rng.randint(31, 60)
                else:
                    aging_days = rng.randint(61, 90)

            bucket = bucket_from_days(aging_days)
            dos = (today - timedelta(days=aging_days)).isoformat()

            # Balanced dollar distribution so enterprise 90+ AR % lands around ~7.1% (and top 25 AI blitz drives toward <5%)
            if is_90_plus and rng.random() < 0.14:
                balance = round(rng.uniform(5200, 18500), 2)
            elif not is_90_plus and rng.random() < 0.22:
                balance = round(rng.uniform(5500, 26500), 2)
            else:
                balance = round(rng.uniform(950, 4800), 2)
            billed = round(balance * rng.uniform(1.15, 1.85), 2)

            # TFL logic using TFL Limit (90, 120, 180, 365) & DOS vs today + Status Code ('Yet to address' vs others)
            if aging_days >= 180 and rng.random() < 0.45:
                tfl_limit = 180
                tfl_days_remaining = -rng.randint(1, 35)
                if tfl_days_remaining < 0:
                    aging_days = tfl_limit + abs(tfl_days_remaining)
                    dos = (today - timedelta(days=aging_days)).isoformat()
            elif aging_days >= 91 and rng.random() < 0.38:
                tfl_limit = 120 if aging_days <= 120 else 180
                tfl_days_remaining = rng.randint(2, 15)
                dos = (today - timedelta(days=max(1, tfl_limit - tfl_days_remaining))).isoformat()
            elif aging_days >= 65 and rng.random() < 0.14:
                tfl_limit = 90
                tfl_days_remaining = rng.randint(4, 15)
                dos = (today - timedelta(days=max(1, tfl_limit - tfl_days_remaining))).isoformat()
            else:
                tfl_limit = 180 if aging_days < 150 else 365
                tfl_days_remaining = max(20, tfl_limit - aging_days)

            if is_90_plus:
                status_code = "Yet to address" if rng.random() < 0.28 else rng.choice(STATUS_CODES[:-2])
                action_code = rng.choice(ACTION_CODES)
            else:
                status_code = "Yet to address" if rng.random() < 0.15 else rng.choice(["CLEAN-IN-PROCESS", "PEND-REVIEW", "PR-1 Deductible", "CO-16 Missing Info"])
                action_code = rng.choice(["PAYER_CALL", "EOB_VERIFY", "REBILL", "CLIENT_INFO"])

            tfl_info = classify_tfl(dos, tfl_limit, status_code, fallback_aging_days=aging_days, ref_today=today)
            nearing_tfl = tfl_info["nearing_tfl"]
            exceeding_tfl = tfl_info["exceeding_tfl"]
            tfl_days_remaining = tfl_info["tfl_days_remaining"]
            tfl_status = tfl_info["tfl_status"]

            # Worked By & Inventory Status (No Touch vs In Progress vs Escalated vs Appeal Filed)
            if is_90_plus and rng.random() < 0.30:
                worked_by = ""
                last_touch = ""
                inv_status = "No Touch"
            elif not is_90_plus and rng.random() < 0.15:
                worked_by = ""
                last_touch = ""
                inv_status = "No Touch"
            else:
                worked_by = collectors[(idx + c_i) % len(collectors)]
                last_touch = (today - timedelta(days=rng.randint(1, 22))).isoformat()
                if exceeding_tfl or (nearing_tfl and balance >= 5000):
                    inv_status = rng.choice(["Escalated", "Appeal Filed", "In Progress"])
                elif is_90_plus:
                    inv_status = rng.choice(["In Progress", "Pending Payer", "Appeal Filed", "Escalated"])
                else:
                    inv_status = rng.choice(["In Progress", "Pending Payer", "Resolved"])

            if exceeding_tfl or (balance >= 10000 and is_90_plus) or (nearing_tfl and is_90_plus):
                priority = "Critical"
            elif is_90_plus or balance >= 5000:
                priority = "High"
            elif aging_days > 45:
                priority = "Medium"
            else:
                priority = "Low"

            batch_id = batch_ids[2] if idx == 0 else (batch_ids[3] if idx == 2 else batch_ids[1])
            claims_to_insert.append(
                (
                    claim_id, cid, mrn_chart, payer, provider, location, dos, billed, balance,
                    aging_days, bucket, worked_by, last_touch, priority, inv_status,
                    action_code, status_code, nearing_tfl, exceeding_tfl, tfl_limit, tfl_days_remaining, tfl_status, batch_id
                )
            )
            tot_ar += balance
            if aging_days > 90:
                ar_90 += balance
        client_totals[cid] = (round(tot_ar, 2), round(ar_90, 2))

    conn.executemany(
        """
        INSERT INTO claims (
            claim_id, client_id, mrn_chart, payer, provider, location, dos, billed_amount, claim_balance,
            aging_days, aging_bucket, worked_by, last_touch_date, priority, inventory_status,
            action_code, status_code, nearing_tfl, exceeding_tfl, tfl_limit, tfl_days_remaining, tfl_status, upload_batch_id
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        claims_to_insert,
    )

    # Update batch 1 summary & CLT-001 Week 2 batch summary + snapshots
    total_ent_ar = sum(v[0] for v in client_totals.values())
    total_ent_90 = sum(v[1] for v in client_totals.values())
    conn.execute(
        "UPDATE aging_uploads SET total_rows=?, inserted_rows=?, total_ar_amount=?, ar_90_plus_amount=? WHERE id=?",
        (len(claims_to_insert), len(claims_to_insert), round(total_ent_ar, 2), round(total_ent_90, 2), batch_ids[1]),
    )

    clt0_claims = conn.execute(
        "SELECT claim_id, client_id, mrn_chart, payer, aging_days, aging_bucket, claim_balance, inventory_status FROM claims WHERE client_id=?",
        (client_ids[0],),
    ).fetchall()
    clt0_tot = sum(float(r["claim_balance"]) for r in clt0_claims)
    clt0_90 = sum(float(r["claim_balance"]) for r in clt0_claims if r["aging_days"] > 90)
    conn.execute(
        "UPDATE aging_uploads SET total_rows=?, inserted_rows=?, total_ar_amount=?, ar_90_plus_amount=? WHERE id=?",
        (len(clt0_claims), len(clt0_claims), round(clt0_tot, 2), round(clt0_90, 2), batch_ids[2]),
    )

    # Week 2 snapshots (current CLT-001 claims)
    conn.executemany(
        """
        INSERT INTO upload_claim_snapshots (
            upload_batch_id, client_id, claim_id, mrn_chart, payer, aging_days, aging_bucket, claim_balance, inventory_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [(batch_ids[2], r["client_id"], r["claim_id"], r["mrn_chart"], r["payer"], r["aging_days"], r["aging_bucket"], r["claim_balance"], r["inventory_status"]) for r in clt0_claims],
    )
    # Week 1 snapshots = Week 2 claims (with -7 aging days) + 5 claims closed this week (3 in 90+ bucket, 2 in <90 bucket)
    week1_snaps = [
        (
            batch_ids[0], r["client_id"], r["claim_id"], r["mrn_chart"], r["payer"],
            max(1, r["aging_days"] - 7), bucket_from_days(max(1, r["aging_days"] - 7)),
            r["claim_balance"], r["inventory_status"],
        )
        for r in clt0_claims
    ]
    closed_demo = [
        (batch_ids[0], client_ids[0], "CLM-W1-CLS-901", "MRN-109901", "UnitedHealthcare", 142, "121-180", 14800.0, "In Progress"),
        (batch_ids[0], client_ids[0], "CLM-W1-CLS-902", "MRN-109902", "Aetna", 118, "91-120", 9650.0, "Escalated"),
        (batch_ids[0], client_ids[0], "CLM-W1-CLS-903", "MRN-109903", "Cigna", 195, "181-365", 11200.0, "Appeal Filed"),
        (batch_ids[0], client_ids[0], "CLM-W1-CLS-041", "MRN-109041", "BlueCross BlueShield", 54, "31-60", 3420.0, "In Progress"),
        (batch_ids[0], client_ids[0], "CLM-W1-CLS-042", "MRN-109042", "Medicare Part B", 28, "0-30", 1890.0, "Pending Payer"),
    ]
    week1_snaps.extend(closed_demo)
    w1_tot = sum(x[7] for x in week1_snaps)
    w1_90 = sum(x[7] for x in week1_snaps if x[5] > 90)
    conn.execute(
        "UPDATE aging_uploads SET total_rows=?, inserted_rows=?, total_ar_amount=?, ar_90_plus_amount=? WHERE id=?",
        (len(week1_snaps), len(week1_snaps), round(w1_tot, 2), round(w1_90, 2), batch_ids[0]),
    )
    conn.executemany(
        """
        INSERT INTO upload_claim_snapshots (
            upload_batch_id, client_id, claim_id, mrn_chart, payer, aging_days, aging_bucket, claim_balance, inventory_status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        week1_snaps,
    )

    # 4. Seed Findings (18 realistic RCM findings)
    finding_templates = [
        ("Surge in CO-197 Pre-Auth Denials on Surgical Implants", "Authorization", "Critical", 142500.0, "Open"),
        ("Unworked High-Dollar Oncology Infusion Backlog (>120 Days)", "Inventory Backlog", "Critical", 198400.0, "In Progress"),
        ("UnitedHealthcare Portal Batch Rejection Without Clearinghouse Alert", "Payer EDI", "High", 94200.0, "Open"),
        ("Missing Referring NPI on Diagnostic Radiology Claims (CO-16)", "Front-End Coding", "High", 67800.0, "Open"),
        ("Nearing Timely Filing Cluster on Aetna Out-of-Network Claims", "Timely Filing", "Critical", 118900.0, "Escalated"),
        ("Duplicate Bundling Edits (CO-97) on Pain Management Procedures", "Coding / Modifiers", "Medium", 48200.0, "In Progress"),
        ("Medicaid Secondary EOB Crossover Delay Exceeding 90 Days", "COB / Secondary", "High", 73400.0, "Open"),
        ("Unassigned No-Touch Inventory Spike After Clinic Onboarding", "Staffing / Routing", "High", 85600.0, "Open"),
        ("Cigna Medical Necessity Documentation Hold (CO-50)", "Clinical Appeal", "Critical", 112000.0, "In Progress"),
        ("Humana Medicare Advantage Capitation Misrouting", "Payer Enrollment", "Medium", 41900.0, "Resolved"),
        ("Zero-Touch High Dollar Claims Over $15K Lacking Supervisor Review", "SLA Governance", "Critical", 164000.0, "Open"),
        ("BCBS Retro-Auth Window Missed on Urgent Outpatient Procedures", "Timely Filing", "High", 59300.0, "Open"),
    ]
    finding_ids = []
    team_leads = ["Maya Patel", "Derek Vance", "Carlos Mendez", "Hannah Brooks", "Vikram Rao"]
    for i, (title, cat, sev, impact, status) in enumerate(finding_templates, start=1):
        cid = client_ids[(i * 3 - 3) % 15]
        sample_claim = conn.execute(
            "SELECT claim_id FROM claims WHERE client_id=? AND aging_days > 90 LIMIT 1", (cid,)
        ).fetchone()
        clm_ref = sample_claim[0] if sample_claim else ""
        owner = team_leads[i % len(team_leads)]
        trig_date = ""
        rem_cnt = 0
        if status in ("Open", "In Progress", "Escalated") and i <= 5:
            trig_offsets = {1: 8, 2: 15, 3: 22, 4: 30, 5: 3}
            trig_date = (today - timedelta(days=trig_offsets[i])).isoformat()
            rem_cnt = max(0, i - 1) if i <= 4 else 0
        f_code = f"FND-2026-{i:03d}"
        cur = conn.execute(
            """
            INSERT INTO findings (
                finding_code, client_id, claim_id, title, category, severity,
                ar_impact, owner, team_leader, status, description,
                email_triggered_date, reminder_count, ai_generated, created_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                f_code, cid, clm_ref, title, cat, sev, impact, owner, owner, status,
                f"Identified during Control Tower 90+ AR audit affecting ${impact:,.0f} across aged inventory.",
                trig_date, rem_cnt,
                1 if i % 3 == 0 else 0,
                "Maya Patel",
            ),
        )
        fid = cur.fetchone()[0]
        finding_ids.append(fid)
        if clm_ref:
            conn.execute(
                "INSERT INTO finding_claims (finding_id, claim_id) VALUES (?, ?) ON CONFLICT (finding_id, claim_id) DO NOTHING",
                (fid, clm_ref),
            )

    # 5. Seed RCAs (10 structured Root Cause Analyses)
    rca_data = [
        (finding_ids[0], client_ids[0], "UnitedHealthcare", "Prior Auth Workflow Gap",
         "1) Surgical schedulers bypassed auth check for add-on hardware codes. 2) Clearinghouse scrub lacked CPT-level auth rule.",
         "Deploy mandatory pre-bill CPT auth validation rule and retro-auth escalation desk within 48h.",
         "Automated EHR-to-Clearinghouse auth verification gate", "Derek Vance", "Approved"),
        (finding_ids[2], client_ids[6], "UnitedHealthcare", "EDI Clearinghouse Rejections",
         "1) 837P batch ACK 277CA warnings were not routed to AR queue. 2) Claims aged silently in No-Touch status.",
         "Configure daily 277CA rejection auto-ingestion into Control Tower No-Touch workqueue.",
         "Daily automated EDI reconciliation check", "Maya Patel", "Implemented"),
        (finding_ids[3], client_ids[9], "BlueCross BlueShield", "Demographic / Ordering Provider Gap",
         "1) Outpatient radiology orders lacked referring provider NPI. 2) Auto-resubmission failed without NPI.",
         "Mandate ordering NPI hard-stop at registration and batch-correct open CO-16 claims.",
         "Registration hard-stop in PM system", "Priya Nair", "In Review"),
        (finding_ids[4], client_ids[12], "Aetna", "Timely Filing SLA Blindspot",
         "1) Out-of-network appeals waited 65+ days for payer fax confirmation. 2) TFL alerts were only checked monthly.",
         "Activate Control Tower Nearing TFL 30-day automated escalation workflow and certified electronic appeals.",
         "Real-time TFL countdown alerts at 30/15/7 days", "Derek Vance", "Approved"),
        (finding_ids[8], client_ids[1], "Cigna", "Clinical Documentation Deficiency",
         "1) Operative notes and pathology reports were omitted from initial claim packet. 2) Payer issued CO-50 denials.",
         "Attach clinical summary automatically via payer portal for high-dollar procedures.",
         "Pre-submission clinical attachment checklist", "Ananya Sharma", "In Review"),
        (finding_ids[10], client_ids[3], "Medicare Part B", "Queue Prioritization Breakdown",
         "1) Analysts worked FIFO small balances while >$15K claims remained untouched for 30+ days.",
         "Enforce AI-weighted High Dollar + TFL priority routing in daily analyst workqueues.",
         "Supervisor daily High-Dollar No-Touch signoff", "Maya Patel", "Approved"),
    ]
    rca_ids = []
    for i, (fid, cid, payer, cat, why, plan, prev, owner, status) in enumerate(rca_data, start=1):
        t_date = (today + timedelta(days=7 * i)).isoformat()
        cur = conn.execute(
            """
            INSERT INTO rcas (
                rca_code, finding_id, client_id, payer, root_cause_category,
                why_summary, corrective_plan, preventive_control, owner, target_date, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (f"RCA-2026-{i:03d}", fid, cid, payer, cat, why, plan, prev, owner, t_date, status),
        )
        rca_ids.append(cur.fetchone()[0])

    # 6. Seed Actions (16 concrete corrective & claim-level actions)
    action_templates = [
        ("Submit L1 Clinical Appeal Packet for UHC CO-50 Cluster", "Clinical Appeal", "Critical", "Open", 48500.0, 3),
        ("Execute Retro-Auth Blitz on Apex Ortho 91-180 Day Claims", "Auth Recovery", "Critical", "In Progress", 64200.0, 5),
        ("Assign All 42 Unworked High-Dollar Claims to Senior Analysts", "Queue Rebalance", "High", "Open", 115000.0, 2),
        ("Escalate Aetna Nearing-TFL Claims to Payer Provider Relations", "Payer Escalation", "Critical", "In Progress", 78900.0, 4),
        ("Batch Rebill BCBS CO-16 Claims with Validated Referring NPI", "Clearinghouse Rebill", "High", "Completed", 41200.0, -2),
        ("Verify Medicare Secondary Crossover EOBs Across 18 Claims", "EOB Audit", "Medium", "Open", 29400.0, 10),
        ("Conduct Payer JOC Call with Cigna Regional Rep on Pending Appeals", "Payer JOC", "High", "In Progress", 83000.0, 6),
        ("Apply Modifier 59/XS Coding Audit on CO-97 Bundled Claims", "Coding Correction", "Medium", "Open", 34500.0, 9),
        ("Clear 7-Day TFL Emergency Queue Across Southwest Clients", "TFL Rescue", "Critical", "Open", 92000.0, 1),
        ("Automate 277CA Rejection Ingestion Alert Rule", "EDI Automation", "High", "Completed", 54000.0, -4),
        ("Client Billing Liaison Review for Unresolved PR-1 Deductibles", "Client Sync", "Low", "Open", 18700.0, 14),
        ("Supervisor Audit of No-Touch Claims > 120 Days", "QA Governance", "High", "In Progress", 67500.0, 4),
    ]
    for i, (title, atype, prio, status, exp_rec, due_offset) in enumerate(action_templates, start=1):
        cid = client_ids[(i - 1) % 12]
        fid = finding_ids[(i - 1) % len(finding_ids)]
        rid = rca_ids[(i - 1) % len(rca_ids)]
        owner = collectors[i % len(collectors)]
        due = (today + timedelta(days=due_offset)).isoformat()
        conn.execute(
            """
            INSERT INTO actions (
                action_code_ref, client_id, finding_id, rca_id, claim_id,
                title, action_type, priority, owner, due_date, status, expected_recovery, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"ACT-2026-{i:03d}", cid, fid, rid, "", title, atype, prio,
                owner, due, status, exp_rec,
                "Tracked in 90+ AR Control Tower SLA board.",
            ),
        )

    # 7. Seed Recoveries (30 historical & recent recovery postings)
    channels = ["Electronic Rebill", "Payer Appeal Won", "Payer Rep Escalation", "Retro-Auth Approved", "COB Crossover"]
    for i in range(1, 31):
        cid = client_ids[(i - 1) % 15]
        payer = PAYERS[i % len(PAYERS)]
        collector = collectors[i % len(collectors)]
        rdate = (today - timedelta(days=rng.randint(1, 45))).isoformat()
        exp_amt = round(rng.uniform(3200, 38000), 2)
        rec_amt = round(exp_amt * rng.uniform(0.76, 1.0), 2)
        chan = channels[i % len(channels)]
        conn.execute(
            """
            INSERT INTO recoveries (
                recovery_code, client_id, claim_id, payer, collector,
                recovery_date, expected_amount, recovered_amount, recovery_channel, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"REC-2026-{i:03d}", cid, f"CLM-26-{10000 + i * 7}", payer, collector,
                rdate, exp_amt, rec_amt, chan, f"Posted via {chan} remission ERA 835.",
            ),
        )

    # 8. Seed Email Escalation Repository (10 tracked escalations)
    esc_templates = [
        ("UnitedHealthcare", "provider.relations@uhc-payer.example", "Payer Relations Lead", "Level 2 - Payer JOC", "Escalated", 84200.0,
         "URGENT: Nearing TFL & High-Dollar CO-197 Batch Escalation — Apex Orthopedic"),
        ("Aetna", "escalations@aetna-claims.example", "Claims Escalation Desk", "Level 3 - Executive", "Awaiting Response", 118900.0,
         "CRITICAL TFL ALERT (<14 Days): 14 Claims Pending Clinical Review — Crestline Partners"),
        ("Cigna", "medical.appeals@cigna-ops.example", "Medical Director Review", "Level 2 - Payer JOC", "Resolved", 52400.0,
         "Batch Clinical Attachment Submission for CO-50 Orthopedic Spine Claims"),
        ("BlueCross BlueShield", "rcm.ops@apexortho.example", "Client Practice Admin", "Level 1 - Client Ops", "Sent", 39100.0,
         "Action Needed: Missing Referring NPI & Signed Orders for 90+ Radiology Backlog"),
        ("Humana", "ma.providerops@humana.example", "MA Ops Escalation", "Level 2 - Payer JOC", "Sent", 46800.0,
         "Reconsideration Request: Capitation Misrouting on Outpatient Diagnostic Claims"),
        ("Medicare Part B", "mac.appeals@novitas-med.example", "MAC Redetermination", "Level 3 - Executive", "Awaiting Response", 71300.0,
         "Formal Redetermination Packet: High-Dollar Inpatient-to-Outpatient Split Billing"),
    ]
    for i, (payer, email, role, lvl, status, risk, subj) in enumerate(esc_templates, start=1):
        cid = client_ids[(i - 1) % 10]
        sla_due = (today + timedelta(days=3 + i)).isoformat()
        body = (
            f"Dear {role},\n\n"
            f"We are escalating ${risk:,.2f} in 90+ aged claims with {payer} that are approaching Timely Filing "
            f"or exceed our High-Dollar SLA threshold.\n\n"
            f"Requested Resolution: Expedited claims adjudication and confirmation reference within 5 business days.\n\n"
            f"Regards,\niMagnum 90+ AR Control Tower Operations"
        )
        conn.execute(
            """
            INSERT INTO escalations (
                escalation_code, client_id, claim_id, payer, recipient_email,
                recipient_role, subject, email_body, escalation_level, ar_at_risk, status, sla_due_date, sent_by
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                f"ESC-2026-{i:03d}", cid, "", payer, email, role, subj, body, lvl,
                risk, status, sla_due, "Maya Patel",
            ),
        )

    # 9. Seed Monthly Enterprise Trajectory (Jul 2026 - Dec 2026 showing improvement toward <5%)
    months = [
        ("2026-07", total_ent_ar * 1.06, total_ent_ar * 0.118, 11.1, 412000.0),
        ("2026-08", total_ent_ar * 1.04, total_ent_ar * 0.104, 10.0, 488000.0),
        ("2026-09", total_ent_ar * 1.03, total_ent_ar * 0.094, 9.1, 535000.0),
        ("2026-10", total_ent_ar * 1.01, total_ent_ar * 0.083, 8.2, 610000.0),
        ("2026-11", total_ent_ar * 1.00, total_ent_ar * 0.075, 7.5, 675000.0),
        ("2026-12", round(total_ent_ar, 2), round(total_ent_90, 2), round((total_ent_90 / max(total_ent_ar, 1.0)) * 100, 2), 742000.0),
    ]
    for m_lbl, t_ar, a90, pct, rec in months:
        conn.execute(
            """
            INSERT INTO monthly_trends (month_label, client_id, total_ar, ar_90_plus, pct_90_plus, recovered_amount)
            VALUES (?, NULL, ?, ?, ?, ?)
            """,
            (m_lbl, round(t_ar, 2), round(a90, 2), round(pct, 2), rec),
        )

    # 10. Seed Audit Logs
    audit_entries = [
        ("Sriram Levan", "Administrator", "System", "SEED_INITIALIZED", "105 Clients", "Initialized enterprise Control Tower with 105 clients"),
        ("Maya Patel", "Operations Manager", "Aging Upload", "BATCH_UPLOAD", "BATCH-20261201-01", "Uploaded December enterprise master aging snapshot"),
        ("Derek Vance", "Supervisor", "RCA Management", "RCA_APPROVED", "RCA-2026-001", "Approved prior-auth preventive gate for Apex Orthopedic"),
        ("Priya Nair", "AR Analyst", "Action Tracker", "ACTION_COMPLETED", "ACT-2026-005", "Batch rebilled BCBS CO-16 claims with validated referring NPI"),
        ("Maya Patel", "Operations Manager", "Email Escalations", "ESCALATION_SENT", "ESC-2026-002", "Sent Level 3 TFL alert to Aetna Claims Escalation Desk"),
    ]
    for actor, role, mod, act, ref, det in audit_entries:
        log_audit(conn, actor, role, mod, act, ref, det)


def sync_current_month_trend(conn: sqlite3.Connection) -> None:
    """Upsert the current month's trajectory point from live claims & recoveries."""
    month_label = datetime.now().strftime("%Y-%m")
    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(claim_balance), 0) AS total_ar,
            COALESCE(SUM(CASE WHEN aging_days > 90 THEN claim_balance ELSE 0 END), 0) AS ar_90_plus
        FROM claims
        WHERE inventory_status != 'Resolved'
        """
    ).fetchone()
    tot = float(row["total_ar"])
    a90 = float(row["ar_90_plus"])
    pct = round((a90 / tot * 100.0), 2) if tot > 0 else 0.0
    rec = float(conn.execute("SELECT COALESCE(SUM(recovered_amount), 0) FROM recoveries").fetchone()[0])

    existing = conn.execute(
        "SELECT id FROM monthly_trends WHERE month_label = ? AND client_id IS NULL",
        (month_label,),
    ).fetchone()
    if existing:
        conn.execute(
            "UPDATE monthly_trends SET total_ar=?, ar_90_plus=?, pct_90_plus=?, recovered_amount=? WHERE id=?",
            (round(tot, 2), round(a90, 2), pct, round(rec, 2), existing["id"]),
        )
    else:
        conn.execute(
            "INSERT INTO monthly_trends (month_label, client_id, total_ar, ar_90_plus, pct_90_plus, recovered_amount) VALUES (?, NULL, ?, ?, ?, ?)",
            (month_label, round(tot, 2), round(a90, 2), pct, round(rec, 2)),
        )


def build_claim_where(filters: Dict[str, Any], include_resolved: bool = False) -> Tuple[str, List[Any]]:
    """Build parameterized WHERE clause supporting all 10 BRD filters + queue/search."""
    clauses = ["1=1"]
    params: List[Any] = []

    if not include_resolved and not filters.get("inventory_status"):
        clauses.append("c.inventory_status != 'Resolved'")

    if filters.get("client_id"):
        clauses.append("c.client_id = ?")
        params.append(int(filters["client_id"]))
    elif filters.get("client"):
        clauses.append("cl.client_name = ?")
        params.append(filters["client"])

    if filters.get("payer"):
        clauses.append("c.payer = ?")
        params.append(filters["payer"])
    if filters.get("provider"):
        clauses.append("c.provider = ?")
        params.append(filters["provider"])
    if filters.get("location"):
        clauses.append("c.location = ?")
        params.append(filters["location"])
    if filters.get("collector"):
        if filters["collector"] == "Unassigned":
            clauses.append("(c.worked_by = '' OR c.worked_by IS NULL)")
        else:
            clauses.append("c.worked_by = ?")
            params.append(filters["collector"])
    if filters.get("priority"):
        clauses.append("c.priority = ?")
        params.append(filters["priority"])
    if filters.get("status_code"):
        clauses.append("c.status_code = ?")
        params.append(filters["status_code"])
    if filters.get("action_code"):
        clauses.append("c.action_code = ?")
        params.append(filters["action_code"])
    if filters.get("aging_bucket"):
        b_val = filters["aging_bucket"].strip()
        if b_val in ("90+", "90"):
            clauses.append("c.aging_days > 90")
        else:
            clauses.append("c.aging_bucket = ?")
            params.append(b_val)
    if filters.get("inventory_status"):
        clauses.append("c.inventory_status = ?")
        params.append(filters["inventory_status"])

    queue = filters.get("queue")
    if queue == "high_dollar":
        clauses.append("c.claim_balance >= cl.high_dollar_threshold")
        clauses.append("LOWER(TRIM(c.status_code)) = 'yet to address'")
    elif queue == "no_touch":
        clauses.append("LOWER(TRIM(c.status_code)) = 'yet to address'")
    elif queue == "nearing_tfl":
        clauses.append("c.nearing_tfl = 1")
    elif queue == "exceeding_tfl":
        clauses.append("c.exceeding_tfl = 1")
    elif queue == "tfl_all":
        clauses.append("(c.nearing_tfl = 1 OR c.exceeding_tfl = 1)")
    elif queue == "tfl_exceeded_no_followup":
        clauses.append("c.tfl_status = 'TFL Exceeded (No followup happen)'")
    elif queue == "tfl_exceeded_followup":
        clauses.append("c.tfl_status = 'TFL Exceeded (Already followup happen)'")
    elif queue == "tfl_nearing_no_followup":
        clauses.append("c.tfl_status = 'Nearing TFL (No followup happen)'")
    elif queue == "tfl_nearing_followup":
        clauses.append("c.tfl_status = 'Nearing TFL (Already followup happen)'")
    elif queue == "90_plus":
        clauses.append("c.aging_days > 90")

    if filters.get("tfl_status"):
        clauses.append("c.tfl_status = ?")
        params.append(filters["tfl_status"])

    if filters.get("hide_moved_findings") in ("1", "true", "yes"):
        clauses.append(
            "NOT EXISTS (SELECT 1 FROM finding_claims fc JOIN findings fn ON fn.id = fc.finding_id WHERE fc.claim_id = c.claim_id AND fn.status NOT IN ('Completed', 'Resolved'))"
        )

    if filters.get("search"):
        q = f"%{filters['search'].strip().lower()}%"
        clauses.append(
            "(LOWER(c.claim_id) LIKE ? OR LOWER(c.mrn_chart) LIKE ? OR LOWER(c.cpt_code) LIKE ? OR LOWER(c.payer) LIKE ? OR LOWER(cl.client_name) LIKE ? OR LOWER(c.status_code) LIKE ? OR LOWER(c.worked_by) LIKE ?)"
        )
        params.extend([q, q, q, q, q, q, q])

    return " AND ".join(clauses), params
