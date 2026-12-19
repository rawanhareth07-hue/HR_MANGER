"""
محرك النسخ الاحتياطي الآمن (sqlite3.Connection.backup + encrypted_vault)
وإغلاق وأرشفة الدورة الإدارية وفتح الدورة التالية تلقائياً.
"""
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import config
from database.schema import log_audit_event
from security.auth import require_role


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def create_full_backup(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    backups_dir: Optional[Path] = None,
    vault_dir: Optional[Path] = None,
) -> Path:
    """
    إنشاء نسخة احتياطية آمنة من قاعدة البيانات عبر sqlite3.Connection.backup()
    ونسخ مجلد الخزنة المشفرة encrypted_vault/.
    """
    require_role(actor_user, "hr_manager")
    config.ensure_storage_dirs()

    target_backups = Path(backups_dir) if backups_dir is not None else config.BACKUPS_DIR
    target_vault = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    dest_dir = target_backups / f"backup_{ts}"
    dest_dir.mkdir(parents=True, exist_ok=True)

    db_backup_path = dest_dir / "onyx_governance_backup.db"
    dest_conn = sqlite3.connect(str(db_backup_path))
    try:
        conn.backup(dest_conn)
    finally:
        dest_conn.close()

    if target_vault.exists():
        shutil.copytree(target_vault, dest_dir / "encrypted_vault", dirs_exist_ok=True)

    log_audit_event(
        conn,
        actor_user["user_id"],
        "SYSTEM_BACKUP_CREATED",
        str(dest_dir),
        f"تم إنشاء نسخة احتياطية كاملة في {dest_dir}.",
    )
    conn.commit()
    return dest_dir


def _compute_next_cycle(end_date_str: str) -> Tuple[str, str, str]:
    """حساب معرف وتواريخ الدورة التالية (21 إلى 20)."""
    end_dt = datetime.strptime(end_date_str, "%Y-%m-%d")
    next_start = f"{end_dt.year:04d}-{end_dt.month:02d}-{config.CYCLE_START_DAY:02d}"

    if end_dt.month == 12:
        next_year = end_dt.year + 1
        next_month = 1
    else:
        next_year = end_dt.year
        next_month = end_dt.month + 1

    next_end = f"{next_year:04d}-{next_month:02d}-{config.CYCLE_END_DAY:02d}"
    next_cycle_id = f"Cycle_{next_year:04d}_{next_month:02d}"
    return next_cycle_id, next_start, next_end


def close_and_rollover_cycle(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    confirmation_code: str,
) -> str:
    """
    إغلاق وأرشفة الدورة الحالية في cycles_archive وفتح الدورة التالية تلقائياً.
    يتطلب كتابة رمز الدورة للتأكيد.
    """
    require_role(actor_user, "hr_manager")

    if (confirmation_code or "").strip() != cycle_id:
        raise ValueError("رمز التأكيد المدخل لا يطابق رمز الدورة الحالية.")

    cycle = conn.execute(
        "SELECT * FROM cycles_archive WHERE cycle_id = ?", (cycle_id,)
    ).fetchone()
    if cycle is None:
        raise ValueError(f"الدورة {cycle_id} غير موجودة.")
    if cycle["status"] == "CLOSED":
        raise ValueError(f"الدورة {cycle_id} مغلقة بالفعل.")

    now = _utc_now()
    conn.execute(
        """
        UPDATE cycles_archive
        SET status = 'CLOSED', closed_at = ?, closed_by = ?
        WHERE cycle_id = ?
        """,
        (now, actor_user["user_id"], cycle_id),
    )

    next_id, next_start, next_end = _compute_next_cycle(cycle["end_date"])
    existing_next = conn.execute(
        "SELECT cycle_id FROM cycles_archive WHERE cycle_id = ?", (next_id,)
    ).fetchone()
    if existing_next is None:
        conn.execute(
            """
            INSERT INTO cycles_archive (cycle_id, start_date, end_date, status, closed_at, closed_by)
            VALUES (?, ?, ?, 'OPEN', NULL, NULL)
            """,
            (next_id, next_start, next_end),
        )

    log_audit_event(
        conn,
        actor_user["user_id"],
        "CYCLE_CLOSED_ROLLOVER",
        cycle_id,
        f"تم إغلاق الدورة {cycle_id} وفتح الدورة الجديدة {next_id} ({next_start} إلى {next_end}).",
    )
    conn.commit()
    return next_id
