"""Saha kara kutusu: tarama sirasinda sunucu ne gordu, neden cekmedi / okuyamadi.

Gercek kullanimda (vizit, acil) bilgisayarin basinda kimse olmaz; "EKG'ye baktim, olcmedi" denildiginde
nedenin sonradan bulunabilmesi icin her oturum satir satir (JSONL) data/logs/trace-YYYYMMDD.jsonl
dosyasina yazilir. GORUNTU, METIN ve OLCUM DEGERI YAZILMAZ: yalnizca durum, sure, boyut, guven ve hata
kodlari. Dosyalar `keep_days` gun sonra silinir.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path


class Trace:
    def __init__(self, folder: Path, keep_days: int = 14) -> None:
        self.dir, self._lock, self._day, self._f = Path(folder), threading.Lock(), None, None
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            for p in self.dir.glob("trace-*.jsonl"):
                if time.time() - p.stat().st_mtime > keep_days * 86400:
                    p.unlink(missing_ok=True)
        except OSError:
            pass

    def log(self, ev: str, **kw) -> None:
        """Hicbir kosulda cagirani durdurmaz (disk dolu vb.)."""
        now = time.time()
        line = json.dumps({"t": time.strftime("%H:%M:%S", time.localtime(now)) + f".{int(now * 10) % 10}", "ev": ev, **kw}, ensure_ascii=False, default=str)
        try:
            with self._lock:
                day = time.strftime("%Y%m%d", time.localtime(now))
                if day != self._day:
                    if self._f:
                        self._f.close()
                    self._f, self._day = open(self.dir / f"trace-{day}.jsonl", "a", encoding="utf-8"), day
                self._f.write(line + "\n")
                self._f.flush()
        except (OSError, ValueError):
            pass

    def close(self) -> None:
        with self._lock:
            if self._f:
                self._f.close()
                self._f = None


class LiveSummary:
    """Canli akisin saniyelik ozeti (her kareyi yazmak yerine)."""

    def __init__(self) -> None:
        self.reset(time.time())

    def reset(self, now: float) -> None:
        self.t0, self.n, self.states, self.best, self.size, self.hint = now, 0, {}, None, None, None

    def add(self, st: dict, dets: list, shape: tuple) -> None:
        self.n += 1
        self.states[st["state"]] = self.states.get(st["state"], 0) + 1
        self.size = f"{shape[1]}x{shape[0]}"
        self.hint = st.get("hint") or st.get("probe") or self.hint
        for d in dets:
            if self.best is None or d.conf > self.best[1]:
                self.best = (d.cls, round(d.conf, 2), round((d.box[2] - d.box[0]) * (d.box[3] - d.box[1]), 3))

    def due(self, now: float, every: float = 1.0) -> dict | None:
        if now - self.t0 < every or not self.n:
            return None
        out = {"n": self.n, "size": self.size, "states": self.states, "best": self.best}
        if self.hint:
            out["hint"] = self.hint
        self.reset(now)
        return out
