"""Isci sureclerinde calisan servis nesneleri (worker.Worker tarafindan kurulur)."""

from __future__ import annotations

import time
from dataclasses import asdict

import cv2
import numpy as np

from .imaging import crop, decode, encode_jpeg, find_quad, rotate, warp_quad


def release_memory() -> None:
    """Sayisallastirma tepe noktasinda ~4 GB RAM kullaniyor; is bitince isletim sistemine geri ver."""
    import gc

    gc.collect()  # calisma kumesi BUDANMAZ: budaninca sonraki analiz sayfalari diskten geri okuyordu


def upscale_small(img: np.ndarray, target: int = 2300, max_scale: float = 4.0, sharpen: float = 0.5) -> tuple[np.ndarray, float]:
    """Gozluk cekiminde EKG kucuk kalir (3-4 px/mm); sayisallastirici o olcekte cizgiyi bulamiyor.

    Kirpinti hedef boya buyutulur ve hafifce keskinlestirilir (dogrusal suzgec; uretken degil, orijinal
    dosya degismeden saklanir). Olcum: training/eval_lowres.py (950 px: kalp hizi +-5 %72 -> %100).
    """
    s = min(max_scale, target / max(img.shape[:2]))
    if s <= 1.15:
        return img, 1.0
    img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_CUBIC)
    blur = cv2.GaussianBlur(img, (0, 0), max(1.0, s / 2))
    return cv2.addWeighted(img, 1 + sharpen, blur, -sharpen, 0), s


PRE_SHARPEN = True  # gozluk fotografinda ilk denemede buyutmeden once keskinlestir (eval_enhance.py)


def unsharp(img: np.ndarray, sigma: float, amount: float) -> np.ndarray:
    """Dogrusal keskinlestirme (uretken degil: goruntuye olmayan ayrinti eklemez, var olan kenari belirginlestirir)."""
    return cv2.addWeighted(img, 1 + amount, cv2.GaussianBlur(img, (0, 0), sigma), -amount, 0)


def local_contrast(img: np.ndarray) -> np.ndarray:
    """Parlaklik kanalinda yerel kontrast esitleme (CLAHE): silik monitor fotografinda cizgi zeminden ayrilir."""
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.createCLAHE(2.0, (8, 8)).apply(lab[..., 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


def flatten_glare(img: np.ndarray, min_saturated: float = 0.2, min_floor: float = 50.0) -> tuple[np.ndarray, float, bool]:
    """Asiri pozlanmis (parlak monitor) EKG kirpintisinda cizgiyi belirginlestir. Doner: (goruntu, doygun piksel orani, uygulandi mi).

    Yalnizca PARLAMA imzasinda uygulanir: zemin doymus (>= min_saturated) VE murekkep solmus (en az doymus kanalin
    en koyu %1'i >= min_floor). Beyaz zeminli temiz tarama da "doygun"dur ama cizgisi simsiyahtir (%1 = 2-16):
    ona dokunulmaz. Uygulaninca en az doymus renk kanali alinir (sicak ortam isiginda ekran mavi-yesile kayar,
    kirmizi kanal patlamaz), buyuk olcekli arka plana bolunur ve kontrast gerilir. Dogrusal islemdir, uretken
    degildir; orijinal dosya degismeden saklanir.

    Olcum (2026-12-25): 18 foto, 950 piksel, benzetilmis 2 kat asiri pozlama: sonuc 11/18 -> 16/18, hepsi kalp
    hizi +-5 (parlama yokken 18/18, islemsiz 17/18). Gercek gozluk karesi (parlak ekrandaki EKG, doygun %29,
    en koyu %1 = 70): cizgi kapsamasi 0,62 -> 0,93, "okunamadi" -> okundu. 3,5 kat ve ustu pozlamada cizgi
    goruntude kalmiyor: hicbir on isleme geri getirmiyor (1-3/18). Kanal germe / CLAHE denendi, daha kotu.
    """
    sat = float((img.max(2) >= 250).mean())
    if sat < min_saturated:
        return img, sat, False
    ch = int(np.argmin([(img[..., c] >= 250).mean() for c in range(3)]))
    if float(np.percentile(img[..., ch], 1)) < min_floor:
        return img, sat, False  # zemin parlak ama cizgi koyu: parlama degil, temiz belge
    g = img[..., ch].astype(np.float32) + 1
    k = max(15, (min(img.shape[:2]) // 12) | 1)
    bg = cv2.GaussianBlur(cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8)), (0, 0), k / 2) + 1
    r = np.clip(g / bg, 0, 1.2)
    lo, hi = np.percentile(r, (0.5, 99.0))
    u = (np.clip((r - lo) / max(0.05, hi - lo), 0, 1) * 255).astype(np.uint8)
    return cv2.cvtColor(u, cv2.COLOR_GRAY2BGR), sat, True


class OcrService:
    """Laboratory OCR Service + genel belge OCR."""

    def __init__(self) -> None:
        from .labs.ocr import OcrEngine

        self.eng = OcrEngine()
        self.eng.load()

    def health(self) -> dict:
        return self.eng.health()

    def lines(self, data: bytes, box=None) -> list[str]:
        """Yalnizca metin satirlari (EKG kalibrasyonu / cihaz degerleri icin)."""
        from .ecg.pipeline import read_calibration
        from .labs.parser import group_rows

        img = decode(data)
        if box is not None:
            img = crop(img, box, pad=0.05)
        k = 2200 / max(img.shape[:2])  # kenar yazisi icin yeterli
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img
        t0 = time.perf_counter()
        page, words, _ = self._upright(img, allow_rotate=False)
        text = lambda ws: ["  ".join(w.text for w in r) for r in group_rows([w for w in ws if w.score > 0.5])]  # noqa: E731
        out = text(words)
        if read_calibration(out)["speed"] is None:
            # Hiz yazisi en kucuk yazidir ve kenarlardadir: alt ve ust seritleri buyutup yeniden oku
            h, w = page.shape[:2]
            for strip in (page[int(0.8 * h):], page[: int(0.22 * h)]):
                if time.perf_counter() - t0 > 1.6:
                    break  # EKG analizini yazi okuma bekletmesin
                k = min(3.0, 3600 / w)
                if k > 1.15:
                    out += text(self.eng.read(cv2.resize(strip, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)))
                if read_calibration(out)["speed"] is not None:
                    break
        return out

    def warm(self) -> None:
        im = np.full((96, 520, 3), 255, np.uint8)
        cv2.putText(im, "25 mm/s 10 mm/mV", (12, 62), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 2)
        self.eng.read(im)

    def monitor(self, data: bytes) -> dict:
        """Vizit: ekran kirpintisindan etiketli yasamsal degerler (visit/monitor.py). Goruntu saklanmaz."""
        from .visit.monitor import parse

        img = decode(data)
        k = 1280 / max(img.shape[:2])  # hiz: monitor rakamlari buyuktur
        img = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img
        return parse(self.eng.read(img), img)

    def _upright(self, img: np.ndarray, allow_rotate: bool = True) -> tuple[np.ndarray, list, int]:
        """Sayfayi dik konuma getir. Dikey kutular cogunluktaysa 90/270, guven dusukse 180 denenir."""
        words = self.eng.read(img)
        long_ = [w for w in words if len(w.text) >= 4]
        tall = np.mean([w.box[3] - w.box[1] > 1.5 * (w.box[2] - w.box[0]) for w in long_]) if long_ else 0.0
        conf = float(np.mean([w.score for w in words])) if words else 0.0
        if not allow_rotate or (tall < 0.5 and conf > 0.75):
            return img, words, 0
        best = (conf * len(words) * (0.3 if tall >= 0.5 else 1.0), img, words, 0)
        for k in (1, 3) if tall >= 0.5 else (2,):
            im = np.ascontiguousarray(np.rot90(img, k))
            ws = self.eng.read(im)
            sc = sum(w.score for w in ws)
            if sc > best[0]:
                best = (sc, im, ws, k)
        return best[1], best[2], best[3]

    @staticmethod
    def _safe_quad(img: np.ndarray, words: list) -> np.ndarray | None:
        """Kagit koseleri yalnizca HICBIR yaziyi kesmiyorsa ve kenar egimi satir egimiyle uyumluysa kullanilir."""
        q = find_quad(img)
        if q is None:
            return None
        pts = [p for w in words for p in ((w.box[0], w.cy), (w.box[2], w.cy))]
        if any(cv2.pointPolygonTest(q.astype(np.float32), p, True) < -0.004 * max(img.shape) for p in pts):
            return None
        tl, tr, br, bl = q
        top, bot = (tr[1] - tl[1]) / max(1, tr[0] - tl[0]), (br[1] - bl[1]) / max(1, br[0] - bl[0])
        wide = sorted((w for w in words if w.box[2] - w.box[0] > 3 * w.h), key=lambda w: w.cy)
        if len(wide) < 4:
            return None
        n = max(2, len(wide) // 4)
        ok = abs(np.median([w.slope for w in wide[:n]]) - top) < 0.05 and abs(np.median([w.slope for w in wide[-n:]]) - bot) < 0.05
        return q if ok else None

    def lab(self, data: bytes, box) -> dict:
        """Tahlil raporu -> yapilandirilmis sonuc. Geometri kagit kenarindan degil yazi satirlarindan bulunur."""
        from .labs.parser import parse_report

        img = decode(data)
        page, words, rot = self._upright(crop(img, box, pad=0.03) if box is not None else img)
        # Kucuk yaziyi buyutup yeniden okumak denendi ve ISE YARAMADI (720x1280: bulunan %69,3 -> %67,0,
        # deger dogrulugu %98,1 -> %96,6, sure 2,8 -> 4,0 sn; 2026-12-25). EKG'deki buyutme burada uygulanmaz.
        wide = [w for w in words if w.box[2] - w.box[0] > 3 * w.h]
        slope = float(np.median([w.slope for w in wide])) if wide else 0.0
        quad = self._safe_quad(page, words)
        if quad is not None:
            page = warp_quad(page, quad)
            words = self.eng.read(page)
        elif abs(slope) > 0.012:
            page = rotate(page, float(np.degrees(np.arctan(slope))))
            words = self.eng.read(page)
        rep = parse_report(words, self.eng.second_reader(page))
        h, w = page.shape[:2]
        # Kaynak fotograftaki yazi yuksekligi: cok kucukse hicbir deger tek basina guvenilir degildir
        px = float(np.median([x.h for x in words])) if words else 0.0
        if px and px < 11:
            rep.warnings.append("Yazı çok küçük görünüyor; belgeyi daha yakından yeniden tarayın")
            for r in rep.results:
                if r.flag not in ("unreadable",):
                    r.issues.append("small_text")
                    r.flag, r.color = "needs_review", "yellow"
        res = []
        for r in rep.results:
            d = r.dict()
            if r.box:
                d["box"] = [round(r.box[0] / w, 4), round(r.box[1] / h, 4), round(r.box[2] / w, 4), round(r.box[3] / h, 4)]
            res.append(d)
        return {"results": res, "unmapped": rep.unmapped, "subtype": rep.subtype, "sample_date": rep.sample_date, "result_date": rep.result_date,
                "patient": rep.patient, "text": rep.text, "warnings": rep.warnings, "corrected": encode_jpeg(page), "rotated": rot * 90,
                "skew_deg": round(float(np.degrees(np.arctan(slope))), 1), "perspective": quad is not None, "text_px": round(px, 1),
                "ocr_confidence": round(float(np.mean([x.score for x in words])), 3) if words else 0.0, "second_engine": self.eng.second_available,
                "ocr_ms": self.eng.last_ms}

class EcgService:
    """ECG Digitization + Analysis Service."""

    def __init__(self, device: str | None = None) -> None:
        from .ecg.classify import Classifier
        from .ecg.digitizer import Digitizer

        self.dz = Digitizer(device)
        self.clf = Classifier("cpu")  # ~0,3 sn; VRAM LLM'e kalsin

    def warm(self) -> None:
        self.dz.warm()
        self.clf.predict(np.zeros((12, 5000), np.float32))
        self.clf.predict(np.zeros((1, 5000), np.float32))

    def digitize(self, rid: str, data: bytes, box, attempt: int = 0) -> dict:
        """Fotograftan sinyal cikar.

        attempt: gozluk fotografinda (kucuk kirpinti) goruntu iyilestirme basamagi. 0: buyutmeden once
        keskinlestir. 1: ilk deneme okunamadiysa (pipeline) buyuttukten sonra keskinlestir + yerel kontrast.
        Olcum: training/eval_enhance.py ve 12 gercek gozluk cekimi (2026-12-25).
        """
        img = decode(data)
        if box is not None:
            img = crop(img, box, pad=0.04)  # perspektifi sayisallastirici kendi izgarasindan duzeltir
        src = [img.shape[1], img.shape[0]]
        img, glare, deglared = flatten_glare(img)  # parlak monitor: yalnizca parlama imzasinda devreye girer
        small = max(img.shape[:2]) < 1400
        enhance = None
        if small and attempt == 0 and PRE_SHARPEN:
            img, enhance = unsharp(img, 1.0, 1.5), "sharpen"
        # Gozluk fotografi araliginda (650-1300 px) 1900 hem daha hizli hem daha isabetli: 54/54 sonuc, hepsi
        # kalp hizi +-5, 1,7 sn (2300: 52/54, 2,4 sn; 1600: 45/54). Daha buyuk girdide olculmus 2300 kalir.
        img, up = upscale_small(img, 1900 if small else 2300)
        if small and attempt == 1:
            img, enhance = local_contrast(unsharp(img, 2.0, 1.0)), "sharpen+contrast"
        # Sayisallastirici uzun kenari `resample`dan buyuk girdiyi kendisi kucultur (12 MP kirpintisi): olcek o kucuk
        # goruntude olculur, cekimdeki gercek cozunurluk bu oranla geri carpilir (yoksa 12 MP "dusuk" gorunur)
        shrink = min(1.0, getattr(self.dz, "resample", 0) / max(img.shape[:2]) or 1.0)
        d = self.dz.run(img)
        release_memory()
        native = round(d.px_per_mm[0] / (up * shrink), 2) if d.px_per_mm[0] else 0.0  # cekimdeki gercek cozunurluk
        return {"ms": d.ms, "device": d.device, "layout": d.layout, "aligned": encode_jpeg(d.aligned), "rows": d.rows, "segments": [asdict(s) for s in d.segments],
                "meta": {"layout": d.layout, "layout_cost": d.layout_cost, "coverage": d.coverage, "issues": d.issues, "px_per_mm": d.px_per_mm,
                         "upscale": round(up, 2), "source_px": src, "native_px_per_mm": native, "saturated": round(glare, 3), "deglared": deglared,
                         "enhance": enhance}}

    def analyze(self, rows: np.ndarray, segments: list[dict], meta: dict, lines: list[str], confirmed: dict | None = None) -> dict:
        from .ecg.digitizer import Digital, Segment
        from .ecg.pipeline import analyze

        d = Digital(rows, [Segment(**s) for s in segments], meta["layout"], meta["layout_cost"], tuple(meta["px_per_mm"]), np.zeros((1, 1, 3), np.uint8),
                    meta["coverage"], meta.get("ms", 0), meta.get("device", ""), 0, list(meta["issues"]))
        out = analyze(d, lines, self.clf, confirmed, assume=bool(meta.get("assume_calibration")), native_px_mm=meta.get("native_px_per_mm"),
                      enhance=meta.get("enhance"))
        if "_segments" in out:
            out["_segments"] = [asdict(s) for s in out["_segments"]]
        return out
