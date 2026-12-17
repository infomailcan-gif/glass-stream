"""Sayisallastiriciyi gercek fotograflarda yer gercegi sinyale karsi olc.

  python try_digitizer.py --set D0 --n 12 [--device cpu] [--resample 2000] [--sheet out.jpg]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from healthvision.ecg.digitizer import FS, LEADS, Digital, Digitizer  # noqa: E402


def truth(folder: Path) -> np.ndarray:
    import wfdb

    r = wfdb.rdrecord(str(folder / folder.name))
    names = [n.upper() for n in r.sig_name]
    sig = np.stack([r.p_signal[:, names.index(x.upper())] for x in LEADS if x.upper() in names])
    if r.fs != FS:
        from scipy.signal import resample_poly

        sig = resample_poly(np.nan_to_num(sig), FS, int(r.fs), axis=1)
    return sig


def compare(d: Digital, gt: np.ndarray) -> dict:
    """Her segmentte en iyi kaydirmada korelasyon ve SNR (dikey ofset serbest, olcek serbest DEGIL)."""
    cors, snrs = [], []
    for s in d.segments:
        if s.lead not in LEADS:
            continue
        x = d.lead_signal(s)
        ok = np.isfinite(x)
        if ok.sum() < FS:
            continue
        x = np.where(ok, x, np.nanmedian(x)) - np.nanmedian(x)
        g = np.nan_to_num(gt[LEADS.index(s.lead)])
        best = (-1.0, -99.0)
        lo, hi = max(0, int((s.start - 0.5) * FS)), min(len(g) - len(x), int((s.start + 0.5) * FS))
        for o in range(lo, max(lo + 1, hi + 1), 2):
            y = g[o:o + len(x)]
            if len(y) < len(x):
                break
            y = y - np.median(y)
            c = float(np.corrcoef(x[ok], y[ok])[0, 1]) if y[ok].std() > 1e-6 else 0.0
            if c > best[0]:
                e = (x - y)[ok]
                e = e - e.mean()
                best = (c, 10 * np.log10((y[ok] ** 2).sum() / ((e**2).sum() + 1e-9)))
        cors.append(best[0])
        snrs.append(best[1])
    return {"corr": float(np.median(cors)) if cors else None, "snr": float(np.median(snrs)) if snrs else None, "segments": len(cors)}


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="D0")
    ap.add_argument("--n", type=int, default=12)
    ap.add_argument("--device")
    ap.add_argument("--resample", type=int)
    ap.add_argument("--sheet")
    ap.add_argument("--out")
    a = ap.parse_args()
    dz = Digitizer(a.device, a.resample)
    imgs = [p for d in sorted((HERE / "datasets" / "ecgdb" / a.set).iterdir()) for p in sorted(d.glob("*.jp*g"))]
    imgs = imgs[:: max(1, len(imgs) // a.n)][: a.n]
    rows, tiles = [], []
    for p in imgs:
        im = cv2.imread(str(p))
        t = time.time()
        try:
            d = dz.run(im)
            r = {"file": p.name, "wh": f"{im.shape[1]}x{im.shape[0]}", "layout": d.layout, "cost": round(d.layout_cost, 2), "sec": round(d.seconds, 2),
                 "rows": int(d.rows.shape[0]), "cov": d.coverage, "issues": d.issues, "dev": d.device, "t": round(time.time() - t, 1), **compare(d, truth(p.parent))}
        except Exception as e:
            r = {"file": p.name, "error": repr(e)[:200]}
        rows.append(r)
        print(json.dumps(r, ensure_ascii=False), flush=True)
        if a.sheet:
            k = 420 / max(im.shape[:2])
            s = cv2.resize(im, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
            c = np.zeros((450, 430, 3), np.uint8)
            c[: s.shape[0], : s.shape[1]] = s
            cv2.putText(c, f"{p.stem[-12:]} r={r.get('corr') and round(r['corr'], 2)}", (5, 440), 0, 0.55, (0, 255, 255), 1)
            tiles.append(c)
    if a.sheet:
        while len(tiles) % 4:
            tiles.append(np.zeros_like(tiles[0]))
        cv2.imwrite(a.sheet, np.vstack([np.hstack(tiles[i:i + 4]) for i in range(0, len(tiles), 4)]))
    if a.out:
        Path(a.out).write_text(json.dumps(rows, indent=1))
    ok = [r["corr"] for r in rows if r.get("corr") is not None]
    print("medyan korelasyon:", np.median(ok) if ok else None, "basarili:", len(ok), "/", len(rows))
