"""الاستثناءات المخصصة لمنصة Onyx AI Governance Platform (V1)."""


class OnyxGovernanceError(Exception):
    """الاستثناء الأساسي للمنصة."""


class InvalidSchemaError(OnyxGovernanceError):
    """يُطلق عند نقص الأعمدة الإلزامية أو وجود قيم غير صالحة أو سالبة في الملف المرفوع."""


class DayLockedError(OnyxGovernanceError):
    """يُطلق عند محاولة الرفع أو الاستبدال على يوم مقفل في التقويم."""


class PermissionDeniedError(OnyxGovernanceError):
    """يُطلق عند محاولة تنفيذ عملية حساسة بدون الصلاحية المطلوبة (Defense in Depth)."""


class TamperDetectedError(OnyxGovernanceError):
    """يُطلق عند اكتشاف عبث ببصمة SHA-256 للملف المشفر أو لصفوف daily_snapshots."""
