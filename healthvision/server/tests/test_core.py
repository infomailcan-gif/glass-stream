"""Model gerektirmeyen testler: sayi/birim ayristirma, guvenlik kurallari, yakalama mantigi, arsiv, sohbet denetimi."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from healthvision import explain  # noqa: E402
from healthvision.archive import Archive  # noqa: E402
from healthvision.capture import CaptureEngine, Detection  # noqa: E402
from healthvision.config import Settings  # noqa: E402
from healthvision.conversation import Conversation, find_params, grounded, numbers  # noqa: E402
from healthvision.ecg.pipeline import read_calibration, read_device  # noqa: E402
from healthvision.imaging import Fingerprint, assess  # noqa: E402
from healthvision.labs.catalog import norm_unit  # noqa: E402
from healthvision.labs.parser import Word, number_candidates, parse_report  # noqa: E402
from healthvision.security import Devices, Vault  # noqa: E402


# ---------------------------------------------------------------- tahlil
@pytest.mark.parametrize("t,want", [("4,5", [4.5]), ("4.5", [4.5]), ("1.234,5", [1234.5]), ("1,234.5", [1234.5]), ("250", [250]), ("0.012", [0.012]),
                                    ("1.234", [1.234, 1234]), ("1.234.567", [1234567]), ("12.34.5", []), ("", [])])
def test_number_candidates(t, want):
    assert number_candidates(t) == want


@pytest.mark.parametrize("u,want", [("10³/µL", "10^3/ul"), ("x10^3/uL", "10^3/ul"), ("K/uL", "10^3/ul"), ("10^9/L", "10^3/ul"), ("10^12/L", "10^6/ul"), ("bin/mm3", "10^3/ul"),
                                    ("µIU/mL", "uiu/ml"), ("mIU/L", "uiu/ml"), ("IU/L", "u/l"), ("mL/dk/1.73m²", "ml/dk/1.73m2"), ("mg/dL", "mg/dl"), ("%", "%")])
def test_units(u, want):
    assert norm_unit(u) == want


def sheet(*rows, score=0.99):
    """(ad, deger, birim, referans) satirlarini konumlu hucrelere cevir."""
    out = [Word(t, 0.99, (x, 10, x + 120, 34)) for t, x in (("Tahlil", 20), ("Sonuç", 320), ("Birim", 480), ("Referans Değeri", 660))]
    for i, r in enumerate(rows):
        y = 60 + 40 * i
        out += [Word(t, score, (x, y, x + 11 * len(t), y + 24)) for t, x in zip(r, (20, 320, 480, 660)) if t]
    return out


def one(*row, second=None, **kw):
    r = parse_report(sheet(row, **kw), (lambda b: second) if second is not None else None).results
    assert len(r) == 1
    return r[0]


def test_flags_and_colors():
    assert (one("Glukoz", "95", "mg/dL", "74 - 106", second="95").color, one("Glukoz", "126", "mg/dL", "74 - 106", second="126").flag) == ("green", "high")
    assert one("Potasyum", "3,1", "mmol/L", "3,5 - 5,1", second="3,1").flag == "low"
    assert one("LDL Kolesterol", "145", "mg/dL", "< 130", second="145").flag == "high"
    assert one("HDL Kolesterol", "38", "mg/dL", "> 40", second="38").flag == "low"


def test_engines_disagree_is_never_silent():
    r = one("Kreatinin", "0,9", "mg/dL", "0,7 - 1,2", second="0,8")
    assert r.flag == "needs_review" and r.color == "yellow" and "ocr_mismatch" in r.issues


def test_lost_decimal_is_flagged_not_fixed():
    r = one("Potasyum", "42", "mmol/L", "3,5 - 5,1", second="42")
    assert r.flag == "needs_review" and r.value == 42  # 4,2'ye "duzeltilmez"


def test_garbled_value_is_unreadable():
    r = one("Kalsiyum", "9,O", "mg/dL", "8,8 - 10,6", second="9")
    assert r.value is None and r.flag == "unreadable" and r.color == "gray"


def test_missing_value_does_not_take_reference():
    r = one("Kalsiyum", "", "mg/dL", "8,8 - 10,6")
    assert r.value is None and r.ref_low == 8.8


def test_low_confidence_needs_review():
    assert one("Glukoz", "95", "mg/dL", "74 - 106", second="95", score=0.6).flag == "needs_review"


def test_thousands_separator_resolved_by_plausibility():
    r = one("Trombosit", "250.000", "/uL", "150.000 - 400.000", second="250.000")
    assert r.value == 250000 and r.canonical == 250 and r.flag == "in_range"


def test_names_that_change_meaning_are_not_mapped():
    for n in ("Kreatinin Klirensi", "Glukoz İdrar", "Albumin / Kreatinin Oranı"):
        assert parse_report(sheet((n, "95", "mg/dL", "74 - 106"))).results == []
    assert one("hs-Troponin I", "12,5", "ng/L", "< 34", second="12,5").key == "HSTN"
    assert one("NT-proBNP", "80", "pg/mL", "< 125", second="80").key == "NTPROBNP"


def test_multiple_reference_ranges_not_guessed():
    r = one("Hemoglobin", "12,5", "g/dL", "E: 13 - 17 K: 12 - 16", second="12,5")
    assert r.flag == "no_reference" and "ref_ambiguous" in r.issues


def test_previous_result_column_is_ignored():
    w = [Word(t, 0.99, (x, 10, x + 110, 34)) for t, x in (("Tahlil", 20), ("Sonuç", 250), ("Önceki Sonuç", 400), ("Birim", 560), ("Referans", 700))]
    w += [Word(t, 0.99, (x, 60, x + 60, 84)) for t, x in (("Glukoz", 20), ("95", 250), ("188", 400), ("mg/dL", 560), ("74 - 106", 700))]
    assert parse_report(w).results[0].value == 95


def test_hemogram_equation_catches_misread():
    rep = parse_report(sheet(("RBC", "4,50", "10^6/uL", "3,9 - 5,7"), ("HCT", "40,0", "%", "36 - 50"), ("MCV", "68,9", "fL", "80 - 99")))  # dogrusu 88,9
    assert all(r.flag == "needs_review" for r in rep.results) and rep.warnings


# ---------------------------------------------------------------- EKG
def test_calibration_text():
    c = read_calibration(["50 mm/s, 10 mm/mV   LP 40 Hz"])
    assert (c["speed"], c["gain"]) == (50, 10)
    assert read_calibration(["25mm/sn 10mm/mV"])["speed"] == 25
    assert read_calibration(["ID 2510 Kalp"])["speed"] is None
    assert read_calibration(["25 mm/s", "50 mm/s"])["speed"] is None  # celiski: secme


def test_device_values_kept_separate():
    d = read_device(["HF 70 spm   RR 857 ms", "PR 152 ms  QRS 88 ms", "QT/QTcB 394/425 ms", "Sinusrytme"])
    assert d["values"] == {"hr": 70, "pr": 152, "qrs": 88, "qt": 394, "qtc": 425} and d["statements"] == ["Sinusrytme"]


def _digital(rows, issues=()):
    from healthvision.ecg.digitizer import Digital, Segment

    return Digital(rows, [Segment("II", 0, 0, rows.shape[1] / 500, True)], "x", 0.1, (10, 10), np.zeros((1, 1, 3), np.uint8), 1.0, 1, "cpu", 2000, list(issues))


def synth_ecg(bpm, sec=10):
    t = np.arange(int(sec * 500)) / 500
    g = lambda c, w, a: a * np.exp(-((t - c) ** 2) / (2 * w**2))  # noqa: E731
    return sum(g(b - 0.16, 0.02, 0.15) + g(b - 0.025, 0.008, -0.1) + g(b, 0.01, 1.1) + g(b + 0.03, 0.01, -0.25) + g(b + 0.27, 0.045, 0.3) for b in np.arange(0.5, sec, 60 / bpm))[None]


def test_no_numbers_without_calibration():
    from healthvision.ecg.pipeline import analyze

    d = _digital(synth_ecg(72).astype(np.float32))
    r = analyze(d, ["Hasta adı"])
    assert r["status"] == "needs_calibration" and r["measures"] is None and r["findings"] == []
    ok = analyze(d, ["25 mm/sn 10 mm/mV"])
    assert ok["status"] == "ok" and abs(ok["measures"]["hr"] - 72) < 1.5
    # Ayni cizgi 50 mm/sn ile basildiysa hiz iki kattir
    assert abs(analyze(d, ["50 mm/s 10 mm/mV"])["measures"]["hr"] - 144) < 3


def test_speed_recovered_from_printed_device_rate():
    from healthvision.ecg.pipeline import analyze

    d = _digital(synth_ecg(40).astype(np.float32))  # 50 mm/sn baskisi 25 varsayilinca 40 gorunur
    r = analyze(d, ["HF 80 spm"])
    assert r["calibration"]["source"] == "device_rate" and r["calibration"]["speed"] == 50 and abs(r["measures"]["hr"] - 80) < 2
    assert analyze(d, ["HF 57 spm"])["status"] == "needs_calibration"  # hicbir hiz uymuyor: secme


def test_unverified_grid_gives_no_numbers():
    from healthvision.ecg.pipeline import analyze

    r = analyze(_digital(synth_ecg(72).astype(np.float32), ["grid_scale_uncertain"]), ["25 mm/sn 10 mm/mV"])
    assert r["status"] == "insufficient" and r["measures"] is None


def test_monitor_mode_assumes_standard_speed_and_says_so():
    from healthvision.ecg.pipeline import analyze

    d = _digital(synth_ecg(72).astype(np.float32))
    r = analyze(d, ["Hasta adı"], assume=True)
    assert r["status"] == "ok" and r["calibration"]["source"] == "assumed" and "calibration_assumed" in r["issues"] and abs(r["measures"]["hr"] - 72) < 1.5
    # Kazanc varsayilmaz: genlik / ST / voltaj bulgusu uretilmez; guvenilirlik "yuksek" olamaz
    assert r["measures"]["leads"] == {} and not any(f["key"].startswith("ST_") or f["key"] == "VOLT" for f in r["findings"]) and r["reliability"] != "high"
    said = explain.say_result({"kind": "ecg", "ecg": r}, "detailed")
    assert "varsayıldı" in said and "72" in said and "VARSAYILDI" in str(explain.ecg_explanation(r))
    assert analyze(d, ["25 mm/sn", "50 mm/sn"], assume=True)["status"] == "needs_calibration"  # celiskili yazi: varsayim yok


def test_low_resolution_gives_only_rate_and_regularity():
    from healthvision.ecg.pipeline import analyze

    x = synth_ecg(72).astype(np.float32)
    assert analyze(_digital(x), ["25 mm/sn 10 mm/mV"], native_px_mm=9.5)["limited"] is False
    r = analyze(_digital(x), ["25 mm/sn 10 mm/mV"], native_px_mm=3.8)
    m = r["measures"]
    assert r["status"] == "ok" and r["limited"] and "low_resolution" in r["issues"] and abs(m["hr"] - 72) < 2
    assert m["pr_ms"] is None and m["qrs_ms"] is None and m["qt_ms"] is None and m["axis_deg"] is None
    assert r["reliability"] == "low" and all(f["key"] in ("TACHY", "BRADY", "IRREG") for f in r["findings"])
    said = explain.say_result({"kind": "ecg", "ecg": r}, "detailed")
    assert "yaklaşık 72, normal aralıkta. Ritim düzenli." in said and " ms" not in said and "milisaniye" not in said  # QRS suresi okunmaz
    assert len(said) < 80 and "yaklaşın" not in said  # kirmizi alan: anons kisa, olculemeyen sey icin "yaklasin" denmez
    fast = analyze(_digital(synth_ecg(130).astype(np.float32)), ["25 mm/sn 10 mm/mV"], native_px_mm=3.8)
    slow = analyze(_digital(synth_ecg(45).astype(np.float32)), ["25 mm/sn 10 mm/mV"], native_px_mm=3.8)
    assert "taşikardi" in explain.say_result({"kind": "ecg", "ecg": fast}, "detailed") and "bradikardi" in explain.say_result({"kind": "ecg", "ecg": slow}, "detailed")
    # Kagit hizi okunamayip 25 varsayildiysa bu anonsta da soylenir: 50 mm/sn kayitta soylenen hiz gercegin yarisidir
    a = analyze(_digital(x), ["Hasta"], assume=True, native_px_mm=3.8)
    assert "varsayıldı" in explain.say_result({"kind": "ecg", "ecg": a}, "detailed")
    assert "değerlendirmesi yapılmadı" in str(explain.ecg_explanation(r))


def test_zoomed_photo_gets_a_detailed_reading_with_known_bias_removed():
    """12 MP'den kesilen EKG (4,3-6 piksel/mm): ayrintili okuma acik; QRS / QT'den olculen yanlilik dusulur (eval_zoom.py)."""
    from types import SimpleNamespace

    from healthvision.ecg.pipeline import ZOOM_QRS_BIAS_MS, ZOOM_QT_BIAS_MS, analyze

    x, ran = synth_ecg(72).astype(np.float32), []
    clf = SimpleNamespace(run=lambda rows, segs: ran.append(1) or {"findings": [], "evaluated": ["AF"], "inputs": ["rhythm"]})
    a = analyze(_digital(x), ["25 mm/sn 10 mm/mV"], clf, native_px_mm=9.5)
    z = analyze(_digital(x), ["25 mm/sn 10 mm/mV"], clf, native_px_mm=5.0)
    assert z["status"] == "ok" and not z["limited"] and z["zoom"] and not a["zoom"] and len(ran) == 2  # siniflandirma modeli de calisir
    assert "zoom_approximate" in z["issues"] and "low_resolution" not in z["issues"] and "qrs_approximate" not in z["issues"]
    ma, mz = a["measures"], z["measures"]
    assert ma["qrs_ms"] and ma["qt_ms"] and mz["pr_ms"] == ma["pr_ms"] and abs(mz["hr"] - 72) < 1.5
    assert mz["qrs_ms"] == max(40.0, ma["qrs_ms"] - ZOOM_QRS_BIAS_MS) and mz["qt_ms"] == ma["qt_ms"] - ZOOM_QT_BIAS_MS and mz["qtc_fridericia"] < ma["qtc_fridericia"]
    assert a["reliability"] == "high" and z["reliability"] == "medium"  # yakinlastirma "yuksek" guvenilirlik alamaz
    said = explain.say_result({"kind": "ecg", "ecg": z}, "detailed")
    assert "Yaklaşık PR" in said and "milisaniye" in said and "yaklaşın" not in said and "yakından" not in str(explain.ecg_explanation(z))
    assert "yaklaşıktır" in str(explain.ecg_explanation(z))
    assert analyze(_digital(x), ["25 mm/sn 10 mm/mV"], clf, native_px_mm=4.0)["limited"] and len(ran) == 2  # 4,3'un altinda yalnizca hiz + ritim
    # Parcali cizgi yakinlastirmada da reddedilir: ayrinti yerine hizli okuma kalir
    d = _digital(x)
    d.coverage = 0.6
    assert analyze(d, ["25 mm/sn 10 mm/mV"], clf, native_px_mm=5.0)["status"] == "insufficient"


def test_detailed_announcement_leads_with_acs_findings_and_never_claims_absence():
    """Ayrintili okumada (12 MP / yakin cekim) ritim tipi, aks, araliklar ve QRS durumu soylenir; ST / infarkt
    bulgusu varsa EN BASTA soylenir. Bulgu yokken "MI yok" denmez."""
    m = {"hr": 82.0, "rr_cv": 0.03, "pr_ms": 160, "qrs_ms": 92, "qt_ms": 380, "qtc_fridericia": 412, "axis_deg": 45}
    e = {"status": "ok", "limited": False, "measures": m, "rhythm": "P dalgaları izleniyor, RR düzenli: sinüs ritmi ile uyumlu", "findings": [], "calibration": {"source": "text"}}
    said = explain.say_result({"kind": "ecg", "ecg": e}, "detailed")
    assert "sinüs ritmi" in said and "Aks normal" in said and "QRS 92" in said and "QT 380" in said and "QTc 412" in said and "QRS dar" in said
    assert "normal olduğu anlamına gelmez" in said and "MI yok" not in said and "saptanmadı" not in said
    st = {"key": "ST_UP_inferior", "name": "ST yükselmesi ile uyumlu görünüm (II, III, aVF)", "group": "st", "urgent": True}
    lad = {"key": "LAD", "name": "Sol aks sapması", "group": "axis"}
    wide = {"key": "WIDE_QRS", "name": "Geniş QRS", "group": "conduction"}
    said = explain.say_result({"kind": "ecg", "ecg": {**e, "measures": {**m, "qrs_ms": 148, "axis_deg": -50}, "findings": [lad, wide, st]}}, "detailed")
    assert said.index("Akut koroner sendrom yönünden dikkat: ST yükselmesi") < said.index("Sol aks sapması") and "Geniş QRS" in said
    assert "QRS dar" not in said and "Aks normal" not in said and "anlamına gelmez" not in said


def test_coarse_qrs_class_is_conservative_at_low_resolution():
    """Dusuk cozunurlukte QRS suresi verilmez; yalnizca dar / sinirda / genis ve yalnizca olculebildiyse."""
    from healthvision.ecg.pipeline import analyze, coarse_qrs

    assert coarse_qrs(None, 3.5, 12) is None and coarse_qrs(140, 2.5, 12) is None and coarse_qrs(140, 3.5, 4) is None
    assert coarse_qrs(135, 3.9, 12)["class"] == "narrow"  # 135 - 45 = 90
    assert coarse_qrs(170, 3.9, 12)["class"] == "borderline"  # 125: soylenmez
    assert coarse_qrs(200, 3.9, 12)["class"] == "wide"  # 155
    x = synth_ecg(72).astype(np.float32)
    r = analyze(_digital(x), ["25 mm/sn 10 mm/mV"], native_px_mm=3.8)
    assert r["measures"]["qrs_ms"] is None  # milisaniye degeri kayda da girmez
    for cls, word in (("narrow", "dar görünüyor"), ("wide", "geniş görünüyor")):
        said = explain.say_result({"kind": "ecg", "ecg": {**r, "qrs_estimate": {"class": cls}}}, "detailed")
        assert word in said and "yaklaşık 72" in said
    for est in ({"class": "borderline"}, None):  # secilemeyen / sinirda QRS hic soylenmez
        assert "QRS" not in explain.say_result({"kind": "ecg", "ecg": {**r, "qrs_estimate": est}}, "detailed")


def test_grid_scale_is_recovered_from_the_page_itself():
    """Ust kaynagin olcegi tutmadiginda 5 mm'lik kare, sayfa genisliginin ongordugu cevrede izgaradan olculur."""
    from healthvision.ecg.digitizer import grid_period_near, page_scale

    def lines(n, period, fine=0):
        p = np.zeros(n)
        p[::period] = 1.0
        if fine:
            p[::fine] += 0.35
        return np.convolve(p, np.ones(3) / 3, "same") + np.random.default_rng(1).normal(0, 0.02, n)

    T, v = grid_period_near(lines(1700, 30), 29.0)
    assert abs(T - 30) < 0.6 and v > 0.5
    mm = page_scale(lines(1700, 30), lines(1000, 31), 1450)  # iz 1450 piksel -> beklenen kare 29 piksel
    assert mm and abs(mm[0] - 5 / 30) < 0.004 and abs(mm[1] - 5 / 31) < 0.004
    assert page_scale(lines(1700, 30, fine=6), lines(1000, 30, fine=6), 1450)  # ince cizgiler de seciliyorsa yine 5 mm bulunur
    # Sayfanin bir bolumu (kare 60 piksel, beklenen 29): izgara o cevrede periyodik degil -> duzeltme yok
    assert page_scale(lines(1700, 60), lines(1000, 60), 1450) is None
    assert page_scale(np.random.default_rng(2).normal(0, 1, 1700), np.random.default_rng(3).normal(0, 1, 1000), 1450) is None  # izgara yok
    # Iki eksen birbirini tutmuyorsa (kare degil) kabul edilmez
    assert page_scale(lines(1700, 30), lines(1000, 38), 1450) is None


def test_scale_assumed_from_page_width_gives_only_rate():
    from healthvision.ecg.pipeline import analyze

    x = synth_ecg(72).astype(np.float32)
    r = analyze(_digital(x, ["scale_from_page_width"]), ["Hasta"], assume=True, native_px_mm=9.5)  # cozunurluk yuksek olsa bile
    assert r["status"] == "ok" and r["limited"] and r["measures"]["qrs_ms"] is None and abs(r["measures"]["hr"] - 72) < 2
    assert "VARSAYILDI" in str(explain.ecg_explanation(r))
    few = analyze(_digital(synth_ecg(30).astype(np.float32), ["scale_from_page_width"]), ["Hasta"], assume=True, native_px_mm=3.5)
    assert few["status"] == "insufficient"  # 10 sn'de 5 atim: sayfa varsayimini desteklemez


def test_medium_resolution_raises_wide_qrs_threshold():
    """Bulanik / orta cozunurluklu cekimde QRS ~18 ms genis olculur: yanlis 'genis QRS' uyarisi verilmez."""
    from healthvision.ecg.measure import Measures
    from healthvision.ecg.pipeline import analyze, rule_findings

    m = Measures(hr=70, qrs_ms=128, beats=8)
    assert any(f["key"] == "WIDE_QRS" for f in rule_findings(m)) and not any(f["key"] == "WIDE_QRS" for f in rule_findings(m, 140))
    r = analyze(_digital(synth_ecg(72).astype(np.float32)), ["25 mm/sn 10 mm/mV"], native_px_mm=7.5)
    assert r["status"] == "ok" and not r["limited"] and ("qrs_approximate" in r["issues"]) == bool(r["measures"]["qrs_ms"])


def test_robust_rate_ignores_a_missed_beat():
    from healthvision.ecg.pipeline import robust_rate

    t = list(np.arange(0, 8, 0.8))
    del t[4]  # bir atim kacti: ortalama RR bozulur, medyan bozulmaz
    hr, cv = robust_rate(t)
    assert abs(hr - 75) < 0.5 and cv < 0.05


def test_small_ecg_crop_is_upscaled():
    from healthvision.workers import upscale_small

    small, big = np.zeros((300, 900, 3), np.uint8), np.zeros((1500, 2200, 3), np.uint8)
    up, s = upscale_small(small)
    assert abs(s - 2300 / 900) < 0.01 and abs(max(up.shape[:2]) - 2300) <= 1
    same, s2 = upscale_small(big)
    assert s2 == 1.0 and same is big


def test_glare_is_flattened_only_when_saturated():
    from healthvision.workers import flatten_glare

    normal = page(1)
    same, sat, used = flatten_glare(normal)
    assert same is normal and sat < 0.2 and not used  # parlama yoksa goruntuye dokunulmaz
    ink = (page(1)[..., 0] < 128)[..., None]
    scan = np.where(ink, np.uint8(8), np.uint8(255)).repeat(3, 2).astype(np.uint8)  # temiz tarama: zemin doymus ama yazi simsiyah
    same, sat, used = flatten_glare(scan)
    assert same is scan and sat > 0.8 and not used
    washed = np.where(ink, np.array([205, 170, 70], np.uint8), np.array([255, 252, 150], np.uint8)).astype(np.uint8)  # mavi-yesil patlak, yazi soluk
    out, sat, used = flatten_glare(washed)
    assert used and sat > 0.8 and out.shape == washed.shape and (out[..., 0] == out[..., 2]).all()
    g, w = out[..., 0], cv2.cvtColor(washed, cv2.COLOR_BGR2GRAY)
    spread = lambda a: float(np.percentile(a, 99.5) - np.percentile(a, 0.5))  # noqa: E731
    assert spread(g) > 200 > spread(w) and g[ink[..., 0]].mean() < 90 and g[~ink[..., 0]].mean() > 220


def test_patchy_and_irregular_low_res_trace_is_refused():
    """Parcali cizgi + degisken RR: kacan atim olasiligi yuksek (olcumde bu imzali 5 okumanin 4'u yanlisti)."""
    from healthvision.ecg.digitizer import Digital, Segment
    from healthvision.ecg.pipeline import analyze

    t = np.arange(5000) / 500
    beats = np.cumsum([0.5] + [0.7, 0.95] * 5)
    g = lambda c, w, a: a * np.exp(-((t - c) ** 2) / (2 * w**2))  # noqa: E731
    x = sum(g(b - 0.16, 0.02, 0.15) + g(b, 0.01, 1.1) + g(b + 0.03, 0.01, -0.25) + g(b + 0.27, 0.045, 0.3) for b in beats if b < 9.6)[None].astype(np.float32)

    def run(cov):
        d = Digital(x, [Segment("II", 0, 0, 10, True)], "x", 0.1, (10, 10), np.zeros((1, 1, 3), np.uint8), cov, 1, "cpu", 2000, [])
        return analyze(d, [], assume=True, native_px_mm=3.8)

    full = run(1.0)
    assert full["status"] == "ok" and 0.22 < full["measures"]["rr_cv"] < 0.35  # tam okunan cizgide duzensizlik bildirilir
    assert "düzensiz" in explain.say_result({"kind": "ecg", "ecg": full}, "detailed")
    assert run(0.8)["status"] == "insufficient" and run(0.9)["status"] == "ok"


def test_single_lead_gets_no_twelve_lead_findings():
    from healthvision.ecg.pipeline import analyze

    r = analyze(_digital(synth_ecg(72).astype(np.float32)), ["25 mm/sn 10 mm/mV"])
    assert r["lead_count"] == 1 and not {"LAD", "RAD", "VOLT"} & {f["key"] for f in r["findings"]} and not any(f["key"].startswith("ST_") for f in r["findings"])
    x = explain.ecg_explanation(r)
    assert "normal olduğu anlamına gelmez" in x["summary"] and "112" in str(x["sections"])


# ---------------------------------------------------------------- yakalama
def page(seed, w=900, h=640):
    rng, im = np.random.default_rng(seed), np.full((h, w, 3), 245, np.uint8)
    for y in range(40, h - 20, 34):
        cv2.putText(im, " ".join(str(rng.integers(100, 99999)) for _ in range(8)), (20, y), 0, 0.8, (20, 20, 20), 2)
    return im


class Rig:
    def __init__(self, photo=False):
        self.t, self.caps, self.events, self.n, self.photo = 0.0, [], [], 0, photo
        self.e = CaptureEngine(Settings(), lambda cid: self.photo, self.caps.append, lambda k, d: self.events.append(k), self._id, clock=lambda: self.t)

    def _id(self, kind):
        self.n += 1
        return f"{kind}-{self.n}"

    def show(self, im, sec=2.0, conf=0.9, cls="lab"):
        s = None
        for _ in range(int(sec * 8)):
            self.t += 0.125
            s = self.e.on_frame(b"x", im, [Detection(cls, conf, (0.0, 0.0, 1.0, 1.0))] if im is not None and conf else [])
        return s


def test_same_document_for_30_seconds_is_one_record():
    r, im = Rig(), page(1)
    rng = np.random.default_rng(0)
    for _ in range(30):  # elde titreme
        M = np.float32([[1, rng.normal(0, 0.01), rng.normal(0, 6)], [rng.normal(0, 0.01), 1, rng.normal(0, 6)]])
        r.show(cv2.warpAffine(im, M, (900, 640), borderValue=(200, 200, 200)), 1.0)
    assert len(r.caps) == 1


def test_ecg_revisited_is_not_recaptured():
    r = Rig()
    r.show(page(1), 3, cls="ecg")
    r.show(page(2), 6, cls="ecg")
    assert len(r.caps) == 2
    r.show(page(1), 6, cls="ecg")  # ilk belgeye geri donus: yeni kayit yok
    assert len(r.caps) == 2


def test_lab_page_turn_is_reread_silently():
    """Ayni sablonlu yeni tahlil goruntuden ayirt edilemez: atlanmamali, sessizce okunmali."""
    r, a, b = Rig(), page(1), page(1)
    b[:, 600:] = page(9)[:, 600:]
    r.show(a, 8)
    assert len(r.caps) == 1
    r.show(None, 1.0)  # sayfa cevrildi
    r.show(b, 3)
    assert len(r.caps) == 2 and r.caps[1].meta.get("recheck") == "lab-1" and r.events.count("detected") == 1


def test_signal_duplicate_check():
    from healthvision.pipeline import same_signal

    a = np.vstack([synth_ecg(72), synth_ecg(72) * 0.5]).astype(np.float32)
    noisy = np.roll(a, 60, axis=1) + np.random.default_rng(0).normal(0, 0.03, a.shape).astype(np.float32)
    b = np.vstack([synth_ecg(95), synth_ecg(95) * 0.5]).astype(np.float32)
    assert same_signal(a, noisy) and not same_signal(a, b)

def test_unstable_or_absent_document_not_captured():
    r = Rig()
    r.show(page(1), 0.25)
    r.show(page(1), 5, conf=0)
    assert not r.caps


def test_blurry_document_asks_to_come_closer():
    r = Rig()
    r.show(cv2.GaussianBlur(page(1), (0, 0), 9), 6)
    assert not r.caps and "low_quality" in r.events


def test_photo_timeout_falls_back_to_video_frame():
    r = Rig(photo=True)
    r.show(page(1), 1.0)
    assert not r.caps and r.e.pending
    r.show(page(1), 7)
    assert not r.caps  # gercek gozlukte foto 5 sn'yi buluyor: 6 sn'de vazgecilmez
    r.show(page(1), 4)
    assert len(r.caps) == 1 and r.caps[0].source == "video_frame" and r.caps[0].meta["note"] == "foto_zaman_asimi"


def test_good_photo_is_used():
    r, big = Rig(photo=True), cv2.resize(page(1), None, fx=2, fy=2)
    r.show(page(1), 1.0)
    assert r.e.on_photo(r.e.pending[0], b"photo", big, Detection("lab", 0.9, (0, 0, 1, 1)))
    assert r.caps[0].source == "dat_photo" and r.caps[0].data == b"photo"


def test_photo_without_document_is_retaken_once():
    r, big = Rig(photo=True), cv2.resize(page(1), None, fx=2, fy=2)
    r.show(page(1), 1.0)
    cid = r.e.pending[0]
    assert r.e.on_photo(cid, b"miss", None, None)
    assert not r.caps and r.e.pending and r.e.pending[0] == cid  # ikinci foto istendi
    assert r.e.on_photo(cid, b"sharp", big, Detection("lab", 0.9, (0, 0, 1, 1)))
    assert r.caps[0].source == "dat_photo" and r.caps[0].data == b"sharp" and "note" not in r.caps[0].meta


def test_soft_photo_still_beats_video_frame():
    r, blur = Rig(photo=True), cv2.GaussianBlur(cv2.resize(page(1), None, fx=2, fy=2), (0, 0), 22)
    r.show(page(1), 1.0)
    r.e.on_photo(r.e.pending[0], b"p1", blur, Detection("lab", 0.9, (0, 0, 1, 1)))
    assert r.caps[0].source == "dat_photo" and r.caps[0].data == b"p1"
    r2 = Rig(photo=True)  # fotografta belge yoksa (iki kez) video karesine duser
    r2.show(page(1), 1.0)
    c2 = r2.e.pending[0]
    r2.e.on_photo(c2, b"x", None, None)
    r2.e.on_photo(c2, b"x", None, None)
    assert r2.caps[0].source == "video_frame" and r2.caps[0].meta["note"] == "foto_yetersiz"


def test_limited_ecg_is_recaptured_only_when_closer():
    """Uzaktan yalnizca hizi okunan EKG: ayni uzaklikta yeniden cekilmez, yaklasinca cekilir (yeni anons olmadan)."""
    r, doc = Rig(), page(1)

    def show(k, sec):
        im = np.full((1280, 1800, 3), 90, np.uint8)
        box = (0.5 - k / 2, 0.5 - k / 2, 0.5 + k / 2, 0.5 + k / 2)
        x0, y0, x1, y1 = int(box[0] * 1800), int(box[1] * 1280), int(box[2] * 1800), int(box[3] * 1280)
        im[y0:y1, x0:x1] = cv2.resize(doc, (x1 - x0, y1 - y0))
        for _ in range(int(sec * 8)):
            r.t += 0.125
            r.e.on_frame(b"x", im, [Detection("ecg", 0.9, box)])

    show(0.5, 2)
    assert len(r.caps) == 1
    r.e.allow_upgrade(r.caps[0].id)
    show(0.5, 4)
    assert len(r.caps) == 1
    show(0.8, 3)
    assert len(r.caps) == 2 and r.caps[1].meta.get("recheck") == r.caps[0].id and r.events.count("detected") == 1


def test_tiny_ecg_is_not_analysed_but_asks_to_come_closer():
    r, small = Rig(photo=True), cv2.resize(page(1), (300, 220))  # 0,07 MP: okunamayacak kadar kucuk
    r.show(page(1), 1.0, cls="ecg")
    r.e.on_photo(r.e.pending[0], b"p", small, Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert not r.caps and "too_far" in r.events and r.e.latched is None
    r.show(page(1), 1.0, cls="ecg")  # kisa bekleme: hemen yeniden cekmez
    assert not r.caps and r.e.pending is None


def test_low_resolution_garbage_is_refused():
    """Parcali cizgi ya da dagilmis atimlar dusuk cozunurlukte sayi uretmez (gercek uzak cekimde 'duzensiz, 64' cikiyordu)."""
    from healthvision.ecg.digitizer import Digital, Segment
    from healthvision.ecg.pipeline import analyze

    x = synth_ecg(72).astype(np.float32)
    d = Digital(x, [Segment("II", 0, 0, 10, True)], "x", 0.1, (10, 10), np.zeros((1, 1, 3), np.uint8), 0.54, 1, "cpu", 2000, [])
    assert analyze(d, [], assume=True, native_px_mm=3.6)["status"] == "insufficient"
    assert analyze(_digital(x), [], assume=True, native_px_mm=3.6)["status"] == "ok"


def test_low_res_stream_frame_still_requests_photo():
    """Canli yayin 504x896'ya dusunce kare puani esigi gecemez; foto cekilebiliyorsa analiz fotoyla yapilir, foto istenmeli."""
    frame = np.full((896, 504, 3), 60, np.uint8)
    frame[300:640, 12:492] = cv2.GaussianBlur(cv2.resize(page(1), (480, 340)), (0, 0), 3.0)  # kare puani ~0,32
    box = (12 / 504, 300 / 896, 492 / 504, 640 / 896)

    def look(r, b=box):
        for _ in range(48):
            r.t += 0.125
            s = r.e.on_frame(b"x", frame, [Detection("ecg", 0.9, b)])
        return s

    old = Rig(photo=True)  # foto yetenegi bilinmiyorken eski davranis: kare olcutu
    assert look(old)["state"] == "low_quality" and old.e.pending is None
    r = Rig(photo=True)
    r.e.can_photo = lambda: True
    look(r)
    assert r.e.pending is not None and "low_quality" not in r.events
    far = Rig(photo=True)  # belge kadrajin %8'i (fotografta ~124 000 piksel): artik "yaklasin" denmez, foto cekilip buyutulerek okunur
    far.e.can_photo = lambda: True
    assert look(far, (0.3, 0.4, 0.7, 0.6))["state"] == "capturing" and far.e.pending is not None and "low_quality" not in far.events
    tiny = Rig(photo=True)  # kadrajin %2'si: okunamayacak kadar kucuk -> foto istenmez (hub bunu sessiz gecer)
    tiny.e.can_photo = lambda: True
    assert look(tiny, (0.4, 0.45, 0.6, 0.55))["state"] == "low_quality" and tiny.e.pending is None
    assert explain.say_low_quality(["uzak"]) == "" and "yaklaş" not in explain.say_low_quality(["ekran_parlak"]).lower()


class ProbeRig(Rig):
    """Foto cekebilen telefon; istenen fotograflarin kimligi ve olay adlari saklanir."""

    def __init__(self, can=True):
        super().__init__(photo=True)
        self.asked, self.named = [], []
        self.e.request_photo = lambda cid: bool(self.asked.append((cid, self.t))) or True
        self.e.on_event = lambda k, d: (self.events.append(k), self.named.append((k, d)))
        self.e.can_photo = lambda: can

    def look(self, frame, sec, dets=()):
        s = None
        for _ in range(int(sec * 8)):
            self.t += 0.125
            s = self.e.on_frame(b"x", frame, list(dets))
        return s


def washed_screen():
    """Los ortamda patlamis monitor: mavi kanal doymus, icerik yok (gercek oturum 2026-12-25'teki kare gibi)."""
    f = np.full((1280, 720, 3), 45, np.uint8)
    f[660:1060, 10:710] = (255, 236, 120)
    return f


def test_bright_screen_is_found_and_small_lights_are_not():
    from healthvision.imaging import bright_screen

    hit = bright_screen(washed_screen())
    assert hit and abs(hit[0][1] - 660 / 1280) < 0.03 and abs(hit[0][3] - 1060 / 1280) < 0.03 and hit[1] > 0.9
    lamp = np.full((1280, 720, 3), 45, np.uint8)
    lamp[20:60, 300:420] = 255  # tavan lambasi: kucuk
    assert bright_screen(lamp) is None and bright_screen(np.full((1280, 720, 3), 180, np.uint8)) is None
    assert bright_screen(cv2.resize(page(1), (720, 1280))) is None  # okunabilen belge: patlak ekran degil (algilayici zaten gorur)


def test_washed_out_screen_is_probed_with_a_photo():
    """Canli yayinda ekran patlak, algilayici kor: fotografla yoklanir; fotografta EKG varsa analiz edilir."""
    r, big = ProbeRig(), cv2.resize(page(1), None, fx=2, fy=2)
    s = r.look(washed_screen(), 0.75)
    assert s["state"] == "searching" and s["hint"] == "glare" and not r.asked  # ipucu 1 sn surmeden foto istenmez
    assert r.look(washed_screen(), 0.75)["state"] == "capturing" and len(r.asked) == 1 and "probe" in r.events
    assert r.e.on_photo(r.asked[0][0], b"photo", big, Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert len(r.caps) == 1 and r.caps[0].source == "dat_photo" and r.caps[0].data == b"photo" and r.caps[0].meta["note"] == "yoklama_glare"
    assert r.caps[0].cls == "ecg" and r.events.count("detected") == 1
    r.look(washed_screen(), 12)  # ayni ekrana bakmaya devam: hemen yeniden cekmez
    assert len(r.asked) == 1
    r.look(washed_screen(), 20)
    assert len(r.asked) == 1  # sonuc dinlenirken arkada deklansor sesi olmasin: 40 sn'den once yeniden yoklanmaz
    r.look(washed_screen(), 10)  # arada bir yeniden yoklar; ayni belgeyse yeni kayit yok
    assert len(r.asked) == 2
    r.e.on_photo(r.asked[1][0], b"again", big, Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert len(r.caps) == 1 and "probe_known" in r.events and r.events.count("detected") == 1
    r.look(washed_screen(), 41)  # ekranda YENI bir EKG acildi: yoklama onu yakalar
    r.e.on_photo(r.asked[2][0], b"new", cv2.resize(page(7), None, fx=2, fy=2), Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert len(r.caps) == 2 and r.caps[1].data == b"new"


def test_empty_probe_backs_off_and_resets_when_scene_changes():
    room, times, r2 = np.full((1280, 720, 3), 45, np.uint8), [], ProbeRig()
    for _ in range(4):  # her yoklamaya "belge yok" cevabi
        while len(r2.asked) == len(times):
            r2.look(washed_screen(), 0.125)
        times.append(r2.t)
        r2.e.on_photo(r2.asked[-1][0], b"p", washed_screen(), None)
    gaps = np.diff(times)
    assert 5.9 < gaps[0] < 7 and 11.9 < gaps[1] < 13 and 19.9 < gaps[2] < 21  # 6, 12, 20 sn: pil ve yayin korunur
    assert r2.events.count("probe_empty") == 4 and [d["count"] for k, d in r2.named if k == "probe_empty"] == [1, 2, 3, 4] and not r2.caps
    r2.look(room, 4)  # baska yere bakildi
    r2.look(washed_screen(), 1.5)  # yeni sahne: bekleme sifirlanir
    assert len(r2.asked) == 5


def test_weak_ecg_trace_is_probed_but_weak_lab_is_not():
    r, room, box = ProbeRig(), np.full((1280, 720, 3), 90, np.uint8), (0.1, 0.4, 0.9, 0.7)
    r.look(room, 3, [Detection("lab", 0.4, box)])
    assert not r.asked  # tahlilde zayif iz yanlis alarm kaynagi: yoklanmaz
    r.look(room, 0.5, [Detection("ecg", 0.2, box)])
    assert not r.asked  # 0,30'un alti iz sayilmaz
    s = r.look(room, 1.25, [Detection("ecg", 0.4, box)])
    assert s["state"] == "capturing" and s["probe"] == "weak" and len(r.asked) == 1
    r.e.on_photo(r.asked[0][0], b"p", cv2.resize(page(1), None, fx=2, fy=2), Detection("ecg", 0.45, (0, 0, 1, 1)))
    assert not r.caps and "probe_empty" in r.events  # fotografta da emin degil: analiz yok
    r.look(room, 7, [Detection("ecg", 0.4, box)])
    r.e.on_photo(r.asked[1][0], b"p2", cv2.resize(page(1), None, fx=2, fy=2), Detection("ecg", 0.8, (0, 0, 1, 1)))
    assert len(r.caps) == 1 and r.caps[0].meta["note"] == "yoklama_weak"


def test_no_probe_without_photo_or_while_capturing():
    r = ProbeRig(can=False)
    assert r.look(washed_screen(), 5)["state"] == "searching" and not r.asked and "probe" not in r.events
    n = ProbeRig()  # normal akis: belge net goruluyor -> yoklama devreye girmez
    n.look(page(1), 1.0, [Detection("ecg", 0.9, (0.0, 0.0, 1.0, 1.0))])
    assert n.e.pending and len(n.asked) == 1 and "probe" not in n.events
    n.look(washed_screen(), 3)  # foto beklenirken belge kayboldu: ikinci (yoklama) fotografi istenmez
    assert len(n.asked) == 1


def test_no_photo_while_analysis_or_announcement_is_running():
    """Sonuc okunurken / analiz surerken arkada fotograf cekilmez (gercek oturum 2026-12-25: surekli deklansor)."""
    r, busy = ProbeRig(), [True]
    r.e.busy = lambda: busy[0]
    r.look(washed_screen(), 4)
    r.look(page(1), 3, [Detection("ecg", 0.9, (0.0, 0.0, 1.0, 1.0))])
    assert not r.asked and not r.caps and "probe" not in r.events
    busy[0] = False
    r.look(page(1), 1, [Detection("ecg", 0.9, (0.0, 0.0, 1.0, 1.0))])
    assert len(r.asked) == 1 and r.e.pending


def test_detection_during_a_probe_waits_for_the_probe_photo():
    """Yoklama fotografi yoldayken belge yayinda da secildi: ikinci foto istenmez (telefon reddediyor, bulanik
    video karesi analiz ediliyordu); yoldaki fotograf sonucu verir."""
    r, big = ProbeRig(), cv2.resize(page(1), None, fx=2, fy=2)
    r.look(washed_screen(), 1.5)
    assert r.e.probe and len(r.asked) == 1
    s = r.look(page(1), 2, [Detection("ecg", 0.9, (0.0, 0.0, 1.0, 1.0))])
    assert s["state"] == "capturing" and len(r.asked) == 1 and not r.caps and "too_far" not in r.events
    r.e.on_photo(r.asked[0][0], b"photo", big, Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert len(r.caps) == 1 and r.caps[0].source == "dat_photo" and r.caps[0].data == b"photo"


def test_probe_photo_failure_retries_soon_and_tiny_ecg_says_come_closer():
    r = ProbeRig()
    r.look(washed_screen(), 1.5)
    r.e.photo_failed(r.asked[0][0])
    assert r.e.probe is None and not r.caps
    r.look(washed_screen(), 3.5)
    assert len(r.asked) == 2  # foto alinamadi: 3 sn sonra yeniden
    small = cv2.resize(page(1), (300, 220))  # 0,07 MP
    r.e.on_photo(r.asked[1][0], b"p", small, Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert not r.caps and "too_far" in r.events and "detected" not in r.events  # "okunuyor" deyip ardindan "uzak" demez
    r.look(washed_screen(), 11)
    assert len(r.asked) == 2  # "yaklasin" dedikten sonra ayni uzakliktan ust uste cekmez (her foto yayini 4-5 sn durduruyor)
    r.look(washed_screen(), 2)
    assert len(r.asked) == 3


def test_coming_closer_after_too_far_probes_at_once_and_failed_photos_back_off():
    r = ProbeRig()
    r.look(washed_screen(), 1.5)
    r.e.on_photo(r.asked[0][0], b"p", cv2.resize(page(1), (300, 220)), Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert "too_far" in r.events
    near = np.full((1280, 720, 3), 45, np.uint8)
    near[560:1160, 0:720] = (255, 236, 120)  # ayni ekran, kadrajda 1,5 kat buyuk: hekim yaklasti
    r.look(near, 2)
    assert len(r.asked) == 2  # 12 sn beklemeden yeniden yoklandi
    # Telefon fotografi veremiyor (Bluetooth yavas): istekler 3, 10, 20 sn araliklarla seyrelir
    f, times = ProbeRig(), []
    for _ in range(4):
        while len(f.asked) == len(times):
            f.look(washed_screen(), 0.5)
        times.append(f.t)
        f.e.photo_failed(f.asked[-1][0])
    gaps = [round(b - a) for a, b in zip(times[:-1], times[1:])]
    assert gaps[0] <= 4 and 9 <= gaps[1] <= 11 and 19 <= gaps[2] <= 21, gaps


def test_lost_photo_with_tiny_video_frame_is_not_announced_as_too_far():
    """Fotograf alinamadi ve elde yalnizca kucuk video karesi var: "cok uzak" denmez, sessizce yeniden denenir."""
    r = ProbeRig()
    small = cv2.resize(page(1), (360, 640))
    r.look(small, 1.0, [Detection("ecg", 0.9, (0.0, 0.3, 1.0, 0.7))])
    assert r.e.pending and len(r.asked) == 1
    r.e.photo_failed(r.e.pending[0])
    assert not r.caps and "too_far" not in r.events and "photo_lost" in r.events
    r.look(small, 2.5, [Detection("ecg", 0.9, (0.0, 0.3, 1.0, 0.7))])
    assert len(r.asked) == 1  # hemen yeniden istemez
    r.look(small, 2.0, [Detection("ecg", 0.9, (0.0, 0.3, 1.0, 0.7))])
    assert len(r.asked) == 2


def test_unreadable_probe_capture_can_be_retried_after_hold():
    r, big = ProbeRig(), cv2.resize(page(1), None, fx=2, fy=2)
    r.look(washed_screen(), 1.5)
    r.e.on_photo(r.asked[0][0], b"p", big, Detection("ecg", 0.9, (0, 0, 1, 1)))
    r.e.forget(r.caps[0].id)  # analiz "okunamadi" dedi (hub): belge unutulur, kisa bekleme
    r.e.hold(1.0)
    r.look(washed_screen(), 0.75)
    assert len(r.asked) == 1
    r.look(washed_screen(), 3)
    assert len(r.asked) == 2
    r.e.on_photo(r.asked[1][0], b"p2", big, Detection("ecg", 0.9, (0, 0, 1, 1)))
    assert len(r.caps) == 2 and r.events.count("detected") == 2


def test_worker_is_revived_after_a_hung_call():
    """Takilan cagri sureci kapatir; servis bir sonraki analizi beklemeden arka planda yeniden kurulmali."""
    import time as _t

    from healthvision.worker import Worker, WorkerError

    w = Worker("t", "threading:Event", start_timeout=60)
    try:
        assert w.call("is_set", timeout=60) is False and not w.revive()  # saglikliyken dokunulmaz
        with pytest.raises(WorkerError):
            w.call("wait", 30, timeout=0.6)
        assert w.state == "error" and not w.health()["ready"]
        assert w.revive()
        for _ in range(300):
            if w.state == "ready":
                break
            _t.sleep(0.1)
        assert w.state == "ready" and w.restarts == 1 and w.call("is_set", timeout=60) is False
    finally:
        w.stop()
    assert not w.revive()  # kapatilan servis yeniden baslatilmaz


def test_trace_writes_events_without_content(tmp_path):
    import json

    from healthvision.trace import LiveSummary, Trace

    t = Trace(tmp_path)
    s = LiveSummary()
    s.add({"state": "searching", "hint": "glare"}, [Detection("ecg", 0.41, (0.1, 0.4, 0.9, 0.7))], (1280, 720, 3))
    s.add({"state": "searching"}, [], (1280, 720, 3))
    assert s.due(s.t0 + 0.5) is None
    row = s.due(s.t0 + 1.1)
    assert row == {"n": 2, "size": "720x1280", "states": {"searching": 2}, "best": ("ecg", 0.41, 0.24), "hint": "glare"} and s.n == 0
    t.log("live", **row)
    t.log("speak", what="result:ecg:ok")
    t.close()
    lines = [json.loads(x) for x in next(tmp_path.glob("trace-*.jsonl")).read_text(encoding="utf-8").splitlines()]
    assert [x["ev"] for x in lines] == ["live", "speak"] and lines[0]["best"] == ["ecg", 0.41, 0.24]


def test_hold_delays_recapture_after_failed_read():
    r = Rig()
    r.show(page(1), 2, cls="ecg")
    assert len(r.caps) == 1
    r.e.forget(r.caps[0].id)
    r.e.hold(3.0)
    r.show(page(1), 2, cls="ecg")
    assert len(r.caps) == 1  # bekleme suresinde yeniden cekmez
    r.show(page(1), 3, cls="ecg")
    assert len(r.caps) == 2


def test_lab_on_monitor_uses_the_whole_sharp_photo():
    """Monitordeki tahlil net fotografta kutulanamiyor: bulanik video karesine dusmek yerine fotografin tamami okunur."""
    r, big = ProbeRig(), cv2.resize(page(1), None, fx=2, fy=2)
    r.look(page(1), 1.0, [Detection("lab", 0.9, (0.0, 0.0, 1.0, 1.0))])
    assert r.e.pending and len(r.asked) == 1
    assert r.e.on_photo(r.asked[0][0], b"photo", big, None)  # fotografta algilayici kutu bulamadi
    c = r.caps[0]
    assert len(r.asked) == 1 and c.source == "dat_photo" and c.data == b"photo" and c.cls == "lab" and c.box == (0.0, 0.0, 1.0, 1.0) and c.meta["note"] == "foto_kutusuz"


def test_ecg_seen_in_stream_but_not_in_two_photos_is_dropped_silently():
    r, room = ProbeRig(), np.full((1440, 1080, 3), 90, np.uint8)
    r.look(page(1), 1.0, [Detection("ecg", 0.9, (0.0, 0.0, 1.0, 1.0))])
    cid = r.asked[0][0]
    assert r.e.on_photo(cid, b"p1", room, None) and len(r.asked) == 2 and not r.caps  # bir kez daha cek
    assert r.e.on_photo(cid, b"p2", room, None)
    assert not r.caps and r.e.pending is None and "unconfirmed" in r.events and "too_far" not in r.events
    r.look(page(1), 2.0, [Detection("ecg", 0.9, (0.0, 0.0, 1.0, 1.0))])
    assert len(r.asked) == 2  # kisa sure yeniden denemez
    r.look(page(1), 2.0, [Detection("ecg", 0.9, (0.0, 0.0, 1.0, 1.0))])
    assert len(r.asked) == 3


def test_coming_closer_ends_the_hold_early():
    """'Okunamadi, yaklasin' denildikten sonra yaklasilirsa 8 sn beklenmez; ayni uzaklikta beklenir."""
    doc = page(1)

    def show(r, k, sec):
        im = np.full((1280, 1800, 3), 90, np.uint8)
        box = (0.5 - k / 2, 0.5 - k / 2, 0.5 + k / 2, 0.5 + k / 2)
        x0, y0, x1, y1 = int(box[0] * 1800), int(box[1] * 1280), int(box[2] * 1800), int(box[3] * 1280)
        im[y0:y1, x0:x1] = cv2.resize(doc, (x1 - x0, y1 - y0))
        for _ in range(int(sec * 8)):
            r.t += 0.125
            r.e.on_frame(b"x", im, [Detection("ecg", 0.9, box)])

    for k2, want in ((0.5, 1), (0.52, 1), (0.6, 2)):  # ayni, %8 buyuk (titreme), %44 buyuk (yaklasti)
        r = Rig()
        show(r, 0.5, 2)
        assert len(r.caps) == 1
        r.e.forget(r.caps[0].id)
        r.e.hold(8.0)
        show(r, k2, 2)
        assert len(r.caps) == want, k2


def test_fingerprint_separates_same_template_different_values():
    a, b = page(1), page(1)
    b[:, 450:] = page(9)[:, 450:]  # ayni sablon, farkli sonuc sutunu
    assert Fingerprint(a).similarity(Fingerprint(a)) > 0.9 > Fingerprint(a).similarity(Fingerprint(b))
    assert Fingerprint(a).similarity(Fingerprint(page(9))) < 0.2


def test_quality_orders_blur():
    im = page(3)
    assert assess(im).score > assess(cv2.GaussianBlur(im, (0, 0), 3)).score > assess(cv2.GaussianBlur(im, (0, 0), 9)).score


# ---------------------------------------------------------------- arsiv / guvenlik
@pytest.fixture
def archive(tmp_path):
    a = Archive(Vault(tmp_path / "secrets"), tmp_path)
    yield a
    a.close()


def test_unreadable_glasses_photo_gets_a_second_look_with_enhancement(archive):
    """Ilk okuma basarisizsa ayni fotograf farkli iyilestirmeyle bir kez daha okunur; hekimden yeni cekim istenmez."""
    from types import SimpleNamespace

    from healthvision.capture import Capture
    from healthvision.pipeline import Pipeline
    from healthvision.workers import EcgService

    good, noise, attempts = synth_ecg(72).astype(np.float32), np.random.default_rng(0).normal(0, 0.01, (1, 5000)).astype(np.float32), []

    class Ecg:
        readable_on = 1  # hangi denemede okunur

        def call(self, name, *a, timeout=None):
            if name == "digitize":
                attempt = a[3] if len(a) > 3 else 0
                attempts.append(attempt)
                rows = good if attempt >= self.readable_on else noise
                return {"ms": 1, "device": "cpu", "layout": "x", "aligned": b"jpg%d" % attempt, "rows": rows, "segments": [{"lead": "II", "row": 0, "start": 0.0, "end": 10.0, "rhythm": True}],
                        "meta": {"layout": "x", "layout_cost": 0.1, "coverage": 1.0, "issues": [], "px_per_mm": (7.0, 7.0), "native_px_per_mm": 3.2,
                                 "enhance": ("sharpen", "sharpen+contrast")[attempt]}}
            return EcgService.analyze(SimpleNamespace(clf=None), *a)

    ocr = SimpleNamespace(call=lambda *a, **k: ["25 mm/sn 10 mm/mV"])
    img = cv2.imencode(".jpg", page(1))[1].tobytes()

    def run(source, readable_on):
        attempts.clear()
        Ecg.readable_on = readable_on
        p, rec = Pipeline(archive, ocr, Ecg(), lambda *a: None, lambda cid: None), {"id": f"ecg-{source}-{readable_on}", "timing": {}}
        p._ecg(rec, Capture(rec["id"], "ecg", 0.9, None, img, source, 0.0), page(1))
        return rec

    r = run("dat_photo", 1)
    assert attempts == [0, 1] and r["status"] == "ok" and "enhanced_retry" in r["ecg"]["issues"] and abs(r["ecg"]["measures"]["hr"] - 72) < 2
    assert r["signal_meta"]["enhance"] == "sharpen+contrast" and archive.get_file(r["id"], "corrected.jpg") == b"jpg1" and "second_look_ms" in r["timing"]
    r = run("dat_photo", 9)  # ikinci bakis da okuyamadi: ilk sonuc (okunamadi) kalir
    assert attempts == [0, 1] and r["status"] == "insufficient" and r["signal_meta"]["enhance"] == "sharpen" and archive.get_file(r["id"], "corrected.jpg") == b"jpg0"
    r = run("dat_photo", 0)  # ilk bakista okundu: ikinci bakis yok (bekleme uzamaz)
    assert attempts == [0] and r["status"] == "ok" and "enhanced_retry" not in r["ecg"]["issues"]
    assert run("upload", 1)["status"] == "insufficient" and attempts == [0]  # yukleme: olculmus yol degismez


def scene(seed=4, w=600, h=800):
    """Dik sahne: ustte "EKG" (yatay yazili bolge), cevresinde simetrik olmayan ayrinti."""
    rng, im = np.random.default_rng(seed), np.full((h, w, 3), 60, np.uint8)
    im[120:420, 40:560] = 235
    for y in range(150, 410, 30):
        cv2.putText(im, " ".join(str(rng.integers(100, 99999)) for _ in range(6)), (50, y), 0, 0.7, (20, 20, 20), 2)
    for _ in range(25):
        x, y = int(rng.integers(20, w - 80)), int(rng.integers(460, h - 40))
        cv2.rectangle(im, (x, y), (x + int(rng.integers(15, 70)), y + int(rng.integers(10, 35))), [int(v) for v in rng.integers(90, 255, 3)], -1)
    return im


@pytest.mark.parametrize("undo,turn", [(None, 0), (cv2.ROTATE_90_COUNTERCLOCKWISE, 90), (cv2.ROTATE_180, 180), (cv2.ROTATE_90_CLOCKWISE, 270)])
def test_sideways_photo_orientation_is_found_from_the_upright_photo(undo, turn):
    """12 MP fotograf yan / ters gelebilir: yon, ayni sahnenin dik yayin fotografindan bulunur."""
    from healthvision.imaging import TURNS, relative_turn, turned

    ref = scene()
    big = cv2.resize(ref, None, fx=2.6, fy=2.6, interpolation=cv2.INTER_CUBIC)[60:, 40:]  # daha buyuk, biraz kaymis
    big = cv2.convertScaleAbs(big, alpha=1.25, beta=20)  # farkli pozlama
    shot = big if undo is None else cv2.rotate(big, undo)
    t, n = relative_turn(shot, ref)
    assert n >= 12 and 90 * TURNS.index(t) == turn
    fixed = turned(shot, t)
    assert fixed.shape == big.shape and np.abs(fixed.astype(int) - big.astype(int)).mean() < 1
    assert relative_turn(page(7, 800, 600), ref) == (None, 0)  # baska sahne: karar verilmez


def test_sideways_12mp_photo_is_turned_cropped_and_kept_for_diagnosis(archive):
    """Yan gelen 12 MP fotograf dik cevrilir, EKG ve cevresi kesilip analize verilir; ham dosya sifreli saklanir."""
    from types import SimpleNamespace

    from healthvision.hub import Hub
    from healthvision.imaging import decode, encode_jpeg

    ref = scene()
    archive.put_file("ecg-old", "original.jpg", encode_jpeg(ref))
    side = cv2.rotate(cv2.resize(ref, None, fx=2.5, fy=2.5, interpolation=cv2.INTER_CUBIC), cv2.ROTATE_90_COUNTERCLOCKWISE)
    seen, logs, sent = [], [], []

    class Det:  # algilayici yan duran EKG'yi de "EKG" diye isaretler (gercekte oldugu gibi), kutusu yanlistir
        def scan(self, img, conf=0.25, rotate=False):
            seen.append(img.shape[:2])
            return [Detection("ecg", 0.92, (40 / 600, 120 / 800, 560 / 600, 420 / 800) if img.shape[0] > img.shape[1] else (0.3, 0.3, 0.6, 0.7))]

    def hub(detector):
        return SimpleNamespace(_detail={"ecg-new": ("ecg-old", 0.0, None)}, _detail_fails=1, archive=archive, detector=detector,
                               trace=SimpleNamespace(log=lambda ev, **k: logs.append((ev, k))), emit=lambda m: None,
                               pipe=SimpleNamespace(submit=lambda cap: sent.append(cap) or True))

    raw = encode_jpeg(side)
    h = hub(Det())
    assert Hub._detail_photo(h, "ecg-new", raw) and h._detail_fails == 0
    cap, log = sent[0], logs[0][1]
    assert log["turn"] == 90 and log["how"].startswith("eslesme") and seen == [(2000, 1500)]  # yalnizca dogru yonde arandi
    out = decode(cap.data)
    assert cap.source == "dat_photo_hires" and cap.meta["recheck"] == "ecg-old" and out.shape[1] > out.shape[0]  # yatay EKG kirpintisi
    assert abs(out.shape[1] - 1500) < 8 and abs(out.shape[0] - 1.4 * 750) < 8  # kutu + %20 pay (yanlarda kadraj siniri)
    assert all(abs(a - b) < 0.01 for a, b in zip(cap.box, (40 / 600, 0.2 / 1.4, 560 / 600, 1.2 / 1.4)))
    assert archive.get_file("ecg-old", "detail.jpg") == raw  # ham fotograf, sifreli arsivde

    # Dik fotograf yoksa (eslesme yapilamaz) dort yon denenir; yatay kutu veren yon secilir
    archive.delete("ecg-old")
    sent.clear(), logs.clear(), seen.clear()
    assert Hub._detail_photo(hub(Det()), "ecg-new", raw)
    assert logs[0][1]["how"] == "algilayici" and len(seen) == 4 and decode(sent[0].data).shape[1] > decode(sent[0].data).shape[0]


def test_12mp_photo_is_not_requested_when_it_cannot_reach_detail_resolution():
    """EKG kadrajda cok kucukse 12 MP de ayrinti esigine cikamaz: yayin bosuna 12-17 sn durdurulmaz."""
    from types import SimpleNamespace

    from healthvision.hub import Hub

    logs, out, said = [], [], []

    def hub():
        return SimpleNamespace(cfg=Settings(), _detail={}, _detail_fails=0, mobiles={"a": {"caps": ["photo", "speech", "hires"]}},
                               archive=SimpleNamespace(new_id=lambda k: "ecg-new"), trace=SimpleNamespace(log=lambda ev, **k: logs.append(ev)),
                               emit=out.append, speak=lambda *a, **k: said.append(a[0]))

    rec = {"id": "ecg-old", "source": "dat_photo", "box": [0.1, 0.2, 0.9, 0.6]}
    h = hub()
    Hub._request_detail(h, rec, 1.2)
    assert logs == ["detail_skip"] and not out and not said and not h._detail
    Hub._request_detail(h, rec, 1.77)  # 12 MP'de ~4,8 piksel/mm: ayrintili okuma esiginin (4,3) ustu
    assert logs[-1] == "detail_request" and out[0]["hires"] and out[0]["id"] == "ecg-new" and len(said) == 1 and "ecg-new" in h._detail
    h = hub()
    Hub._request_detail(h, rec)  # cozunurluk bilinmiyorsa eskisi gibi istenir
    assert "ecg-new" in h._detail


def test_archive_is_encrypted_at_rest(archive, tmp_path):
    archive.put_file("lab-1", "original.jpg", b"GIZLI-GORUNTU")
    archive.save({"id": "lab-1", "kind": "lab", "created": 1.0, "status": "ok", "text": "Ayse Yilmaz Glukoz"})
    blob = b"".join(p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert b"GIZLI-GORUNTU" not in blob and b"Yilmaz" not in blob and b"Glukoz" not in blob
    assert archive.get_file("lab-1", "original.jpg") == b"GIZLI-GORUNTU" and archive.get("lab-1")["text"].startswith("Ayse")


def test_delete_removes_files(archive, tmp_path):
    archive.put_file("ecg-1", "original.jpg", b"x")
    archive.save({"id": "ecg-1", "kind": "ecg", "created": 1.0, "status": "ok"})
    assert archive.delete("ecg-1") and archive.get("ecg-1") is None and not (tmp_path / "records" / "ecg-1").exists()


def test_path_traversal_blocked(archive):
    with pytest.raises(ValueError):
        archive.put_file("..", "..\\evil", b"x")


def test_tampered_file_rejected(archive, tmp_path):
    archive.put_file("ecg-1", "a", b"veri")
    p = tmp_path / "records" / "ecg-1" / "a.enc"
    d = bytearray(p.read_bytes())
    d[-1] ^= 1
    p.write_bytes(bytes(d))
    with pytest.raises(Exception):
        archive.get_file("ecg-1", "a")


def test_pairing_code_single_use(tmp_path):
    d = Devices(tmp_path)
    c = d.new_pairing_code()
    assert d.pair("yanlis", "x") is None
    tok = d.pair(c, "iPhone")
    assert tok and d.check(tok) and d.pair(c, "ikinci") is None and d.check("sahte") is None
    assert tok not in d.file.read_text()
    d.revoke(d.list()[0]["id"])
    assert d.check(tok) is None


# ---------------------------------------------------------------- sohbet
def test_number_guard():
    ok = numbers("QRS 92 ms, potasyum 4,2 mmol/L")
    assert grounded("QRS süresi 92 milisaniye ölçülmüş.", ok) and grounded("Potasyum 4.2 bulunmuş.", ok)
    assert not grounded("Normal QRS 120 milisaniyenin altındadır.", ok) and grounded("V1 ve B12 için 2 ölçüm var.", ok)


def test_find_params_turkish():
    assert [p.key for p in find_params("Kalsiyum değerim önceki sonuçlara göre değişmiş mi?")] == ["CA"]
    assert [p.key for p in find_params("Troponin I sonucumu açıkla")] == ["TNI"]
    assert find_params("Bu EKG'yi açıkla") == []


def lab_rec(i, v, pk="a"):
    r = one("Kalsiyum", v, "mg/dL", "8,8 - 10,6", second=v).dict()
    return {"id": f"lab-{i}", "kind": "lab", "created": float(i), "status": "ok", "patient_key": pk,
            "lab": {"results": [r], "subtype": "Biyokimya", "sample_date": None, "warnings": [], "unmapped": []}}


def test_context_excludes_other_patients_and_respects_consent(archive):
    for r in (lab_rec(1, "9,1"), lab_rec(2, "7,7", "b"), lab_rec(3, "11,2")):
        archive.save(r)
    c = Conversation(archive, "http://127.0.0.1:1", "k")
    ctx, used, focus = c.ctx.build("Kalsiyum önceki sonuçlara göre değişmiş mi?", None, True)
    assert focus == "lab-3" and used == ["lab-3", "lab-1"] and "7,7" not in ctx and "9,1" in ctx
    ctx, used, _ = c.ctx.build("Kalsiyum önceki sonuçlara göre değişmiş mi?", None, False)
    assert used == ["lab-3"] and "izni vermedi" in ctx


def test_emergency_and_fallback_without_llm(archive):
    archive.save(lab_rec(3, "11,2"))
    c = Conversation(archive, "http://127.0.0.1:1", "k")

    async def go(q):
        return [e async for e in c.ask("x", q)]

    ev = asyncio.run(go("Göğsüm ağrıyor, kalsiyum sonucum ne demek?"))
    s = [e["text"] for e in ev if e["event"] == "sentence"]
    assert "112" in s[0] and any("11,2" in x and "üstünde" in x for x in s) and ev[-1]["engine"] == "template"


def test_short_notifications_have_no_values():
    r = lab_rec(1, "11,2")
    t = explain.say_result(r)
    assert "Bir parametre" in t and "11" not in t and "alsiyum" not in t
    assert "Kalsiyum yüksek" in explain.say_result(r, "detailed")


def test_detailed_ecg_notification_names_findings():
    f = [{"name": "Geniş QRS"}, {"name": "ST yükselmesi ile uyumlu görünüm (II, III, aVF)"}]
    r = {"kind": "ecg", "ecg": {"status": "ok", "findings": f, "measures": {"hr": 84.2}, "rhythm": "Ritim türü belirlenemedi (RR düzenli)"}}
    t = explain.say_result(r, "detailed")
    assert "Geniş QRS ve ST yükselmesi ile uyumlu görünüm." in t and "84" in t and "aVF" not in t
    assert "Geniş QRS" not in explain.say_result(r)  # kisa bildirim ad ve deger icermez
