"""Sifreli saglik arsivi.

SQLite'ta yalnizca filtrelemeye yetecek ustveri (id, tarih, tur, durum) acik durur; hasta adi,
olcumler, OCR metni ve aciklama AES-GCM ile sifreli `payload` sutunundadir. Goruntu, WFDB ve CSV
dosyalari data/records/<id>/<ad>.enc olarak sifreli saklanir.
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .config import DATA
from .security import Vault

KINDS = ("ecg", "lab", "document")


class Archive:
    def __init__(self, vault: Vault, folder: Path | None = None) -> None:
        self.vault = vault
        self.root = folder or DATA
        self.records = self.root / "records"
        self.records.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.root / "archive.db", check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("""CREATE TABLE IF NOT EXISTS records(
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, subtype TEXT, created REAL NOT NULL,
            status TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0, payload BLOB NOT NULL)""")
        self.db.execute("CREATE INDEX IF NOT EXISTS ix_created ON records(created)")
        self.db.execute("""CREATE TABLE IF NOT EXISTS audit(
            time REAL NOT NULL, action TEXT NOT NULL, record TEXT, actor TEXT)""")
        self.db.commit()

    # ------------------------------------------------------------ dosyalar
    @staticmethod
    def new_id(kind: str) -> str:
        return f"{kind}-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"

    def _path(self, rid: str, name: str) -> Path:
        p = (self.records / rid / f"{name}.enc").resolve()
        if self.records.resolve() not in p.parents:
            raise ValueError("gecersiz dosya adi")
        return p

    def put_file(self, rid: str, name: str, data: bytes) -> None:
        p = self._path(rid, name)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(self.vault.encrypt(data, f"{rid}/{name}"))

    def get_file(self, rid: str, name: str) -> bytes | None:
        p = self._path(rid, name)
        return self.vault.decrypt(p.read_bytes(), f"{rid}/{name}") if p.exists() else None

    def files(self, rid: str) -> list[str]:
        d = self.records / rid
        return sorted(f.name[:-4] for f in d.glob("*.enc")) if d.is_dir() else []

    # ------------------------------------------------------------ kayitlar
    def save(self, rec: dict, actor: str = "sistem") -> None:
        """rec: {id, kind, subtype, created, status, archived, ...serbest alanlar}"""
        if rec["kind"] not in KINDS:
            raise ValueError(f"bilinmeyen kayit turu: {rec['kind']}")
        with self._lock:
            new = self.db.execute("SELECT 1 FROM records WHERE id=?", (rec["id"],)).fetchone() is None
            self.db.execute(
                "INSERT INTO records(id,kind,subtype,created,status,archived,payload) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, subtype=excluded.subtype, status=excluded.status, "
                "archived=excluded.archived, payload=excluded.payload",
                (rec["id"], rec["kind"], rec.get("subtype"), rec["created"], rec["status"],
                 int(rec.get("archived", False)), self.vault.encrypt_json(rec, rec["id"])))
            if new:
                self._audit("create", rec["id"], actor)
            self.db.commit()

    def get(self, rid: str) -> dict | None:
        with self._lock:
            row = self.db.execute("SELECT id, payload FROM records WHERE id=?", (rid,)).fetchone()
        if not row:
            return None
        rec = self.vault.decrypt_json(row["payload"], row["id"])
        rec["files"] = self.files(rid)
        return rec

    def query(self, kind: str | None = None, subtype: str | None = None, since: float | None = None,
              until: float | None = None, archived: bool | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
        q, a = "SELECT id, payload FROM records WHERE 1=1", []
        for cond, val in (("kind=?", kind), ("subtype=?", subtype), ("created>=?", since), ("created<=?", until),
                          ("archived=?", None if archived is None else int(archived))):
            if val is not None:
                q += f" AND {cond}"
                a.append(val)
        q += " ORDER BY created DESC LIMIT ? OFFSET ?"
        with self._lock:
            rows = self.db.execute(q, (*a, min(limit, 500), offset)).fetchall()
        return [self.vault.decrypt_json(r["payload"], r["id"]) for r in rows]

    def patch(self, rid: str, changes: dict, actor: str = "kullanici") -> dict | None:
        with self._lock:
            rec = self.get(rid)
            if rec is None:
                return None
            rec.pop("files", None)
            rec.update(changes)
            self.save(rec)
            self._audit("update:" + ",".join(sorted(changes)), rid, actor)
            self.db.commit()
        return rec

    def delete(self, rid: str, actor: str = "kullanici") -> bool:
        with self._lock:
            n = self.db.execute("DELETE FROM records WHERE id=?", (rid,)).rowcount
            self._audit("delete", rid, actor)
            self.db.commit()
        d = self._path(rid, "x").parent
        if d.is_dir():
            shutil.rmtree(d)
        return n > 0

    def _audit(self, action: str, rid: str | None, actor: str) -> None:
        self.db.execute("INSERT INTO audit VALUES(?,?,?,?)", (time.time(), action, rid, actor))

    def stats(self) -> dict:
        with self._lock:
            rows = self.db.execute("SELECT kind, COUNT(*) n FROM records GROUP BY kind").fetchall()
        return {r["kind"]: r["n"] for r in rows}

    def close(self) -> None:
        self.db.close()
