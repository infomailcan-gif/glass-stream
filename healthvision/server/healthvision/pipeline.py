"""Yakalamadan arsive: kaydet -> duzelt -> OCR/EKG -> acikla -> arsivle -> bildir.

EKG ve belge islerinin ayri kuyrugu ve is parcacigi vardir; agir hesap isci sureclerindedir. Kuyruk
doluysa yeni yakalama reddedilir (geri basinc), bellek sinirsiz buyumez.
"""

from __future__ import annotations

import io
import queue
import threading
import time
from typing import Callable

import numpy as np

from . import __version__, explain
from .archive import Archive
from .capture import Capture
from .config import settings
from .imaging import adaptive_contrast, assess, crop, decode, encode_jpeg
from .worker import Worker, WorkerError

MODEL_VERSIONS = {
    "ecg": "Open-ECG-Digitizer 1.9.4 + HealthVision ölçüm motoru " + __version__ + " + ECGFounder",
    "lab": "PP-OCRv6 (RapidOCR) + Tesseract tur + HealthVision ayrıştırıcı " + __version__,
    "document": "PP-OCRv6 (RapidOCR)",
}


def quality_label(s: float) -> str:
    return "iyi" if s >= 0.7 else "orta" if s >= 0.5 else "düşük"


def csv_bytes(rows: list[list]) -> bytes:
    import csv

    b = io.StringIO()
    csv.writer(b, delimiter=";").writerows(rows)
    return ("﻿" + b.getvalue()).encode("utf-8")  # Excel Turkce karakterleri dogru acsin


LIVE_OCR_WAIT_S = 2.0  # canli taramada sinyal ciktiktan sonra yazi okumasi en cok bu kadar beklenir (olagan gecikme 0,3-1,2 sn)


class Pipeline:
    def __init__(self, archive: Archive, ocr: Worker, ecg: Worker, emit: Callable[[str, dict], None], on_failed: Callable[[str], None]) -> None:
        self.ar, self.ocr, self.ecg, self.emit, self.on_failed = archive, ocr, ecg, emit, on_failed
        self.queues = {"ecg": queue.Queue(maxsize=4), "doc": queue.Queue(maxsize=4)}
        self.last_ms: dict[str, int] = {}
        self.active = 0  # su an analiz edilen belge sayisi (hub: bu sirada algilama seyreltilir, islemci analize kalir)
        for k in self.queues:
            threading.Thread(target=self._loop, args=(k,), daemon=True, name=f"pipeline-{k}").start()

    def submit(self, cap: Capture) -> bool:
        try:
            self.queues["ecg" if cap.cls == "ecg" else "doc"].put_nowait(cap)
            return True
        except queue.Full:
            self.emit("error", {"capture": cap.id, "text": "Analiz kuyruğu dolu; belge yeniden taranmalı."})
            self.on_failed(cap.id)
            return False

    def _loop(self, k: str) -> None:
        while True:
            cap = self.queues[k].get()
            t0 = time.perf_counter()
            self.active += 1
            try:
                rec = self._process(cap)
                rec["analysis_ms"] = int((time.perf_counter() - t0) * 1000)
                self.last_ms[rec["kind"]] = rec["analysis_ms"]
                dup = None if rec.get("upgrade_of") else self._same_content(rec)  # yaklasinca yeniden cekim mukerrer sayilmaz
                if dup:
                    self.ar.delete(rec["id"], "mukerrer")
                    self.emit("duplicate", {"capture": cap.id, "record": dup})
                    continue
                self.ar.save(rec)
                sm = rec.get("signal_meta") or {}
                self.emit("record", {"record": self.public(rec), "signal": {n: sm.get(n) for n in ("source_px", "native_px_per_mm", "upscale", "saturated", "deglared", "ms", "device")}})
            except Exception as e:  # kayit yarim kalmasin: orijinal saklanir, durum "failed"
                msg = str(e).splitlines()[0][:300]
                self.ar.save({"id": cap.id, "kind": {"ecg": "ecg", "lab": "lab"}.get(cap.cls, "document"), "subtype": None, "created": cap.time, "status": "failed",
                              "archived": False, "error": msg, "source": cap.source})
                self.emit("error", {"capture": cap.id, "text": "Analiz tamamlanamadı; orijinal fotoğraf saklandı.", "detail": msg})
                self.on_failed(cap.id)
            finally:
                self.active -= 1

    # ------------------------------------------------------------
    def _process(self, cap: Capture) -> dict:
        img = decode(cap.data)
        if img is None:
            raise ValueError("goruntu cozulemedi")
        self.ar.put_file(cap.id, "original.jpg", cap.data)
        q = cap.quality or assess(crop(img, cap.box) if cap.box else img)
        rec = {"id": cap.id, "kind": cap.cls, "subtype": None, "created": cap.time, "status": "ok", "archived": False, "source": cap.source, "note": cap.meta.get("note"), "timing": dict(cap.meta.get("timing") or {}),
               "width": img.shape[1], "height": img.shape[0], "detect_conf": round(cap.conf, 3), "box": cap.box, "quality": q.dict(), "quality_label": quality_label(q.score),
               "model": MODEL_VERSIONS[cap.cls], "experimental": True, "user_verified": False, "physician_verified": False}
        if cap.cls == "ecg" and cap.meta.get("recheck"):
            rec["upgrade_of"] = cap.meta["recheck"]  # sinirli okunan EKG'ye yaklasilinca yapilan yeniden cekim
        self.emit("analyzing", {"capture": cap.id, "cls": cap.cls})
        if cap.cls == "ecg":
            self._ecg(rec, cap, img)
        else:
            self._lab(rec, cap, img)
        return rec

    def _ecg(self, rec: dict, cap: Capture, img: np.ndarray) -> None:
        # Yazi okuma ve sinyal cikarma ayri sureclerde, ayni anda
        box: dict = {}

        def read() -> None:
            t_ocr = time.perf_counter()
            try:
                box["lines"] = self.ocr.call("lines", cap.data, cap.box, timeout=90)
            except WorkerError as e:
                box["lines"], box["ocr_error"] = [], str(e)
            box["ocr_ms"] = int((time.perf_counter() - t_ocr) * 1000)

        t = threading.Thread(target=read, daemon=True)
        t.start()
        t_dig = time.perf_counter()
        dig = self.ecg.call("digitize", cap.id, cap.data, cap.box, timeout=180)
        rec["timing"]["digitize_ms"] = int((time.perf_counter() - t_dig) * 1000)
        # Yazi okumasi BEKLENIR: kagit hizi (25 / 50 mm/sn) oradan gelir. Beklemeden 25 varsayildiginda 50 mm/sn
        # cekilmis EKG'de kalp hizi YARIYA iniyor (benzetim 2026-12-25: gercek 84, okunan 42). Canli taramada
        # bekleme sinirlidir: takilan / mesgul OCR sonucu 90 sn'ye kadar tutuyordu; sure dolarsa hiz varsayilir
        # ve bu hem kartta hem anonsta soylenir.
        # 12 MP fotografta yazi okunur (kagit hizi, kazanc, cihazin kendi olcumleri): daha uzun beklenir
        t.join({"dat_photo": LIVE_OCR_WAIT_S, "video_frame": LIVE_OCR_WAIT_S, "dat_photo_hires": 8.0}.get(cap.source))
        box.setdefault("lines", [])
        rec["timing"]["ocr_ms"] = box.get("ocr_ms")
        self.ar.put_file(cap.id, "corrected.jpg", dig["aligned"])
        self._save_signal(cap.id, dig["rows"], dig["segments"])
        meta = {**dig["meta"], "ms": dig["ms"], "device": dig["device"]}
        rec["signal_meta"], rec["segments"], rec["text"] = meta, dig["segments"], "\n".join(box["lines"])
        self.finish_ecg(rec, dig["rows"], None)
        if rec["status"] == "insufficient" and cap.source == "dat_photo" and (meta.get("coverage") or 0) >= 0.3 and meta.get("enhance"):
            self._ecg_second_look(rec, cap)

    def _ecg_second_look(self, rec: dict, cap: Capture) -> None:
        """Kendini duzeltme: gozluk fotografi okunamadiysa hekimden yeni cekim istemeden ayni fotograf farkli
        iyilestirmeyle (keskinlestirme + yerel kontrast) bir kez daha okunur (~2 sn; yeni foto dongusu 6-8 sn).

        12 gercek cekimde (2026-12-25) okunamayan 4'un 2'sini kurtardi, ikisi de dogru hizla. Ikinci bakisin
        sonucu daha siki kabul edilir (duzenli RR, en az 6 atim): ilk bakista okunamayan goruntu zordur.
        """
        t0 = time.perf_counter()
        try:
            dig = self.ecg.call("digitize", cap.id, cap.data, cap.box, 1, timeout=60)
            trial = {**rec, "timing": dict(rec["timing"]), "signal_meta": {**dig["meta"], "ms": dig["ms"], "device": dig["device"]}, "segments": dig["segments"]}
            cal = self.finish_ecg(trial, dig["rows"], None, export=False)
        except WorkerError:
            return
        m = trial["ecg"].get("measures") or {}
        rec["timing"]["second_look_ms"] = int((time.perf_counter() - t0) * 1000)
        if trial["status"] != "ok" or (m.get("rr_cv") or 0) > 0.15 or (m.get("beats") or 0) < 6:
            return
        trial["ecg"]["issues"].append("enhanced_retry")
        trial["explanation"] = explain.ecg_explanation(trial["ecg"])
        trial["timing"]["second_look_ms"] = rec["timing"]["second_look_ms"]
        rec.update(trial)
        self.ar.put_file(cap.id, "corrected.jpg", dig["aligned"])
        self._save_signal(cap.id, dig["rows"], dig["segments"])
        if cal:
            self._export_signal(cap.id, *cal)

    def finish_ecg(self, rec: dict, rows: np.ndarray, confirmed: dict | None, export: bool = True) -> tuple | None:
        """Olcum + siniflandirma + aciklama. Kalibrasyon onayindan sonra da cagrilir. Doner: kalibre (satirlar, parcalar)."""
        meta = {**rec["signal_meta"], "assume_calibration": settings.assume_standard_calibration}
        e = self.ecg.call("analyze", rows, rec["segments"], meta, rec["text"].splitlines(), confirmed, timeout=90)
        cal_rows, cal_segs = e.pop("_rows", None), e.pop("_segments", None)
        if cal_rows is not None and export:
            self._export_signal(rec["id"], cal_rows, cal_segs)
        rec["ecg"], rec["status"] = e, e["status"]
        rec["subtype"] = explain.lead_type(e["lead_count"])
        rec["explanation"] = explain.ecg_explanation(e)
        return None if cal_rows is None else (cal_rows, cal_segs)

    def _save_signal(self, rid: str, rows: np.ndarray, segs: list[dict]) -> None:
        b = io.BytesIO()
        np.savez_compressed(b, rows=rows.astype(np.float32))
        self.ar.put_file(rid, "signal_raw.npz", b.getvalue())

    def load_signal(self, rid: str) -> np.ndarray | None:
        d = self.ar.get_file(rid, "signal_raw.npz")
        return None if d is None else np.load(io.BytesIO(d), allow_pickle=False)["rows"]

    def _export_signal(self, rid: str, rows: np.ndarray, segs: list[dict]) -> None:
        """Kalibre sinyal: CSV (mV) ve WFDB (format 16). Okunamayan ornekler bos / gecersiz isaretlidir."""
        fs, names, sig = 500, [], []
        for s in sorted(segs, key=lambda s: s["rhythm"]):
            x = np.full(rows.shape[1], np.nan, np.float32)
            a, b = int(s["start"] * fs), int(s["end"] * fs)
            x[a:b] = rows[s["row"], a:b]
            names.append(s["lead"] + ("_ritim" if s["rhythm"] else ""))
            sig.append(x)
        if not sig:
            names, sig = [f"satir{i + 1}" for i in range(len(rows))], list(rows)
        S = np.stack(sig)
        self.ar.put_file(rid, "signal.csv", csv_bytes([["saniye", *names], *([f"{i / fs:.3f}", *("" if np.isnan(v) else f"{v:.4f}" for v in S[:, i])] for i in range(S.shape[1]))]))
        d = np.where(np.isfinite(S), np.clip(np.round(np.nan_to_num(S) * 1000), -32767, 32767), -32768).astype("<i2").T
        hea = [f"{rid} {len(names)} {fs} {S.shape[1]}"]
        for i, n in enumerate(names):
            hea.append(f"{rid}.dat 16 1000(0)/mV 16 0 {d[0, i]} {int(np.int16(d[:, i].astype(np.int64).sum() & 0xFFFF))} 0 {n}")
        self.ar.put_file(rid, "signal.hea", ("\n".join(hea) + "\n").encode())
        self.ar.put_file(rid, "signal.dat", d.tobytes())

    def _lab(self, rec: dict, cap: Capture, img: np.ndarray) -> None:
        r = self.ocr.call("lab", cap.data, cap.box, timeout=240)
        corrected = r.pop("corrected")
        self.ar.put_file(cap.id, "corrected.jpg", corrected)
        c = decode(corrected)
        self.ar.put_file(cap.id, "enhanced.jpg", encode_jpeg(adaptive_contrast(c), 88))
        rec["corrected_size"] = [c.shape[1], c.shape[0]]
        rec["text"] = r.pop("text")
        p = r["patient"]
        ident = p.get("national_id") if p.get("national_id") and "*" not in p["national_id"] else p.get("name")
        if ident:  # farkli kisilerin sonuclari karsilastirilmasin diye; kimligin kendisi degil ozeti kullanilir
            rec["patient_key"] = self.ar.vault.pseudonym(ident)
        if cap.cls == "lab" or len(r["results"]) >= 2:
            rec["kind"], rec["subtype"], rec["lab"] = "lab", r["subtype"], r
            rec["model"] = MODEL_VERSIONS["lab"]
            rec["status"] = "ok" if r["results"] else "insufficient"
            rec["explanation"] = explain.lab_explanation(r)
        else:
            rec["kind"], rec["subtype"], rec["document"] = "document", document_type(rec["text"]), {"ocr_confidence": r["ocr_confidence"]}
            rec["explanation"] = {"summary": f"Metin belgesi kaydedildi ({len(rec['text'].split())} kelime okundu).", "sections": [], "disclaimer": explain.DISCLAIMER}

    def _same_content(self, rec: dict) -> str | None:
        """Gorsel olarak farkli gorunse de ICERIGI ayni belge (15 dk icinde) yeni kayit acmaz."""
        if rec["kind"] == "ecg":
            return self._same_signal(rec)
        if rec["kind"] != "lab" or len(rec["lab"]["results"]) < 2:
            return None
        key = lambda r: {(x["key"], x["value"]) for x in r["lab"]["results"] if x["value"] is not None}  # noqa: E731
        mine = key(rec)
        for o in self.ar.query(kind="lab", since=rec["created"] - 900, limit=20):
            if o["id"] == rec["id"] or "lab" not in o or o["lab"].get("sample_date") != rec["lab"].get("sample_date"):
                continue
            k = key(o)
            if mine and len(mine & k) >= 0.9 * max(len(mine), len(k)):
                return o["id"]
        return None

    def _same_signal(self, rec: dict) -> str | None:
        """Son 15 dakikadaki EKG'lerden biriyle ayni cizgi mi? (satir satir, +-0,5 sn kaydirmali korelasyon)"""
        mine = self.load_signal(rec["id"])
        if mine is None or mine.size == 0 or rec["source"] == "upload":
            return None
        for o in self.ar.query(kind="ecg", since=rec["created"] - 900, limit=12):
            # Yalnizca OKUNMUS kayitla karsilastirilir. Okunamayan denemeyle eslesen yeniden cekim eskiden
            # "mukerrer" sayilip atiliyor ve belge "tarandi" diye kilitleniyordu: "yaklasin" denildikten sonra
            # yaklasilsa bile ayni EKG bir daha okunmuyordu (uctan uca denemede goruldu, 2026-12-25).
            if o["id"] != rec["id"] and o.get("status") == "ok" and (other := self.load_signal(o["id"])) is not None and same_signal(mine, other):
                return o["id"]
        return None

    def public(self, rec: dict) -> dict:
        """Arayuze giden kayit (ham metin ve kimlik alanlari haric; ayrinti istegiyle gelir)."""
        r = {k: v for k, v in rec.items() if k not in ("text", "signal_meta", "segments", "patient_key")}
        if "lab" in r:
            r["lab"] = {k: v for k, v in r["lab"].items() if k != "patient"}
            r["lab"]["results"] = [{**x, "ref": explain.lab_ref(x), "detail": explain.lab_param(x)} for x in r["lab"]["results"]]
        r["files"] = self.ar.files(rec["id"])
        return r


def same_signal(a: np.ndarray, b: np.ndarray, thr: float = 0.8) -> bool:
    if a.size == 0 or b.size == 0 or a.shape[0] != b.shape[0] or abs(a.shape[1] - b.shape[1]) > 0.08 * a.shape[1]:
        return False
    n, cs = min(a.shape[1], b.shape[1]) // 5 * 5, []
    for x, y in zip(a, b):
        x, y = (np.nan_to_num(v[:n].reshape(-1, 5).mean(1)) for v in (x, y))  # 100 Hz
        x, y = (v - np.median(v) for v in (x, y))
        if x.std() < 0.02 or y.std() < 0.02:
            continue
        m = len(x)
        cs.append(max(float(np.corrcoef(x[max(0, d):m + min(0, d)], y[max(0, -d):m - max(0, d)])[0, 1]) for d in range(-50, 51, 2)))
    return bool(cs) and float(np.median(cs)) >= thr


def document_type(text: str) -> str:
    from .labs.catalog import norm

    t = norm(text)
    for k, v in (("holter", "Holter raporu"), ("ekokardiyo", "Ekokardiyografi raporu"), ("ejeksiyon", "Ekokardiyografi raporu"), ("pco2", "Kan gazı"), ("kan gazi", "Kan gazı"),
                 ("dansite", "İdrar tahlili"), ("urobilinojen", "İdrar tahlili"), ("epikriz", "Epikriz"), ("recete", "Reçete"), ("radyoloji", "Radyoloji raporu")):
        if k in t:
            return v
    return "Metin belgesi"
