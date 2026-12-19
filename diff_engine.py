"""
محرك المطابقة التراكمية (Diff Engine) وكشف التعديلات اللاحقة (RETRO_MOD)
واستكمال الفروع المنقطعة (LATE_SYNC) والسلال المالية الثلاث.
"""
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import config
from connectors.excel_connector import parse_and_validate_attendance_file
from database.schema import log_audit_event
from engine.ai_auditor import calculate_financial_impact, get_valuation_mode
from engine.exceptions import TamperDetectedError
from security.auth import require_role
from security.crypto_vault import compute_row_sha256


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def _normalize_val(field: str, val: Any) -> str:
    if field in ("delay_minutes", "overtime_hours"):
        try:
            return f"{float(val or 0.0):.2f}"
        except (TypeError, ValueError):
            return "0.00"
    return str(val or "").strip()


def _is_late_sync_baseline(baseline_row: sqlite3.Row) -> bool:
    """تحديد ما إذا كان السجل الأصلي يمثل انقطاع بصمة/فرع منقطع (LATE_SYNC)."""
    status = str(baseline_row["attendance_status"] or "")
    check_in = str(baseline_row["check_in_time"] or "").strip()
    if check_in == "" and any(
        kw in status for kw in ("انقطاع", "مفقود", "بدون بصمة", "offline")
    ):
        return True
    return False


def compare_updated_report(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    raw_bytes: bytes,
    filename: str,
    invalid_dir: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    مقارنة الكشف المحدّث التراكمي (02_Updated_Compare) مع اللقطات اليومية الموثقة:
    - التحقق من row_sha256 لكل صف مطابق في daily_snapshots.
    - فصل ذكي بين LATE_SYNC و RETRO_MOD.
    - منع تكرار نفس التعديل عند إعادة رفع كشف محدّث لاحقاً.
    """
    require_role(actor_user, "hr_manager")

    df, _ = parse_and_validate_attendance_file(
        raw_bytes, filename, invalid_dir=invalid_dir
    )

    prefer_exact = get_valuation_mode(conn) == "EXACT"
    now = _utc_now()

    retro_count = 0
    late_sync_count = 0
    skipped_duplicates = 0

    for _, row in df.iterrows():
        emp_id = str(row["emp_id"])
        work_date = str(row["work_date"])

        baseline = conn.execute(
            """
            SELECT * FROM daily_snapshots
            WHERE cycle_id = ? AND work_date = ? AND emp_id = ?
            """,
            (cycle_id, work_date, emp_id),
        ).fetchone()

        if baseline is None:
            continue

        # التحقق من سلامة row_sha256 قبل المطابقة
        if compute_row_sha256(dict(baseline)) != baseline["row_sha256"]:
            raise TamperDetectedError(
                f"تم اكتشاف عبث ببصمة السجل الأصلي للموظف {emp_id} بتاريخ {work_date}."
            )

        classification = "LATE_SYNC" if _is_late_sync_baseline(baseline) else "RETRO_MOD"
        modified_by_onyx = str(row.get("modified_by", "") or "Onyx Pro")

        for field in config.DIFF_TRACKED_FIELDS:
            old_val = _normalize_val(field, baseline[field])
            new_val = _normalize_val(field, row.get(field, ""))

            if old_val == new_val:
                continue

            # منع تكرار نفس التعديل إذا رُصد مسبقاً
            dup = conn.execute(
                """
                SELECT mod_id FROM retro_modifications
                WHERE cycle_id = ? AND emp_id = ? AND work_date = ?
                  AND field_changed = ? AND old_value = ? AND new_value = ?
                """,
                (cycle_id, emp_id, work_date, field, old_val, new_val),
            ).fetchone()
            if dup is not None:
                skipped_duplicates += 1
                continue

            # حساب الأثر المالي للتعديل
            impact = 0.0
            mode = "ESTIMATED"
            if field == "overtime_hours":
                diff_ot = abs(float(new_val) - float(old_val))
                impact, mode = calculate_financial_impact(
                    conn, emp_id, baseline["job_role"], overtime_hours=diff_ot, prefer_exact=prefer_exact
                )
            elif field == "delay_minutes":
                diff_del = abs(float(new_val) - float(old_val))
                impact, mode = calculate_financial_impact(
                    conn, emp_id, baseline["job_role"], delay_minutes=diff_del, prefer_exact=prefer_exact
                )
            elif field == "attendance_status":
                impact, mode = calculate_financial_impact(
                    conn, emp_id, baseline["job_role"], absent_days=1.0, prefer_exact=prefer_exact
                )

            conn.execute(
                """
                INSERT INTO retro_modifications
                    (cycle_id, emp_id, work_date, detected_at, field_changed,
                     old_value, new_value, modified_by_onyx, classification,
                     hr_decision, hr_reason, decided_at,
                     estimated_financial_impact, valuation_mode)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', NULL, NULL, ?, ?)
                """,
                (
                    cycle_id,
                    emp_id,
                    work_date,
                    now,
                    field,
                    old_val,
                    new_val,
                    modified_by_onyx,
                    classification,
                    impact,
                    mode,
                ),
            )
            if classification == "RETRO_MOD":
                retro_count += 1
            else:
                late_sync_count += 1

    log_audit_event(
        conn,
        actor_user["user_id"],
        "UPDATED_COMPARE_RUN",
        cycle_id,
        f"مطابقة الكشف المحدّث: {retro_count} تعديل لاحق، {late_sync_count} استكمال فرع، {skipped_duplicates} مكرر.",
    )
    conn.commit()

    return {
        "cycle_id": cycle_id,
        "retro_mod_count": retro_count,
        "late_sync_count": late_sync_count,
        "skipped_duplicates": skipped_duplicates,
    }


def decide_retro_modification(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    mod_id: int,
    decision: str,
    reason: str = "",
) -> None:
    """
    اتخاذ قرار مدير الموارد البشرية بشأن تعديل لاحق (APPROVED / REJECTED / PENDING).
    عند الرفض (REJECTED): يُبقي الأصل ويُصعّد تلقائياً إلى deviations_log بـ source='REJECTED_MOD'.
    """
    require_role(actor_user, "hr_manager")
    if decision not in ("APPROVED", "REJECTED", "PENDING"):
        raise ValueError("القرار غير صالح.")

    mod = conn.execute(
        "SELECT * FROM retro_modifications WHERE mod_id = ?", (mod_id,)
    ).fetchone()
    if mod is None:
        raise ValueError(f"لم يتم العثور على التعديل رقم {mod_id}.")

    now = _utc_now()
    conn.execute(
        """
        UPDATE retro_modifications
        SET hr_decision = ?, hr_reason = ?, decided_at = ?
        WHERE mod_id = ?
        """,
        (decision, reason.strip(), now, mod_id),
    )

    if decision == "REJECTED":
        # تصعيد تلقائي إلى deviations_log
        snap = conn.execute(
            """
            SELECT branch, department FROM daily_snapshots
            WHERE cycle_id = ? AND work_date = ? AND emp_id = ?
            """,
            (mod["cycle_id"], mod["work_date"], mod["emp_id"]),
        ).fetchone()
        branch = snap["branch"] if snap else "غير محدد"
        dept = snap["department"] if snap else "غير محدد"

        existing_dev = conn.execute(
            "SELECT dev_id FROM deviations_log WHERE linked_mod_id = ?", (mod_id,)
        ).fetchone()
        if existing_dev is None:
            conn.execute(
                """
                INSERT INTO deviations_log
                    (cycle_id, emp_id, work_date, branch, department, source, severity,
                     description, status, estimated_financial_impact, linked_mod_id, created_at)
                VALUES (?, ?, ?, ?, ?, 'REJECTED_MOD', 'CRITICAL', ?, 'OPEN', ?, ?, ?)
                """,
                (
                    mod["cycle_id"],
                    mod["emp_id"],
                    mod["work_date"],
                    branch,
                    dept,
                    f"رفض تعديل لاحق للحقل ({mod['field_changed']}) من '{mod['old_value']}' إلى '{mod['new_value']}'. السبب: {reason}",
                    float(mod["estimated_financial_impact"] or 0.0),
                    mod_id,
                    now,
                ),
            )

    log_audit_event(
        conn,
        actor_user["user_id"],
        f"MOD_DECISION_{decision}",
        f"mod_id:{mod_id}",
        f"قرار {decision} للتعديل {mod_id}. السبب: {reason}",
    )
    conn.commit()


def get_financial_baskets(conn: sqlite3.Connection, cycle_id: str) -> Dict[str, float]:
    """
    حساب السلال المالية الثلاث للدورة:
    1) stopped_leakage: التسرب التشغيلي الموقوف (التعديلات المرفوضة + الانحرافات المفتوحة غير المرتبطة بتعديل مرفوض).
    2) under_review: قيمة تحت المراجعة (التعديلات المعلقة PENDING).
    3) approved_mods_cost: تكلفة التعديلات المعتمدة (APPROVED).
    """
    rejected_row = conn.execute(
        """
        SELECT COALESCE(SUM(estimated_financial_impact), 0.0) AS total
        FROM retro_modifications
        WHERE cycle_id = ? AND hr_decision = 'REJECTED'
        """,
        (cycle_id,),
    ).fetchone()

    open_devs_row = conn.execute(
        """
        SELECT COALESCE(SUM(estimated_financial_impact), 0.0) AS total
        FROM deviations_log
        WHERE cycle_id = ? AND status = 'OPEN' AND source != 'REJECTED_MOD'
        """,
        (cycle_id,),
    ).fetchone()

    pending_row = conn.execute(
        """
        SELECT COALESCE(SUM(estimated_financial_impact), 0.0) AS total
        FROM retro_modifications
        WHERE cycle_id = ? AND hr_decision = 'PENDING'
        """,
        (cycle_id,),
    ).fetchone()

    approved_row = conn.execute(
        """
        SELECT COALESCE(SUM(estimated_financial_impact), 0.0) AS total
        FROM retro_modifications
        WHERE cycle_id = ? AND hr_decision = 'APPROVED'
        """,
        (cycle_id,),
    ).fetchone()

    stopped = float(rejected_row["total"]) + float(open_devs_row["total"])
    return {
        "stopped_leakage": round(stopped, 2),
        "under_review": round(float(pending_row["total"]), 2),
        "approved_mods_cost": round(float(approved_row["total"]), 2),
    }
