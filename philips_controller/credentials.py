"""Access keys of Hue Bridges, kept in Windows Credential Manager."""
from __future__ import annotations

import ctypes
import json
from ctypes import wintypes
from dataclasses import asdict, dataclass
from typing import Protocol

_GENERIC, _PERSIST_LOCAL_MACHINE = 1, 2
_ERROR_NOT_FOUND = 1168


@dataclass(frozen=True)
class BridgeAccess:
    key: str
    fingerprint: str  # SHA-256 of the bridge's certificate when it was authorized

    def __repr__(self) -> str:  # so the key cannot end up in a log or an error message
        return "BridgeAccess(...)"


class Credentials(Protocol):
    def get(self, bridge_id: str) -> BridgeAccess | None: ...

    def set(self, bridge_id: str, access: BridgeAccess) -> None: ...

    def delete(self, bridge_id: str) -> None: ...


class _CREDENTIAL(ctypes.Structure):
    _fields_ = [
        ("Flags", wintypes.DWORD),
        ("Type", wintypes.DWORD),
        ("TargetName", wintypes.LPWSTR),
        ("Comment", wintypes.LPWSTR),
        ("LastWritten", wintypes.FILETIME),
        ("CredentialBlobSize", wintypes.DWORD),
        ("CredentialBlob", ctypes.POINTER(ctypes.c_char)),
        ("Persist", wintypes.DWORD),
        ("AttributeCount", wintypes.DWORD),
        ("Attributes", ctypes.c_void_p),
        ("TargetAlias", wintypes.LPWSTR),
        ("UserName", wintypes.LPWSTR),
    ]


class WindowsCredentials:
    def __init__(self, prefix: str = "PhilipsController:hue:"):
        self._prefix = prefix
        self._api = ctypes.WinDLL("advapi32", use_last_error=True)
        self._api.CredReadW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_CREDENTIAL)),
        ]
        self._api.CredWriteW.argtypes = [ctypes.POINTER(_CREDENTIAL), wintypes.DWORD]
        self._api.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
        self._api.CredFree.argtypes = [ctypes.c_void_p]

    def get(self, bridge_id: str) -> BridgeAccess | None:
        found = ctypes.POINTER(_CREDENTIAL)()
        if not self._api.CredReadW(self._prefix + bridge_id, _GENERIC, 0, ctypes.byref(found)):
            self._check_not_found()
            return None
        try:
            credential = found.contents
            blob = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
        finally:
            self._api.CredFree(found)
        return BridgeAccess(**json.loads(blob))

    def set(self, bridge_id: str, access: BridgeAccess) -> None:
        blob = json.dumps(asdict(access)).encode()
        credential = _CREDENTIAL(
            Type=_GENERIC,
            TargetName=self._prefix + bridge_id,
            CredentialBlobSize=len(blob),
            CredentialBlob=ctypes.create_string_buffer(blob, len(blob)),
            Persist=_PERSIST_LOCAL_MACHINE,
            UserName="Hue Bridge",
        )
        if not self._api.CredWriteW(ctypes.byref(credential), 0):
            raise ctypes.WinError(ctypes.get_last_error())

    def delete(self, bridge_id: str) -> None:
        if not self._api.CredDeleteW(self._prefix + bridge_id, _GENERIC, 0):
            self._check_not_found()

    @staticmethod
    def _check_not_found() -> None:
        error = ctypes.get_last_error()
        if error != _ERROR_NOT_FOUND:
            raise ctypes.WinError(error)
