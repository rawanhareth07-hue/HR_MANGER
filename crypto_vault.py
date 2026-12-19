"""
الخزنة المشفرة (AES-256-GCM) وحماية المفتاح الرئيسي عبر Windows DPAPI
وكشف العبث المزدوج ببصمة SHA-256 على مستوى الملف والصفوف.
"""
import ctypes
import ctypes.wintypes
import hashlib
import os
import platform
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

import config


# ---------------------------------------------------------------------------
# حماية المفتاح الرئيسي عبر Windows DPAPI (مع Fallback آمن لغير Windows)
# ---------------------------------------------------------------------------
class _DATA_BLOB(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_byte)),
    ]


def _dpapi_protect(raw_bytes: bytes) -> bytes:
    """تشفير المفتاح الرئيسي باستخدام Windows CryptProtectData."""
    if platform.system() != "Windows":
        return b"FALLBACK_NON_WIN:" + raw_bytes

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = (ctypes.c_byte * len(raw_bytes))(*raw_bytes)
    in_blob = _DATA_BLOB(len(raw_bytes), in_buf)
    out_blob = _DATA_BLOB()

    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "OnyxAIVaultMasterKey",
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    ):
        raise RuntimeError("فشل تشفير المفتاح الرئيسي عبر Windows DPAPI.")

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(protected_bytes: bytes) -> bytes:
    """فك تشفير المفتاح الرئيسي باستخدام Windows CryptUnprotectData."""
    if protected_bytes.startswith(b"FALLBACK_NON_WIN:"):
        return protected_bytes[len(b"FALLBACK_NON_WIN:") :]

    if platform.system() != "Windows":
        raise RuntimeError("مفتاح DPAPI محمي على نظام Windows ولا يمكن فكه هنا.")

    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32

    in_buf = (ctypes.c_byte * len(protected_bytes))(*protected_bytes)
    in_blob = _DATA_BLOB(len(protected_bytes), in_buf)
    out_blob = _DATA_BLOB()

    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    ):
        raise RuntimeError("فشل فك تشفير المفتاح الرئيسي عبر Windows DPAPI.")

    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def get_or_create_master_key(key_path: Optional[Path] = None) -> bytes:
    """استرجاع المفتاح الرئيسي (32 بايت) أو توليده وحمايته بـ DPAPI."""
    config.ensure_storage_dirs()
    target = Path(key_path) if key_path is not None else config.KEY_FILE_PATH
    if target.exists():
        protected = target.read_bytes()
        key = _dpapi_unprotect(protected)
        if len(key) != 32:
            raise ValueError("طول المفتاح الرئيسي المسترجع غير صالح.")
        return key

    key = os.urandom(32)
    protected = _dpapi_protect(key)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(protected)
    return key


def export_recovery_key(
    master_password: str,
    key_path: Optional[Path] = None,
) -> bytes:
    """
    تصدير نسخة استعادة مشفرة من المفتاح الرئيسي بكلمة مرور رئيسية
    باستخدام PBKDF2HMAC + AES-256-GCM.
    الصيغة: Salt[16B] || Nonce[12B] || Ciphertext || AuthTag[16B]
    """
    if not master_password or len(master_password) < 8:
        raise ValueError("كلمة مرور الاستعادة يجب أن تكون 8 أحرف على الأقل.")

    master_key = get_or_create_master_key(key_path)
    salt = os.urandom(16)
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=390000,
    )
    wrapping_key = kdf.derive(master_password.encode("utf-8"))
    nonce = os.urandom(12)
    aesgcm = AESGCM(wrapping_key)
    ct = aesgcm.encrypt(nonce, master_key, b"OnyxAIRecoveryKeyV1")
    return salt + nonce + ct


def import_recovery_key(
    recovery_blob: bytes,
    master_password: str,
    key_path: Optional[Path] = None,
) -> bytes:
    """استعادة المفتاح الرئيسي من نسخة الاستعادة المشفرة وحفظه محلياً."""
    if len(recovery_blob) < 16 + 12 + 16:
        raise ValueError("ملف الاستعادة تالف أو غير مكتمل.")
    salt = recovery_blob[:16]
    nonce = recovery_blob[16:28]
    ct = recovery_blob[28:]

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=390000,
    )
    wrapping_key = kdf.derive(master_password.encode("utf-8"))
    aesgcm = AESGCM(wrapping_key)
    master_key = aesgcm.decrypt(nonce, ct, b"OnyxAIRecoveryKeyV1")

    target = Path(key_path) if key_path is not None else config.KEY_FILE_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(_dpapi_protect(master_key))
    return master_key


# ---------------------------------------------------------------------------
# تشفير وفك تشفير ملفات الخزنة (AES-256-GCM)
# ---------------------------------------------------------------------------
def compute_sha256_bytes(data: bytes) -> str:
    """حساب بصمة SHA-256 لبايتات."""
    return hashlib.sha256(data).hexdigest()


def compute_row_sha256(row: Dict[str, Any]) -> str:
    """
    حساب بصمة SHA-256 حتمية لصف في daily_snapshots لكشف أي تعديل مباشر على قاعدة البيانات.
    """
    fields = [
        str(row.get("cycle_id", "")),
        str(row.get("work_date", "")),
        str(row.get("emp_id", "")),
        str(row.get("branch", "")),
        str(row.get("department", "")),
        str(row.get("job_role", "")),
        str(row.get("attendance_status", "")),
        str(row.get("check_in_time", "") or ""),
        str(row.get("check_out_time", "") or ""),
        f"{float(row.get('delay_minutes', 0.0) or 0.0):.2f}",
        f"{float(row.get('overtime_hours', 0.0) or 0.0):.2f}",
        str(row.get("biometric_source", "") or ""),
    ]
    payload = "|".join(fields).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def encrypt_and_store_file(
    raw_bytes: bytes,
    cycle_id: str,
    work_date: str,
    vault_dir: Optional[Path] = None,
    key_path: Optional[Path] = None,
) -> Tuple[str, str]:
    """
    تشفير ملف الكشف اليومي بـ AES-256-GCM وحفظه بصيغة:
    Nonce[12B] || Ciphertext || AuthTag[16B] بامتداد .enc
    مع associated_data = work_date.encode('utf-8').
    يُرجع: (encrypted_file_path, file_sha256)
    """
    config.ensure_storage_dirs()
    target_vault = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR
    target_vault.mkdir(parents=True, exist_ok=True)

    master_key = get_or_create_master_key(key_path)
    nonce = os.urandom(12)
    aesgcm = AESGCM(master_key)
    aad = work_date.encode("utf-8")
    ct_and_tag = aesgcm.encrypt(nonce, raw_bytes, aad)
    encrypted_blob = nonce + ct_and_tag

    safe_cycle = cycle_id.replace("/", "_").replace("\\", "_")
    safe_date = work_date.replace("/", "-")
    enc_path = target_vault / f"{safe_cycle}_{safe_date}.enc"
    enc_path.write_bytes(encrypted_blob)

    file_sha256 = compute_sha256_bytes(encrypted_blob)
    return str(enc_path), file_sha256


def decrypt_vault_file(
    encrypted_file_path: str,
    work_date: str,
    key_path: Optional[Path] = None,
) -> bytes:
    """فك تشفير ملف .enc من الخزنة والتحقق من AuthTag و associated_data."""
    enc_path = Path(encrypted_file_path)
    blob = enc_path.read_bytes()
    if len(blob) < 12 + 16:
        raise ValueError("حجم الملف المشفر غير صالح.")

    nonce = blob[:12]
    ct_and_tag = blob[12:]
    master_key = get_or_create_master_key(key_path)
    aesgcm = AESGCM(master_key)
    return aesgcm.decrypt(nonce, ct_and_tag, work_date.encode("utf-8"))


def verify_vault_integrity(
    conn: sqlite3.Connection,
    cycle_id: str,
) -> Dict[str, Any]:
    """
    فحص تلقائي مزدوج لسلامة الخزنة:
    1) مطابقة SHA-256 لكل ملف .enc مسجل في upload_calendar_logs.
    2) مطابقة row_sha256 لكل صف في daily_snapshots.
    """
    tampered_files: List[Dict[str, str]] = []
    tampered_rows: List[Dict[str, Any]] = []

    logs = conn.execute(
        """
        SELECT work_date, encrypted_file_path, file_sha256
        FROM upload_calendar_logs
        WHERE cycle_id = ?
        """,
        (cycle_id,),
    ).fetchall()

    for log in logs:
        enc_path = Path(log["encrypted_file_path"])
        if not enc_path.exists():
            tampered_files.append(
                {
                    "work_date": log["work_date"],
                    "path": str(enc_path),
                    "reason": "الملف المشفر مفقود من الخزنة",
                }
            )
            continue

        actual_hash = compute_sha256_bytes(enc_path.read_bytes())
        if actual_hash != log["file_sha256"]:
            tampered_files.append(
                {
                    "work_date": log["work_date"],
                    "path": str(enc_path),
                    "reason": "عدم تطابق بصمة SHA-256 للملف المشفر",
                }
            )

    snapshots = conn.execute(
        """
        SELECT snapshot_id, cycle_id, work_date, emp_id, branch, department,
               job_role, attendance_status, check_in_time, check_out_time,
               delay_minutes, overtime_hours, biometric_source, row_sha256
        FROM daily_snapshots
        WHERE cycle_id = ?
        """,
        (cycle_id,),
    ).fetchall()

    for row in snapshots:
        row_dict = dict(row)
        expected_hash = compute_row_sha256(row_dict)
        if expected_hash != row["row_sha256"]:
            tampered_rows.append(
                {
                    "snapshot_id": row["snapshot_id"],
                    "emp_id": row["emp_id"],
                    "work_date": row["work_date"],
                    "reason": "عدم تطابق بصمة row_sha256 في قاعدة البيانات",
                }
            )

    is_intact = (len(tampered_files) == 0) and (len(tampered_rows) == 0)
    return {
        "is_intact": is_intact,
        "checked_files": len(logs),
        "checked_rows": len(snapshots),
        "tampered_files": tampered_files,
        "tampered_rows": tampered_rows,
        "status": "OK" if is_intact else "TAMPER_ALERT",
    }
