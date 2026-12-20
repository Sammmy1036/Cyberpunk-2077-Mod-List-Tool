"""Protect the Nexus sign-in at rest with Windows DPAPI (per-user encryption).

Calls crypt32.dll directly through ctypes, so pywin32 isn't required.

There is deliberately no fallback: if DPAPI isn't available or fails, protect() raises
SecureStorageError and the caller keeps the sign-in in memory for this session only.
Nothing is ever written to disk in plain or merely encoded (base64) form.
"""
from __future__ import annotations

import base64
import sys

_PREFIX_DPAPI = "dpapi:"


class SecureStorageError(Exception):
    """Secure storage is unavailable; the secret was not stored."""


def _dpapi(data: bytes, protect: bool) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(DATA_BLOB), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(DATA_BLOB)]
    fn.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    blob_in = DATA_BLOB(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob_out = DATA_BLOB()
    if not fn(ctypes.byref(blob_in), None, None, None, None, 0x1, ctypes.byref(blob_out)):  # UI_FORBIDDEN
        raise OSError("DPAPI call failed")
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(blob_out.pbData, ctypes.c_void_p))


def _encrypt(raw: bytes) -> bytes:
    if sys.platform != "win32":
        raise SecureStorageError("Secure credential storage is only available on Windows.")
    return _dpapi(raw, True)


def _decrypt(blob: bytes) -> bytes:
    if sys.platform != "win32":
        raise SecureStorageError("Secure credential storage is only available on Windows.")
    return _dpapi(blob, False)


def protect(secret: str) -> str:
    """Encrypt for storage. Raises SecureStorageError instead of ever storing it unprotected."""
    if not secret:
        return ""
    try:
        blob = _encrypt(secret.encode("utf-8"))
    except SecureStorageError:
        raise
    except Exception as e:
        raise SecureStorageError(f"Windows couldn't encrypt your sign-in ({e}).") from e
    return _PREFIX_DPAPI + base64.b64encode(blob).decode("ascii")


def unprotect(stored: str) -> str:
    """Decrypt a stored value. Anything that isn't DPAPI-protected (including the base64 values
    older builds wrote when DPAPI failed) is treated as absent."""
    if not stored or not stored.startswith(_PREFIX_DPAPI):
        return ""
    try:
        return _decrypt(base64.b64decode(stored[len(_PREFIX_DPAPI):])).decode("utf-8")
    except Exception:
        return ""


def is_protected(stored: str) -> bool:
    return bool(stored) and stored.startswith(_PREFIX_DPAPI)
