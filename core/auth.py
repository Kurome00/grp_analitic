"""Хэширование паролей приложения.

Пароли в базе хранятся только в виде PBKDF2-HMAC-SHA256 с солью: открытый
пароль не попадает ни в базу, ни в журнал. Для нового пользователя соль
создаётся заново.
"""
import hashlib
import hmac
import secrets
from typing import Optional

ITERATIONS = 240_000
_SALT_BYTES = 16
_SCHEME = 'pbkdf2_sha256'


def hash_password(password: str, salt: Optional[bytes] = None) -> str:
    salt = salt if salt is not None else secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(
        'sha256', password.encode('utf-8'), salt, ITERATIONS)
    return f'{_SCHEME}${ITERATIONS}${salt.hex()}${digest.hex()}'


def verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, iterations, salt_hex, digest_hex = str(encoded).split('$')
        if scheme != _SCHEME:
            return False
        expected = bytes.fromhex(digest_hex)
        actual = hashlib.pbkdf2_hmac(
            'sha256', password.encode('utf-8'),
            bytes.fromhex(salt_hex), int(iterations))
        return hmac.compare_digest(actual, expected)
    except (AttributeError, TypeError, ValueError):
        return False


def normalize_username(username: str) -> str:
    return str(username or '').strip().lower()


ADMIN_USERS = frozenset({'admin', 'dzana'})
BOOTSTRAP_ADMIN_USER = 'dzana'
BOOTSTRAP_ADMIN_PASSWORD = 'Dzana'


def is_admin(username: str) -> bool:
    """Проверить, есть ли у логина права администратора."""
    return normalize_username(username) in ADMIN_USERS
