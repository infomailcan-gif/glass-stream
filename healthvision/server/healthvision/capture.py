"""Smart Medical Capture Engine.

Kare akisindan (JPEG) saglik belgesini izler; yeterince sabit ve net olunca telefondan resmi
DAT fotografi ister. Foto gelmezse penceredeki en iyi video karesini kullanir ve kaydi
`video_frame` olarak isaretler. Ayni belgeye bakmaya devam edilmesi yeni kayit acmaz.

Bu modul saf mantiktir (ag / model bilmez); testlerde sahte algilayici ile calistirilir.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from .config import Settings
from .imaging import Box, Fingerprint, Quality, assess, crop


@dataclass
class Detection:
    cls: str  # "ecg" | "lab" | "document"
    conf: float
    box: Box


@dataclass
class Candidate:
    jpeg: bytes
    image: np.ndarray
    det: Detection
    quality: Quality
    time: float


@dataclass
class Capture:
    """Analiz hattina verilen yakalama."""
    id: str
    cls: str
    conf: float
    box: Box | None
    data: bytes  # orijinal dosya (degistirilmeden saklanir)
    source: str  # "dat_photo" | "video_frame" | "upload"
    time: float
    quality: Quality | None = None
    meta: dict = field(default_factory=dict)


def iou(a: Box, b: Box) -> float:
    ix, iy = max(0.0, min(a[2], b[2]) - max(a[0], b[0])), max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    u = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / u if u > 0 else 0.0


class CaptureEngine:
    """Mukerrer ayrimi (olcum: docs/TEST_RAPORU.md):
      * EKG: gorsel benzerlik farkli hastalari net ayiriyor (ayni ~0,55-0,9 / farkli <= 0,32).
      * Tahlil: ayni sablonlu iki raporun degerleri goruntuden AYRILAMIYOR (AUC 0,76). Gorsel olarak
        benzeyen tahlil atlanmaz; `recheck` isaretiyle sessizce okunur, karari degerler verir (pipeline).
    """

    SAME = 0.45
    LATCH_LOST_S = 2.0  # belge bu kadar gorunmezse kilit kalkar (ama yakin gecmisle yine karsilastirilir)
    RECHECK_S = 5.0  # tahlilde iki sessiz okuma arasindaki en kisa sure

    def __init__(self, cfg: Settings, on_request_photo: Callable[[str], bool], on_capture: Callable[[Capture], None],
                 on_event: Callable[[str, dict], None], new_id: Callable[[str], str], clock: Callable[[], float] = time.time) -> None:
        self.cfg, self.clock = cfg, clock
        self.request_photo, self.on_capture, self.on_event, self.new_id = on_request_photo, on_capture, on_event, new_id
        self._lock = threading.RLock()
        self.recent: deque[tuple[Fingerprint, str, float]] = deque(maxlen=24)  # son belgeler
        self.reset()

    def reset(self) -> None:
        with self._lock:
            self.window: deque[Detection | None] = deque(maxlen=self.cfg.stable_window)
            self.best: Candidate | None = None
            self.pending: tuple[str, Candidate, float] | None = None  # foto bekleniyor
            self.latched: tuple[str, float] | None = None  # (kayit id, son gorulme)
            self.low_since: float | None = None
            self.last_hint = float("-inf")
            self._latch_check = 0.0
            self._recheck, self._captured_at = None, float("-inf")
            self._misses, self._last_box, self._last_seen, self._moved = 0, None, 0.0, False

    # ------------------------------------------------------------ kare
    def on_frame(self, jpeg: bytes, img: np.ndarray, dets: list[Detection]) -> dict:
        """Bir kareyi isle; arayuz icin durum sozlugu doner."""
        with self._lock:
            now = self.clock()
            self._expire_pending(now)
            det = max((d for d in dets if d.conf >= self.cfg.detect_min_conf), key=lambda d: d.conf, default=None)
            self.window.append(det)
            if det is None:
                if self.latched and now - self.latched[1] > self.LATCH_LOST_S:
                    self.latched = None
                if not any(self.window):
                    self.best, self.low_since = None, None
                return {"state": "searching"}

            q = assess(crop(img, det.box))
            out = {"cls": det.cls, "conf": round(det.conf, 3), "box": det.box, "quality": q.dict()}

            # Sayfa cevirme izi: belge ani yer degistirdi ya da kisa sure kayboldu
            if self._last_box is not None and (iou(self._last_box, det.box) < 0.5 or now - self._last_seen > 0.7):
                self._moved = True
            self._last_box, self._last_seen = det.box, now

            if self.latched and det.cls != "ecg" and self._moved and now - self._captured_at > self.RECHECK_S:
                self.latched, self.best = None, None
                self.window.clear()
                self.window.append(det)
            if self.latched:
                # Ayni belge mi? Her karede degil, saniyede bir kontrol et
                if now - self._latch_check > 1.0:
                    self._latch_check = now
                    if q.score >= self.cfg.min_quality * 0.7:
                        hit = self._find_recent(Fingerprint(crop(img, det.box)), now)
                        if hit is None:
                            self._misses += 1
                        else:
                            self._misses = 0
                            self.latched = (hit, now)
                        if self._misses >= 3:  # 3 kez ust uste farkli: gercekten yeni belge
                            self.latched, self._misses, self.best = None, 0, None
                            self.window.clear()
                if self.latched:
                    self.latched = (self.latched[0], now)
                    return {**out, "state": "done", "record": self.latched[0]}

            if self.pending:
                return {**out, "state": "capturing"}

            cand = Candidate(jpeg, img, det, q, now)
            if self.best is None or now - self.best.time > 1.5 or q.score > self.best.quality.score:
                self.best = cand

            hits = [d for d in self.window if d and d.cls == det.cls and iou(d.box, det.box) > 0.4]
            stable = len(hits) >= self.cfg.stable_hits
            if not stable:
                return {**out, "state": "stabilizing"}
            if self.best.quality.score < self.cfg.min_quality:
                self.low_since = self.low_since or now
                if now - self.low_since > self.cfg.low_quality_hint_s and now - self.last_hint > 15:
                    self.last_hint = now
                    self.on_event("low_quality", {"reasons": self.best.quality.reasons, "cls": det.cls})
                return {**out, "state": "low_quality"}
            self.low_since = None

            best = self.best
            hit = self._find_recent(Fingerprint(crop(best.image, best.det.box)), now)
            if hit and det.cls == "ecg":
                self.latched = (hit, now)
                self.on_event("duplicate", {"record": hit})
                return {**out, "state": "done", "record": hit}

            cid, self._recheck = self.new_id(det.cls), hit
            if not hit:
                self.on_event("detected", {"capture": cid, "cls": det.cls})
            if self.request_photo(cid):
                self.pending = (cid, best, now + self.cfg.photo_timeout_s)
                return {**out, "state": "capturing", "capture": cid}
            self._finish(cid, best, None)
            return {**out, "state": "analyzing", "capture": cid}

    # ------------------------------------------------------------ foto
    def on_photo(self, cid: str, data: bytes, img: np.ndarray | None, det: Detection | None) -> bool:
        """Telefondan gelen yuksek cozunurluklu foto. Uygun degilse video karesine duser."""
        with self._lock:
            if not self.pending or self.pending[0] != cid:
                return False
            _, best, _ = self.pending
            self.pending = None
            ok = img is not None and det is not None
            if ok:
                q = assess(crop(img, det.box))
                if q.score >= max(self.cfg.min_quality, best.quality.score * 0.8):
                    self._finish(cid, best, (data, img, det, q))
                    return True
            self._finish(cid, best, None, note="foto_yetersiz")
            return True

    def photo_failed(self, cid: str) -> None:
        with self._lock:
            if self.pending and self.pending[0] == cid:
                _, best, _ = self.pending
                self.pending = None
                self._finish(cid, best, None, note="foto_alinamadi")

    def _expire_pending(self, now: float) -> None:
        if self.pending and now > self.pending[2]:
            cid, best, _ = self.pending
            self.pending = None
            self._finish(cid, best, None, note="foto_zaman_asimi")

    def _finish(self, cid: str, best: Candidate, photo, note: str | None = None) -> None:
        now = self.clock()
        self.recent.append((Fingerprint(crop(best.image, best.det.box)), cid, now))
        if photo:
            data, img, det, q = photo
            self.recent.append((Fingerprint(crop(img, det.box)), cid, now))
            cap = Capture(cid, best.det.cls, max(det.conf, best.det.conf), det.box, data, "dat_photo", now, q)
        else:
            cap = Capture(cid, best.det.cls, best.det.conf, best.det.box, best.jpeg, "video_frame", now, best.quality,
                          {"note": note} if note else {})
        self.latched, self.best, self.low_since, self._misses = (cid, now), None, None, 0
        self._latch_check = self._captured_at = now
        self._moved = False
        if self._recheck:
            cap.meta["recheck"], self._recheck = self._recheck, None
        self.on_capture(cap)

    # ------------------------------------------------------------ mukerrer
    def _find_recent(self, fp: Fingerprint, now: float) -> str | None:
        best, rid = 0.0, None
        for other, cid, _ in reversed(self.recent):
            s = fp.similarity(other)
            if s > best:
                best, rid = s, cid
            if best > 0.8:
                break
        return rid if best >= self.SAME else None

    def forget(self, cid: str) -> None:
        """Kayit silindi / analiz basarisiz: ayni belge yeniden taranabilsin."""
        with self._lock:
            self.recent = deque((r for r in self.recent if r[1] != cid), maxlen=self.recent.maxlen)
            if self.latched and self.latched[0] == cid:
                self.latched = None
