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
from .imaging import Box, Fingerprint, Quality, assess, bright_screen, crop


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
    # EKG kirpintisi bundan az pikselse analiz denenmez. Eskiden 220 000 idi ve altinda "cok uzak, yaklasin" deniyordu;
    # kirmizi alanda hekim yaklasamaz, kucuk EKG'yi sistem kendisi buyutup okur. Olcum (glare_eval, bugunku kabul
    # kurallariyla): 110 000 pikselde (380 px genislik) 18 EKG'nin 6'si, 164 000'de 9'u, 234 000'de 13'u okunuyor ve
    # kabul edilenlerin HEPSI kalp hizinda +-5 icinde. Okunamayan sessizce gecilir.
    MIN_ECG_PX = 80_000
    MIN_FRAME_ECG_PX = 220_000  # foto alinamayip elde yalnizca video karesi kaldiysa: bundan kucuk kare analiz edilmez
    PHOTO_PX = 1080 * 1440  # DAT akis fotografinin boyutu (gercek cihazda olculdu)
    # Yoklama: canli yayinda belge SECILEMIYOR ama orada olabilir -> fotograf cekip ona bakilir.
    WEAK_CONF = 0.30  # esigin altinda kalan ama suren EKG izi (parlama / dusuk cozunurluk)
    PROBE_AFTER_S = 1.0  # ipucu bu kadar surerse yokla
    PROBE_CONF = 0.5  # yoklama fotografinda tek kanit fotograftir: belge bu guvenle gorulmeli
    PROBE_BACKOFF_S = (6.0, 12.0, 20.0)  # bos yoklamadan sonra ayni ipucu icin bekleme (pil / yayin takilmasi)
    # Yoklamayla okunan belge yayinda gorunmedigi icin ekran arada yeniden yoklanir. 15 sn iken hekim sonucu
    # dinlerken arkada surekli deklansor sesi duyuyordu (gercek oturum 2026-12-25); baska yere bakip donunce
    # ipucu sifirlandigi icin yeni belge yine 1 sn'de yoklanir.
    PROBE_AGAIN_S = 40.0
    FAR_HOLD_S = 12.0  # "cok uzak" denildikten sonra ayni uzakliktan yeniden foto istenmez (yaklasilirsa erken biter)
    FAIL_BACKOFF_S = (3.0, 10.0, 20.0)  # telefon fotografi veremedikce (Bluetooth yavas) istekler seyrelir

    def __init__(self, cfg: Settings, on_request_photo: Callable[[str], bool], on_capture: Callable[[Capture], None],
                 on_event: Callable[[str, dict], None], new_id: Callable[[str], str], clock: Callable[[], float] = time.time,
                 can_photo: Callable[[], bool] | None = None, busy: Callable[[], bool] | None = None) -> None:
        self.cfg, self.clock = cfg, clock
        self.can_photo = can_photo or (lambda: False)  # telefon fotograf cekebiliyor mu (kare yerine foto analiz edilir)
        self.busy = busy or (lambda: False)  # analiz suruyor / sonuc okunuyor: bu sirada fotograf istenmez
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
            self._photo, self._photo_tries, self._hold_until, self._hold_area = None, 0, float("-inf"), None
            self._areas: dict[str, float] = {}  # kayit -> yakalama anindaki kutu alani (kareye oranla)
            self._upgrade: dict[str, float] = {}  # yaklasilinca yeniden cekilebilecek (sinirli okunan) EKG'ler
            self.probe: tuple[str, float, str, float] | None = None  # yoklama fotografi bekleniyor: (id, son an, ipucu, baslangic)
            self._cue: tuple[str, Box, float, float] | None = None  # (tur, kutu, ilk gorulme, son gorulme)
            self._probe_next, self._probe_empty, self._probe_cid = float("-inf"), 0, None
            self._photo_fails = 0  # art arda alinamayan fotograf sayisi
            self._far: tuple[str, float] | None = None  # "cok uzak" anindaki (ipucu turu, kutu alani)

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
                return self._maybe_probe(img, dets, now) or {"state": "searching"}

            if self._cue:  # esigin cevresinde gidip gelen iz: ipucu suresi kesilmesin
                self._cue = (self._cue[0], det.box, self._cue[2], now)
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

            if self.pending or self.probe:
                # Yoklama fotografi yoldayken ikinci istek telefonda hemen basarisiz oluyor ve bulanik video
                # karesi analiz ediliyordu ("cok uzak" / "okunamadi"): yoldaki fotograf beklenir.
                return {**out, "state": "capturing"}
            if self.busy():
                return {**out, "state": "stabilizing"}
            if now < self._hold_until:
                # "Okunamadi, yaklasin" denildi ve hekim yaklasti (belge kadrajda belirgin buyudu): beklemeyi kes
                closer = self._far and self._far[0] == "det" and self._area(det.box) >= 1.25 * self._far[1]
                if closer or (self._hold_area and self._area(det.box) >= 1.25 * self._hold_area):
                    self._hold_until, self._far = float("-inf"), None
                else:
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

    # ------------------------------------------------------------ yoklama
    def _maybe_probe(self, img: np.ndarray, dets: list[Detection], now: float) -> dict | None:
        """Canli yayinda belge SECILEMIYOR ama orada olabilir: fotograf cek, karari ona birak.

        Iki ipucu: (a) esigin altinda kalan ama suren EKG izi, (b) icerigi patlamis parlak ekran (imaging.bright_screen).
        Fotograf yayin karesinden 2-4 kat fazla piksel tasir ve yayindan ayri pozlanir. Bos cikan yoklama artan
        araliklarla yinelenir: her fotograf yayini ~1 sn yavaslatir ve pil harcar.
        """
        if self.probe:
            return {"state": "capturing", "probe": self.probe[2]}
        if self.pending or self.latched:
            return None
        weak = max((d for d in dets if d.cls == "ecg" and d.conf >= self.WEAK_CONF), key=lambda d: d.conf, default=None)
        glare = None if weak else bright_screen(img)
        if weak is None and glare is None:
            if self._cue and now - self._cue[3] > 3.0:  # ipucu kayboldu: yeni sahne, bekleme sifirlanir
                self._cue, self._probe_empty, self._probe_next = None, 0, float("-inf")
            return None
        kind, box = ("weak", weak.box) if weak else ("glare", glare[0])
        since = now if self._cue is None or now - self._cue[3] > 0.6 else self._cue[2]  # kesintiden sonra sure bastan
        self._cue = (kind, box, since, now)
        out = {"state": "searching", "hint": kind, "hint_box": box}
        if self._far and self._far[0] == kind and now < self._hold_until and self._area(box) >= 1.25 * self._far[1]:
            self._hold_until = self._probe_next = float("-inf")  # "cok uzak" denilmisti, hekim yaklasti: hemen yokla
            self._far = None
        if not self.can_photo() or self.busy() or now < max(self._hold_until, self._probe_next) or now - since < self.PROBE_AFTER_S:
            return out
        cid = self.new_id("probe")
        if not self.request_photo(cid):
            return out
        self.probe = (cid, now + self.cfg.photo_timeout_s, kind, since)
        self.on_event("probe", {"capture": cid, "hint": kind})
        return {"state": "capturing", "probe": kind, "hint_box": box}

    def _probe_result(self, data: bytes | None, img: np.ndarray | None, det: Detection | None) -> bool:
        _, _, kind, since = self.probe
        self.probe, now = None, self.clock()
        if data is None:  # foto alinamadi: bu, belgenin olmadigini gostermez; yeniden dene ama artan araliklarla
            self._photo_fails += 1
            self._probe_next = now + self.FAIL_BACKOFF_S[min(self._photo_fails, len(self.FAIL_BACKOFF_S)) - 1]
            self.on_event("probe_empty", {"hint": kind, "count": self._probe_empty, "failed": True})
            return True
        self._photo_fails = 0
        if img is None or det is None or det.conf < self.PROBE_CONF:
            self._probe_miss(now, kind)
            return True
        hit = self._find_recent(Fingerprint(crop(img, det.box)), now)
        closer = det.cls == "ecg" and self._closer(hit, det.box)
        if hit and not closer:  # ayni belge hala ekranda: yeni kayit yok
            self._probe_empty, self._probe_next = 0, now + self.PROBE_AGAIN_S
            self.on_event("probe_known", {"record": hit})
            return True
        cid, q = self.new_id(det.cls), assess(crop(img, det.box))
        self._recheck = hit if closer else None
        small = det.cls == "ecg" and self._area(det.box) * img.shape[0] * img.shape[1] < self.MIN_ECG_PX
        if closer:
            self._upgrade.pop(hit, None)
        elif not small:  # cok kucukse "okunuyor" denmez: hemen ardindan "cok uzak" denecek
            self.on_event("detected", {"capture": cid, "cls": det.cls})
        self._since, self._req_at = since, since + self.PROBE_AFTER_S
        cue = (kind, self._area(self._cue[1])) if self._cue else None
        self._finish(cid, Candidate(data, img, det, q, now), (data, img, det, q), note="yoklama_" + kind, cue=cue)
        if self.latched and self.latched[0] == cid:
            self._probe_empty, self._probe_next, self._probe_cid = 0, now + self.PROBE_AGAIN_S, cid
        else:  # fotografta bile cok kucuk ("yaklasin" denildi): bos yoklama gibi seyrekles
            self._probe_miss(now, kind, announce=False)
        return True

    def _probe_miss(self, now: float, kind: str, announce: bool = True) -> None:
        self._probe_empty += 1
        self._probe_next = now + self.PROBE_BACKOFF_S[min(self._probe_empty, len(self.PROBE_BACKOFF_S)) - 1]
        if announce:
            self.on_event("probe_empty", {"hint": kind, "count": self._probe_empty})

    # ------------------------------------------------------------ foto
    def on_photo(self, cid: str, data: bytes, img: np.ndarray | None, det: Detection | None) -> bool:
        """Telefondan gelen yuksek cozunurluklu foto. Uygun degilse video karesine duser."""
        with self._lock:
            if self.probe and self.probe[0] == cid:
                return self._probe_result(data, img, det)
            if not self.pending or self.pending[0] != cid:
                return False
            self._photo_fails = 0
            _, best, _ = self.pending
            cand = None
            if img is not None and det is not None:
                cand = (data, img, det, assess(crop(img, det.box)))
                if self._photo is None or cand[3].score > self._photo[3].score:
                    self._photo = cand
            if cand is None and img is not None and best.det.cls != "ecg":
                # Tahlil / belge: algilayici monitordeki tabloyu net fotografta KUTULAYAMIYOR (kagit raporlarla egitildi)
                # ama yayinda gormustu. Eskiden ikinci foto cekilip 504x896 bulanik video karesine dusuluyordu
                # (gercek oturum 2026-12-25: "Tahlil algilandi" -> 9,5 sn sonra "okunamadi"). Net fotografin TAMAMI
                # okunur; tahlil mi degil mi, kararini okunan satirlar verir. Ikinci foto beklenmez (4-5 sn kazanc).
                whole = Detection(best.det.cls, best.det.conf, (0.0, 0.0, 1.0, 1.0))
                self._photo = (data, img, whole, assess(img))
                self._settle(cid, best, "foto_kutusuz")
                return True
            if cand is None and self._photo_tries < 1:
                # Fotografta belge yok (bas oynadi): video karesine dusmeden once bir kez daha cek
                self._photo_tries += 1
                if self.request_photo(cid):
                    self.pending = (cid, best, self.clock() + self.cfg.photo_timeout_s)
                    return True
            if cand is None and self._photo is None and img is not None:
                # EKG yayinda goruldu ama iki net fotografta da yok: yayin algilamasi yanlis alarmdi. Bulanik
                # video karesini analiz edip "cok uzak / okunamadi" demek yerine sessizce vazgecilir.
                self._photo_tries, self.pending = 0, None
                self.best, self.low_since, self._since, self._req_at = None, None, None, None
                self.window.clear()
                self._hold_until = self.clock() + 3.0
                self.on_event("unconfirmed", {"capture": cid, "cls": best.det.cls})
                return True
            low = self._photo is not None and self._photo[3].score < self.cfg.min_quality
            self._settle(cid, best, "foto_dusuk_kalite" if low else None if self._photo else "foto_yetersiz")
            return True

    def photo_failed(self, cid: str) -> None:
        with self._lock:
            if self.probe and self.probe[0] == cid:
                self._probe_result(None, None, None)
            elif self.pending and self.pending[0] == cid:
                self._settle(cid, self.pending[1], "foto_alinamadi")

    def _expire_pending(self, now: float) -> None:
        if self.probe and now > self.probe[1]:
            self._probe_result(None, None, None)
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
        """Okunamayan belgeden sonra kisa bekleme: ayni kareyi art arda cekip durmasin.

        Bekleme, belge kadrajda 1,25 kat buyurse (yaklasilirsa) erken biter: yeni goruntu farklidir.
        """
        with self._lock:
            self._hold_until = self.clock() + seconds
            self._hold_area = self._area(self._last_box) if self._last_box and self.clock() - self._last_seen < 1.0 else None

    def _finish(self, cid: str, best: Candidate, photo, note: str | None = None, cue: tuple[str, float] | None = None) -> None:
        now = self.clock()
        if best.det.cls == "ecg":
            # Okunamayacak kadar kucuk EKG: analiz denenmez ve hekime bir sey SOYLENMEZ (hub: sessiz olay)
            src, box = (photo[1], photo[2].box) if photo else (best.image, best.det.box)
            px = self._area(box) * src.shape[0] * src.shape[1]
            lost = photo is None and note in ("foto_alinamadi", "foto_zaman_asimi") and px < self.MIN_FRAME_ECG_PX
            if lost or px < self.MIN_ECG_PX:
                self.best, self.low_since, self._recheck = None, None, None
                self._since = self._req_at = None
                self.window.clear()
                if lost:
                    # Telefon fotografi veremedi (Bluetooth yavas) ve elde yalnizca kucuk video karesi var: bu
                    # "uzak" demek DEGILDIR. Sessizce vazgec, artan araliklarla yeniden dene (her istek yayini durduruyor).
                    self._photo_fails += 1
                    self._hold_until = now + self.FAIL_BACKOFF_S[min(self._photo_fails, len(self.FAIL_BACKOFF_S)) - 1]
                    self.on_event("photo_lost", {"capture": cid, "note": note, "count": self._photo_fails})
                    return
                # "Uzak" denildikten sonra ayni uzakliktan yeniden cekmek yalnizca yayini durdurur (gercek oturum
                # 2026-12-25 16:58: 100 sn'de 6 foto, her biri 4-5 sn donma). Hekim yaklasirsa (belge / ekran
                # kadrajda 1,25 kat buyurse) bekleme hemen biter.
                self._hold_until, self.last_hint = now + self.FAR_HOLD_S, now
                self._far = cue or ("det", self._area(best.det.box))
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
            if cid == self._probe_cid:  # yoklamayla cekilen belge okunamadi: beklemeden yeniden yoklanabilsin (hold suresi gecerli)
                self._probe_next, self._probe_cid = float("-inf"), None
