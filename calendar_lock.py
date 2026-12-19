"""
محرك قفل التقويم اليومي (21 إلى 20) وإدارة الرفع اليومي وفك القفل الحصري لمدير الموارد البشرية.
"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import config
from connectors.excel_connector import parse_and_validate_attendance_file
from database.schema import log_audit_event
from engine.ai_auditor import run_daily_audit
from engine.exceptions import DayLockedError
from security.auth import require_role
from security.crypto_vault import compute_row_sha256, encrypt_and_store_file


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def upload_daily_baseline(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    raw_bytes: bytes,
    filename: str,
    expected_work_date: Optional[str] = None,
    vault_dir: Optional[Path] = None,
    key_path: Optional[Path] = None,
    invalid_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    رفع الكشف اليومي الأساسي (01_Daily_Baseline):
    - التحقق من أن اليوم غير مقفل (DayLockedError).
    - استيعاب والتحقق من الملف عبر excel_connector.
    - تشفير الملف وحفظه في الخزنة (AES-256-GCM).
    - حفظ اللقطات في daily_snapshots مع row_sha256.
    - قفل اليوم في upload_calendar_logs.
    - تشغيل التدقيق اليومي الفوري.
    """
    df, _ = parse_and_validate_attendance_file(
        raw_bytes, filename, invalid_dir=invalid_dir
    )

    unique_dates = df["work_date"].unique().tolist()
    work_date = expected_work_date or str(unique_dates[0])

    # التحقق من حالة القفل في التقويم
    existing_log = conn.execute(
        """
        SELECT log_id, is_locked
        FROM upload_calendar_logs
        WHERE cycle_id = ? AND work_date = ?
        """,
        (cycle_id, work_date),
    ).fetchone()

    if existing_log is not None and int(existing_log["is_locked"]) == 1:
        raise DayLockedError(
            f"اليوم {work_date} مقفل بالفعل في الدورة {cycle_id}. لا يمكن الاستبدال إلا بعد فك القفل من مدير الموارد البشرية."
        )

    # تشفير الملف وحفظه في الخزنة
    enc_path, file_sha256 = encrypt_and_store_file(
        raw_bytes,
        cycle_id=cycle_id,
        work_date=work_date,
        vault_dir=vault_dir,
        key_path=key_path,
    )

    # في حال كان اليوم مفتوحاً بعد hr_unlock_day، نحذف اللقطات القديمة لهذا اليوم قبل إعادة الإدراج
    if existing_log is not None and int(existing_log["is_locked"]) == 0:
        conn.execute(
            "DELETE FROM daily_snapshots WHERE cycle_id = ? AND work_date = ?",
            (cycle_id, work_date),
        )
        conn.execute(
            "DELETE FROM upload_calendar_logs WHERE log_id = ?",
            (existing_log["log_id"],),
        )

    # إدراج اللقطات اليومية مع row_sha256
    for _, row in df.iterrows():
        row_dict = {
            "cycle_id": cycle_id,
            "work_date": str(row["work_date"]),
            "emp_id": str(row["emp_id"]),
            "branch": str(row["branch"]),
            "department": str(row["department"]),
            "job_role": str(row["job_role"]),
            "attendance_status": str(row["attendance_status"]),
            "check_in_time": str(row["check_in_time"]),
            "check_out_time": str(row["check_out_time"]),
            "delay_minutes": float(row["delay_minutes"]),
            "overtime_hours": float(row["overtime_hours"]),
            "biometric_source": str(row["biometric_source"]),
        }
        r_hash = compute_row_sha256(row_dict)
        conn.execute(
            """
            INSERT INTO daily_snapshots
                (cycle_id, work_date, emp_id, branch, department, job_role,
                 attendance_status, check_in_time, check_out_time,
                 delay_minutes, overtime_hours, biometric_source, row_sha256)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                row_dict["cycle_id"],
                row_dict["work_date"],
                row_dict["emp_id"],
                row_dict["branch"],
                row_dict["department"],
                row_dict["job_role"],
                row_dict["attendance_status"],
                row_dict["check_in_time"],
                row_dict["check_out_time"],
                row_dict["delay_minutes"],
                row_dict["overtime_hours"],
                row_dict["biometric_source"],
                r_hash,
            ),
        )

    # تحديد حالة الرفع (ON_TIME أو LATE) مقارنة بتاريخ اليوم الفعلي
    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    upload_status = "ON_TIME" if work_date >= today_str else "LATE"

    conn.execute(
        """
        INSERT INTO upload_calendar_logs
            (cycle_id, work_date, uploaded_by, uploaded_at, is_locked,
             encrypted_file_path, file_sha256, record_count, upload_status)
        VALUES (?, ?, ?, ?, 1, ?, ?, ?, ?)
        """,
        (
            cycle_id,
            work_date,
            actor_user["user_id"],
            _utc_now(),
            enc_path,
            file_sha256,
            len(df),
            upload_status,
        ),
    )

    log_audit_event(
        conn,
        actor_user["user_id"],
        "DAILY_BASELINE_UPLOADED",
        f"{cycle_id}:{work_date}",
        f"تم رفع وتشفير {len(df)} سجل ليوم {work_date} (SHA-256: {file_sha256[:16]}...).",
    )
    conn.commit()

    # تشغيل التدقيق اليومي الفوري
    deviations = run_daily_audit(conn, cycle_id, work_date, df)

    return {
        "cycle_id": cycle_id,
        "work_date": work_date,
        "record_count": len(df),
        "upload_status": upload_status,
        "file_sha256": file_sha256,
        "encrypted_file_path": enc_path,
        "deviations_count": len(deviations),
    }


def hr_unlock_day(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    work_date: str,
    reason: str,
) -> None:
    """
    فك قفل يوم في التقويم (حصري لمدير الموارد البشرية):
    - يتحقق من الصلاحية (PermissionDeniedError).
    - يشترط مبرراً لا يقل عن 5 أحرف.
    - يوثق البصمة السابقة في system_audit_logs.
    """
    require_role(actor_user, "hr_manager")

    clean_reason = (reason or "").strip()
    if len(clean_reason) < 5:
        raise ValueError("يجب إدخال مبرر واضح لفك القفل (5 أحرف على الأقل).")

    log_row = conn.execute(
        """
        SELECT log_id, file_sha256, is_locked
        FROM upload_calendar_logs
        WHERE cycle_id = ? AND work_date = ?
        """,
        (cycle_id, work_date),
    ).fetchone()

    if log_row is None:
        raise ValueError(f"لا يوجد سجل مرفوع لليوم {work_date} في الدورة {cycle_id}.")

    conn.execute(
        "UPDATE upload_calendar_logs SET is_locked = 0 WHERE log_id = ?",
        (log_row["log_id"],),
    )
    log_audit_event(
        conn,
        actor_user["user_id"],
        "HR_UNLOCK_DAY",
        f"{cycle_id}:{work_date}",
        f"فك قفل اليوم {work_date}. البصمة السابقة: {log_row['file_sha256']}. المبرر: {clean_reason}",
    )
    conn.commit()
