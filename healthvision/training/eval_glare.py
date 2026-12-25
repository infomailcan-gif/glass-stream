"""Olcum: (1) daha kucuk EKG (uzaktan) okunuyor mu, (2) parlamis (asiri pozlanmis) ekran goruntusunde
algilama ve sayisallastirma ne kadar dusuyor, on isleme bunu geri getiriyor mu.

  python eval_glare.py datasets/eval_glare.json [--n 18] [--part dist|glare|det|all]

Sonuclar: docs/TEST_RAPORU.md bolum 4c. "duzle" = workers.flatten_glare'in kosulsuz hali.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
import time
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
sys.path.insert(0, str(ROOT / "training"))
from make_detector_data import DS  # noqa: E402
from try_digitizer import LEADS, truth  # noqa: E402

from healthvision.detector import DocumentDetector  # noqa: E402
from healthvision.ecg.digitizer import Digitizer, Segment  # noqa: E402
from healthvision.ecg.measure import measure  # noqa: E402
from healthvision.ecg.pipeline import analyze  # noqa: E402
from healthvision.imaging import crop  # noqa: E402
from healthvision.workers import upscale_small  # noqa: E402
from eval_lowres import simulate  # noqa: E402


def washout(img: np.ndarray, gain: float, flare: float = 0.06, tint=(1.25, 1.1, 0.8), q: int = 60) -> np.ndarray:
    """Asiri pozlama benzetimi: dogrusal isikta kazanc + perdeleme isigi + tasma (bloom) + mavi-yesil kayma + JPEG.
    tint: B, G, R kanal kazanclari (sicak ortam isiginda beyaz dengesi: ekran mavi-yesile kayar)."""
    lin = (img.astype(np.float32) / 255.0) ** 2.2
    lin = lin * gain * np.array(tint, np.float32)[None, None]
    bloom = cv2.GaussianBlur(np.clip(lin, 0, 4), (0, 0), 2.0)
    lin = 0.8 * lin + 0.2 * bloom + flare
    out = (np.clip(lin, 0, 1) ** (1 / 2.2) * 255).astype(np.uint8)
    return cv2.imdecode(cv2.imencode(".jpg", out, [cv2.IMWRITE_JPEG_QUALITY, q])[1], cv2.IMREAD_COLOR)


# ---------------------------------------------------------------- aday on islemeler
def norm_stretch(img: np.ndarray) -> np.ndarray:
    """Kanal basina yuzdelik germe + gamma (renk korunur)."""
    out = np.empty_like(img)
    for c in range(3):
        lo, hi = np.percentile(img[..., c], (0.5, 99.5))
        x = np.clip((img[..., c].astype(np.float32) - lo) / max(8.0, hi - lo), 0, 1)
        out[..., c] = (x ** 1.6 * 255).astype(np.uint8)
    return out


def norm_flat(img: np.ndarray) -> np.ndarray:
    """Arka plani duzle: en az doymus kanal / buyuk olcekli arka plan, sonra germe. Gri (3 kanal)."""
    sat = [(img[..., c] >= 250).mean() for c in range(3)]
    g = img[..., int(np.argmin(sat))].astype(np.float32) + 1
    k = max(15, (min(img.shape[:2]) // 12) | 1)
    bg = cv2.GaussianBlur(cv2.morphologyEx(g, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8)), (0, 0), k / 2) + 1
    r = np.clip(g / bg, 0, 1.2)
    lo, hi = np.percentile(r, (0.5, 99.0))
    x = np.clip((r - lo) / max(0.05, hi - lo), 0, 1)
    u = (x * 255).astype(np.uint8)
    return cv2.cvtColor(u, cv2.COLOR_GRAY2BGR)


def norm_min(img: np.ndarray) -> np.ndarray:
    """Her kanali en az doymus kanalla degistirmeden once kanal basina germe + CLAHE (L)."""
    x = norm_stretch(img)
    lab = cv2.cvtColor(x, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.createCLAHE(2.0, (8, 8)).apply(lab[..., 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


NORMS = {"yok": lambda x: x, "germe": norm_stretch, "duzle": norm_flat, "germe+clahe": norm_min}


def run_prod(dz, low, target=1900):
    with contextlib.redirect_stdout(io.StringIO()):
        big, up = upscale_small(low, target)
        d = dz.run(big)
        e = analyze(d, [], None, None, assume=True, native_px_mm=(d.px_per_mm[0] / up) if d.px_per_mm[0] else 0)
    return d, e


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--n", type=int, default=18)
    ap.add_argument("--part", default="all")
    a = ap.parse_args()
    det, rng = DocumentDetector(), np.random.default_rng(5)
    ids = sorted(d.name for d in (DS / "ecgdb" / "D0").iterdir() if d.is_dir())
    files = []
    for i, rid in enumerate(ids):
        pats = ["*_07.jpeg"] if i % 3 else ["*_05.jpeg", "*_06.jpeg", "*_10.jpeg"]
        fs = [p for g in pats for p in sorted((DS / "ecgdb" / "D0" / rid).glob(g))]
        if fs:
            files.append(fs[0])
    files = files[: a.n]
    res: dict = {"dist": [], "glare": [], "det": []}
    out = Path(a.out)

    # ---------------- algilayici: parlamis tam karede EKG bulunuyor mu
    if a.part in ("all", "det"):
        for p in files:
            img = cv2.imread(str(p))
            # gozluk karesi gibi: 720 genislige indir
            k = 720 / img.shape[1]
            small = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
            for gain in (1.0, 2.0, 3.5, 6.0):
                fr = washout(small, gain) if gain > 1 else small
                row = {"file": p.name, "gain": gain, "sat": float((fr.max(2) >= 250).mean())}
                for nm, fn in NORMS.items():
                    if nm == "duzle":
                        continue
                    d = [x for x in det.scan(fn(fr)) if x.cls == "ecg"]
                    row[nm] = round(d[0].conf, 3) if d else 0.0
                res["det"].append(row)
        out.write_text(json.dumps(res, indent=1))
        print("\n== ALGILAYICI (EKG guveni >= 0,55 orani) ==")
        for gain in (1.0, 2.0, 3.5, 6.0):
            R = [r for r in res["det"] if r["gain"] == gain]
            print(f"kazanc {gain:>4}: doygun {np.mean([r['sat'] for r in R]):.2f} | " + " | ".join(f"{nm}: {np.mean([r[nm] >= 0.55 for r in R]):.2f} (ort {np.mean([r[nm] for r in R]):.2f})" for nm in NORMS if nm != "duzle"), flush=True)

    dz = Digitizer() if a.part in ("all", "dist", "glare") else None

    def record(p, low, tag, extra):
        sig = truth(p.parent)
        t = measure(sig, [Segment(l, i, 0.0, sig.shape[1] / 500, True) for i, l in enumerate(LEADS)])
        try:
            d, e = run_prod(dz, low)
        except Exception as ex:
            return {"file": p.name, **extra, "status": "error", "err": repr(ex)[:80]}
        m = e.get("measures") or {}
        return {"file": p.name, **extra, "status": e["status"], "limited": bool(e.get("limited")), "hr": m.get("hr"), "t_hr": t.hr, "cov": d.coverage, "ms": d.ms,
                "issues": e["issues"], "beats": m.get("beats"), "rr_cv": m.get("rr_cv")}

    def table(rows, key, vals, sub=None):
        for v in vals:
            for s in (sub or [None]):
                R = [r for r in rows if r[key] == v and (s is None or r["norm"] == s)]
                ok = [r for r in R if r["status"] == "ok" and r.get("hr")]
                good = sum(abs(r["hr"] - r["t_hr"]) <= 5 for r in ok)
                bad = sum(abs(r["hr"] - r["t_hr"]) > 10 for r in ok)
                ms = int(np.median([r["ms"] for r in R if "ms" in r])) if R else 0
                print(f"{key} {v:>6} {s or '':12} sonuc {len(ok)}/{len(R)} | hiz+-5: {good}/{len(ok)} | hiz>10 hata: {bad} | {ms} ms", flush=True)

    # ---------------- uzaklik: daha kucuk EKG
    if a.part in ("all", "dist"):
        for p in files:
            img = cv2.imread(str(p))
            d0 = [x for x in det(img) if x.cls == "ecg"]
            roi = crop(img, d0[0].box, pad=0.03) if d0 else img
            for w in (380, 460, 550, 650):
                low = simulate(roi, w, 0.8, rng)
                res["dist"].append(record(p, low, "dist", {"w": w, "px": int(low.shape[0] * low.shape[1])}))
        out.write_text(json.dumps(res, indent=1))
        print("\n== UZAKLIK (EKG genisligi piksel) ==")
        table(res["dist"], "w", (380, 460, 550, 650))
        for w in (380, 460, 550, 650):
            print(f"  w={w}: ortalama kirpinti pikseli {int(np.mean([r['px'] for r in res['dist'] if r['w'] == w]))}")

    # ---------------- parlama: sayisallastirma
    if a.part in ("all", "glare"):
        for p in files:
            img = cv2.imread(str(p))
            d0 = [x for x in det(img) if x.cls == "ecg"]
            roi = crop(img, d0[0].box, pad=0.03) if d0 else img
            base = simulate(roi, 950, 1.2, rng)
            for gain in (1.0, 2.0, 3.5, 6.0):
                fr = washout(base, gain) if gain > 1 else base
                for nm, fn in NORMS.items():
                    if gain == 1.0 and nm in ("duzle",):
                        pass
                    res["glare"].append(record(p, fn(fr), "glare", {"gain": gain, "norm": nm}))
            print(p.name, flush=True)
        out.write_text(json.dumps(res, indent=1))
        print("\n== PARLAMA (950 px EKG, sayisallastirma + olcum) ==")
        table(res["glare"], "gain", (1.0, 2.0, 3.5, 6.0), list(NORMS))
    print("BITTI", time.strftime("%H:%M:%S"))
