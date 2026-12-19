"""
منصة الحوكمة والتدقيق الذكي لما قبل الرواتب — Onyx AI Governance Platform (V1)
واجهة Streamlit عربية RTL بالوضع الداكن — تعمل محلياً بالكامل (100% Offline).
"""
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

import pandas as pd
import streamlit as st

import os
import sys

# ضمان إضافة مجلد المشروع إلى مسار الاستيراد (ضروري عند التشغيل على Streamlit Cloud)
_APP_DIR = os.path.dirname(os.path.abspath(__file__))
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

import config
from database.schema import init_db, log_audit_event

# استيراد مباشر من الوحدات الفرعية (لا يعتمد على وجود ملفات __init__.py داخل الحزم)
from engine.exceptions import (
    DayLockedError,
    InvalidSchemaError,
    PermissionDeniedError,
    TamperDetectedError,
)
from engine.ai_auditor import get_valuation_mode
from engine.backup import close_and_rollover_cycle, create_full_backup
from engine.calendar_lock import hr_unlock_day, upload_daily_baseline
from engine.diff_engine import (
    compare_updated_report,
    decide_retro_modification,
    get_financial_baskets,
)
from engine.exporter import (
    export_deviations_report,
    export_master_reconciliation_report,
    export_modifications_report,
    export_unified_exceptions_report,
)
from security.auth import (
    authenticate_user,
    create_or_update_user,
    is_session_expired,
)
from security.crypto_vault import verify_vault_integrity

# إعداد الصفحة
st.set_page_config(
    page_title="Onyx AI Governance Platform (V1)",
    page_icon="🛡️",
    layout="wide",
    initial_sidebar_state="collapsed",
)

# حقن CSS محلي بالكامل (بدون أي CDN أو خطوط خارجية)
CUSTOM_CSS = """
<style>
html, body, [class*="css"], .stApp {
    direction: rtl;
    text-align: right;
    background-color: #0B0F19;
    color: #E2E8F0;
    font-family: 'Segoe UI', 'Tahoma', system-ui, -apple-system, sans-serif;
}
code, pre, .mono {
    font-family: 'Consolas', monospace !important;
    direction: ltr;
    unicode-bidi: embed;
}
/* إخفاء القائمة الجانبية تماماً للحفاظ على Zero-Leak UI */
[data-testid="stSidebar"] {
    display: none;
}
.top-bar {
    background-color: #131A26;
    border: 1px solid #243044;
    border-radius: 10px;
    padding: 12px 18px;
    margin-bottom: 16px;
    display: flex;
    justify-content: space-between;
    align-items: center;
    flex-wrap: wrap;
    gap: 10px;
}
.badge-offline {
    background-color: rgba(16, 185, 129, 0.15);
    color: #10B981;
    border: 1px solid #10B981;
    padding: 4px 10px;
    border-radius: 20px;
    font-size: 12px;
    font-weight: 600;
}
.badge-cycle {
    background-color: rgba(59, 130, 246, 0.15);
    color: #3B82F6;
    border: 1px solid #3B82F6;
    padding: 4px 10px;
    border-radius: 20px;
    font-size: 12px;
    font-weight: 600;
}
.tamper-banner {
    background-color: rgba(239, 68, 68, 0.18);
    border: 2px solid #EF4444;
    color: #FECACA;
    padding: 12px 16px;
    border-radius: 8px;
    margin-bottom: 16px;
    font-weight: 700;
}
.kpi-card {
    background-color: #131A26;
    border: 1px solid #243044;
    border-radius: 10px;
    padding: 14px 16px;
    margin-bottom: 10px;
}
.kpi-title {
    color: #94A3B8;
    font-size: 13px;
    margin-bottom: 6px;
}
.kpi-value {
    font-size: 24px;
    font-weight: 700;
    font-family: 'Consolas', monospace;
}
.login-box {
    max-width: 420px;
    margin: 40px auto;
    background-color: #131A26;
    border: 1px solid #243044;
    border-radius: 12px;
    padding: 28px;
}
.cal-day {
    border-radius: 8px;
    padding: 8px;
    text-align: center;
    font-size: 12px;
    border: 1px solid #243044;
    margin-bottom: 6px;
}
.cal-locked {
    background-color: rgba(16, 185, 129, 0.15);
    border-color: #10B981;
    color: #10B981;
}
.cal-unlocked {
    background-color: rgba(245, 158, 11, 0.15);
    border-color: #F59E0B;
    color: #F59E0B;
}
.cal-empty {
    background-color: #131A26;
    color: #94A3B8;
}
</style>
"""
st.markdown(CUSTOM_CSS, unsafe_allow_html=True)


def get_db():
    if "db_conn" not in st.session_state:
        st.session_state["db_conn"] = init_db()
    return st.session_state["db_conn"]


def get_active_cycle(conn) -> Dict[str, Any]:
    row = conn.execute(
        "SELECT * FROM cycles_archive WHERE status = 'OPEN' ORDER BY start_date DESC LIMIT 1"
    ).fetchone()
    if row is None:
        return {
            "cycle_id": config.DEFAULT_CYCLE_ID,
            "start_date": config.DEFAULT_CYCLE_START,
            "end_date": config.DEFAULT_CYCLE_END,
            "status": "OPEN",
        }
    return dict(row)


def generate_cycle_dates(start_date: str, end_date: str) -> List[str]:
    s_dt = datetime.strptime(start_date, "%Y-%m-%d")
    e_dt = datetime.strptime(end_date, "%Y-%m-%d")
    dates = []
    cur = s_dt
    while cur <= e_dt:
        dates.append(cur.strftime("%Y-%m-%d"))
        cur += timedelta(days=1)
    return dates


def fmt_money(amount: float) -> str:
    if st.session_state.get("hide_financials", False):
        return "•••••"
    return f"{amount:,.2f}"


def paginate_df(df: pd.DataFrame, key_prefix: str, page_size: int = 15) -> pd.DataFrame:
    if df.empty:
        return df
    total_pages = max(1, (len(df) - 1) // page_size + 1)
    col_p1, col_p2 = st.columns([1, 4])
    with col_p1:
        page = st.number_input(
            "الصفحة",
            min_value=1,
            max_value=total_pages,
            value=1,
            step=1,
            key=f"{key_prefix}_page",
        )
    with col_p2:
        st.caption(f"إجمالي السجلات: {len(df)} | صفحة {page} من {total_pages}")
    start_idx = (page - 1) * page_size
    return df.iloc[start_idx : start_idx + page_size]


def render_login(conn) -> None:
    st.markdown(
        """
        <div class="login-box">
            <h2 style="text-align:center; color:#3B82F6; margin-bottom:4px;">🛡️ Onyx AI Governance</h2>
            <p style="text-align:center; color:#94A3B8; font-size:13px; margin-bottom:20px;">
                منصة الحوكمة والتدقيق الذكي لما قبل الرواتب — V1 (100% Offline)
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    col1, col2, col3 = st.columns([1, 1.4, 1])
    with col2:
        with st.form("login_form"):
            username = st.text_input("اسم المستخدم")
            password = st.text_input("كلمة المرور", type="password")
            submitted = st.form_submit_button("تسجيل الدخول", use_container_width=True)
            if submitted:
                res = authenticate_user(conn, username, password)
                if res["authenticated"]:
                    st.session_state["user"] = res["user"]
                    st.session_state["last_activity"] = datetime.now(timezone.utc)
                    st.session_state["hide_financials"] = False
                    st.rerun()
                else:
                    st.error(res["error"])


def render_top_bar(user: Dict[str, Any], cycle: Dict[str, Any]) -> None:
    role_label = "مدير الموارد البشرية" if user["role"] == "hr_manager" else "مسؤول الرفع اليومي"
    st.markdown(
        f"""
        <div class="top-bar">
            <div>
                <strong style="font-size:16px; color:#E2E8F0;">🛡️ منصة Onyx AI للحوكمة</strong>
                <span class="badge-cycle" style="margin-right:10px;">{cycle['cycle_id']} ({cycle['start_date']} ⬅ {cycle['end_date']})</span>
                <span class="badge-offline" style="margin-right:8px;">محلي آمن — 100% Offline</span>
            </div>
            <div style="font-size:13px; color:#94A3B8;">
                الدور: <strong style="color:#E2E8F0;">{role_label}</strong> ({user['username']})
            </div>
        </div>
        """,
        unsafe_allow_html=True,
    )
    c1, c2, c3 = st.columns([6, 2, 1])
    with c2:
        if user["role"] == "hr_manager":
            btn_lbl = "إظهار الأرقام المالية" if st.session_state.get("hide_financials", False) else "إخفاء الأرقام المالية (•••••)"
            if st.button(btn_lbl, key="toggle_fin_btn", use_container_width=True):
                st.session_state["hide_financials"] = not st.session_state.get("hide_financials", False)
                st.rerun()
    with c3:
        if st.button("خروج", key="logout_btn", use_container_width=True):
            st.session_state.pop("user", None)
            st.session_state.pop("last_activity", None)
            st.rerun()


def render_uploader_zero_leak_ui(conn, user: Dict[str, Any], cycle: Dict[str, Any]) -> None:
    """واجهة مسؤول الرفع الأعمى (Zero-Leak UI): رفع يومي + تقويم الدورة فقط."""
    st.subheader("📤 رفع الكشف اليومي الأساسي (01_Daily_Baseline)")
    st.info("هذه الواجهة مخصصة لرفع الكشف اليومي وتشفيره فورياً. لا تُعرض أي بيانات موظفين أو مؤشرات مالية هنا.")

    logs = conn.execute(
        "SELECT work_date, is_locked, upload_status FROM upload_calendar_logs WHERE cycle_id = ?",
        (cycle["cycle_id"],),
    ).fetchall()
    log_map = {r["work_date"]: dict(r) for r in logs}

    cycle_dates = generate_cycle_dates(cycle["start_date"], cycle["end_date"])
    available_dates = [
        d for d in cycle_dates if not (d in log_map and int(log_map[d]["is_locked"]) == 1)
    ]

    col_u1, col_u2 = st.columns([1, 1])
    with col_u1:
        selected_date = st.selectbox(
            "اختر تاريخ الدوام المتاح للرفع",
            options=available_dates if available_dates else ["لا توجد أيام متاحة"],
            disabled=not bool(available_dates),
        )
        uploaded_file = st.file_uploader(
            "اختر ملف الحضور (.xlsx أو .csv)",
            type=["xlsx", "csv"],
            key="uploader_daily_file",
        )
        if st.button("تشفير ورفع الكشف اليومي", type="primary", disabled=(uploaded_file is None or not available_dates)):
            try:
                res = upload_daily_baseline(
                    conn,
                    actor_user=user,
                    cycle_id=cycle["cycle_id"],
                    raw_bytes=uploaded_file.getvalue(),
                    filename=uploaded_file.name,
                    expected_work_date=selected_date,
                )
                st.success(
                    f"تم رفع وتشفير يوم {res['work_date']} بنجاح ({res['record_count']} سجل) وقفل اليوم في التقويم."
                )
                st.rerun()
            except (DayLockedError, InvalidSchemaError) as exc:
                st.error(str(exc))
            except Exception as exc:
                st.error(f"حدث خطأ غير متوقع: {exc}")

    with col_u2:
        st.markdown("**📅 تقويم الدورة (21 إلى 20)**")
        cols = st.columns(5)
        for idx, d in enumerate(cycle_dates):
            info = log_map.get(d)
            if info and int(info["is_locked"]) == 1:
                css_cls = "cal-locked"
                status_txt = "🔒 مقفل"
            elif info and int(info["is_locked"]) == 0:
                css_cls = "cal-unlocked"
                status_txt = "🔓 مفتوح"
            else:
                css_cls = "cal-empty"
                status_txt = "⏳ بانتظار الرفع"
            with cols[idx % 5]:
                st.markdown(
                    f'<div class="cal-day {css_cls}"><div>{d[5:]}</div><div>{status_txt}</div></div>',
                    unsafe_allow_html=True,
                )


def render_hr_manager_ui(conn, user: Dict[str, Any], cycle: Dict[str, Any]) -> None:
    cycle_id = cycle["cycle_id"]

    # فحص سلامة الخزنة التلقائي وعرض شريط الإنذار عند أي عبث
    integrity = verify_vault_integrity(conn, cycle_id)
    if not integrity["is_intact"]:
        st.markdown(
            f"""
            <div class="tamper-banner">
                🚨 إنذار أمني (TAMPER_ALERT): تم اكتشاف عدم تطابق في بصمة SHA-256!
                ملفات متأثرة: {len(integrity['tampered_files'])} | صفوف متأثرة: {len(integrity['tampered_rows'])}
            </div>
            """,
            unsafe_allow_html=True,
        )

    tab1, tab2, tab3, tab4, tab5 = st.tabs(
        [
            "1️⃣ التقويم والخزنة المشفرة (متابعة يومية)",
            "2️⃣ المطابقة والتعديلات اللاحقة (عند الطلب)",
            "3️⃣ الانحرافات والشذوذ والكادر الميداني",
            "4️⃣ مركز التصدير والمطابقة النهائية",
            "5️⃣ الإعدادات والمرجع المالي وإغلاق الدورة",
        ]
    )

    # ------------------------------------------------------------------
    # التبويب 1: التقويم والخزنة المشفرة
    # ------------------------------------------------------------------
    with tab1:
        logs = conn.execute(
            "SELECT * FROM upload_calendar_logs WHERE cycle_id = ? ORDER BY work_date DESC",
            (cycle_id,),
        ).fetchall()
        snap_count = conn.execute(
            "SELECT COUNT(*) AS c FROM daily_snapshots WHERE cycle_id = ?", (cycle_id,)
        ).fetchone()["c"]
        open_devs = conn.execute(
            "SELECT COUNT(*) AS c FROM deviations_log WHERE cycle_id = ? AND status = 'OPEN'",
            (cycle_id,),
        ).fetchone()["c"]

        k1, k2, k3, k4 = st.columns(4)
        k1.markdown(f'<div class="kpi-card"><div class="kpi-title">الأيام المرفوعة</div><div class="kpi-value" style="color:#3B82F6;">{len(logs)} / 30</div></div>', unsafe_allow_html=True)
        k2.markdown(f'<div class="kpi-card"><div class="kpi-title">اللقطات الموثقة</div><div class="kpi-value" style="color:#10B981;">{snap_count}</div></div>', unsafe_allow_html=True)
        k3.markdown(f'<div class="kpi-card"><div class="kpi-title">انحرافات مفتوحة</div><div class="kpi-value" style="color:#F59E0B;">{open_devs}</div></div>', unsafe_allow_html=True)
        k4.markdown(f'<div class="kpi-card"><div class="kpi-title">حالة الخزنة (SHA-256)</div><div class="kpi-value" style="color:{"#10B981" if integrity["is_intact"] else "#EF4444"};">{integrity["status"]}</div></div>', unsafe_allow_html=True)

        col_l, col_r = st.columns([1.2, 1])
        with col_l:
            st.markdown("#### سجل الأيام المرفوعة وفك القفل")
            if logs:
                df_logs = pd.DataFrame([dict(r) for r in logs])
                st.dataframe(
                    df_logs[["work_date", "record_count", "upload_status", "is_locked", "file_sha256"]],
                    use_container_width=True,
                    hide_index=True,
                )
                locked_dates = [r["work_date"] for r in logs if int(r["is_locked"]) == 1]
                if locked_dates:
                    with st.expander("🔓 فك قفل يوم محدد (حصري لمدير الموارد البشرية)"):
                        unlock_date = st.selectbox("اختر اليوم", locked_dates, key="unlock_date_sel")
                        unlock_reason = st.text_input("مبرر فك القفل (5 أحرف على الأقل)", key="unlock_reason_inp")
                        if st.button("تأكيد فك القفل", key="confirm_unlock_btn"):
                            try:
                                hr_unlock_day(conn, user, cycle_id, unlock_date, unlock_reason)
                                st.success(f"تم فك قفل يوم {unlock_date} وتوثيق البصمة السابقة في سجل الرقابة.")
                                st.rerun()
                            except Exception as exc:
                                st.error(str(exc))
            else:
                st.info("لم يتم رفع أي أيام في هذه الدورة بعد.")

        with col_r:
            st.markdown("#### الخزنة المشفرة والنسخ الاحتياطي")
            if st.button("🔍 فحص سلامة SHA-256 الآن", use_container_width=True):
                res_chk = verify_vault_integrity(conn, cycle_id)
                if res_chk["is_intact"]:
                    st.success(f"الخزنة سليمة 100% (ملفات: {res_chk['checked_files']} | صفوف: {res_chk['checked_rows']}).")
                else:
                    st.error("تم اكتشاف عبث في الخزنة أو قاعدة البيانات!")

            if st.button("💾 إنشاء نسخة احتياطية كاملة الآن", use_container_width=True):
                b_path = create_full_backup(conn, user)
                st.success(f"تم إنشاء النسخة الاحتياطية في: {b_path}")

            st.markdown("#### آخر أحداث سجل الرقابة (Append-Only)")
            audits = conn.execute(
                "SELECT action_type, target_ref, details, created_at FROM system_audit_logs ORDER BY audit_id DESC LIMIT 10"
            ).fetchall()
            if audits:
                st.dataframe(pd.DataFrame([dict(a) for a in audits]), use_container_width=True, hide_index=True)

    # ------------------------------------------------------------------
    # التبويب 2: المطابقة والتعديلات اللاحقة
    # ------------------------------------------------------------------
    with tab2:
        st.markdown("#### رفع الكشف المحدّث التراكمي (02_Updated_Compare)")
        comp_file = st.file_uploader("اختر ملف المقارنة (.xlsx أو .csv)", type=["xlsx", "csv"], key="compare_file_up")
        if st.button("تشغيل محرك المطابقة الذكي", type="primary", disabled=(comp_file is None)):
            try:
                res = compare_updated_report(conn, user, cycle_id, comp_file.getvalue(), comp_file.name)
                st.success(
                    f"اكتملت المطابقة: {res['retro_mod_count']} تعديل لاحق، {res['late_sync_count']} استكمال فرع، {res['skipped_duplicates']} مكرر تم تجاهله."
                )
                st.rerun()
            except (TamperDetectedError, InvalidSchemaError, PermissionDeniedError) as exc:
                st.error(str(exc))

        sub_retro, sub_late = st.tabs(["⚠️ التعديلات اللاحقة (RETRO_MOD)", "🔄 استكمال فروع منقطعة (LATE_SYNC)"])

        def _render_mod_list(classification: str) -> None:
            rows = conn.execute(
                """
                SELECT * FROM retro_modifications
                WHERE cycle_id = ? AND classification = ?
                ORDER BY mod_id DESC
                """,
                (cycle_id, classification),
            ).fetchall()
            if not rows:
                st.info("لا توجد سجلات في هذا التصنيف حالياً.")
                return
            df_m = pd.DataFrame([dict(r) for r in rows])
            search_q = st.text_input("بحث برقم الموظف أو التاريخ", key=f"search_{classification}")
            if search_q:
                df_m = df_m[
                    df_m["emp_id"].str.contains(search_q, case=False, na=False)
                    | df_m["work_date"].str.contains(search_q, case=False, na=False)
                ]
            st.dataframe(
                paginate_df(
                    df_m[["mod_id", "emp_id", "work_date", "field_changed", "old_value", "new_value", "hr_decision", "estimated_financial_impact"]],
                    key_prefix=f"pag_{classification}",
                ),
                use_container_width=True,
                hide_index=True,
            )
            pending_ids = df_m[df_m["hr_decision"] == "PENDING"]["mod_id"].tolist()
            if pending_ids:
                with st.expander("اتخاذ قرار بشأن تعديل معلق"):
                    sel_id = st.selectbox("اختر رقم التعديل", pending_ids, key=f"sel_{classification}")
                    reason_txt = st.text_input("مبرر القرار", key=f"reason_{classification}")
                    b1, b2 = st.columns(2)
                    if b1.button("✅ اعتماد (APPROVED)", key=f"app_{classification}"):
                        decide_retro_modification(conn, user, int(sel_id), "APPROVED", reason_txt)
                        st.success("تم اعتماد التعديل.")
                        st.rerun()
                    if b2.button("❌ رفض وتصعيد (REJECTED)", key=f"rej_{classification}"):
                        decide_retro_modification(conn, user, int(sel_id), "REJECTED", reason_txt)
                        st.warning("تم رفض التعديل وتصعيده إلى سجل الانحرافات.")
                        st.rerun()

        with sub_retro:
            _render_mod_list("RETRO_MOD")
        with sub_late:
            _render_mod_list("LATE_SYNC")

    # ------------------------------------------------------------------
    # التبويب 3: الانحرافات والشذوذ والكادر الميداني
    # ------------------------------------------------------------------
    with tab3:
        baskets = get_financial_baskets(conn, cycle_id)
        b1, b2, b3 = st.columns(3)
        b1.markdown(f'<div class="kpi-card"><div class="kpi-title">التسرب التشغيلي الموقوف</div><div class="kpi-value" style="color:#EF4444;">{fmt_money(baskets["stopped_leakage"])}</div></div>', unsafe_allow_html=True)
        b2.markdown(f'<div class="kpi-card"><div class="kpi-title">قيمة تحت المراجعة</div><div class="kpi-value" style="color:#F59E0B;">{fmt_money(baskets["under_review"])}</div></div>', unsafe_allow_html=True)
        b3.markdown(f'<div class="kpi-card"><div class="kpi-title">تكلفة التعديلات المعتمدة</div><div class="kpi-value" style="color:#10B981;">{fmt_money(baskets["approved_mods_cost"])}</div></div>', unsafe_allow_html=True)

        sub_devs, sub_field = st.tabs(["🚨 سجل الانحرافات والشذوذ", "🚗 الكادر الميداني المعزول"])
        with sub_devs:
            devs = conn.execute(
                "SELECT * FROM deviations_log WHERE cycle_id = ? ORDER BY dev_id DESC",
                (cycle_id,),
            ).fetchall()
            if devs:
                df_d = pd.DataFrame([dict(d) for d in devs])
                st.dataframe(paginate_df(df_d, "devs_pag"), use_container_width=True, hide_index=True)
            else:
                st.info("لا توجد انحرافات مسجلة في هذه الدورة.")

        with sub_field:
            placeholders = ",".join("?" for _ in config.FIELD_JOB_ROLES)
            field_rows = conn.execute(
                f"""
                SELECT emp_id, work_date, branch, department, job_role, attendance_status, overtime_hours
                FROM daily_snapshots
                WHERE cycle_id = ? AND job_role IN ({placeholders})
                ORDER BY work_date DESC
                """,
                (cycle_id, *config.FIELD_JOB_ROLES),
            ).fetchall()
            if field_rows:
                df_f = pd.DataFrame([dict(r) for r in field_rows])
                st.dataframe(paginate_df(df_f, "field_pag"), use_container_width=True, hide_index=True)
            else:
                st.info("لا توجد سجلات للكادر الميداني في هذه الدورة.")

    # ------------------------------------------------------------------
    # التبويب 4: مركز التصدير والمطابقة النهائية
    # ------------------------------------------------------------------
    with tab4:
        st.markdown("#### تصدير الكشوفات الأربعة (Excel RTL)")
        c_d1, c_d2, c_fin = st.columns([1, 1, 1])
        s_date = c_d1.text_input("من تاريخ (YYYY-MM-DD)", value=cycle["start_date"])
        e_date = c_d2.text_input("إلى تاريخ (YYYY-MM-DD)", value=cycle["end_date"])
        inc_fin = c_fin.checkbox("تضمين عمود الأثر المالي", value=False)

        ex1, ex2, ex3, ex4 = st.columns(4)
        with ex1:
            b_mods = export_modifications_report(conn, user, cycle_id, s_date, e_date, inc_fin)
            st.download_button("1. كشف التعديلات فقط", data=b_mods, file_name=f"modifications_{cycle_id}.xlsx", use_container_width=True)
        with ex2:
            b_devs = export_deviations_report(conn, user, cycle_id, s_date, e_date, inc_fin)
            st.download_button("2. كشف الانحرافات فقط", data=b_devs, file_name=f"deviations_{cycle_id}.xlsx", use_container_width=True)
        with ex3:
            b_uni = export_unified_exceptions_report(conn, user, cycle_id, s_date, e_date, inc_fin)
            st.download_button("3. الاستثناءات الموحد", data=b_uni, file_name=f"unified_exceptions_{cycle_id}.xlsx", use_container_width=True)
        with ex4:
            b_mas = export_master_reconciliation_report(conn, user, cycle_id, s_date, e_date)
            st.download_button("4. الكشف الكامل التراكمي", data=b_mas, file_name=f"master_reconciliation_{cycle_id}.xlsx", use_container_width=True)

    # ------------------------------------------------------------------
    # التبويب 5: الإعدادات والمرجع المالي وإغلاق الدورة
    # ------------------------------------------------------------------
    with tab5:
        mode = get_valuation_mode(conn)
        st.info(f"وضع التقييم المالي النشط حالياً: **{mode}**")

        col_s1, col_s2 = st.columns(2)
        with col_s1:
            st.markdown("#### إدارة حساب مسؤول الرفع (uploader)")
            with st.form("manage_uploader_form"):
                new_pw = st.text_input("كلمة مرور جديدة لحساب uploader", type="password")
                if st.form_submit_button("تحديث كلمة المرور"):
                    try:
                        create_or_update_user(conn, user, "uploader", new_pw, role="uploader")
                        st.success("تم تحديث كلمة مرور uploader بنجاح.")
                    except Exception as exc:
                        st.error(str(exc))

        with col_s2:
            st.markdown("#### إغلاق وأرشفة الدورة الحالية")
            st.warning(f"لإغلاق الدورة **{cycle_id}** وفتح الدورة التالية تلقائياً، اكتب رمز الدورة أدناه:")
            conf_code = st.text_input("رمز تأكيد الإغلاق", placeholder=cycle_id)
            if st.button("إغلاق وأرشفة الدورة", type="primary"):
                try:
                    next_c = close_and_rollover_cycle(conn, user, cycle_id, conf_code)
                    st.success(f"تم إغلاق {cycle_id} وفتح الدورة الجديدة {next_c}.")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

        st.markdown("---")
        st.markdown(
            """
            <div class="kpi-card" style="opacity:0.7;">
                <strong>🔒 معاينة المرحلة الثانية (V2 — مقفلة حالياً):</strong>
                حساب المدير العام التنفيذي • الربط المباشر مع قاعدة بيانات Onyx Pro (Read-Only SQL View) • الوحدة المالية المتقدمة.
            </div>
            """,
            unsafe_allow_html=True,
        )


def main() -> None:
    conn = get_db()
    user = st.session_state.get("user")
    last_act = st.session_state.get("last_activity")

    if user is not None:
        if is_session_expired(last_act):
            log_audit_event(conn, user["user_id"], "SESSION_TIMEOUT", user["username"], "انتهاء الجلسة بعد 15 دقيقة خمول.")
            conn.commit()
            st.session_state.pop("user", None)
            st.session_state.pop("last_activity", None)
            st.warning("انتهت الجلسة بسبب الخمول لمدة 15 دقيقة. يرجى تسجيل الدخول مجدداً.")
            render_login(conn)
            return
        st.session_state["last_activity"] = datetime.now(timezone.utc)

    if user is None:
        render_login(conn)
        return

    cycle = get_active_cycle(conn)
    render_top_bar(user, cycle)

    if user["role"] == "uploader":
        render_uploader_zero_leak_ui(conn, user, cycle)
    else:
        render_hr_manager_ui(conn, user, cycle)


if __name__ == "__main__":
    main()
