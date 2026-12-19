"""
محرك التصدير إلى Excel (.xlsx) باتجاه RTL (rightToLeft = True)
لتوليد الكشوفات الأربعة لأي نطاق زمني مع خيار إخفاء الأثر المالي افتراضياً.
"""
import io
import sqlite3
from typing import Any, Dict, List, Optional

import openpyxl
from openpyxl.styles import Alignment, Font, PatternFill

from security.auth import require_role


def _style_sheet_rtl(ws: openpyxl.worksheet.worksheet.Worksheet, headers: List[str], rows: List[List[Any]]) -> None:
    """تنسيق ورقة Excel باتجاه من اليمين إلى اليسار مع ترويسة داكنة."""
    ws.views.sheetView[0].rightToLeft = True
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(name="Tahoma", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Tahoma", size=10, color="0F172A")
    align_rtl = Alignment(horizontal="right", vertical="center")

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = align_rtl

    for r_idx, row_data in enumerate(rows, start=2):
        ws.append(row_data)
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=r_idx, column=col_idx)
            cell.font = body_font
            cell.alignment = align_rtl

    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 14), 42)


def _wb_to_bytes(wb: openpyxl.Workbook) -> bytes:
    bio = io.BytesIO()
    wb.save(bio)
    bio.seek(0)
    return bio.getvalue()


def _fetch_modifications(
    conn: sqlite3.Connection,
    cycle_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> List[sqlite3.Row]:
    query = "SELECT * FROM retro_modifications WHERE cycle_id = ?"
    params: List[Any] = [cycle_id]
    if start_date:
        query += " AND work_date >= ?"
        params.append(start_date)
    if end_date:
        query += " AND work_date <= ?"
        params.append(end_date)
    query += " ORDER BY work_date ASC, emp_id ASC"
    return conn.execute(query, params).fetchall()


def _fetch_deviations(
    conn: sqlite3.Connection,
    cycle_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> List[sqlite3.Row]:
    query = "SELECT * FROM deviations_log WHERE cycle_id = ?"
    params: List[Any] = [cycle_id]
    if start_date:
        query += " AND work_date >= ?"
        params.append(start_date)
    if end_date:
        query += " AND work_date <= ?"
        params.append(end_date)
    query += " ORDER BY work_date ASC, severity ASC"
    return conn.execute(query, params).fetchall()


def export_modifications_report(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_financial_impact: bool = False,
) -> bytes:
    """1. كشف التعديلات اللاحقة فقط (.xlsx RTL)."""
    require_role(actor_user, "hr_manager")
    rows_db = _fetch_modifications(conn, cycle_id, start_date, end_date)

    headers = [
        "رقم التعديل",
        "رقم الموظف",
        "تاريخ الدوام",
        "الحقل المعدل",
        "القيمة الأصلية",
        "القيمة الجديدة",
        "التصنيف",
        "قرار الموارد البشرية",
        "مبرر القرار",
        "المعدل في أونكس",
    ]
    if include_financial_impact:
        headers.append("الأثر المالي التقديري")

    data_rows: List[List[Any]] = []
    for r in rows_db:
        item = [
            r["mod_id"],
            r["emp_id"],
            r["work_date"],
            r["field_changed"],
            r["old_value"],
            r["new_value"],
            r["classification"],
            r["hr_decision"],
            r["hr_reason"] or "",
            r["modified_by_onyx"] or "",
        ]
        if include_financial_impact:
            item.append(float(r["estimated_financial_impact"] or 0.0))
        data_rows.append(item)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "التعديلات اللاحقة"
    _style_sheet_rtl(ws, headers, data_rows)
    return _wb_to_bytes(wb)


def export_deviations_report(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_financial_impact: bool = False,
) -> bytes:
    """2. كشف الانحرافات والشذوذ فقط (.xlsx RTL)."""
    require_role(actor_user, "hr_manager")
    rows_db = _fetch_deviations(conn, cycle_id, start_date, end_date)

    headers = [
        "رقم الانحراف",
        "رقم الموظف",
        "تاريخ الدوام",
        "الفرع",
        "القسم",
        "المصدر",
        "الخطورة",
        "الوصف",
        "الحالة",
    ]
    if include_financial_impact:
        headers.append("الأثر المالي التقديري")

    data_rows: List[List[Any]] = []
    for r in rows_db:
        item = [
            r["dev_id"],
            r["emp_id"],
            r["work_date"],
            r["branch"],
            r["department"],
            r["source"],
            r["severity"],
            r["description"],
            r["status"],
        ]
        if include_financial_impact:
            item.append(float(r["estimated_financial_impact"] or 0.0))
        data_rows.append(item)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "الانحرافات والشذوذ"
    _style_sheet_rtl(ws, headers, data_rows)
    return _wb_to_bytes(wb)


def export_unified_exceptions_report(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    include_financial_impact: bool = False,
) -> bytes:
    """3. كشف الاستثناءات الموحد (ورقتان: التعديلات + الانحرافات) (.xlsx RTL)."""
    require_role(actor_user, "hr_manager")
    mods_db = _fetch_modifications(conn, cycle_id, start_date, end_date)
    devs_db = _fetch_deviations(conn, cycle_id, start_date, end_date)

    wb = openpyxl.Workbook()
    ws_mods = wb.active
    ws_mods.title = "التعديلات"
    mod_headers = [
        "رقم التعديل", "رقم الموظف", "تاريخ الدوام", "الحقل المعدل",
        "القيمة الأصلية", "القيمة الجديدة", "التصنيف", "القرار", "المبرر",
    ]
    if include_financial_impact:
        mod_headers.append("الأثر المالي")
    mod_rows = []
    for r in mods_db:
        row = [
            r["mod_id"], r["emp_id"], r["work_date"], r["field_changed"],
            r["old_value"], r["new_value"], r["classification"], r["hr_decision"], r["hr_reason"] or "",
        ]
        if include_financial_impact:
            row.append(float(r["estimated_financial_impact"] or 0.0))
        mod_rows.append(row)
    _style_sheet_rtl(ws_mods, mod_headers, mod_rows)

    ws_devs = wb.create_sheet(title="الانحرافات")
    dev_headers = [
        "رقم الانحراف", "رقم الموظف", "تاريخ الدوام", "الفرع",
        "القسم", "المصدر", "الخطورة", "الوصف", "الحالة",
    ]
    if include_financial_impact:
        dev_headers.append("الأثر المالي")
    dev_rows = []
    for r in devs_db:
        row = [
            r["dev_id"], r["emp_id"], r["work_date"], r["branch"],
            r["department"], r["source"], r["severity"], r["description"], r["status"],
        ]
        if include_financial_impact:
            row.append(float(r["estimated_financial_impact"] or 0.0))
        dev_rows.append(row)
    _style_sheet_rtl(ws_devs, dev_headers, dev_rows)

    return _wb_to_bytes(wb)


def export_master_reconciliation_report(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    cycle_id: str,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> bytes:
    """
    4. الكشف الكامل التراكمي (Master Reconciliation Sheet):
    يُبنى من daily_snapshots + التعديلات المعتمدة (APPROVED) فقط في ورقتين:
    - الورقة 1: ملخص الموظفين التراكمي بنفس أعمدة أونكس.
    - الورقة 2: التفصيل اليومي وحالة كل سجل.
    """
    require_role(actor_user, "hr_manager")

    query = "SELECT * FROM daily_snapshots WHERE cycle_id = ?"
    params: List[Any] = [cycle_id]
    if start_date:
        query += " AND work_date >= ?"
        params.append(start_date)
    if end_date:
        query += " AND work_date <= ?"
        params.append(end_date)
    query += " ORDER BY emp_id ASC, work_date ASC"
    snapshots = [dict(r) for r in conn.execute(query, params).fetchall()]

    # جلب التعديلات المعتمدة فقط
    approved_mods = conn.execute(
        """
        SELECT emp_id, work_date, field_changed, new_value
        FROM retro_modifications
        WHERE cycle_id = ? AND hr_decision = 'APPROVED'
        """,
        (cycle_id,),
    ).fetchall()

    mods_map: Dict[tuple, Dict[str, str]] = {}
    for m in approved_mods:
        key = (m["emp_id"], m["work_date"])
        mods_map.setdefault(key, {})[m["field_changed"]] = m["new_value"]

    daily_rows: List[List[Any]] = []
    emp_summary: Dict[str, Dict[str, Any]] = {}

    for snap in snapshots:
        key = (snap["emp_id"], snap["work_date"])
        record_state = "أصلي موثق"
        if key in mods_map:
            record_state = "معدل ومعتمد (APPROVED)"
            for fld, new_val in mods_map[key].items():
                if fld in ("delay_minutes", "overtime_hours"):
                    snap[fld] = float(new_val or 0.0)
                else:
                    snap[fld] = new_val

        daily_rows.append(
            [
                snap["emp_id"],
                snap["work_date"],
                snap["branch"],
                snap["department"],
                snap["job_role"],
                snap["attendance_status"],
                snap["check_in_time"] or "",
                snap["check_out_time"] or "",
                float(snap["delay_minutes"] or 0.0),
                float(snap["overtime_hours"] or 0.0),
                record_state,
            ]
        )

        emp_id = snap["emp_id"]
        if emp_id not in emp_summary:
            emp_summary[emp_id] = {
                "emp_id": emp_id,
                "branch": snap["branch"],
                "department": snap["department"],
                "job_role": snap["job_role"],
                "present_days": 0,
                "absent_days": 0,
                "total_delay_minutes": 0.0,
                "total_overtime_hours": 0.0,
            }
        summary = emp_summary[emp_id]
        status_str = str(snap["attendance_status"])
        if "غائب" in status_str or "غياب" in status_str or "انقطاع" in status_str:
            summary["absent_days"] += 1
        else:
            summary["present_days"] += 1
        summary["total_delay_minutes"] += float(snap["delay_minutes"] or 0.0)
        summary["total_overtime_hours"] += float(snap["overtime_hours"] or 0.0)

    summary_rows = [
        [
            s["emp_id"],
            s["branch"],
            s["department"],
            s["job_role"],
            s["present_days"],
            s["absent_days"],
            round(s["total_delay_minutes"], 2),
            round(s["total_overtime_hours"], 2),
        ]
        for s in emp_summary.values()
    ]

    wb = openpyxl.Workbook()
    ws_sum = wb.active
    ws_sum.title = "ملخص الموظفين التراكمي"
    _style_sheet_rtl(
        ws_sum,
        [
            "رقم الموظف",
            "الفرع",
            "القسم",
            "المسمى الوظيفي",
            "أيام الحضور",
            "أيام الغياب",
            "إجمالي دقائق التأخير",
            "إجمالي ساعات الإضافي",
        ],
        summary_rows,
    )

    ws_daily = wb.create_sheet(title="التفصيل اليومي")
    _style_sheet_rtl(
        ws_daily,
        [
            "رقم الموظف",
            "تاريخ الدوام",
            "الفرع",
            "القسم",
            "المسمى الوظيفي",
            "حالة الحضور",
            "وقت الحضور",
            "وقت الانصراف",
            "دقائق التأخير",
            "ساعات الإضافي",
            "حالة السجل",
        ],
        daily_rows,
    )

    return _wb_to_bytes(wb)
