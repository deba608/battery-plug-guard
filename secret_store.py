"""Encrypt and decrypt saved secrets for the signed-in Windows user (DPAPI)."""
from __future__ import annotations

import base64
import ctypes
import sys
from ctypes import wintypes

SECRET_PREFIX = "dpapi:"
CRYPTPROTECT_UI_FORBIDDEN = 0x01


class _DATA_BLOB(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    """Encrypt or decrypt bytes for the signed-in Windows user (DPAPI)."""
    if sys.platform != "win32":
        raise RuntimeError("Windows only (DPAPI)")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    blob = ctypes.POINTER(_DATA_BLOB)
    crypt32.CryptProtectData.argtypes = (
        blob, wintypes.LPCWSTR, blob, wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, blob)
    crypt32.CryptProtectData.restype = wintypes.BOOL
    crypt32.CryptUnprotectData.argtypes = (
        blob, ctypes.POINTER(wintypes.LPWSTR), blob, wintypes.LPVOID, wintypes.LPVOID,
        wintypes.DWORD, blob)
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = (wintypes.LPVOID,)
    kernel32.LocalFree.restype = wintypes.LPVOID
    source = ctypes.create_string_buffer(data, max(1, len(data)))
    in_blob = _DATA_BLOB(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_char)))
    out_blob = _DATA_BLOB()
    if protect:
        ok = crypt32.CryptProtectData(ctypes.byref(in_blob), "Battery Plug Guard", None, None, None,
                                      CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    else:
        ok = crypt32.CryptUnprotectData(ctypes.byref(in_blob), None, None, None, None,
                                        CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out_blob))
    if not ok:
        raise OSError(ctypes.get_last_error(), "Windows could not protect the saved Tapo password")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out_blob.pbData, wintypes.LPVOID))


def protect_secret(text: str) -> str:
    """Encrypt a secret for this Windows user and mark it so it can be recognised."""
    if not text:
        return ""
    sealed = _dpapi(text.encode("utf-8"), True)
    return SECRET_PREFIX + base64.b64encode(sealed).decode("ascii")


def unprotect_secret(value: str | None) -> str:
    """Decrypt a saved secret. Plain text from older configs is returned unchanged."""
    value = value or ""
    if not value.startswith(SECRET_PREFIX):
        return value
    try:
        sealed = base64.b64decode(value[len(SECRET_PREFIX):], validate=True)
        return _dpapi(sealed, False).decode("utf-8")
    except (OSError, ValueError) as exc:
        raise ValueError("could not decrypt the saved Tapo password") from exc
