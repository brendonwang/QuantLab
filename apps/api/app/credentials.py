import ctypes
import os
import sys
from ctypes import POINTER, byref, c_char_p, c_int32, c_uint32, c_void_p, string_at

_SERVICE = "QuantLab"
_ACCOUNTS = {
    "TIINGO_API_TOKEN": "tiingo-api-token",
    "ALPACA_PAPER_API_KEY": "alpaca-paper-api-key",
    "ALPACA_PAPER_SECRET_KEY": "alpaca-paper-secret-key",
}
_ERR_ITEM_NOT_FOUND = -25300


def _security():
    if sys.platform != "darwin":
        raise RuntimeError("macos_keychain_unavailable")
    try:
        framework = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    except OSError as error:
        raise RuntimeError("macos_keychain_unavailable") from error
    framework.SecKeychainFindGenericPassword.restype = c_int32
    framework.SecKeychainFindGenericPassword.argtypes = [
        c_void_p,
        c_uint32,
        c_char_p,
        c_uint32,
        c_char_p,
        POINTER(c_uint32),
        POINTER(c_void_p),
        POINTER(c_void_p),
    ]
    framework.SecKeychainAddGenericPassword.restype = c_int32
    framework.SecKeychainAddGenericPassword.argtypes = [
        c_void_p,
        c_uint32,
        c_char_p,
        c_uint32,
        c_char_p,
        c_uint32,
        c_void_p,
        POINTER(c_void_p),
    ]
    framework.SecKeychainItemModifyContent.restype = c_int32
    framework.SecKeychainItemModifyContent.argtypes = [c_void_p, c_void_p, c_uint32, c_void_p]
    framework.SecKeychainItemDelete.restype = c_int32
    framework.SecKeychainItemDelete.argtypes = [c_void_p]
    framework.SecKeychainItemFreeContent.restype = c_int32
    framework.SecKeychainItemFreeContent.argtypes = [c_void_p, c_void_p]
    return framework


def _release(item) -> None:
    core_foundation = ctypes.CDLL(
        "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
    )
    core_foundation.CFRelease.argtypes = [c_void_p]
    core_foundation.CFRelease(item)


def _find(framework, name: str):
    service = _SERVICE.encode()
    account = _ACCOUNTS[name].encode()
    length, data, item = c_uint32(), c_void_p(), c_void_p()
    status = framework.SecKeychainFindGenericPassword(
        None,
        len(service),
        service,
        len(account),
        account,
        byref(length),
        byref(data),
        byref(item),
    )
    return status, length, data, item


def _keychain_read(name: str) -> str | None:
    if name not in _ACCOUNTS or sys.platform != "darwin":
        return None
    framework = _security()
    status, length, data, item = _find(framework, name)
    if status == _ERR_ITEM_NOT_FOUND:
        return None
    if status != 0:
        raise RuntimeError("macos_keychain_unavailable")
    try:
        return string_at(data, length.value).decode("utf-8") or None
    finally:
        framework.SecKeychainItemFreeContent(None, data)
        _release(item)


def _credential_lookups_disabled() -> bool:
    return os.environ.get("QUANTLAB_DISABLE_CREDENTIAL_LOOKUPS") == "1"


def get_credential(name: str) -> str | None:
    if name not in _ACCOUNTS:
        raise ValueError("unknown credential")
    if _credential_lookups_disabled():
        return None
    environment = os.environ.get(name)
    if environment and environment.strip():
        return environment
    try:
        return _keychain_read(name)
    except (OSError, RuntimeError):
        return None


def credential_status(name: str) -> dict[str, bool]:
    if name not in _ACCOUNTS:
        raise ValueError("unknown credential")
    if _credential_lookups_disabled():
        return {"configured": False, "environment_override": False}
    environment = bool(os.environ.get(name, "").strip())
    try:
        configured = environment or bool(_keychain_read(name))
    except (OSError, RuntimeError):
        configured = environment
    return {"configured": configured, "environment_override": environment}


def save_credential(name: str, value: str) -> None:
    if name not in _ACCOUNTS:
        raise ValueError("unknown credential")
    if sys.platform != "darwin":
        raise RuntimeError("macos_keychain_unavailable")
    framework = _security()
    encoded = value.encode("utf-8")
    status, _, _, item = _find(framework, name)
    if status == 0:
        try:
            buffer = ctypes.create_string_buffer(encoded)
            status = framework.SecKeychainItemModifyContent(item, None, len(encoded), buffer)
        finally:
            _release(item)
    elif status == _ERR_ITEM_NOT_FOUND:
        service, account = _SERVICE.encode(), _ACCOUNTS[name].encode()
        buffer, item = ctypes.create_string_buffer(encoded), c_void_p()
        status = framework.SecKeychainAddGenericPassword(
            None,
            len(service),
            service,
            len(account),
            account,
            len(encoded),
            buffer,
            byref(item),
        )
        if item:
            _release(item)
    if status != 0:
        raise RuntimeError("macos_keychain_unavailable")


def clear_credential(name: str) -> None:
    if name not in _ACCOUNTS:
        raise ValueError("unknown credential")
    if sys.platform != "darwin":
        raise RuntimeError("macos_keychain_unavailable")
    framework = _security()
    status, _, _, item = _find(framework, name)
    if status == _ERR_ITEM_NOT_FOUND:
        return
    if status != 0:
        raise RuntimeError("macos_keychain_unavailable")
    try:
        status = framework.SecKeychainItemDelete(item)
    finally:
        _release(item)
    if status != 0:
        raise RuntimeError("macos_keychain_unavailable")
