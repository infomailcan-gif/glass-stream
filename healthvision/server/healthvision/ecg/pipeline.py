"""ECG Analysis Service: fotograf -> kalibrasyon -> sinyal -> olcum -> siniflandirma -> karsilastirma.

Guvenlik kurallari:
  * Kagit hizi / kazanc okunamadiysa SAYISAL OLCUM URETILMEZ (kullanici onaylayabilir).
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
def rule_findings(m: Measures) -> list[dict]:
    """Olcume dayali, aciklanabilir bulgular. Duyarlilik/ozgulluk: docs/TEST_RAPORU.md"""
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
    if m.qrs_ms and m.qrs_ms >= 120:
        add("WIDE_QRS", "Geniş QRS", f"QRS {m.qrs_ms} ms", "conduction")
    q = m.qtc_fridericia
    if q and m.qrs_ms and m.qrs_ms < 120 and q >= 480:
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


def analyze(digital, lines: list[str], classifier=None, confirmed: dict | None = None) -> dict:
    """digital: digitizer.Digital. confirmed: kullanicinin onayladigi {'speed','gain'}."""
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
        out["issues"].append("calibration_unknown")
        return {**out, "status": "needs_calibration", "measures": None, "findings": [],
                "message": "Kâğıt hızı okunamadı; sayısal ölçüm üretilmedi. Kâğıttaki değeri (çoğunlukla 25 mm/sn, 10 mm/mV) onaylayın."}
    gain_ok = cal["gain"] is not None
    rows, segs = recalibrate(digital.rows, digital.segments, cal["speed"], cal["gain"] or 10.0)
    m = measure(rows, segs)
    if not gain_ok:  # genlik olcumleri guvenilmez
        out["issues"].append("gain_unknown")
        m.leads = {}
    if m.quality < 0.6:
        out["issues"].append("low_signal_quality")
    if m.beats < 3:
        return {**out, "status": "insufficient", "message": "Yeterli sayıda kalp atımı seçilemedi; ölçüm yapılmadı."}
    model = classifier.run(rows, segs) if classifier is not None and m.quality >= 0.6 else {"findings": [], "evaluated": [], "inputs": []}
    rules = rule_findings(m)
    cross = compare(m, model, device)
    rel = "low" if m.quality < 0.6 or digital.layout_cost > 0.6 or any(not c["agree"] for c in cross) else "high" if m.quality > 0.85 and cal["source"] else "medium"
    return {**out, "status": "ok", "measures": asdict(m), "rhythm": describe_rhythm(m, model), "findings": model["findings"] + rules, "evaluated": model["evaluated"],
            "cross_check": cross, "reliability": rel, "seconds": round(rows.shape[1] / FS, 1), "_rows": rows, "_segments": segs}


def describe_rhythm(m: Measures, model: dict) -> str:
    k = {f["key"] for f in model["findings"]}
    reg = "düzenli" if (m.rr_cv or 0) < 0.08 else "hafif değişken" if (m.rr_cv or 0) < 0.15 else "düzensiz"
    if "AF" in k:
        return f"Atriyal fibrilasyon ile uyumlu ritim ({reg} RR)"
    if "AFL" in k:
        return f"Atriyal flutter ile uyumlu ritim ({reg} RR)"
    if m.p_present and m.pr_ms and (m.rr_cv or 0) < 0.15:
        rate = "sinüs taşikardisi" if (m.hr or 0) > 100 else "sinüs bradikardisi" if (m.hr or 99) < 60 else "sinüs ritmi"
        return f"P dalgaları izleniyor, RR {reg}: {rate} ile uyumlu"
    return f"Ritim türü belirlenemedi (RR {reg})"
