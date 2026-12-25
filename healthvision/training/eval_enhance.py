"""Gozluk cozunurlugunde goruntu iyilestirme (keskinlestirme / kontrast) okumayi nasil etkiliyor?

Gercegi bilinen EKG'ler (dar ve GENIS QRS'li) gozluk fotografi boyutuna indirilir; her on isleme secenegi icin
kalp hizi hatasi, QRS'in olculebilme orani, ham QRS yanliligi ve kaba QRS sinifinin (dar / sinirda / genis)
dogrulugu olculur. Cikti: datasets/eval_enhance.json

  python eval_enhance.py --narrow 12 --wide 10 --widths 850 1080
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
from healthvision.ecg.pipeline import recalibrate, robust_rate  # noqa: E402
from healthvision.imaging import crop  # noqa: E402
from healthvision.workers import upscale_small  # noqa: E402


def unsharp(img: np.ndarray, sigma: float, amount: float) -> np.ndarray:
    return cv2.addWeighted(img, 1 + amount, cv2.GaussianBlur(img, (0, 0), sigma), -amount, 0)


def clahe(img: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.createCLAHE(2.0, (8, 8)).apply(lab[..., 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


VARIANTS = {  # ad -> (buyutmeden once, buyuttukten sonra)
    "yok": (None, None),
    "keskin-once": (lambda im: unsharp(im, 1.0, 1.5), None),
    "keskin+kontrast": (None, lambda im: clahe(unsharp(im, 2.0, 1.0))),
}

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--narrow", type=int, default=12)
    ap.add_argument("--wide", type=int, default=10)
    ap.add_argument("--widths", type=int, nargs="+", default=[850, 1080])
    a = ap.parse_args()
    ids = sorted(d.name for d in (DS / "ecgdb" / "D0").iterdir() if d.is_dir())
    picks, nn, nw = [], 0, 0
    for i, rid in enumerate(ids):  # gercek QRS'e gore sec: genis QRS'liler onceki olcumde hic yoktu
        if nn >= a.narrow and nw >= a.wide:
            break
        fs = sorted((DS / "ecgdb" / "D0" / rid).glob("*_07.jpeg")) or sorted((DS / "ecgdb" / "D0" / rid).glob("*_0[56].jpeg"))
        if not fs:
            continue
        try:
            sig = truth(fs[0].parent)
            t = measure(sig, [Segment(l, k, 0.0, sig.shape[1] / 500, True) for k, l in enumerate(LEADS)])
        except Exception:  # noqa: BLE001
            continue
        if not t.qrs_ms or not t.hr:
            continue
        if t.qrs_ms >= 120 and nw < a.wide:
            nw += 1
            picks.append((fs[0], t))
        elif t.qrs_ms < 110 and nn < a.narrow:
            nn += 1
            picks.append((fs[0], t))
    print(f"secilen: dar {nn}, genis {nw} (taranan {i + 1}/{len(ids)})", flush=True)
    det, dz, rng, rows = DocumentDetector(), Digitizer(), np.random.default_rng(5), []
    for p, t in picks:
        img = cv2.imread(str(p))
        d0 = [x for x in det(img) if x.cls == "ecg"]
        roi = crop(img, d0[0].box, pad=0.03) if d0 else img
        for w in a.widths:
            low = simulate(roi, w, 1.2 if w > 800 else 0.8, rng)
            for name, (pre, post) in VARIANTS.items():
                try:
                    with contextlib.redirect_stdout(io.StringIO()):
                        big, up = upscale_small(pre(low) if pre else low, 1900)
                        d = dz.run(post(big) if post else big)
                        r, s = recalibrate(d.rows, d.segments, 25.0, 10.0)
                        m = measure(r, s)
                        hr, cv = robust_rate(m.r_times)
                except Exception as ex:  # noqa: BLE001
                    rows.append({"file": p.name, "w": w, "v": name, "err": repr(ex)[:80]})
                    continue
                rows.append({"file": p.name, "w": w, "v": name, "px_mm": round(d.px_per_mm[0] / up, 2) if d.px_per_mm[0] else 0, "cov": d.coverage, "q": m.quality,
                             "beats": m.beats, "hr": hr, "cv": cv, "qrs": m.qrs_ms, "issues": d.issues, "t_hr": t.hr, "t_qrs": t.qrs_ms})
        print(p.name, "gercek qrs", t.qrs_ms, flush=True)
    (DS / "eval_enhance.json").write_text(json.dumps(rows, indent=1))
    print("yazildi:", DS / "eval_enhance.json")
