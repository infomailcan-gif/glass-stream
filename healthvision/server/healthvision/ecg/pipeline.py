"""ECG Analysis Service: fotograf -> kalibrasyon -> sinyal -> olcum -> siniflandirma -> karsilastirma.

Guvenlik kurallari:
  * Kagit hizi okunamadiysa: `assume` kapaliysa SAYISAL OLCUM URETILMEZ (kullanici onaylayabilir).
    `assume` aciksa (monitorden okuma; ayar: assume_standard_calibration) standart 25 mm/sn varsayilir,
    sonuc "calibration_assumed" ile isaretlenir ve sesli / yazili olarak soylenir. Kazanc ASLA varsayilmaz:
    kazanc okunamadiysa genlik ve ST olcumu yapilmaz.
  * Cekim cozunurlugu dusukse (LOWRES_PX_MM) yalnizca kalp hizi ve RR duzeni verilir; aralik, aks,
    siniflandirma modeli ve morfoloji bulgusu uretilmez.
  * Tek ya da eksik derivasyonda 12 derivasyon gerektiren bulgu raporlanmaz.
  * Cihazin kendi bastigi degerler ve yorumu ayri alanda tutulur, bizimkiyle karistirilmaz.
  * Sonuc hicbir zaman "normal" ya da "hastalik yok" demez.
"""

from __future__ import annotations

import re
from dataclasses import asdict, replace

import numpy as np

from .measure import FS, Measures, measure

SPEEDS, GAINS = (12.5, 25.0, 50.0, 100.0), (5.0, 10.0, 20.0)


# ---------------------------------------------------------------- kagittaki yazi
def read_calibration(lines: list[str]) -> dict:
    """OCR satirlarindan kagit hizi ve kazanc."""
    speeds, gains = [], []
    for ln in lines:
        t = ln.replace(",", ".").replace("İ", "i")
        for m in re.finditer(r"(\d{2,3}(?:\.\d)?)\s*mm\s*[/\\|1l.]?\s*(?:s(?:n|ec|ek|an)?)\b", t, re.I):
            if float(m.group(1)) in SPEEDS:
                speeds.append(float(m.group(1)))
        for m in re.finditer(r"(\d{1,2}(?:\.\d)?)\s*mm\s*[/\\|1l.]?\s*m\s?v", t, re.I):
            if float(m.group(1)) in GAINS:
                gains.append(float(m.group(1)))
    s, g = set(speeds), set(gains)
    return {"speed": s.pop() if len(s) == 1 else None, "gain": g.pop() if len(g) == 1 else None,
            "source": "paper_text" if speeds or gains else None, "conflict": len(s) > 1 or len(g) > 1}


_DEV = {
    "hr": r"(?:\bHR\b|\bHF\b|\bVR\b|vent\.?\s*(?:rate|h[ıi]z[ıi]?)|kalp\s*h[ıi]z[ıi]|\bKAH\b|ventrik[uü]ler\s*h[ıi]z)\D{0,12}(\d{2,3})\b",
    "pr": r"\bP[RQ]\b(?!\s*S)(?:\s*(?:int(?:erval|\.)?|aral[ıi][gğ][ıi]|s[uü]resi))?\D{0,6}(\d{2,3})\b",
    "qrs": r"\bQRS\b(?:\s*(?:dur(?:ation|\.)?|s[uü]resi|d))?(?!\s*[-–]?\s*(?:ak|ax))\D{0,6}(\d{2,3})\b",
    "qt": r"\bQT\b(?!\s*c)(?:\s*(?:int(?:erval)?|s[uü]resi))?\D{0,4}(\d{3})\b",
    "qtc": r"\bQTc\s?[BFbf]?\b\D{0,8}(\d{3})\b",
}
_LIM = {"hr": (20, 300), "pr": (60, 400), "qrs": (40, 260), "qt": (180, 700), "qtc": (250, 700)}


def read_device(lines: list[str]) -> dict:
    """EKG cihazinin kendi bastigi degerler ve otomatik yorum satirlari (ayri gosterilir)."""
    out: dict = {"values": {}, "statements": []}
    for ln in lines:
        for k, rx in _DEV.items():
            m = re.search(rx, ln, re.I)
            if m and k not in out["values"] and _LIM[k][0] <= int(m.group(1)) <= _LIM[k][1]:
                out["values"][k] = int(m.group(1))
        m = re.search(r"QT\s*/\s*QTc\s?[BF]?\D{0,12}(\d{3})\s*/\s*(\d{3})", ln, re.I)
        if m:
            out["values"].update(qt=int(m.group(1)), qtc=int(m.group(2)))
        for cell in re.split(r"\s{2,}", ln):  # ayni satirdaki kimlik / olcum sutunlari yoruma karismasin
            if re.search(r"rhythm|ritm|rytme|block|blok|infar|hypertro|hipertro|iskemi|ischemi|abnormal|anormal|normal\s*(?:ecg|ekg|sin[uü]s)|fibril|flutter"
                         r"|taki?kardi|tachy|brady|bradikardi|aks[ıi]?\s*sap|axis dev", cell, re.I) and 5 < len(cell) < 90:
                out["statements"].append(cell.strip())
    out["statements"] = out["statements"][:12]
    return out


def speed_from_device_rate(rows: np.ndarray, segments: list, device_hr: int | None) -> float | None:
    """Hiz yazisi okunamadi ama cihaz kalp hizini basmissa: yalnizca bir kagit hizi bu degeri verir.

    25 ve 50 mm/sn iki kat farkli hiz verdigi icin eslesme belirsiz olamaz; ikisi de uymuyorsa None.
    """
    if not device_hr:
        return None
    hr = measure(rows, segments).hr  # 25 mm/sn varsayimiyla
    if not hr:
        return None
    ok = [v for v in (25.0, 50.0) if abs(hr * v / 25.0 - device_hr) <= max(3.0, 0.05 * device_hr)]
    return ok[0] if len(ok) == 1 else None


def recalibrate(rows: np.ndarray, segments: list, speed: float, gain: float):
    """25 mm/sn ve 10 mm/mV varsayimiyla kurulmus satirlari gercek kalibrasyona cevir."""
    k = 25.0 / speed
    n = int(round(rows.shape[1] * k))
    out = np.full((rows.shape[0], n), np.nan, np.float32)
    x, xn = np.linspace(0, 1, rows.shape[1]), np.linspace(0, 1, n)
    for i, r in enumerate(rows):
        ok = np.isfinite(r)
        if ok.sum() > 2:
            v = np.interp(xn, x[ok], r[ok])
            v[np.interp(xn, x, (~ok).astype(float)) > 0.5] = np.nan
            out[i] = v * 10.0 / gain
    return out, [replace(s, start=s.start * k, end=s.end * k) for s in segments]


# ---------------------------------------------------------------- kurallar
def rule_findings(m: Measures, qrs_wide: int = 120) -> list[dict]:
    """Olcume dayali, aciklanabilir bulgular. Duyarlilik/ozgulluk: docs/TEST_RAPORU.md

    qrs_wide: orta cozunurlukte bulaniklik QRS'i ~18 ms genis olcturuyor (eval_lowres.py); esik yukseltilir.
    """
    f: list[dict] = []
    add = lambda key, name, why, group: f.append({"key": key, "name": name, "reason": why, "group": group, "source": "measurement"})  # noqa: E731
    if m.hr:
        if m.hr > 100:
            add("TACHY", "Taşikardi (hız > 100/dk)", f"Ölçülen hız {m.hr:.0f}/dk", "rhythm")
        elif m.hr < 60:
            add("BRADY", "Bradikardi (hız < 60/dk)", f"Ölçülen hız {m.hr:.0f}/dk", "rhythm")
    if m.rr_cv is not None and m.beats >= 5 and m.rr_cv > 0.15 and m.premature < m.beats * 0.4:
        add("IRREG", "Düzensiz RR aralıkları", f"RR değişkenliği %{m.rr_cv * 100:.0f}", "rhythm")
    if m.premature:
        add("EARLY", f"{m.premature} erken atım" + (f" ({m.premature_wide} tanesi farklı morfolojide)" if m.premature_wide else ""),
            "Beklenenden kısa RR aralığı", "rhythm")
    if m.pr_ms and m.pr_ms > 205 and (m.rr_cv or 0) < 0.12:
        add("LONG_PR", "Uzamış PR aralığı (birinci derece AV blok ile uyumlu olabilir)", f"PR {m.pr_ms} ms", "conduction")
    if m.qrs_ms and m.qrs_ms >= qrs_wide:
        add("WIDE_QRS", "Geniş QRS", f"QRS {m.qrs_ms} ms" + (" (orta çözünürlük: ölçüm 15-25 ms geniş çıkabilir)" if qrs_wide > 120 else ""), "conduction")
    q = m.qtc_fridericia
    if q and m.qrs_ms and m.qrs_ms < qrs_wide and q >= 480:
        add("LONG_QTC", "QTc uzaması olasılığı", f"QTc (Fridericia) {q} ms", "repolarization")
    if m.axis_deg is not None:
        if m.axis_deg < -30:
            add("LAD", "Sol aks sapması", f"Aks {m.axis_deg}°", "axis")
        elif m.axis_deg > 100:
            add("RAD", "Sağ aks sapması", f"Aks {m.axis_deg}°", "axis")
    if all(k in m.leads for k in ("V1", "V5", "V6")):
        sok = -m.leads["V1"]["s"] + max(m.leads["V5"]["r"], m.leads["V6"]["r"])
        if sok >= 3.5 and (m.qrs_ms or 0) < 120:
            add("VOLT", "Yüksek QRS voltajı (Sokolow-Lyon ölçütü)", f"SV1 + RV5/6 = {sok:.1f} mV", "morphology")
    f += _st(m)
    return f


_CONTIG = {"inferior": ("II", "III", "aVF"), "lateral": ("I", "aVL", "V5", "V6"), "anterior": ("V1", "V2", "V3", "V4")}


def _st(m: Measures) -> list[dict]:
    """Ayni bolgede en az iki derivasyonda ST sapmasi. DENEYSEL.

    Yukselme J noktasinda olculur: J+60 ile normal EKG'lerin %21,6'sinda yanlis alarm vardi, J ile %0,9.
    PTB-XL'in ST yukselmesi etiketlerinde duyarlilik cok dusuk (~%4): bulgu YOKLUGU guvence degildir.
    """
    if not m.leads or (m.qrs_ms or 0) >= 120:
        return []
    out = []
    for region, leads in _CONTIG.items():
        up = [k for k in leads if k in m.leads and m.leads[k]["st_j"] >= (0.2 if k in _CONTIG["anterior"] else 0.1)]
        dn = [k for k in leads if k in m.leads and m.leads[k]["st_j60"] <= -0.08]
        for sign, lst, nm in (("UP", up, "ST yükselmesi"), ("DOWN", dn, "ST çökmesi")):
            if len(lst) >= 2:
                out.append({"key": f"ST_{sign}_{region}", "name": f"{nm} ile uyumlu görünüm ({', '.join(lst)})", "group": "st", "source": "measurement",
                            "reason": ", ".join(f"{k}: {m.leads[k]['st_j' if sign == 'UP' else 'st_j60']:+.2f} mV" for k in lst), "experimental": True, "urgent": sign == "UP"})
    return out


def compare(m: Measures, model: dict, device: dict) -> list[dict]:
    """Bagimsiz kaynaklar birbirini destekliyor mu?"""
    notes = []
    keys = {f["key"] for f in model.get("findings", [])}
    if "AF" in keys and m.rr_cv is not None:
        ok = m.rr_cv > 0.1
        notes.append({"agree": ok, "text": "Model AF ile uyumlu buldu; RR aralıkları " + ("düzensiz, bu bulguyu destekliyor." if ok else
                      "düzenli ölçüldü, bu bulguyla ÇELİŞİYOR.")})
    if keys & {"RBBB", "LBBB"} and m.qrs_ms:
        ok = m.qrs_ms >= 115
        notes.append({"agree": ok, "text": f"Model dal bloğu ile uyumlu buldu; ölçülen QRS {m.qrs_ms} ms " + ("bunu destekliyor." if ok else "bununla ÇELİŞİYOR.")})
    for k, own, tol, nm, u in (("hr", m.hr, 5, "Kalp hızı", "/dk"), ("pr", m.pr_ms, 25, "PR", " ms"), ("qrs", m.qrs_ms, 20, "QRS", " ms"),
                               ("qt", m.qt_ms, 35, "QT", " ms")):
        dv = device["values"].get(k)
        if dv and own:
            ok = abs(dv - own) <= tol
            notes.append({"agree": ok, "text": f"{nm}: bizim ölçüm {own:.0f}{u}, cihaz {dv}{u}" + (" (uyumlu)." if ok else " (FARKLI, doğrulanmalı).")})
    return notes


# Cekimde mm basina bundan az piksel varsa yalnizca kalp hizi + ritim duzeni verilir. 6,0 idi; 12 MP fotograftan
# kesilen (yakinlastirilan) EKG hekimin durdugu yerden 4,3-6 piksel/mm veriyor. training/eval_zoom.py (2026-12-25,
# 24 EKG x 4 genislik = 96 okuma, 3,5-6,2 piksel/mm, tam okuma): 96/96 okundu; kalp hizi +-5 94/96, PR +-20 ms %95,
# aks +-20 derece 84/93, ritim cumlesi 96/96 ayni; 4,4 ile 5,7 arasinda fark yok. 3,9 ve altinda QRS / QT'nin
# olculebilme orani dusuyor (eval_qrs_lowres): sinir 4,3.
LOWRES_PX_MM = 4.3
# 4,3-6 piksel/mm ("yakinlastirilmis okuma"): bulaniklik QRS'i ve QT'yi tutarli bicimde uzun olcturuyor (ham sapma
# medyan +22..+26 ve +13..+17 ms). Yanlilik dusulunce QRS +-15 ms %94, +-20 ms %96; QT +-30 ms %96 (ayni olcum).
ZOOM_PX_MM = 6.0
ZOOM_QRS_BIAS_MS = 24.0
ZOOM_QT_BIAS_MS = 15.0
SHARP_PX_MM = 9.0  # bunun altinda (orta cozunurluk) QRS suresi yaklasik kabul edilir


def unbias_zoom(m: Measures) -> Measures:
    """Yakinlastirilmis okumada olculen QRS / QT'den bilinen yanliligi dus; QTc duzeltilmis QT'den yeniden hesaplanir."""
    qrs = max(40.0, m.qrs_ms - ZOOM_QRS_BIAS_MS) if m.qrs_ms else m.qrs_ms
    qt = m.qt_ms - ZOOM_QT_BIAS_MS if m.qt_ms else m.qt_ms
    qb, qf = m.qtc_bazett, m.qtc_fridericia
    if qt and m.rr_ms:
        rrs = m.rr_ms / 1000.0
        qb, qf = round(qt / rrs**0.5), round(qt / rrs ** (1 / 3))
    return replace(m, qrs_ms=qrs, qt_ms=qt, qtc_bazett=qb, qtc_fridericia=qf)


def robust_rate(r_times: list[float]) -> tuple[float | None, float | None]:
    """Medyan RR'den hiz ve MAD'den duzensizlik: dusuk cozunurlukte kacan / fazladan atimdan etkilenmez."""
    rr = np.diff(np.asarray(r_times, float))
    rr = rr[rr > 0.2]
    if len(rr) < 3:
        return None, None
    med = float(np.median(rr))
    hr = 60.0 / med
    return (round(hr, 1) if 25 <= hr <= 250 else None), round(1.4826 * float(np.median(np.abs(rr - med))) / med, 3)


QRS_BLUR_MS = 175.0  # bulaniklik QRS'i ~175 / (piksel/mm) ms genisletir: 3,9'da +45 (eval_qrs_lowres), 6-9'da +15-25
# Buyutmeden once keskinlestirilen gozluk fotografinda genisleme daha az: 3,1 piksel/mm'de +38, 3,9'da +30 ms
# (eval_enhance.py, 14 EKG, 4'u genis QRS). Eski katsayi kullanilirsa 130 ms'lik QRS 104 cikiyor ("dar"a cok yakin).
QRS_BLUR_SHARP_MS = 118.0


def coarse_qrs(qrs_ms: float | None, native_px_mm: float | None, beats: int, speed: float = 25.0, blur_ms: float = QRS_BLUR_MS) -> dict | None:
    """Dusuk cozunurlukte QRS milisaniye olarak VERILMEZ; yalnizca kaba sinif: dar / sinirda / genis.

    Olcum (eval_qrs_lowres, 3,9 piksel/mm, 18 EKG): ham deger medyan +45 ms genis; yanlilik dusulunce %75'i
    +-15, %81'i +-25 ms icinde, uclar -69 / +39. Bu yuzden araya genis bir "sinirda" bandi konur (100-135):
    dar bir QRS'e "genis" denmesi icin +35'ten fazla sapma gerekir. Uclarda -69 ms sapma da goruldu, yani
    genis bir QRS "dar" cikabilir: sonuc "gorunuyor" diye soylenir, kesin olcum icin yaklasmak gerekir.
    """
    if not qrs_ms or not native_px_mm or native_px_mm < 2.8 or beats < 5:
        return None
    est = qrs_ms - blur_ms / native_px_mm * 25.0 / (speed or 25.0)  # bulaniklik piksel cinsindendir: 50 mm/sn'de yarisi kadar ms
    return {"class": "narrow" if est < 100 else "wide" if est >= 135 else "borderline", "raw_ms": round(float(qrs_ms)), "est_ms": round(est)}


def analyze(digital, lines: list[str], classifier=None, confirmed: dict | None = None, assume: bool = False, native_px_mm: float | None = None,
            enhance: str | None = None) -> dict:
    """digital: digitizer.Digital. confirmed: kullanicinin onayladigi {'speed','gain'}.

    assume: hiz yazisi okunamadiysa (monitorden okuma) standart 25 mm/sn varsay ve bunu ACIKCA isaretle.
    native_px_mm: cekimdeki gercek cozunurluk; dusukse yalnizca kalp hizi ve ritim duzeni verilir.
    """
    cal = read_calibration(lines)
    if confirmed:
        cal = {"speed": float(confirmed["speed"]), "gain": float(confirmed["gain"]), "source": "user", "conflict": False}
    device = read_device(lines)
    names = sorted({s.lead for s in digital.segments if s.lead != "?"})
    out: dict = {"calibration": cal, "device": device, "layout": digital.layout, "leads": names, "lead_count": len(names), "issues": list(digital.issues),
                 "coverage": digital.coverage, "digitizer_ms": digital.ms, "digitizer_device": digital.device}
    if digital.rows.size == 0 or digital.coverage < 0.5:
        return {**out, "status": "insufficient", "message": "EKG çizgisi güvenilir biçimde çıkarılamadı. Daha yakından ve düz tutarak yeniden tarayın."}
    if "grid_scale_uncertain" in digital.issues and not confirmed:
        return {**out, "status": "insufficient", "measures": None, "findings": [],
                "message": "Kâğıttaki kare ölçeği doğrulanamadı; hatalı hız göstermemek için ölçüm yapılmadı. Kâğıdın tamamını kadraja alıp yeniden tarayın."}
    if cal["speed"] is None and not cal["conflict"] and (v := speed_from_device_rate(digital.rows, digital.segments, device["values"].get("hr"))):
        cal.update(speed=v, source="device_rate")
    if cal["speed"] is None:
        if not assume or cal["conflict"]:
            out["issues"].append("calibration_unknown")
            return {**out, "status": "needs_calibration", "measures": None, "findings": [],
                    "message": "Kâğıt hızı okunamadı; sayısal ölçüm üretilmedi. Kâğıttaki değeri (çoğunlukla 25 mm/sn, 10 mm/mV) onaylayın."}
        cal.update(speed=25.0, source="assumed")  # kazanc varsayilmaz: genlik / ST olcumu yapilmaz
        out["issues"].append("calibration_assumed")
    assumed = cal["source"] == "assumed"
    # Olcek sayfa genisliginden VARSAYILDIYSA (digitizer: izgara hic dogrulanamadi) ayrinti olcumu yapilmaz
    paged = "scale_from_page_width" in digital.issues
    limited = paged or (bool(native_px_mm) and native_px_mm < LOWRES_PX_MM)
    zoom = not limited and bool(native_px_mm) and native_px_mm < ZOOM_PX_MM  # 12 MP'den yakinlastirilmis okuma
    gain_ok = cal["gain"] is not None
    qrs_est = None
    rows, segs = recalibrate(digital.rows, digital.segments, cal["speed"], cal["gain"] or 10.0)
    m = measure(rows, segs)
    if zoom:
        m = unbias_zoom(m)
        out["issues"].append("zoom_approximate")
    if not gain_ok:  # genlik olcumleri guvenilmez
        out["issues"].append("gain_unknown")
        m.leads = {}
    if limited:
        # Dusuk cozunurluk: QRS / QT sinirlari piksel boyutunun altinda; yalnizca hiz ve ritim duzeni verilir
        out["issues"].append("low_resolution")
        hr, cv = robust_rate(m.r_times)
        # Kaba QRS sinifi yalnizca duzenli ritimde (duzensiz ritimde medyan atim guvenilmez: olcumde dar QRS'e
        # "genis" denen tek ornek buydu) ve ikinci bakis (keskin + kontrast) DISINDA verilir: o gorselde yanlilik
        # dagiliyor (-30 / +50 ms) ve genis bir QRS "dar" cikti (eval_enhance.py).
        if cv is not None and cv <= 0.15 and enhance != "sharpen+contrast":
            qrs_est = coarse_qrs(m.qrs_ms, native_px_mm, m.beats, cal["speed"], QRS_BLUR_SHARP_MS if enhance == "sharpen" else QRS_BLUR_MS)
        m = replace(m, hr=hr, rr_ms=round(60000 / hr) if hr else None, rr_cv=cv, pr_ms=None, qrs_ms=None, qt_ms=None, qtc_bazett=None, qtc_fridericia=None,
                    axis_deg=None, p_present=None, premature=0, premature_wide=0, leads={})
    if m.quality < 0.6:
        out["issues"].append("low_signal_quality")
    weak = (limited or assumed) and (m.beats < 4 or m.quality < 0.4 or not m.hr)
    # Dusuk cozunurlukte parcali cizgi / dagilmis atimlar "duzensiz ritim" gibi gorunur: sayi uretme.
    # Parcali cizgi + degisken RR birlikteyse kacan atim olasiligi yuksek: 116 benzetim sonucunda bu imzayi
    # tasiyan 5 okumanin 4'u yanlisti (kalp hizi 6-15 /dk dusuk); eleyince kalan 111'de >10 hata 3 -> 1
    # (2026-12-25, uzaklik + parlama olcumu). Gercek duzensiz ritim tam okunan cizgide yine bildirilir.
    # RR degiskenligi 0,30'un ustunde sayi verilmez: iki olcumde bu bantta kabul edilen 6 sonucun 4'u yanlisti
    # (>10 /dk); 0,15'in altindaki 220 sonucta hata yok (glare_eval + eval_enhance, 2026-12-25).
    # Yakinlastirilmis okumada (4,3-6) ayni koruma gecerli: olcumu temiz benzetimle yapildi, gercek fotografta parcali
    # cizgi ayni hatayi uretir; o durumda ayrinti yerine hizli okuma kalir.
    if (limited or zoom) and (digital.coverage < 0.7 or m.beats < 5 or (m.rr_cv or 0) > 0.30 or ((m.rr_cv or 0) > 0.22 and digital.coverage < 0.85)):
        weak = True
    if paged and m.beats < 6:  # 10 saniyelik sayfa varsayimi: 6'dan az atim (< 36/dk) varsayimi desteklemez
        weak = True
    if m.beats < 3 or weak:
        return {**out, "status": "insufficient", "message": "Yeterli sayıda kalp atımı güvenilir biçimde seçilemedi; ölçüm yapılmadı. EKG'ye daha yakından bakın."}
    full = not limited and m.quality >= 0.6
    soft = not limited and not zoom and bool(native_px_mm) and native_px_mm < SHARP_PX_MM  # yakinlastirmada yanlilik zaten dusuldu
    if soft and m.qrs_ms:
        out["issues"].append("qrs_approximate")
    model = classifier.run(rows, segs) if classifier is not None and full else {"findings": [], "evaluated": [], "inputs": []}
    rules = rule_findings(m, 140 if soft else 120)
    cross = compare(m, model, device)
    rel = ("low" if limited or m.quality < 0.6 or digital.layout_cost > 0.6 or any(not c["agree"] for c in cross)
           else "high" if m.quality > 0.85 and cal["source"] and not assumed and not zoom else "medium")  # yakinlastirma "yuksek" olamaz
    return {**out, "status": "ok", "limited": limited, "zoom": zoom, "qrs_estimate": qrs_est, "measures": asdict(m), "rhythm": describe_rhythm(m, model, limited), "findings": model["findings"] + rules,
            "evaluated": model["evaluated"], "cross_check": cross, "reliability": rel, "seconds": round(rows.shape[1] / FS, 1), "_rows": rows, "_segments": segs}


def describe_rhythm(m: Measures, model: dict, limited: bool = False) -> str:
    k = {f["key"] for f in model["findings"]}
    reg = "düzenli" if (m.rr_cv or 0) < 0.08 else "hafif değişken" if (m.rr_cv or 0) < 0.15 else "düzensiz"
    if limited:
        return f"RR aralıkları {reg}; ritim türü bu çözünürlükte değerlendirilmedi"
    if "AF" in k:
        return f"Atriyal fibrilasyon ile uyumlu ritim ({reg} RR)"
    if "AFL" in k:
        return f"Atriyal flutter ile uyumlu ritim ({reg} RR)"
    if m.p_present and m.pr_ms and (m.rr_cv or 0) < 0.15:
        rate = "sinüs taşikardisi" if (m.hr or 0) > 100 else "sinüs bradikardisi" if (m.hr or 99) < 60 else "sinüs ritmi"
        return f"P dalgaları izleniyor, RR {reg}: {rate} ile uyumlu"
    return f"Ritim türü belirlenemedi (RR {reg})"
