"""
مخطط قاعدة البيانات المحلية SQLite 3 لمنصة Onyx AI Governance Platform (V1).
يدعم تفعيل المفاتيح الأجنبية ووضع WAL عند كل اتصال، مع تهيئة أولية (Idempotent Seed).
"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import bcrypt

import config


def utc_now_iso() -> str:
    """إرجاع التوقيت الحالي بصيغة ISO-8601."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_connection(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """
    فتح اتصال SQLite 3 مع تفعيل PRAGMA foreign_keys = ON و PRAGMA journal_mode = WAL.
    """
    config.ensure_storage_dirs()
    target_path = Path(db_path) if db_path is not None else config.DB_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(target_path), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('uploader', 'hr_manager')),
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cycles_archive (
    cycle_id TEXT PRIMARY KEY,
    start_date TEXT NOT NULL,
    end_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('OPEN', 'CLOSED')),
    closed_at TEXT,
    closed_by INTEGER REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS upload_calendar_logs (
    log_id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id TEXT NOT NULL REFERENCES cycles_archive(cycle_id),
    work_date TEXT NOT NULL,
    uploaded_by INTEGER NOT NULL REFERENCES users(user_id),
    uploaded_at TEXT NOT NULL,
    is_locked INTEGER NOT NULL DEFAULT 1,
    encrypted_file_path TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    record_count INTEGER NOT NULL,
    upload_status TEXT NOT NULL CHECK(upload_status IN ('ON_TIME', 'LATE')),
    UNIQUE(cycle_id, work_date)
);

CREATE TABLE IF NOT EXISTS daily_snapshots (
    snapshot_id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id TEXT NOT NULL REFERENCES cycles_archive(cycle_id),
    work_date TEXT NOT NULL,
    emp_id TEXT NOT NULL,
    branch TEXT NOT NULL,
    department TEXT NOT NULL,
    job_role TEXT NOT NULL,
    attendance_status TEXT NOT NULL,
    check_in_time TEXT,
    check_out_time TEXT,
    delay_minutes REAL NOT NULL DEFAULT 0.0,
    overtime_hours REAL NOT NULL DEFAULT 0.0,
    biometric_source TEXT,
    row_sha256 TEXT NOT NULL,
    UNIQUE(cycle_id, work_date, emp_id)
);

CREATE TABLE IF NOT EXISTS retro_modifications (
    mod_id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id TEXT NOT NULL REFERENCES cycles_archive(cycle_id),
    emp_id TEXT NOT NULL,
    work_date TEXT NOT NULL,
    detected_at TEXT NOT NULL,
    field_changed TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT,
    modified_by_onyx TEXT,
    classification TEXT NOT NULL CHECK(classification IN ('RETRO_MOD', 'LATE_SYNC')),
    hr_decision TEXT NOT NULL DEFAULT 'PENDING' CHECK(hr_decision IN ('PENDING', 'APPROVED', 'REJECTED')),
    hr_reason TEXT,
    decided_at TEXT,
    estimated_financial_impact REAL NOT NULL DEFAULT 0.0,
    valuation_mode TEXT NOT NULL DEFAULT 'ESTIMATED' CHECK(valuation_mode IN ('ESTIMATED', 'EXACT'))
);

CREATE TABLE IF NOT EXISTS deviations_log (
    dev_id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id TEXT NOT NULL REFERENCES cycles_archive(cycle_id),
    emp_id TEXT NOT NULL,
    work_date TEXT NOT NULL,
    branch TEXT NOT NULL,
    department TEXT NOT NULL,
    source TEXT NOT NULL CHECK(source IN ('RULE', 'AI_ISOLATION_FOREST', 'REJECTED_MOD')),
    severity TEXT NOT NULL CHECK(severity IN ('CRITICAL', 'MEDIUM')),
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPEN' CHECK(status IN ('OPEN', 'RESOLVED')),
    estimated_financial_impact REAL NOT NULL DEFAULT 0.0,
    linked_mod_id INTEGER REFERENCES retro_modifications(mod_id),
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wage_reference (
    ref_id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_type TEXT NOT NULL CHECK(ref_type IN ('ROLE_ESTIMATE', 'EMP_EXACT')),
    ref_key TEXT NOT NULL UNIQUE,
    daily_rate REAL NOT NULL,
    hourly_rate REAL NOT NULL,
    overtime_multiplier REAL NOT NULL DEFAULT 1.5,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS system_audit_logs (
    audit_id INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_user_id INTEGER REFERENCES users(user_id),
    action_type TEXT NOT NULL,
    target_ref TEXT,
    details TEXT,
    created_at TEXT NOT NULL
);
"""


def log_audit_event(
    conn: sqlite3.Connection,
    actor_user_id: Optional[int],
    action_type: str,
    target_ref: str = "",
    details: str = "",
) -> None:
    """إضافة سجل تدقيق غير قابل للحذف (Append-Only) في system_audit_logs."""
    conn.execute(
        """
        INSERT INTO system_audit_logs (actor_user_id, action_type, target_ref, details, created_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        (actor_user_id, action_type, target_ref, details, utc_now_iso()),
    )


def seed_initial_data(conn: sqlite3.Connection) -> None:
    """
    تهيئة أولية متكررة بأمان (Idempotent Seed):
    - دورة نشطة Cycle_2026_12 (2026-11-21 إلى 2026-12-20)
    - متوسطات الأجور التقديرية للفئات الوظيفية
    - حسابا uploader و hr_manager بكلمات مرور مشفرة بـ bcrypt
    """
    now = utc_now_iso()

    # 1. المستخدمون الافتراضيون
    for username, raw_password, role in config.DEFAULT_SEED_USERS:
        existing = conn.execute(
            "SELECT user_id FROM users WHERE username = ?", (username,)
        ).fetchone()
        if existing is None:
            pw_hash = bcrypt.hashpw(
                raw_password.encode("utf-8"),
                bcrypt.gensalt(rounds=config.BCRYPT_ROUNDS),
            ).decode("utf-8")
            conn.execute(
                """
                INSERT INTO users (username, password_hash, role, is_active, created_at)
                VALUES (?, ?, ?, 1, ?)
                """,
                (username, pw_hash, role, now),
            )

    # 2. الدورة النشطة الافتراضية
    existing_cycle = conn.execute(
        "SELECT cycle_id FROM cycles_archive WHERE cycle_id = ?",
        (config.DEFAULT_CYCLE_ID,),
    ).fetchone()
    if existing_cycle is None:
        conn.execute(
            """
            INSERT INTO cycles_archive (cycle_id, start_date, end_date, status, closed_at, closed_by)
            VALUES (?, ?, ?, 'OPEN', NULL, NULL)
            """,
            (config.DEFAULT_CYCLE_ID, config.DEFAULT_CYCLE_START, config.DEFAULT_CYCLE_END),
        )

    # 3. متوسطات الأجور التقديرية للفئات الوظيفية
    for role_name, (daily_rate, hourly_rate) in config.DEFAULT_ROLE_ESTIMATES.items():
        conn.execute(
            """
            INSERT OR IGNORE INTO wage_reference
                (ref_type, ref_key, daily_rate, hourly_rate, overtime_multiplier, updated_at)
            VALUES ('ROLE_ESTIMATE', ?, ?, ?, ?, ?)
            """,
            (role_name, daily_rate, hourly_rate, config.OVERTIME_MULTIPLIER, now),
        )

    conn.commit()


def init_db(db_path: Optional[Path] = None) -> sqlite3.Connection:
    """تهيئة الجداول الثمانية والبيانات الأولية وإرجاع اتصال نشط."""
    conn = get_connection(db_path)
    conn.executescript(SCHEMA_SQL)
    seed_initial_data(conn)
    return conn
