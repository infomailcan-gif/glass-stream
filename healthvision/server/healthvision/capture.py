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
    MIN_ECG_PX = 220_000  # EKG kirpintisi bundan az pikselse kalp hizi bile guvenilmez (eval_lowres: 650x460 calisiyor, 678x276 calismiyor)
    PHOTO_PX = 1080 * 1440  # DAT akis fotografinin boyutu (gercek cihazda olculdu)

    def __init__(self, cfg: Settings, on_request_photo: Callable[[str], bool], on_capture: Callable[[Capture], None],
                 on_event: Callable[[str, dict], None], new_id: Callable[[str], str], clock: Callable[[], float] = time.time,
                 can_photo: Callable[[], bool] | None = None) -> None:
        self.cfg, self.clock = cfg, clock
        self.can_photo = can_photo or (lambda: False)  # telefon fotograf cekebiliyor mu (kare yerine foto analiz edilir)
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
            self._since, self._req_at = None, None  # belgenin ilk gorulme ve foto isteme ani
            self._photo, self._photo_tries, self._hold_until = None, 0, float("-inf")
            self._areas: dict[str, float] = {}  # kayit -> yakalama anindaki kutu alani (kareye oranla)
            self._upgrade: dict[str, float] = {}  # yaklasilinca yeniden cekilebilecek (sinirli okunan) EKG'ler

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
                    self.best, self.low_since, self._since = None, None, None
                return {"state": "searching"}

            if self._since is None:
                self._since = now
            q = assess(crop(img, det.box))
            out = {"cls": det.cls, "conf": round(det.conf, 3), "box": det.box, "quality": q.dict()}

            # Sayfa cevirme izi: belge ani yer degistirdi ya da kisa sure kayboldu
            if self._last_box is not None and (iou(self._last_box, det.box) < 0.5 or now - self._last_seen > 0.7):
                self._moved = True
            self._last_box, self._last_seen = det.box, now

            if self.latched and det.cls == "ecg" and self._closer(self.latched[0], det.box):
                # Uzaktan yalnizca hizi okunan EKG'ye yaklasildi: ayrintili olcum icin yeniden cek
                self.latched, self.best = None, None
                self.window.clear()
                self.window.append(det)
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
            if now < self._hold_until:
                return {**out, "state": "stabilizing"}

            cand = Candidate(jpeg, img, det, q, now)
            if self.best is None or now - self.best.time > 1.5 or q.score > self.best.quality.score:
                self.best = cand

            hits = [d for d in self.window if d and d.cls == det.cls and iou(d.box, det.box) > 0.4]
            stable = len(hits) >= self.cfg.stable_hits
            if not stable:
                return {**out, "state": "stabilizing"}
            reasons = self._frame_problem(self.best, det)
            if reasons is not None:
                self.low_since = self.low_since or now
                if now - self.low_since > self.cfg.low_quality_hint_s and now - self.last_hint > 15:
                    self.last_hint = now
                    self.on_event("low_quality", {"reasons": reasons, "cls": det.cls})
                return {**out, "state": "low_quality"}
            self.low_since = None

            best = self.best
            hit = self._find_recent(Fingerprint(crop(best.image, best.det.box)), now)
            closer = det.cls == "ecg" and self._closer(hit, det.box)
            if hit and det.cls == "ecg" and not closer:
                self.latched = (hit, now)
                self.on_event("duplicate", {"record": hit})
                return {**out, "state": "done", "record": hit}

            cid, self._recheck = self.new_id(det.cls), hit
            if closer:
                self._upgrade.pop(hit, None)
            if not hit:
                self.on_event("detected", {"capture": cid, "cls": det.cls})
            self._req_at = now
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
            cand = None
            if img is not None and det is not None:
                cand = (data, img, det, assess(crop(img, det.box)))
                if self._photo is None or cand[3].score > self._photo[3].score:
                    self._photo = cand
            if cand is None and self._photo_tries < 1:
                # Fotografta belge yok (bas oynadi): video karesine dusmeden once bir kez daha cek
                self._photo_tries += 1
                if self.request_photo(cid):
                    self.pending = (cid, best, self.clock() + self.cfg.photo_timeout_s)
                    return True
            low = self._photo is not None and self._photo[3].score < self.cfg.min_quality
            self._settle(cid, best, "foto_dusuk_kalite" if low else None if self._photo else "foto_yetersiz")
            return True

    def photo_failed(self, cid: str) -> None:
        with self._lock:
            if self.pending and self.pending[0] == cid:
                self._settle(cid, self.pending[1], "foto_alinamadi")

    def _expire_pending(self, now: float) -> None:
        if self.pending and now > self.pending[2]:
            self._settle(self.pending[0], self.pending[1], "foto_zaman_asimi")

    def _settle(self, cid: str, best: Candidate, note: str | None) -> None:
        """Bekleyen yakalamayi kapat. Fotograf video karesinin ~2 kati piksel tasir ve netlik olcutu ekran
        fotograflarinda guvenilmez (okunabilen gercek cekimler 0 puan aldi): belgeyi gosteren foto her zaman
        kareye tercih edilir. Gercekten okunamazsa analiz sonucu yeniden cekimi tetikler (hub)."""
        photo, self._photo, self._photo_tries, self.pending = self._photo, None, 0, None
        self._finish(cid, best, photo, note=note)

    def _frame_problem(self, best: Candidate, det: Detection) -> list[str] | None:
        """Bu kareyle yakalama baslatilamaz mi? None: baslatilabilir.

        Fotograf cekilebiliyorsa kare yalnizca "belge burada ve sabit" demek icindir: analiz 1080x1440
        fotografla yapilir. Canli yayin 504x896'ya dusunce (Bluetooth bandi) karenin cozunurluk / netlik
        puani hicbir zaman esigi gecemiyor ve foto hic istenmiyordu (2026-12-25 gercek oturum). Bu durumda
        yalnizca fotografin da duzeltemeyecegi sorunlara bakilir: karanlik ve belgenin cok kucuk olmasi.
        Parlama / asiri aydinlik ENGEL DEGILDIR: monitordeki beyaz zemin dogal olarak doygun gorunur;
        cizgi okunabiliyor mu, kararini analiz verir (okunamazsa bir kez soylenir ve yeniden cekilir).
        """
        q = best.quality
        if not self.can_photo():
            return None if q.score >= self.cfg.min_quality else q.reasons
        bad = [r for r in q.reasons if r == "karanlik"]
        if det.cls == "ecg" and self._area(det.box) * self.PHOTO_PX < self.MIN_ECG_PX:
            bad.append("uzak")  # fotografta bile kalp hizi icin yeterli piksel olmaz
        return bad or None

    @staticmethod
    def _area(b: Box) -> float:
        return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])

    def _closer(self, rid: str | None, box: Box) -> bool:
        a = self._upgrade.get(rid) if rid else None
        return a is not None and self._area(box) >= 1.4 * a

    def allow_upgrade(self, cid: str) -> None:
        """Bu EKG yalnizca sinirli okunabildi: belge kadrajda belirgin buyurse (yaklasilirsa) yeniden cekilsin."""
        with self._lock:
            if cid in self._areas:
                self._upgrade[cid] = self._areas[cid]

    def hold(self, seconds: float) -> None:
        """Okunamayan belgeden sonra kisa bekleme: ayni kareyi art arda cekip durmasin."""
        with self._lock:
            self._hold_until = self.clock() + seconds

    def _finish(self, cid: str, best: Candidate, photo, note: str | None = None) -> None:
        now = self.clock()
        if best.det.cls == "ecg":
            # Cok kucuk EKG (uzaktan): analiz bosa gider ve yaniltici sonuc verebilir; hemen "yaklasin" de
            src, box = (photo[1], photo[2].box) if photo else (best.image, best.det.box)
            if self._area(box) * src.shape[0] * src.shape[1] < self.MIN_ECG_PX:
                self.best, self.low_since, self._recheck = None, None, None
                self._since = self._req_at = None
                self._hold_until, self.last_hint = now + 2.0, now
                self.on_event("too_far", {"capture": cid, "cls": "ecg"})
                return
        self._areas[cid] = self._area(best.det.box)
        self.recent.append((Fingerprint(crop(best.image, best.det.box)), cid, now))
        if photo:
            data, img, det, q = photo
            self.recent.append((Fingerprint(crop(img, det.box)), cid, now))
            cap = Capture(cid, best.det.cls, max(det.conf, best.det.conf), det.box, data, "dat_photo", now, q, {"note": note} if note else {})
        else:
            cap = Capture(cid, best.det.cls, best.det.conf, best.det.box, best.jpeg, "video_frame", now, best.quality,
                          {"note": note} if note else {})
        self.latched, self.best, self.low_since, self._misses = (cid, now), None, None, 0
        self._latch_check = self._captured_at = now
        self._moved = False
        if self._recheck:
            cap.meta["recheck"], self._recheck = self._recheck, None
        req = self._req_at or now
        cap.meta["timing"] = {"stabilize_ms": int((req - (self._since or req)) * 1000), "photo_ms": int((now - req) * 1000)}
        self._since = self._req_at = None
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
            self._areas.pop(cid, None)
            self._upgrade.pop(cid, None)
            if self.latched and self.latched[0] == cid:
                self.latched = None
