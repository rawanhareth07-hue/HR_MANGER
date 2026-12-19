"""
إعدادات وثوابت منصة الحوكمة والتدقيق الذكي لما قبل الرواتب — Onyx AI Governance Platform (V1)
"""
from pathlib import Path

# المسارات الأساسية
BASE_DIR = Path(__file__).resolve().parent
STORAGE_DIR = BASE_DIR / "storage"
DB_PATH = STORAGE_DIR / "onyx_governance.db"
VAULT_DIR = STORAGE_DIR / "encrypted_vault"
INVALID_FILES_DIR = STORAGE_DIR / "invalid_files"
EXPORTS_DIR = STORAGE_DIR / "exports"
BACKUPS_DIR = STORAGE_DIR / "backups"
KEY_FILE_PATH = STORAGE_DIR / "master_vault.key"
COLUMN_MAPPING_PATH = BASE_DIR / "column_mapping.json"

# إعدادات الدورة الإدارية (من يوم 21 إلى يوم 20 من الشهر التالي)
CYCLE_START_DAY = 21
CYCLE_END_DAY = 20
DEFAULT_CYCLE_ID = "Cycle_2026_12"
DEFAULT_CYCLE_START = "2026-11-21"
DEFAULT_CYCLE_END = "2026-12-20"

# إعدادات الأمن والجلسات
SESSION_IDLE_TIMEOUT_MINUTES = 15
MAX_LOGIN_ATTEMPTS = 5
LOCKOUT_DURATION_MINUTES = 2
BCRYPT_ROUNDS = 12

# إعدادات التدقيق والرواتب
DAILY_OVERTIME_CAP_HOURS = 4.0
OVERTIME_MULTIPLIER = 1.5
STANDARD_DAILY_HOURS = 8.0
ISOLATION_FOREST_CONTAMINATION = 0.08
ISOLATION_FOREST_MIN_RECORDS = 15

# تصنيف الكادر الميداني (يُعزل في تبويب مستقل نظراً لطبيعة عمله الميدانية)
FIELD_JOB_ROLES = {
    "مندوب مبيعات",
    "محصل",
    "مدير فرع",
    "sales_rep",
    "collector",
    "branch_manager",
}

# الحقول القياسية الإلزامية عند استيعاب الكشوفات
REQUIRED_STANDARD_FIELDS = [
    "emp_id",
    "work_date",
    "branch",
    "department",
    "job_role",
    "attendance_status",
]

# الحقول الخاضعة للمطابقة في كشف المقارنة المحدّث
DIFF_TRACKED_FIELDS = [
    "attendance_status",
    "check_in_time",
    "delay_minutes",
    "overtime_hours",
]

# بيانات الدخول التجريبية الافتراضية (للتجربة المحلية فقط)
DEFAULT_SEED_USERS = [
    ("uploader", "Uploader@2026!", "uploader"),
    ("hr_manager", "HrManager@2026!", "hr_manager"),
]

# متوسطات الأجور التقديرية الافتراضية (بالعملة المحلية)
DEFAULT_ROLE_ESTIMATES = {
    "مكتبي": (8000.0, 1000.0),
    "مندوب مبيعات": (10000.0, 1250.0),
    "محصل": (9000.0, 1125.0),
    "مدير فرع": (18000.0, 2250.0),
    "مشرف": (13000.0, 1625.0),
}


def ensure_storage_dirs() -> None:
    """إنشاء مجلدات التخزين المطلوبة محلياً."""
    for directory in (
        STORAGE_DIR,
        VAULT_DIR,
        INVALID_FILES_DIR,
        EXPORTS_DIR,
        BACKUPS_DIR,
    ):
        directory.mkdir(parents=True, exist_ok=True)
