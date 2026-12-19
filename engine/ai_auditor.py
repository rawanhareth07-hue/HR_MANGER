"""
محرك التدقيق اليومي الفوري والذكاء الاصطناعي (Isolation Forest) وحساب الأثر المالي.
"""
import sqlite3
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

import config


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def get_valuation_mode(conn: sqlite3.Connection) -> str:
    """تحديد وضع التقييم المالي النشط: EXACT إذا وُجدت أجور موظفين دقيقة، وإلا ESTIMATED."""
    row = conn.execute(
        "SELECT COUNT(*) AS cnt FROM wage_reference WHERE ref_type = 'EMP_EXACT'"
    ).fetchone()
    return "EXACT" if (row and row["cnt"] > 0) else "ESTIMATED"


def get_wage_rates(
    conn: sqlite3.Connection,
    emp_id: str,
    job_role: str,
    prefer_exact: bool = True,
) -> Tuple[float, float, float, str]:
    """
    إرجاع (daily_rate, hourly_rate, overtime_multiplier, valuation_mode).
    """
    if prefer_exact:
        exact = conn.execute(
            """
            SELECT daily_rate, hourly_rate, overtime_multiplier
            FROM wage_reference
            WHERE ref_type = 'EMP_EXACT' AND ref_key = ?
            """,
            (str(emp_id),),
        ).fetchone()
        if exact:
            return (
                float(exact["daily_rate"]),
                float(exact["hourly_rate"]),
                float(exact["overtime_multiplier"]),
                "EXACT",
            )

    est = conn.execute(
        """
        SELECT daily_rate, hourly_rate, overtime_multiplier
        FROM wage_reference
        WHERE ref_type = 'ROLE_ESTIMATE' AND ref_key = ?
        """,
        (str(job_role),),
    ).fetchone()
    if est:
        return (
            float(est["daily_rate"]),
            float(est["hourly_rate"]),
            float(est["overtime_multiplier"]),
            "ESTIMATED",
        )

    # متوسط افتراضي عام في حال وجود مسمى وظيفي غير مدرج
    return (8000.0, 1000.0, config.OVERTIME_MULTIPLIER, "ESTIMATED")


def calculate_financial_impact(
    conn: sqlite3.Connection,
    emp_id: str,
    job_role: str,
    delay_minutes: float = 0.0,
    overtime_hours: float = 0.0,
    absent_days: float = 0.0,
    prefer_exact: bool = True,
) -> Tuple[float, str]:
    """حساب الأثر المالي التقديري أو الدقيق."""
    daily_rate, hourly_rate, ot_mult, mode = get_wage_rates(
        conn, emp_id, job_role, prefer_exact=prefer_exact
    )
    delay_cost = (max(0.0, float(delay_minutes)) / 60.0) * hourly_rate
    ot_cost = max(0.0, float(overtime_hours)) * hourly_rate * ot_mult
    absent_cost = max(0.0, float(absent_days)) * daily_rate
    total = round(delay_cost + ot_cost + absent_cost, 2)
    return total, mode


def run_daily_audit(
    conn: sqlite3.Connection,
    cycle_id: str,
    work_date: str,
    df: pd.DataFrame,
) -> List[Dict[str, Any]]:
    """
    تشغيل التدقيق اليومي الفوري على بيانات يوم واحد:
    1) رصد الفروع المنقطعة (صفر بصمات حضور فعلي).
    2) تضارب الغياب مع الإجازة/المهمة.
    3) تجاوز سقف الإضافي اليومي (> 4 ساعات).
    4) عزل الكادر الميداني (مندوب، محصل، مدير فرع) عن مخالفات البصمة الروتينية.
    5) تشغيل IsolationForest(contamination=0.08, random_state=42) عند توفر >= 15 سجلاً.
    """
    now = _utc_now()
    prefer_exact = get_valuation_mode(conn) == "EXACT"
    created_deviations: List[Dict[str, Any]] = []

    def _insert_deviation(
        emp_id: str,
        branch: str,
        department: str,
        source: str,
        severity: str,
        description: str,
        impact: float,
    ) -> None:
        conn.execute(
            """
            INSERT INTO deviations_log
                (cycle_id, emp_id, work_date, branch, department, source, severity,
                 description, status, estimated_financial_impact, linked_mod_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?, NULL, ?)
            """,
            (
                cycle_id,
                emp_id,
                work_date,
                branch,
                department,
                source,
                severity,
                description,
                round(impact, 2),
                now,
            ),
        )
        created_deviations.append(
            {
                "emp_id": emp_id,
                "work_date": work_date,
                "branch": branch,
                "source": source,
                "severity": severity,
                "description": description,
                "estimated_financial_impact": round(impact, 2),
            }
        )

    # 1. رصد الفروع المنقطعة (صفر بصمات حضور فعلي)
    for branch_name, b_df in df.groupby("branch"):
        has_biometric = b_df["check_in_time"].astype(str).str.strip().ne("").any()
        all_offline = (
            b_df["attendance_status"]
            .astype(str)
            .str.contains("انقطاع|مفقود|بدون بصمة|offline", case=False, regex=True)
            .all()
        )
        if not has_biometric or all_offline:
            _insert_deviation(
                emp_id=f"BRANCH_{branch_name}",
                branch=str(branch_name),
                department="كافة الأقسام",
                source="RULE",
                severity="CRITICAL",
                description=f"انقطاع تام للبصمة في فرع ({branch_name}) بتاريخ {work_date} — صفر بصمات مسجلة.",
                impact=0.0,
            )

    # 2. قواعد التدقيق على مستوى الموظف
    for _, row in df.iterrows():
        emp_id = str(row["emp_id"])
        branch = str(row["branch"])
        dept = str(row["department"])
        role = str(row["job_role"])
        status = str(row["attendance_status"])
        delay = float(row.get("delay_minutes", 0.0) or 0.0)
        ot = float(row.get("overtime_hours", 0.0) or 0.0)
        is_field = role in config.FIELD_JOB_ROLES

        # تضارب الغياب مع الإجازة أو المهمة
        if ("غائب" in status or "غياب" in status) and (
            "إجازة" in status or "مهمة" in status
        ):
            impact, _ = calculate_financial_impact(
                conn, emp_id, role, absent_days=1.0, prefer_exact=prefer_exact
            )
            _insert_deviation(
                emp_id=emp_id,
                branch=branch,
                department=dept,
                source="RULE",
                severity="CRITICAL",
                description=f"تضارب حالة الحضور ({status}) للموظف {emp_id}.",
                impact=impact,
            )

        # تجاوز سقف الإضافي اليومي
        if ot > config.DAILY_OVERTIME_CAP_HOURS:
            excess_ot = ot - config.DAILY_OVERTIME_CAP_HOURS
            impact, _ = calculate_financial_impact(
                conn, emp_id, role, overtime_hours=excess_ot, prefer_exact=prefer_exact
            )
            _insert_deviation(
                emp_id=emp_id,
                branch=branch,
                department=dept,
                source="RULE",
                severity="CRITICAL",
                description=f"تجاوز سقف الإضافي اليومي ({ot:.1f} ساعة > {config.DAILY_OVERTIME_CAP_HOURS} ساعات).",
                impact=impact,
            )

        # للموظفين المكتبيين فقط: تأخير كبير (>= 60 دقيقة)
        if not is_field and delay >= 60.0:
            impact, _ = calculate_financial_impact(
                conn, emp_id, role, delay_minutes=delay, prefer_exact=prefer_exact
            )
            _insert_deviation(
                emp_id=emp_id,
                branch=branch,
                department=dept,
                source="RULE",
                severity="MEDIUM",
                description=f"تأخير مرتفع للموظف المكتبي ({delay:.0f} دقيقة).",
                impact=impact,
            )

    # 3. نموذج Isolation Forest لاكتشاف الشذوذ الإحصائي
    if len(df) >= config.ISOLATION_FOREST_MIN_RECORDS:
        features = np.column_stack(
            [
                pd.to_numeric(df["delay_minutes"], errors="coerce").fillna(0.0).values,
                pd.to_numeric(df["overtime_hours"], errors="coerce").fillna(0.0).values,
            ]
        )
        # تشغيل النموذج فقط إذا كان هناك تباين في البيانات
        if np.std(features) > 0:
            iso = IsolationForest(
                contamination=config.ISOLATION_FOREST_CONTAMINATION,
                random_state=42,
            )
            preds = iso.fit_predict(features)
            for idx, pred in enumerate(preds):
                if pred == -1:
                    row = df.iloc[idx]
                    emp_id = str(row["emp_id"])
                    role = str(row["job_role"])
                    delay = float(row.get("delay_minutes", 0.0) or 0.0)
                    ot = float(row.get("overtime_hours", 0.0) or 0.0)
                    impact, _ = calculate_financial_impact(
                        conn,
                        emp_id,
                        role,
                        delay_minutes=delay,
                        overtime_hours=ot,
                        prefer_exact=prefer_exact,
                    )
                    _insert_deviation(
                        emp_id=emp_id,
                        branch=str(row["branch"]),
                        department=str(row["department"]),
                        source="AI_ISOLATION_FOREST",
                        severity="MEDIUM",
                        description=f"شذوذ إحصائي مكتشف بالذكاء الاصطناعي (تأخير: {delay:.0f} د، إضافي: {ot:.1f} س).",
                        impact=impact,
                    )

    conn.commit()
    return created_deviations
