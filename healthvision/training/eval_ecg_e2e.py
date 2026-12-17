"""Uctan uca EKG: gercek fotograf -> algilama -> OCR kalibrasyon -> sayisallastirma -> olcum.

Referans: ayni kaydin ozgun dijital 12 derivasyon sinyalinde ayni olcum motoru (boylece yalnizca
fotograf + sayisallastirma hatasi olculur) ve D0'da ayrica GE 12SL.
  python eval_ecg_e2e.py --n 60
"""

from __future__ import annotations

import argparse
import json
import pickle
import sys
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from eval_measure import reference  # noqa: E402
from make_detector_data import DS, split  # noqa: E402
from try_digitizer import LEADS, truth  # noqa: E402

PATS = {"D0": ("*_05.jpeg", "*_06.jpeg", "*_10.jpeg", "*_07.jpeg"), "D2": ("*_l01.jpg", "*_p01.jpg", "*_l02.jpg", "*_p02.jpg", "*_l00.jpg", "*_p00.jpg")}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--fresh", action="store_true")
    a = ap.parse_args()
    from healthvision.detector import DocumentDetector
    from healthvision.ecg.digitizer import Segment
    from healthvision.ecg.measure import measure
    from healthvision.worker import Worker

    det = DocumentDetector()
    ocr, ecg = Worker("ocr", "healthvision.workers:OcrService"), Worker("ecg", "healthvision.workers:EcgService")
    ref, rng = reference(), np.random.default_rng(1)
    files = [(s, p) for rid in split()["test"] for s in [rid[:2]] for g in PATS[s] for p in (DS / "ecgdb" / s / rid).glob(g)]
    by = {s: [f for f in files if f[0] == s] for s in PATS}
    pick = [f for s in PATS for f in [by[s][i] for i in rng.permutation(len(by[s]))[: a.n // 2]]]
    rows = []
    for s, p in pick:
        data, t0 = p.read_bytes(), time.perf_counter()
        img = cv2.imread(str(p))
        d = [x for x in det(img) if x.conf >= 0.5]
        box = d[0].box if d else None
        cache = DS / "e2e_cache" / (p.stem + ".pkl")  # kendi urettigimiz ara sonuc: olcum kodu degisince yeniden sayisallastirma gerekmez
        if cache.exists() and not a.fresh:
            lines, g, t_ocr = pickle.loads(cache.read_bytes())
            t1 = time.perf_counter()
        else:
            lines = ocr.call("lines", data, box, timeout=240)
            t1 = time.perf_counter()
            t_ocr = t1 - t0
            g = ecg.call("digitize", p.stem, data, box, timeout=240)
            g.pop("aligned")
            cache.parent.mkdir(exist_ok=True)
            cache.write_bytes(pickle.dumps((lines, g, t_ocr)))
        e = ecg.call("analyze", g["rows"], g["segments"], {**g["meta"]}, lines, timeout=120)
        sig = truth(p.parent)
        m0 = measure(sig, [Segment(l, i, 0.0, sig.shape[1] / 500, True) for i, l in enumerate(LEADS)])
        m, want = e.get("measures") or {}, 50.0 if s == "D2" else 25.0
        rows.append({"set": s, "file": p.name, "det": d[0].cls if d else None, "status": e["status"], "speed": e["calibration"]["speed"], "speed_ok": e["calibration"]["speed"] == want,
                     "layout": e["layout"], "leads": e["lead_count"], "issues": e["issues"], "rel": e.get("reliability"), "hr": m.get("hr"), "hr0": m0.hr, "pr": m.get("pr_ms"), "pr0": m0.pr_ms,
                     "qrs": m.get("qrs_ms"), "qrs0": m0.qrs_ms, "qt": m.get("qt_ms"), "qt0": m0.qt_ms, "device": e["device"]["values"], "q": m.get("quality"),
                     "gold": ref.get(int(p.parent.name[3:])) if s == "D0" else None, "findings": [f["key"] for f in e.get("findings") or []],
                     "ocr_s": round(t_ocr, 1), "dig_s": round(g["ms"] / 1000, 1)})
        if a.verbose:
            print(json.dumps(rows[-1], ensure_ascii=False), flush=True)
    (DS / "eval_ecg_e2e.json").write_text(json.dumps(rows, indent=1))
    for s in PATS:
        R = [r for r in rows if r["set"] == s]
        ok = [r for r in R if r["status"] == "ok"]
        print(f"\n{s}: {len(R)} fotograf | durum:", {k: sum(r['status'] == k for r in R) for k in {r['status'] for r in R}},
              f"| hiz dogru okundu {np.mean([r['speed_ok'] for r in R]):.2f}, YANLIS okundu {np.mean([r['speed'] is not None and not r['speed_ok'] for r in R]):.2f}",
              f"| OCR {np.median([r['ocr_s'] for r in R]):.1f} sn, sayisallastirma+olcum {np.median([r['dig_s'] for r in R]):.1f} sn")
        for k, tol in (("hr", 5), ("pr", 20), ("qrs", 15), ("qt", 30)):
            for nm, sub in (("hepsi", ok), ("guvenilirlik orta/yuksek", [r for r in ok if r["rel"] != "low"])):
                e = np.array([r[k] - r[k + "0"] for r in sub if r[k] and r[k + "0"]])
                if len(e):
                    print(f"   {k:4s} {nm:26s} n={len(e):3d}  yanlilik {e.mean():6.1f}  medyan|hata| {np.median(np.abs(e)):5.1f}  +-{tol} icinde {np.mean(np.abs(e) <= tol):.2f}")
        dv = [(r["hr"], r["device"]["hr"]) for r in ok if r["hr"] and "hr" in r["device"]]
        if dv:
            print(f"   cihazin bastigi hiz ile uyum (+-5): {np.mean([abs(x - y) <= 5 for x, y in dv]):.2f}  n={len(dv)}")
    ocr.stop()
    ecg.stop()
