"""Gozluk cozunurlugunde (sinirli kip) QRS / PR / QT ham olcumu ne kadar sapiyor?

Sunucu 6 piksel/mm altinda araliklari hic vermiyor. Burada ayni yolun ham olcumu yer gercegiyle
karsilastirilir: sapma tutarli bir yanlilik mi (duzeltilebilir), yoksa dagilim mi (verilemez)?

  python eval_qrs_lowres.py [--n 18] [--widths 850 1000 1080]
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from eval_lowres import simulate  # noqa: E402
from make_detector_data import DS  # noqa: E402
from try_digitizer import LEADS, truth  # noqa: E402

from healthvision.detector import DocumentDetector  # noqa: E402
from healthvision.ecg.digitizer import Digitizer, Segment  # noqa: E402
from healthvision.ecg.measure import measure  # noqa: E402
from healthvision.ecg.pipeline import recalibrate  # noqa: E402
from healthvision.imaging import crop  # noqa: E402
from healthvision.workers import upscale_small  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=18)
    ap.add_argument("--widths", type=int, nargs="+", default=[850, 1000, 1080])
    a = ap.parse_args()
    det, dz, rng = DocumentDetector(), Digitizer(), np.random.default_rng(5)
    ids = sorted(d.name for d in (DS / "ecgdb" / "D0").iterdir() if d.is_dir())
    files = []
    for i, rid in enumerate(ids):
        pats = ["*_07.jpeg"] if i % 3 else ["*_05.jpeg", "*_06.jpeg", "*_10.jpeg"]
        fs = [p for g in pats for p in sorted((DS / "ecgdb" / "D0" / rid).glob(g))]
        if fs:
            files.append(fs[0])
    rows = []
    for p in files[: a.n]:
        img = cv2.imread(str(p))
        d0 = [x for x in det(img) if x.cls == "ecg"]
        roi = crop(img, d0[0].box, pad=0.03) if d0 else img
        sig = truth(p.parent)
        t = measure(sig, [Segment(l, i, 0.0, sig.shape[1] / 500, True) for i, l in enumerate(LEADS)])
        for w in a.widths:
            low = simulate(roi, w, 1.2 if w > 800 else 0.8, rng)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    big, up = upscale_small(low, 1900)
                    d = dz.run(big)
                    r, s = recalibrate(d.rows, d.segments, 25.0, 10.0)
                    m = measure(r, s)
            except Exception as ex:
                rows.append({"file": p.name, "w": w, "err": repr(ex)[:80]})
                continue
            rows.append({"file": p.name, "w": w, "px_mm": round(d.px_per_mm[0] / up, 2) if d.px_per_mm[0] else 0, "cov": d.coverage, "q": m.quality, "beats": m.beats,
                         "hr": m.hr, "qrs": m.qrs_ms, "pr": m.pr_ms, "qt": m.qt_ms, "t_hr": t.hr, "t_qrs": t.qrs_ms, "t_pr": t.pr_ms, "t_qt": t.qt_ms})
        print(p.name, flush=True)
    (DS / "eval_qrs_lowres.json").write_text(json.dumps(rows, indent=1))
    for w in a.widths:
        R = [r for r in rows if r["w"] == w and "err" not in r]
        print(f"\n== genislik {w} px ({np.median([r['px_mm'] for r in R if r['px_mm']]):.1f} piksel/mm), {len(R)} foto ==")
        for k in ("qrs", "pr", "qt"):
            e = np.array([r[k] - r["t_" + k] for r in R if r.get(k) and r.get("t_" + k)], float)
            if not len(e):
                print(f"{k.upper():4} olculemedi")
                continue
            med = float(np.median(e))
            print(f"{k.upper():4} olculdu {len(e)}/{len(R)} | sapma medyan {med:+.0f} ms, ceyrekler {np.percentile(e, 25):+.0f}/{np.percentile(e, 75):+.0f}, uclar {e.min():+.0f}/{e.max():+.0f}"
                  f" | yanlilik duzeltilince +-15: {np.mean(np.abs(e - med) <= 15):.2f}, +-25: {np.mean(np.abs(e - med) <= 25):.2f}")
        q = [(r["qrs"], r["t_qrs"]) for r in R if r.get("qrs") and r.get("t_qrs")]
        if q:
            print("QRS (olculen -> gercek):", " ".join(f"{int(a_)}>{int(b_)}" for a_, b_ in sorted(q, key=lambda x: x[1])))
    print("BITTI")
