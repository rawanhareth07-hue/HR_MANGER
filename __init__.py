"""حزمة الأمن والمصادقة والخزنة المشفرة."""
from .auth import (
    authenticate_user,
    create_or_update_user,
    hash_password,
    is_session_expired,
    require_role,
    reset_login_attempts,
    verify_password,
)
from .crypto_vault import (
    compute_row_sha256,
    compute_sha256_bytes,
    decrypt_vault_file,
    encrypt_and_store_file,
    export_recovery_key,
    get_or_create_master_key,
    import_recovery_key,
    verify_vault_integrity,
)

__all__ = [
    "authenticate_user",
    "create_or_update_user",
    "hash_password",
    "is_session_expired",
    "require_role",
    "reset_login_attempts",
    "verify_password",
    "compute_row_sha256",
    "compute_sha256_bytes",
    "decrypt_vault_file",
    "encrypt_and_store_file",
    "export_recovery_key",
    "get_or_create_master_key",
    "import_recovery_key",
    "verify_vault_integrity",
]
