"""Vizit nabiz motorunun olcumu: MCD-rPPG videolari -> gozluk benzeri goruntu -> gercek VisitEngine -> referans PPG.

  1) python training/eval_visit.py extract [--part 0/3] [--nn AD.pth ...]   video -> sayisal iz (goruntu KAYDEDILMEZ)
  2) python training/eval_visit.py score                                     esik secimi (deneklerin yarisi) + sinama (diger yarisi)

Gozluk benzeri goruntu: 15 kare/sn (varis zamani oynamali), yeniden kucultme, JPEG kalite 60, ve senaryoya gore yapay kamera hareketi / isik:
  sabit    kamera sabit
  bas      hekimin yavas bas hareketi (0,05-0,4 Hz rastgele kayma)
  yurume   adim ritmi (110/dk dusey + yarisinda yatay salinim)
  los      %45 isik
Yapay hareket gercek yurumenin yerini tutmaz (paralaks ve bulaniklik yok): sonuc IYIMSERDIR.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "server"))
D = ROOT / "training" / "datasets" / "visit" / "mcd"
OUT = ROOT / "training" / "datasets" / "visit" / "traces"
SCEN = ("sabit", "bas", "yurume", "los")
SECONDS = 36.0


def reference(name: str) -> tuple[np.ndarray, np.ndarray]:
    """Kare zamanlari (sn) ve karelere eslenmis temas PPG'si."""
    ts = []
    for line in (D / "meta" / f"{name}.txt").read_text().splitlines():
        if line.strip():
            ts.append(datetime.fromisoformat(line.split(maxsplit=1)[1].strip()).timestamp())
    ppg = np.array([float(x.split()[0]) for x in (D / "ppg_sync" / f"{name}.txt").read_text().splitlines() if x.strip()])
    n = min(len(ts), len(ppg))
    t = np.array(ts[:n])
    return t - t[0], ppg[:n]


def ref_bpm(t: np.ndarray, ppg: np.ndarray, a: float, b: float) -> tuple[float, float]:
    """[a, b] araliginda PPG'nin nabzi ve tepe payi (referans bozuksa pay dusuktur, o an sayilmaz)."""
    from healthvision.visit import signal as sig

    m = (t >= a) & (t <= b)
    x = sig.resample(t[m], ppg[m], 30.0)[:, 0]
    f, p = sig.spectrum(sig.bandpass(x, 30.0, 0.7, 3.5), 30.0, 42, 210)
    return sig.peaks_of(f, p, 1)[0]


def camera(scen: str, t: float, rng_phase: np.ndarray, w: int) -> np.ndarray:
    dx = dy = r = 0.0
    if scen == "bas":
        for i, (f, a) in enumerate(((0.07, 0.030), (0.17, 0.018), (0.38, 0.006))):
            dx += a * np.sin(2 * np.pi * f * t + rng_phase[i])
            dy += 0.6 * a * np.sin(2 * np.pi * f * 1.13 * t + rng_phase[i + 3])
    if scen == "yurume":
        f = 110 / 60
        dy = 0.012 * np.sin(2 * np.pi * f * t + rng_phase[0]) + 0.004 * np.sin(4 * np.pi * f * t)
        dx = 0.010 * np.sin(np.pi * f * t + rng_phase[1])
        r = 0.010 * np.sin(np.pi * f * t + rng_phase[2])
    c, s = np.cos(r), np.sin(r)
    return np.array([[c, -s, dx * w], [s, c, dy * w]], np.float32)


def extract(names: list[str], nn: list[str], scens: list[str]) -> None:
    from healthvision.visit.engine import VisitEngine

    svc = {}
    if nn:
        from healthvision.visit.neural import NeuralService

        for w in nn:
            svc[w] = NeuralService({"rhythmformer_weights": w, "bigsmall": False, "cliffphys": False})
    e = VisitEngine({"pose_model": False, "person_every": 6})  # hiz icin; nabiz yolunu etkilemez
    e.warm()
    OUT.mkdir(parents=True, exist_ok=True)
    for name in names:
        t0 = time.time()
        ts, ppg = reference(name)
        rng = np.random.default_rng(int(name.split("_")[0]))
        phase = rng.uniform(0, 6.28, 6)

        def stream():
            cap, nxt = cv2.VideoCapture(str(D / "video" / f"{name}.avi")), 0.0
            for x in ts[ts < SECONDS]:
                if not cap.grab():
                    break
                if x >= nxt:
                    nxt = x + 1 / 15 - 0.012
                    yield x, cap.retrieve()[1]
        for sc in scens:
            e.reset()
            rows, est, nnout, last_nn = [], [], [], 0.0
            for t, f in stream():
                h, w = f.shape[:2]
                g = f if sc in ("sabit", "los") else cv2.warpAffine(f, camera(sc, t, phase, w), (w, h), borderMode=cv2.BORDER_REFLECT)
                if sc == "los":
                    g = cv2.convertScaleAbs(g, alpha=0.45)
                k = 640 / max(h, w)
                g = cv2.resize(g, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else g
                r = e.step([(t, cv2.imencode(".jpg", g, [cv2.IMWRITE_JPEG_QUALITY, 60])[1].tobytes())])
                p = e.pat.get(e.focus)
                if p is None:
                    continue
                if p.rgb and p.rgb[-1][0] == t:
                    rows.append((t, p.id, p.face_px, *p.rgb[-1][1].ravel(), p.shift[-1][1] if p.shift else 0.0))
                if svc and t - last_nn >= 5 and (job := e.neural_job()) and "face" in job:
                    last_nn = t
                    for wn, s in svc.items():
                        o = s.run(p.id, face=job["face"])["res"].get("rhythmformer")
                        if o:
                            nnout.append((t, nn.index(wn), *o))
            np.savez_compressed(OUT / f"{name}__{sc}.npz", rows=np.array(rows), motion=np.array(e.motion.hist), nn=np.array(nnout), t=ts, ppg=ppg,
                                weights=np.array(nn))
        print(name, round(time.time() - t0, 1), "sn", flush=True)


# ------------------------------------------------------------------ puanlama
def load() -> list[dict]:
    from healthvision.visit.motion import GlobalMotion

    out = []
    for p in sorted(OUT.glob("*.npz")):
        z = np.load(p)
        name, sc = p.stem.split("__")
        m = GlobalMotion()
        m.hist.extend(tuple(x) for x in z["motion"])
        out.append({"name": name, "sc": sc, "patient": name.split("_")[0], "rows": z["rows"], "m": m, "nn": z["nn"], "t": z["t"], "ppg": z["ppg"], "weights": list(z["weights"])})
    return out


def points(d: dict, wi: int | None, step: float = 2.0) -> list[dict]:
    """Her `step` saniyede motorun gorecegi girdi + referans (bir kez hesaplanir, kurallar sonra denenir)."""
    out, r = [], d["rows"]
    if len(r) < 20:
        return out
    for now in np.arange(3.5, min(SECONDS, r[-1, 0]), step):
        a = r[(r[:, 0] >= now - 14) & (r[:, 0] <= now)]
        if len(a) < 10 or now - a[-1, 0] > 1.0:
            out.append({"now": now, "ref": None})
            continue
        a = a[a[:, 1] == a[-1, 1]]
        lo = max(a[0, 0], now - 14)
        ref, share = ref_bpm(d["t"], d["ppg"], min(lo, now - 5), now)
        shift = a[a[:, 0] >= now - 6][:, 12]
        n = d["nn"][(d["nn"][:, 1] == wi) & (d["nn"][:, 0] <= now) & (d["nn"][:, 0] > now - 6)] if wi is not None and len(d["nn"]) else []
        out.append({"now": now, "ref": ref if share > 0.5 else None, "t": a[:, 0], "rgb": a[:, 3:12].reshape(-1, 3, 3), "cad": d["m"].cadence(now - 14, now),
                    "mot": max(d["m"].level(now - 6, now), 0.12 * float(np.median(shift))), "nn": {"rhythmformer": tuple(n[-1][2:4])} if len(n) else {}})
    return out


def run(pts: list[dict], rules, nn: bool, first_s: float | None = None) -> list[tuple]:
    from healthvision.visit import signal as sig

    out = []
    for p in pts:
        if p["ref"] is None:
            continue
        t, x = p["t"], p["rgb"]
        if first_s:
            k = t >= p["now"] - first_s
            t, x = t[k], x[k]
        if len(t) < 10:
            continue
        e = sig.heart_rate(t, x, p["cad"], p["mot"], p["nn"] if nn else None, rules)
        out.append((e.level, e.value, p["ref"], e.reason, e.quality, e.confidence, e.methods))
    return out


def stats(res: list[tuple], level: str) -> dict:
    v = [(a[1] - a[2]) for a in res if a[0] == level]
    if not v:
        return {"oran": 0.0, "n": 0}
    v = np.array(v)
    return {"oran": round(len(v) / max(1, len(res)), 3), "n": len(v), "MAE": round(float(np.abs(v).mean()), 2), "RMSE": round(float(np.sqrt((v ** 2).mean())), 2),
            "<=5": round(float((np.abs(v) <= 5).mean()), 3), ">10": round(float((np.abs(v) > 10).mean()), 3)}


def score(weight: int | None) -> None:
    from concurrent.futures import ProcessPoolExecutor
    from dataclasses import asdict

    ds = load()
    pat = sorted({d["patient"] for d in ds})
    tune = set(pat[::2])
    weights = max((d["weights"] for d in ds), key=len)
    print("denek", len(pat), "ayar", sorted(tune), "| senaryo-video", len(ds), "| agirliklar", weights)
    wis = range(len(weights)) if weight is None else [weight]
    print("\n== RhythmFormer agirliklari (tek basina, tum anlar) ==")
    for wi in wis:
        for sc in SCEN:
            er = []
            for d in ds:
                if d["sc"] == sc and len(d["nn"]):
                    for t, w, b, q in d["nn"][d["nn"][:, 1] == wi]:
                        ref, sh = ref_bpm(d["t"], d["ppg"], max(0, t - 8), t)
                        if sh > 0.5:
                            er.append(abs(b - ref))
            if er:
                print(f"  {weights[wi]:34s} {sc:7s} n={len(er):4d} MAE={np.mean(er):6.2f} ortanca={np.median(er):5.2f} <=5: {np.mean(np.array(er) <= 5):.2f}")
    wi = weight if weight is not None else (0 if weights else None)
    with ProcessPoolExecutor(6) as ex:
        P = list(ex.map(points, ds, [wi] * len(ds)))
        from healthvision.visit.signal import HrRules

        T = [p for d, x in zip(ds, P) if d["patient"] in tune for p in x]
        S = [(d, x) for d, x in zip(ds, P) if d["patient"] not in tune]
        base = HrRules()
        grid = [HrRules(valid_snr=a, agree_bpm=b, valid_s=c, fast_snr=f) for a in (0.30, 0.36, 0.42, 0.48, 0.54) for b in (4.0, 6.0) for c in (6.0, 8.0) for f in (0.34, 0.42, 0.50)]
        for use in (False, True):
            R = list(ex.map(run, [T] * len(grid), grid, [use] * len(grid)))
            rows = [(stats(r, "valid"), stats(r, "preliminary"), g) for r, g in zip(R, grid)]
            ok = [x for x in rows if x[0]["n"] >= 20 and x[0][">10"] <= 0.05]
            ok.sort(key=lambda x: -x[0]["oran"])
            print(f"\n== AYAR ({'RhythmFormer ile' if use else 'yalniz sinyal'}) - en iyi 6 (kosul: >10/dk hata orani <= %5) ==")
            for v, pr, g in (ok or sorted(rows, key=lambda x: x[0].get(">10", 1)))[:6]:
                print("  gecerli", v, "| on", pr, {k: a for k, a in asdict(g).items() if a != getattr(base, k)})
        for use, only_nn in ((False, False), (False, True), (True, True)):
            print(f"\n== SINAMA, su anki varsayilan kurallar ({'RhythmFormer ile' if use else 'yalniz sinyal'}{', RF calisan videolar' if only_nn else ''}) ==")
            everything = []
            for sc in (*SCEN, "HEPSI"):
                r = [x for d, p in S if d["sc"] == sc and (len(d["nn"]) or not only_nn) for x in run(p, base, use)] if sc != "HEPSI" else everything
                everything += r if sc != "HEPSI" else []
                why = {}
                for x in r:
                    why[x[3] or "gecerli"] = why.get(x[3] or "gecerli", 0) + 1
                print(f"  {sc:7s} gecerli {stats(r, 'valid')} | on {stats(r, 'preliminary')} | {json.dumps(why)}")
        print("\n== FAST SCAN: yalnizca son N sn goruntu, on tahmin (sinama) ==")
        for sec in (3.2, 4.0, 5.0):
            r = [x for d, p in S if d["sc"] in ("sabit", "bas") for x in run(p, base, False, sec)]
            print(f"  {sec} sn {stats(r, 'preliminary')}")


if __name__ == "__main__":
    a = argparse.ArgumentParser()
    a.add_argument("what", choices=["extract", "score"])
    a.add_argument("--part", default="0/1")
    a.add_argument("--nn", nargs="*", default=[])
    a.add_argument("--scen", nargs="*", default=list(SCEN))
    a.add_argument("--weight", type=int)
    a.add_argument("--cam", default="", help="yalnizca adinda bu gecen videolar")
    o = a.parse_args()
    if o.what == "extract":
        names = sorted(p.stem for p in (D / "video").glob("*.avi") if o.cam in p.stem)
        i, n = map(int, o.part.split("/"))
        extract(names[i::n], o.nn, o.scen)
    else:
        score(o.weight)
