"""
إدارة المصادقة والجلسات والصلاحيات (Defense in Depth) لمنصة Onyx AI Governance Platform (V1).
- تجزئة كلمات المرور عبر bcrypt بمعامل 12.
- حظر مؤقت لمدة دقيقتين بعد 5 محاولات دخول خاطئة مع التوثيق في system_audit_logs.
- انتهاء الجلسة بعد 15 دقيقة من الخمول.
"""
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

import bcrypt

import config
from database.schema import log_audit_event
from engine.exceptions import PermissionDeniedError


# سجل محاولات الدخول الفاشلة في الذاكرة: {username: {"attempts": int, "locked_until": datetime|None}}
_LOGIN_ATTEMPTS: Dict[str, Dict[str, Any]] = {}


def reset_login_attempts(username: Optional[str] = None) -> None:
    """إعادة ضبط عداد محاولات الدخول (يُستخدم بعد النجاح أو في الاختبارات)."""
    if username is None:
        _LOGIN_ATTEMPTS.clear()
    else:
        _LOGIN_ATTEMPTS.pop(username, None)


def hash_password(raw_password: str) -> str:
    """تجزئة كلمة المرور باستخدام bcrypt بمعامل 12."""
    return bcrypt.hashpw(
        raw_password.encode("utf-8"),
        bcrypt.gensalt(rounds=config.BCRYPT_ROUNDS),
    ).decode("utf-8")


def verify_password(raw_password: str, password_hash: str) -> bool:
    """التحقق من كلمة المرور مقابل التجزئة."""
    try:
        return bcrypt.checkpw(
            raw_password.encode("utf-8"),
            password_hash.encode("utf-8"),
        )
    except Exception:
        return False


def authenticate_user(
    conn: sqlite3.Connection,
    username: str,
    password: str,
    now: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    التحقق من بيانات الدخول مع تطبيق سياسة الحظر المؤقت (5 محاولات -> دقيقتان).
    يُرجع قاموساً يحتوي:
      authenticated: bool
      user: dict | None
      error: str | None
      locked_seconds: int
    """
    current_time = now or datetime.now(timezone.utc)
    clean_user = (username or "").strip()

    state = _LOGIN_ATTEMPTS.get(clean_user, {"attempts": 0, "locked_until": None})
    locked_until = state.get("locked_until")
    if locked_until is not None and current_time < locked_until:
        remaining = int((locked_until - current_time).total_seconds()) + 1
        return {
            "authenticated": False,
            "user": None,
            "error": f"تم حظر الحساب مؤقتاً بسبب تكرار المحاولات الخاطئة. يرجى الانتظار {remaining} ثانية.",
            "locked_seconds": remaining,
        }

    row = conn.execute(
        """
        SELECT user_id, username, password_hash, role, is_active
        FROM users
        WHERE username = ?
        """,
        (clean_user,),
    ).fetchone()

    if row is None or not row["is_active"] or not verify_password(password, row["password_hash"]):
        attempts = state.get("attempts", 0) + 1
        new_locked_until = None
        if attempts >= config.MAX_LOGIN_ATTEMPTS:
            new_locked_until = current_time + timedelta(
                minutes=config.LOCKOUT_DURATION_MINUTES
            )
            log_audit_event(
                conn,
                row["user_id"] if row else None,
                "LOGIN_LOCKOUT",
                clean_user,
                f"تم حظر المستخدم {clean_user} لمدة {config.LOCKOUT_DURATION_MINUTES} دقائق بعد {attempts} محاولات فاشلة.",
            )
            conn.commit()
            _LOGIN_ATTEMPTS[clean_user] = {
                "attempts": 0,
                "locked_until": new_locked_until,
            }
            return {
                "authenticated": False,
                "user": None,
                "error": f"تم تجاوز {config.MAX_LOGIN_ATTEMPTS} محاولات خاطئة. تم حظر الدخول لمدة دقيقتين.",
                "locked_seconds": config.LOCKOUT_DURATION_MINUTES * 60,
            }

        _LOGIN_ATTEMPTS[clean_user] = {"attempts": attempts, "locked_until": None}
        log_audit_event(
            conn,
            row["user_id"] if row else None,
            "LOGIN_FAILED",
            clean_user,
            f"محاولة دخول فاشلة رقم {attempts}.",
        )
        conn.commit()
        return {
            "authenticated": False,
            "user": None,
            "error": f"اسم المستخدم أو كلمة المرور غير صحيحة (محاولة {attempts} من {config.MAX_LOGIN_ATTEMPTS}).",
            "locked_seconds": 0,
        }

    # نجاح الدخول
    reset_login_attempts(clean_user)
    log_audit_event(
        conn,
        row["user_id"],
        "LOGIN_SUCCESS",
        clean_user,
        f"تم تسجيل الدخول بنجاح بدور {row['role']}.",
    )
    conn.commit()
    return {
        "authenticated": True,
        "user": {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
        },
        "error": None,
        "locked_seconds": 0,
    }


def is_session_expired(
    last_activity: Optional[datetime],
    now: Optional[datetime] = None,
) -> bool:
    """التحقق من انتهاء مهلة الخمول (15 دقيقة)."""
    if last_activity is None:
        return True
    current_time = now or datetime.now(timezone.utc)
    return (current_time - last_activity) > timedelta(
        minutes=config.SESSION_IDLE_TIMEOUT_MINUTES
    )


def require_role(user: Optional[Dict[str, Any]], allowed_role: str) -> None:
    """
    فرض الصلاحيات في طبقة المحرك الخلفي (Defense in Depth).
    يُطلق PermissionDeniedError إذا لم يكن المستخدم مخولاً.
    """
    if not user or user.get("role") != allowed_role:
        raise PermissionDeniedError(
            f"غير مصرح لك بتنفيذ هذه العملية. الصلاحية المطلوبة: {allowed_role}."
        )


def create_or_update_user(
    conn: sqlite3.Connection,
    actor_user: Dict[str, Any],
    username: str,
    raw_password: str,
    role: str = "uploader",
    is_active: int = 1,
) -> int:
    """إنشاء أو تحديث حساب مستخدم (حصري لمدير الموارد البشرية)."""
    require_role(actor_user, "hr_manager")
    if role not in ("uploader", "hr_manager"):
        raise ValueError("الدور غير صالح.")
    if len(raw_password) < 8:
        raise ValueError("كلمة المرور يجب أن تكون 8 أحرف على الأقل.")

    pw_hash = hash_password(raw_password)
    existing = conn.execute(
        "SELECT user_id FROM users WHERE username = ?", (username,)
    ).fetchone()

    if existing:
        conn.execute(
            "UPDATE users SET password_hash = ?, role = ?, is_active = ? WHERE user_id = ?",
            (pw_hash, role, is_active, existing["user_id"]),
        )
        user_id = existing["user_id"]
        action = "USER_UPDATED"
    else:
        cur = conn.execute(
            """
            INSERT INTO users (username, password_hash, role, is_active, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (username, pw_hash, role, is_active, datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")),
        )
        user_id = cur.lastrowid
        action = "USER_CREATED"

    log_audit_event(
        conn,
        actor_user["user_id"],
        action,
        username,
        f"تم تحديث/إنشاء الحساب {username} بدور {role} (نشط={is_active}).",
    )
    conn.commit()
    return int(user_id)
