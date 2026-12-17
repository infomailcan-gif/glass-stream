"""Anahtar yonetimi, sifreleme ve cihaz yetkilendirme.

* Ana anahtar (32 bayt) diske yalnizca Windows DPAPI ile sifrelenmis yazilir: dosya baska bir
  bilgisayara ya da baska bir Windows kullanicisina kopyalanirsa acilamaz.
* Arsiv dosyalari ve kayit icerikleri AES-256-GCM ile sifrelenir.
* Telefon, eslestirme sirasinda verilen rastgele jeton ile baglanir. Jetonun kendisi degil
  SHA-256 ozeti saklanir.
* Telefon baglantisi TLS'tir; sertifika parmak izi eslestirme QR'inda tasinir ve uygulama
  yalnizca o sertifikayi kabul eder (pinning).
"""

from __future__ import annotations

import ctypes
import datetime as dt
import hashlib
import hmac
import json
import os
import secrets
import sys
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.x509.oid import NameOID

from .config import DATA

MAGIC = b"HVE1"


# ---------------------------------------------------------------- DPAPI
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _dpapi(data: bytes, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("DPAPI yalnizca Windows'ta var")
    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    buf = ctypes.create_string_buffer(data, len(data))
    src, dst = _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), _Blob()
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # 0x1 = CRYPTPROTECT_UI_FORBIDDEN
    if not fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(dst)):
        raise OSError("DPAPI islemi basarisiz (dosya baska bir kullaniciya ait olabilir)")
    try:
        return ctypes.string_at(dst.pbData, dst.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(dst.pbData, ctypes.c_void_p))


class Vault:
    """Ana anahtar + AES-GCM sifreleme."""

    def __init__(self, folder: Path | None = None) -> None:
        self.folder = folder or DATA / "secrets"
        self.folder.mkdir(parents=True, exist_ok=True)
        f = self.folder / "master.key"
        if f.exists():
            key = _dpapi(f.read_bytes(), protect=False)
        else:
            key = secrets.token_bytes(32)
            f.write_bytes(_dpapi(key, protect=True))
        self._aes = AESGCM(key)
        self._mac = hmac.new(key, b"hv-patient-key", hashlib.sha256).digest()

    def pseudonym(self, ident: str) -> str:
        """Kimlik bilgisinden geri dondurulemez takma anahtar (ana anahtar olmadan hesaplanamaz)."""
        return hmac.new(self._mac, ident.strip().casefold().encode(), hashlib.sha256).hexdigest()[:16]

    def encrypt(self, data: bytes, aad: str = "") -> bytes:
        nonce = os.urandom(12)
        return MAGIC + nonce + self._aes.encrypt(nonce, data, aad.encode())

    def decrypt(self, data: bytes, aad: str = "") -> bytes:
        if data[:4] != MAGIC:
            raise ValueError("Sifreli dosya bicimi taninmadi")
        return self._aes.decrypt(data[4:16], data[16:], aad.encode())

    def encrypt_json(self, obj, aad: str = "") -> bytes:
        return self.encrypt(json.dumps(obj, ensure_ascii=False).encode("utf-8"), aad)

    def decrypt_json(self, data: bytes, aad: str = ""):
        return json.loads(self.decrypt(data, aad))


# ---------------------------------------------------------------- cihaz jetonlari
class Devices:
    def __init__(self, folder: Path | None = None) -> None:
        self.file = (folder or DATA / "secrets") / "devices.json"
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self._pending: tuple[str, float] | None = None

    def _load(self) -> list[dict]:
        try:
            return json.loads(self.file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []

    def _save(self, items: list[dict]) -> None:
        self.file.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")

    def new_pairing_code(self) -> str:
        """10 dakika gecerli, tek kullanimlik eslestirme kodu."""
        code = secrets.token_urlsafe(24)
        self._pending = (code, dt.datetime.now().timestamp() + 600)
        return code

    def pair(self, code: str, name: str) -> str | None:
        p = self._pending
        if not p or dt.datetime.now().timestamp() > p[1] or not hmac.compare_digest(code, p[0]):
            return None
        self._pending = None
        token = secrets.token_urlsafe(32)
        items = self._load()
        items.append({"id": secrets.token_hex(4), "name": name[:60],
                      "hash": hashlib.sha256(token.encode()).hexdigest(),
                      "created": dt.datetime.now().isoformat(timespec="seconds")})
        self._save(items)
        return token

    def check(self, token: str | None) -> dict | None:
        if not token:
            return None
        h = hashlib.sha256(token.encode()).hexdigest()
        for d in self._load():
            if hmac.compare_digest(d["hash"], h):
                return d
        return None

    def list(self) -> list[dict]:
        return [{k: d[k] for k in ("id", "name", "created")} for d in self._load()]

    def revoke(self, device_id: str) -> bool:
        items = self._load()
        left = [d for d in items if d["id"] != device_id]
        self._save(left)
        return len(left) != len(items)


# ---------------------------------------------------------------- TLS
def ensure_certificate(folder: Path | None = None) -> tuple[Path, Path, str]:
    """Kendinden imzali sertifika uret (yoksa). Doner: (cert, key, sha256 parmak izi)."""
    folder = folder or DATA / "secrets"
    folder.mkdir(parents=True, exist_ok=True)
    cert_f, key_f = folder / "server.pem", folder / "server.key"
    if not (cert_f.exists() and key_f.exists()):
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "HealthVision Local")])
        now = dt.datetime.now(dt.timezone.utc)
        cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
                .public_key(key.public_key()).serial_number(x509.random_serial_number())
                .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=3650))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("healthvision.local")]), critical=False)
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .sign(key, hashes.SHA256()))
        key_f.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                            serialization.NoEncryption()))
        cert_f.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    cert = x509.load_pem_x509_certificate(cert_f.read_bytes())
    fp = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return cert_f, key_f, fp
