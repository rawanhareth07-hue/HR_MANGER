"""
موصل استيعاب ملفات Excel/CSV من نظام أونكس برو (Onyx Pro).
مفصول تماماً عن محركات التدقيق لضمان استبداله لاحقاً بـ Read-Only SQL View دون تعديل النواة.
"""
import io
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import pandas as pd

import config
from engine.exceptions import InvalidSchemaError


def load_column_mapping(mapping_path: Optional[Path] = None) -> Dict[str, List[str]]:
    """تحميل خريطة ربط الأعمدة العربية/الإنجليزية بالحقول القياسية."""
    target = Path(mapping_path) if mapping_path is not None else config.COLUMN_MAPPING_PATH
    with target.open("r", encoding="utf-8") as f:
        return json.load(f)


def quarantine_invalid_file(
    raw_bytes: bytes,
    original_filename: str,
    invalid_dir: Optional[Path] = None,
) -> Path:
    """حفظ الملف المرفوض في storage/invalid_files/ دون قفل اليوم."""
    config.ensure_storage_dirs()
    target_dir = Path(invalid_dir) if invalid_dir is not None else config.INVALID_FILES_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    safe_name = Path(original_filename).name
    dest = target_dir / f"INVALID_{ts}_{safe_name}"
    dest.write_bytes(raw_bytes)
    return dest


def _read_tabular_bytes(raw_bytes: bytes, filename: str) -> pd.DataFrame:
    """قراءة بايتات ملف .xlsx أو .csv إلى DataFrame."""
    ext = Path(filename).suffix.lower()
    bio = io.BytesIO(raw_bytes)
    if ext in (".xlsx", ".xls"):
        return pd.read_excel(bio, engine="openpyxl")
    if ext == ".csv":
        for enc in ("utf-8-sig", "utf-8", "cp1256", "latin1"):
            try:
                bio.seek(0)
                return pd.read_csv(bio, encoding=enc)
            except UnicodeDecodeError:
                continue
        raise InvalidSchemaError("تعذر فك ترميز ملف CSV. يرجى حفظه بترميز UTF-8.")
    raise InvalidSchemaError(f"صيغة الملف غير مدعومة ({ext}). الصيغ المدعومة: .xlsx, .csv")


def parse_and_validate_attendance_file(
    raw_bytes: bytes,
    filename: str,
    mapping_path: Optional[Path] = None,
    invalid_dir: Optional[Path] = None,
) -> Tuple[pd.DataFrame, List[str]]:
    """
    قراءة ملف الحضور، توحيد أسماء الأعمدة عبر column_mapping.json،
    والتحقق من الأعمدة الإلزامية والتواريخ وعدم وجود قيم سالبة.
    عند أي خطأ: يتم حجر الملف في invalid_files وإطلاق InvalidSchemaError.
    """
    try:
        df = _read_tabular_bytes(raw_bytes, filename)
    except InvalidSchemaError:
        quarantine_invalid_file(raw_bytes, filename, invalid_dir)
        raise
    except Exception as exc:
        quarantine_invalid_file(raw_bytes, filename, invalid_dir)
        raise InvalidSchemaError(f"فشل قراءة الملف: {exc}") from exc

    if df.empty:
        quarantine_invalid_file(raw_bytes, filename, invalid_dir)
        raise InvalidSchemaError("الملف المرفوع فارغ ولا يحتوي على أي سجلات.")

    # تنظيف أسماء الأعمدة
    df.columns = [str(c).strip() for c in df.columns]
    mapping = load_column_mapping(mapping_path)

    rename_dict: Dict[str, str] = {}
    for std_col, aliases in mapping.items():
        aliases_lower = {a.strip().lower() for a in aliases}
        for col in df.columns:
            if col.lower() in aliases_lower and std_col not in rename_dict.values():
                rename_dict[col] = std_col
                break

    df = df.rename(columns=rename_dict)

    # التحقق من الأعمدة الإلزامية
    missing_cols = [c for c in config.REQUIRED_STANDARD_FIELDS if c not in df.columns]
    if missing_cols:
        quarantine_invalid_file(raw_bytes, filename, invalid_dir)
        raise InvalidSchemaError(
            f"نقص في الأعمدة الإلزامية: {', '.join(missing_cols)}"
        )

    # ملء الأعمدة الاختيارية بقيم افتراضية آمنة
    optional_defaults = {
        "check_in_time": "",
        "check_out_time": "",
        "delay_minutes": 0.0,
        "overtime_hours": 0.0,
        "biometric_source": "جهاز البصمة",
        "modified_by": "",
    }
    for col, default_val in optional_defaults.items():
        if col not in df.columns:
            df[col] = default_val

    # تنظيف القيم الفارغة في الحقول النصية
    for text_col in ("emp_id", "branch", "department", "job_role", "attendance_status"):
        if df[text_col].isna().any() or (df[text_col].astype(str).str.strip() == "").any():
            quarantine_invalid_file(raw_bytes, filename, invalid_dir)
            raise InvalidSchemaError(f"توجد قيم فارغة في العمود الإلزامي: {text_col}")
        df[text_col] = df[text_col].astype(str).str.strip()

    # توحيد والتحقق من التواريخ
    try:
        parsed_dates = pd.to_datetime(df["work_date"], errors="raise")
        df["work_date"] = parsed_dates.dt.strftime("%Y-%m-%d")
    except Exception as exc:
        quarantine_invalid_file(raw_bytes, filename, invalid_dir)
        raise InvalidSchemaError(f"توجد تواريخ غير صالحة في عمود work_date: {exc}") from exc

    # التحقق من القيم الرقمية وعدم وجود قيم سالبة
    for num_col in ("delay_minutes", "overtime_hours"):
        df[num_col] = pd.to_numeric(df[num_col], errors="coerce").fillna(0.0)
        if (df[num_col] < 0).any():
            quarantine_invalid_file(raw_bytes, filename, invalid_dir)
            raise InvalidSchemaError(f"توجد قيم سالبة غير مسموح بها في عمود: {num_col}")

    for opt_text in ("check_in_time", "check_out_time", "biometric_source", "modified_by"):
        df[opt_text] = df[opt_text].fillna("").astype(str).str.strip()

    # إزالة التكرارات داخل نفس الملف إن وجدت مع الاحتفاظ بآخر سجل
    df = df.drop_duplicates(subset=["emp_id", "work_date"], keep="last").reset_index(drop=True)

    return df, list(df.columns)
