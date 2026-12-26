"""Windows Authenticode signature verification via WinVerifyTrust (Slice L).

Uses official Win32 ``wintrust.dll`` + ``crypt32.dll`` APIs through ``ctypes``.
Never trusts unsigned file metadata (e.g. VersionInfo CompanyName) as publisher identity.
"""

from __future__ import annotations

import ctypes
from dataclasses import dataclass
import hashlib
import sys
from typing import Literal, Protocol

SignatureStatus = Literal[
    "verified",
    "verified_no_signer_id",
    "unsigned",
    "invalid",
    "unavailable",
]

# Common WinVerifyTrust HRESULT codes (unsigned 32-bit normalized).
_ERROR_SUCCESS = 0x00000000
_TRUST_E_NOSIGNATURE = 0x800B0100
_TRUST_E_SUBJECT_FORM_UNKNOWN = 0x800B0003
_TRUST_E_PROVIDER_UNKNOWN = 0x800B0001


@dataclass(frozen=True, slots=True)
class SignatureVerificationResult:
    status: SignatureStatus
    signer_subject: str | None
    signer_thumbprint_sha256: str | None
    win32_status: int | None
    detail: str


class AuthenticodeVerifier(Protocol):
    def verify(self, canonical_path: str) -> SignatureVerificationResult: ...


if sys.platform == "win32":
    from ctypes import wintypes

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _WINTRUST_FILE_INFO(ctypes.Structure):
        _fields_ = [
            ("cbStruct", wintypes.DWORD),
            ("pcwszFilePath", wintypes.LPCWSTR),
            ("hFile", wintypes.HANDLE),
            ("pgKnownSubject", ctypes.POINTER(_GUID)),
        ]

    class _WINTRUST_DATA(ctypes.Structure):
        _fields_ = [
            ("cbStruct", wintypes.DWORD),
            ("pPolicyCallbackData", ctypes.c_void_p),
            ("pSIPClientData", ctypes.c_void_p),
            ("dwUIChoice", wintypes.DWORD),
            ("fdwRevocationChecks", wintypes.DWORD),
            ("dwUnionChoice", wintypes.DWORD),
            ("pFile", ctypes.POINTER(_WINTRUST_FILE_INFO)),
            ("dwStateAction", wintypes.DWORD),
            ("hWVTStateData", wintypes.HANDLE),
            ("pwszURLReference", wintypes.LPCWSTR),
            ("dwProvFlags", wintypes.DWORD),
            ("dwUIContext", wintypes.DWORD),
            ("pSignatureSettings", ctypes.c_void_p),
        ]

    class _CERT_CONTEXT(ctypes.Structure):
        _fields_ = [
            ("dwCertEncodingType", wintypes.DWORD),
            ("pbCertEncoded", ctypes.POINTER(ctypes.c_ubyte)),
            ("cbCertEncoded", wintypes.DWORD),
            ("pCertInfo", ctypes.c_void_p),
            ("hCertStore", ctypes.c_void_p),
        ]

    class _CRYPT_DATA_BLOB(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    class _CMSG_SIGNER_INFO_HEADER(ctypes.Structure):
        _fields_ = [
            ("dwVersion", wintypes.DWORD),
            ("Issuer", _CRYPT_DATA_BLOB),
            ("SerialNumber", _CRYPT_DATA_BLOB),
        ]

    class _CERT_INFO_MIN(ctypes.Structure):
        _fields_ = [
            ("dwVersion", wintypes.DWORD),
            ("SerialNumber", _CRYPT_DATA_BLOB),
            ("SignatureAlgorithm", _CRYPT_DATA_BLOB),
            ("Issuer", _CRYPT_DATA_BLOB),
        ]

    # WINTRUST_ACTION_GENERIC_VERIFY_V2: {00AAC56B-CD44-11d0-8CC2-00C04FC295EE}
    _WINTRUST_ACTION_GENERIC_VERIFY_V2 = _GUID(
        0x00AAC56B,
        0xCD44,
        0x11D0,
        (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
    )

    _WTD_UI_NONE = 2
    _WTD_REVOKE_NONE = 0
    _WTD_CHOICE_FILE = 1
    _WTD_STATEACTION_VERIFY = 1
    _WTD_STATEACTION_CLOSE = 2
    _WTD_CACHE_ONLY_URL_RETRIEVAL = 0x00001000

    _CERT_QUERY_OBJECT_FILE = 1
    _CERT_QUERY_CONTENT_FLAG_PKCS7_SIGNED_EMBED = 1 << 10
    _CERT_QUERY_FORMAT_FLAG_BINARY = 1 << 1
    _CMSG_SIGNER_INFO_PARAM = 6
    _X509_ASN_ENCODING = 0x00000001
    _PKCS_7_ASN_ENCODING = 0x00010000
    _CERT_SIMPLE_NAME_STR = 1
    _CERT_NAME_SIMPLE_DISPLAY_TYPE = 4

    _wintrust = ctypes.WinDLL("wintrust", use_last_error=True)
    _crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)

    _wintrust.WinVerifyTrust.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(_WINTRUST_DATA),
    ]
    _wintrust.WinVerifyTrust.restype = wintypes.LONG

    _crypt32.CryptQueryObject.argtypes = [
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _crypt32.CryptQueryObject.restype = wintypes.BOOL

    _crypt32.CryptMsgGetParam.argtypes = [
        ctypes.c_void_p,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _crypt32.CryptMsgGetParam.restype = wintypes.BOOL

    _crypt32.CertEnumCertificatesInStore.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_CERT_CONTEXT),
    ]
    _crypt32.CertEnumCertificatesInStore.restype = ctypes.POINTER(_CERT_CONTEXT)

    _crypt32.CertGetNameStringW.argtypes = [
        ctypes.POINTER(_CERT_CONTEXT),
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.LPWSTR,
        wintypes.DWORD,
    ]
    _crypt32.CertGetNameStringW.restype = wintypes.DWORD

    _crypt32.CertFreeCertificateContext.argtypes = [ctypes.POINTER(_CERT_CONTEXT)]
    _crypt32.CertFreeCertificateContext.restype = wintypes.BOOL

    _crypt32.CertCloseStore.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    _crypt32.CertCloseStore.restype = wintypes.BOOL

    _crypt32.CryptMsgClose.argtypes = [ctypes.c_void_p]
    _crypt32.CryptMsgClose.restype = wintypes.BOOL


def _extract_embedded_signer_win32(path_str: str) -> tuple[str | None, str | None]:
    """Extract signer display name and SHA-256 cert thumbprint from an embedded Authenticode sig."""
    if sys.platform != "win32":
        return None, None
    encoding = wintypes.DWORD()
    content_type = wintypes.DWORD()
    format_type = wintypes.DWORD()
    store_handle = ctypes.c_void_p()
    msg_handle = ctypes.c_void_p()

    ok = _crypt32.CryptQueryObject(
        _CERT_QUERY_OBJECT_FILE,
        ctypes.c_wchar_p(path_str),
        _CERT_QUERY_CONTENT_FLAG_PKCS7_SIGNED_EMBED,
        _CERT_QUERY_FORMAT_FLAG_BINARY,
        0,
        ctypes.byref(encoding),
        ctypes.byref(content_type),
        ctypes.byref(format_type),
        ctypes.byref(store_handle),
        ctypes.byref(msg_handle),
        None,
    )
    if not ok:
        return None, None

    try:
        info_size = wintypes.DWORD(0)
        if not _crypt32.CryptMsgGetParam(
            msg_handle,
            _CMSG_SIGNER_INFO_PARAM,
            0,
            None,
            ctypes.byref(info_size),
        ) or info_size.value == 0:
            return None, None

        info_buf = ctypes.create_string_buffer(info_size.value)
        if not _crypt32.CryptMsgGetParam(
            msg_handle,
            _CMSG_SIGNER_INFO_PARAM,
            0,
            info_buf,
            ctypes.byref(info_size),
        ):
            return None, None

        signer_info = ctypes.cast(info_buf, ctypes.POINTER(_CMSG_SIGNER_INFO_HEADER)).contents
        target_serial = ctypes.string_at(signer_info.SerialNumber.pbData, signer_info.SerialNumber.cbData)

        cert_ptr = _crypt32.CertEnumCertificatesInStore(store_handle, None)
        while cert_ptr:
            cert_ctx = cert_ptr.contents
            # Match leaf certificate by SerialNumber bytes in embedded PKCS#7 store.
            cert_info_ptr = ctypes.cast(cert_ctx.pCertInfo, ctypes.POINTER(_CERT_INFO_MIN))
            c_serial = ctypes.string_at(
                cert_info_ptr.contents.SerialNumber.pbData,
                cert_info_ptr.contents.SerialNumber.cbData,
            )
            if c_serial == target_serial:
                try:
                    raw_cert = ctypes.string_at(cert_ctx.pbCertEncoded, int(cert_ctx.cbCertEncoded))
                    thumbprint = hashlib.sha256(raw_cert).hexdigest()
                    name_len = int(
                        _crypt32.CertGetNameStringW(
                            cert_ptr,
                            _CERT_NAME_SIMPLE_DISPLAY_TYPE,
                            0,
                            None,
                            None,
                            0,
                        )
                    )
                    subject: str | None = None
                    if name_len > 1:
                        name_buf = ctypes.create_unicode_buffer(name_len)
                        _crypt32.CertGetNameStringW(
                            cert_ptr,
                            _CERT_NAME_SIMPLE_DISPLAY_TYPE,
                            0,
                            None,
                            name_buf,
                            name_len,
                        )
                        val = name_buf.value.strip()
                        subject = val if val else None
                    return subject, thumbprint
                finally:
                    _crypt32.CertFreeCertificateContext(cert_ptr)
            cert_ptr = _crypt32.CertEnumCertificatesInStore(store_handle, cert_ptr)
        return None, None
    finally:
        if msg_handle:
            _crypt32.CryptMsgClose(msg_handle)
        if store_handle:
            _crypt32.CertCloseStore(store_handle, 0)


def verify_authenticode_signature(canonical_path: str) -> SignatureVerificationResult:
    """Verify Authenticode signature without UI or blocking network CRL fetches."""
    if sys.platform != "win32":
        return SignatureVerificationResult(
            status="unavailable",
            signer_subject=None,
            signer_thumbprint_sha256=None,
            win32_status=None,
            detail="Windows Authenticode verification is unavailable on non-Windows platforms.",
        )

    file_info = _WINTRUST_FILE_INFO()
    file_info.cbStruct = ctypes.sizeof(_WINTRUST_FILE_INFO)
    file_info.pcwszFilePath = canonical_path
    file_info.hFile = None
    file_info.pgKnownSubject = None

    trust_data = _WINTRUST_DATA()
    trust_data.cbStruct = ctypes.sizeof(_WINTRUST_DATA)
    trust_data.dwUIChoice = _WTD_UI_NONE
    trust_data.fdwRevocationChecks = _WTD_REVOKE_NONE
    trust_data.dwUnionChoice = _WTD_CHOICE_FILE
    trust_data.pFile = ctypes.pointer(file_info)
    trust_data.dwStateAction = _WTD_STATEACTION_VERIFY
    trust_data.dwProvFlags = _WTD_CACHE_ONLY_URL_RETRIEVAL

    action_guid = _WINTRUST_ACTION_GENERIC_VERIFY_V2
    try:
        raw_status = int(
            _wintrust.WinVerifyTrust(None, ctypes.byref(action_guid), ctypes.byref(trust_data))
        )
    finally:
        trust_data.dwStateAction = _WTD_STATEACTION_CLOSE
        _wintrust.WinVerifyTrust(None, ctypes.byref(action_guid), ctypes.byref(trust_data))

    u_status = raw_status & 0xFFFFFFFF
    if u_status == _ERROR_SUCCESS:
        subject, thumbprint = _extract_embedded_signer_win32(canonical_path)
        if thumbprint is None:
            # Windows trust succeeded (e.g. catalog-signed), but no stable embedded signer
            # thumbprint could be extracted. Expose explicitly so callers never treat it as
            # publisher-bound trust without content-hash verification or revalidation.
            return SignatureVerificationResult(
                status="verified_no_signer_id",
                signer_subject=None,
                signer_thumbprint_sha256=None,
                win32_status=raw_status,
                detail="Authenticode trust verified, but no stable embedded signer thumbprint was extracted.",
            )
        return SignatureVerificationResult(
            status="verified",
            signer_subject=subject,
            signer_thumbprint_sha256=thumbprint,
            win32_status=raw_status,
            detail="Authenticode embedded signature verified.",
        )
    if u_status in (_TRUST_E_NOSIGNATURE, _TRUST_E_SUBJECT_FORM_UNKNOWN, _TRUST_E_PROVIDER_UNKNOWN):
        return SignatureVerificationResult(
            status="unsigned",
            signer_subject=None,
            signer_thumbprint_sha256=None,
            win32_status=raw_status,
            detail="Executable does not contain a verifiable Authenticode signature.",
        )
    return SignatureVerificationResult(
        status="invalid",
        signer_subject=None,
        signer_thumbprint_sha256=None,
        win32_status=raw_status,
        detail=f"Authenticode verification failed (Win32 status 0x{u_status:08X}).",
    )


class Win32AuthenticodeVerifier:
    """Default Windows-native Authenticode verifier."""

    def verify(self, canonical_path: str) -> SignatureVerificationResult:
        return verify_authenticode_signature(canonical_path)
