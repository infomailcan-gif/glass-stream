"""Gozluk cozunurlugunde EKG okuma dogrulugu (yer gercegi bilinen fotograflar kucultulup bulaniklastirilir).

  python eval_lowres.py --n 24                       # sunucudaki yolun aynisi (buyutme + varsayilan hiz + sinirli kip)
  python eval_lowres.py --variants native up2300s    # buyutmenin etkisi (kip uygulanmadan)
Benzetim: EKG bolgesi `width` piksele indirilir, yumusak odak (Gauss), gurultu ve JPEG eklenir.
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
from make_detector_data import DS  # noqa: E402
from try_digitizer import LEADS, truth  # noqa: E402

from healthvision.detector import DocumentDetector  # noqa: E402
from healthvision.ecg.digitizer import Digitizer, Segment  # noqa: E402
from healthvision.ecg.measure import measure  # noqa: E402
from healthvision.ecg.pipeline import analyze  # noqa: E402
from healthvision.imaging import crop  # noqa: E402
from healthvision.workers import upscale_small  # noqa: E402


def simulate(roi: np.ndarray, width: int, sigma: float, rng) -> np.ndarray:
    k = width / roi.shape[1]
    s = cv2.resize(roi, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else roi
    s = cv2.GaussianBlur(s, (0, 0), sigma)
    s = np.clip(s + rng.normal(0, 2, s.shape), 0, 255).astype(np.uint8)
    return cv2.imdecode(cv2.imencode(".jpg", s, [cv2.IMWRITE_JPEG_QUALITY, 60])[1], cv2.IMREAD_COLOR)


V = {"native": (0, 0.0), "up2300": (2300, 0.0), "up2300s": (2300, 0.5), "up1800s": (1800, 0.5), "up2800s": (2800, 0.5)}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=24)
    ap.add_argument("--widths", type=int, nargs="+", default=[650, 950, 1300, 1700, 2200])
    ap.add_argument("--variants", nargs="+", default=["prod"])
    ap.add_argument("--target", type=int, default=2300, help="prod yolunda buyutme hedefi (piksel)")
    a = ap.parse_args()
    det, dz, rng = DocumentDetector(), Digitizer(), np.random.default_rng(5)
    ids = sorted(d.name for d in (DS / "ecgdb" / "D0").iterdir() if d.is_dir())
    files = []
    for i, rid in enumerate(ids):
        pats = ["*_07.jpeg"] if i % 3 else ["*_05.jpeg", "*_06.jpeg", "*_10.jpeg"]  # 2/3 ekran, 1/3 kagit fotografi
        fs = [p for g in pats for p in sorted((DS / "ecgdb" / "D0" / rid).glob(g))]
        if fs:
            files.append(fs[0])
    files = files[: a.n]
    rows = []
    for p in files:
        img = cv2.imread(str(p))
        d0 = [x for x in det(img) if x.cls == "ecg"]
        roi = crop(img, d0[0].box, pad=0.03) if d0 else img
        sig = truth(p.parent)
        t = measure(sig, [Segment(l, i, 0.0, sig.shape[1] / 500, True) for i, l in enumerate(LEADS)])
        for w in a.widths:
            low = simulate(roi, w, 1.2 if w > 800 else 0.8, rng)
            for v in a.variants:
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        if v == "prod":  # sunucunun yaptiginin aynisi
                            big, up = upscale_small(low, a.target)
                            d = dz.run(big)
                            e = analyze(d, [], None, None, assume=True, native_px_mm=(d.px_per_mm[0] / up) if d.px_per_mm[0] else 0)
                        else:
                            d = dz.run(upscale_small(low, V[v][0], sharpen=V[v][1])[0] if V[v][0] else low)
                            e = analyze(d, [], None, {"speed": 25, "gain": 10})
                except Exception as ex:
                    rows.append({"file": p.name, "w": w, "v": v, "status": "error", "err": repr(ex)[:80]})
                    continue
                m = e.get("measures") or {}
                rows.append({"file": p.name, "screen": "_07" in p.name, "w": w, "v": v, "status": e["status"], "limited": bool(e.get("limited")),
                             "px_mm": round(d.px_per_mm[0], 2), "layout": d.layout != "Unknown layout" and bool(d.segments),
                             "hr": m.get("hr"), "pr": m.get("pr_ms"), "qrs": m.get("qrs_ms"), "qt": m.get("qt_ms"), "q": m.get("quality"),
                             "t_hr": t.hr, "t_pr": t.pr_ms, "t_qrs": t.qrs_ms, "t_qt": t.qt_ms, "ms": d.ms, "issues": e["issues"]})
        print(p.name, flush=True)
    (DS / "eval_lowres.json").write_text(json.dumps(rows, indent=1))
    print(f"\n{'genislik':>8} {'yontem':8} {'sonuc':>6} {'sinirli':>7} {'yerlesim':>8} | {'hiz+-5':>8} {'hiz>10 hata':>11} | {'PR+-20':>8} {'QRS+-15':>8} {'QT+-30':>8} | {'ms':>5}")
    for w in a.widths:
        for v in a.variants:
            R = [r for r in rows if r["w"] == w and r["v"] == v]
            ok = [r for r in R if r["status"] == "ok" and r.get("hr")]

            def within(key, tol):
                x = [abs(r[key] - r["t_" + key]) <= tol for r in ok if r.get(key) and r.get("t_" + key)]
                return f"{np.mean(x):.2f}/{len(x)}" if x else "-"

            bad = np.mean([abs(r["hr"] - r["t_hr"]) > 10 for r in ok]) if ok else 0
            print(f"{w:8d} {v:8} {len(ok) / max(1, len(R)):6.2f} {np.mean([r.get('limited', False) for r in R]):7.2f} {np.mean([r.get('layout', False) for r in R]):8.2f} | "
                  f"{within('hr', 5):>8} {bad:11.2f} | {within('pr', 20):>8} {within('qrs', 15):>8} {within('qt', 30):>8} | {int(np.median([r['ms'] for r in R if 'ms' in r])):5d}")
