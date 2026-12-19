"""
مولد البيانات التجريبية العربية الواقعية لمنصة Onyx AI Governance Platform (V1).
يولّد:
- كشوفات يومية (01_Daily_Baseline) لفروع (صنعاء، عدن، تعز، مأرب، الضالع، حجة، حضرموت، شبوة)
  تشمل مكتبيين وميدانيين ويوم انقطاع شبكة في الضالع.
- ملف كشف محدّث تراكمي (02_Updated_Compare) يحتوي تعديلات لاحقة + Late Sync.
- ملفاً ناقص الأعمدة لاختبار الحجر (InvalidSchemaError).
- ملف أجور مرجعي تجريبي.
"""
from pathlib import Path
import pandas as pd

import config


SAMPLE_DIR = config.BASE_DIR / "sample_data"


def generate_sample_data(output_dir: Path = SAMPLE_DIR) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)

    # 1. الكشف اليومي ليوم 2026-11-21 (يشمل انقطاع فرع الضالع + تجاوز إضافي + كادر ميداني)
    day1_rows = [
        ("E1001", "2026-11-21", "صنعاء", "المالية", "مكتبي", "حاضر", "08:02", "16:00", 2, 0.0, "جهاز البصمة", ""),
        ("E1002", "2026-11-21", "صنعاء", "المبيعات", "مندوب مبيعات", "حاضر", "", "", 0, 1.0, "تطبيق ميداني", ""),
        ("E1003", "2026-11-21", "عدن", "العمليات", "مشرف", "حاضر", "08:15", "22:00", 15, 6.0, "جهاز البصمة", ""),
        ("E1004", "2026-11-21", "تعز", "التحصيل", "محصل", "حاضر", "", "", 0, 0.0, "تطبيق ميداني", ""),
        ("E1005", "2026-11-21", "مأرب", "الإدارة", "مدير فرع", "حاضر", "08:00", "16:30", 0, 0.5, "جهاز البصمة", ""),
        ("E1006", "2026-11-21", "الضالع", "المالية", "مكتبي", "انقطاع شبكة", "", "", 0, 0.0, "بدون بصمة", ""),
        ("E1007", "2026-11-21", "حجة", "الموارد البشرية", "مكتبي", "حاضر", "09:10", "16:00", 70, 0.0, "جهاز البصمة", ""),
        ("E1008", "2026-11-21", "حضرموت", "المبيعات", "مندوب مبيعات", "حاضر", "", "", 0, 2.0, "تطبيق ميداني", ""),
        ("E1009", "2026-11-21", "شبوة", "العمليات", "مكتبي", "غائب في مهمة", "", "", 0, 0.0, "جهاز البصمة", ""),
    ]
    cols_ar = [
        "رقم الموظف", "تاريخ الدوام", "الفرع", "القسم", "المسمى الوظيفي",
        "حالة الحضور", "وقت الحضور", "وقت الانصراف", "دقائق التأخير",
        "ساعات الإضافي", "مصدر البصمة", "المعدل بواسطة",
    ]
    df_day1 = pd.DataFrame(day1_rows, columns=cols_ar)
    day1_path = output_dir / "01_Daily_Baseline_2026-11-21.xlsx"
    df_day1.to_excel(day1_path, index=False)

    # 2. الكشف المحدّث التراكمي (02_Updated_Compare)
    # - E1001: تعديل لاحق في ساعات الإضافي من 0.0 إلى 3.0 (RETRO_MOD)
    # - E1006 (فرع الضالع المنقطع): استكمال بصمة من 08:05 إلى 16:00 (LATE_SYNC)
    updated_rows = [
        ("E1001", "2026-11-21", "صنعاء", "المالية", "مكتبي", "حاضر", "08:02", "19:00", 2, 3.0, "جهاز البصمة", "onyx_admin"),
        ("E1006", "2026-11-21", "الضالع", "المالية", "مكتبي", "حاضر", "08:05", "16:00", 5, 0.0, "جهاز البصمة", "branch_sync"),
    ]
    df_updated = pd.DataFrame(updated_rows, columns=cols_ar)
    updated_path = output_dir / "02_Updated_Compare_2026-11-21.xlsx"
    df_updated.to_excel(updated_path, index=False)

    # 3. ملف ناقص الأعمدة لاختبار الحجر
    df_invalid = pd.DataFrame([{"رقم الموظف": "E999", "الفرع": "صنعاء"}])
    invalid_path = output_dir / "03_Invalid_Missing_Columns.xlsx"
    df_invalid.to_excel(invalid_path, index=False)

    # 4. ملف أجور مرجعي تجريبي
    df_wages = pd.DataFrame(
        [
            {"emp_id": "E1001", "daily_rate": 12000.0, "hourly_rate": 1500.0, "overtime_multiplier": 1.5},
            {"emp_id": "E1003", "daily_rate": 16000.0, "hourly_rate": 2000.0, "overtime_multiplier": 1.5},
        ]
    )
    wages_path = output_dir / "04_Wage_Reference_Sample.xlsx"
    df_wages.to_excel(wages_path, index=False)

    return {
        "day1": str(day1_path),
        "updated": str(updated_path),
        "invalid": str(invalid_path),
        "wages": str(wages_path),
    }


if __name__ == "__main__":
    paths = generate_sample_data()
    print("تم توليد البيانات التجريبية بنجاح:")
    for k, v in paths.items():
        print(f"  - {k}: {v}")
