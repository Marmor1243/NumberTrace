"""Local, encrypted-at-rest storage for OAuth tokens.

On Windows the blob is encrypted with DPAPI (bound to the current Windows user, no key
file to manage). Elsewhere we fall back to an owner-only file and say so in the status API.
Token values never leave this module except through `StoredCredentials`.
"""

import ctypes
import json
import os
from ctypes import wintypes
from dataclasses import asdict, dataclass
from pathlib import Path

_ENTROPY = b"NumberTrace/token-store/v1"


class TokenProtectionError(RuntimeError):
    pass


@dataclass
class StoredCredentials:
    email: str
    access_token: str
    refresh_token: str
    expires_at: float  # epoch seconds
    scope: str
    connected_at: str
    needs_reauth: bool = False


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


class DpapiProtector:
    name = "windows-dpapi"
    encrypted = True

    def __init__(self) -> None:
        self._crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        blob_p = ctypes.POINTER(_DataBlob)
        self._crypt32.CryptProtectData.argtypes = [
            blob_p, wintypes.LPCWSTR, blob_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob_p,
        ]
        self._crypt32.CryptUnprotectData.argtypes = [
            blob_p, ctypes.c_void_p, blob_p, ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, blob_p,
        ]
        self._crypt32.CryptProtectData.restype = wintypes.BOOL
        self._crypt32.CryptUnprotectData.restype = wintypes.BOOL
        self._kernel32.LocalFree.argtypes = [ctypes.c_void_p]

    @staticmethod
    def _blob(data: bytes) -> tuple[_DataBlob, ctypes.Array]:
        buf = ctypes.create_string_buffer(data, len(data))
        return _DataBlob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(self, fn, data: bytes, *leading) -> bytes:
        src, _src_buf = self._blob(data)
        entropy, _ent_buf = self._blob(_ENTROPY)
        out = _DataBlob()
        ok = fn(ctypes.byref(src), *leading, ctypes.byref(entropy), None, None, 1, ctypes.byref(out))
        if not ok:
            raise TokenProtectionError("Windows DPAPI operation failed")
        try:
            return ctypes.string_at(ctypes.cast(out.pbData, ctypes.c_void_p), out.cbData)
        finally:
            self._kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))

    def protect(self, data: bytes) -> bytes:
        return self._call(self._crypt32.CryptProtectData, data, "NumberTrace")

    def unprotect(self, data: bytes) -> bytes:
        return self._call(self._crypt32.CryptUnprotectData, data, None)


class FilePermissionProtector:
    """Non-Windows fallback: no encryption, relies on owner-only file permissions."""

    name = "file-permissions"
    encrypted = False  # flagged so newer code can tell it apart: it is NOT encryption

    def protect(self, data: bytes) -> bytes:
        return data

    def unprotect(self, data: bytes) -> bytes:
        return data


def default_protector():
    return DpapiProtector() if os.name == "nt" else FilePermissionProtector()


class TokenStore:
    def __init__(self, path: Path, protector=None) -> None:
        self.path = path
        self.protector = protector or default_protector()

    def save(self, creds: StoredCredentials) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        blob = self.protector.protect(json.dumps(asdict(creds)).encode("utf-8"))
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(blob)
        os.replace(tmp, self.path)

    def load(self) -> StoredCredentials | None:
        if not self.path.exists():
            return None
        try:
            raw = self.protector.unprotect(self.path.read_bytes())
            return StoredCredentials(**json.loads(raw))
        except (TokenProtectionError, ValueError, TypeError, OSError):
            # Unreadable (e.g. copied from another Windows user): treat as not connected.
            return None

    def delete(self) -> bool:
        existed = self.path.exists()
        self.path.unlink(missing_ok=True)
        self.path.with_suffix(".tmp").unlink(missing_ok=True)
        return existed

    def mark_needs_reauth(self) -> None:
        creds = self.load()
        if creds and not creds.needs_reauth:
            creds.needs_reauth = True
            self.save(creds)
