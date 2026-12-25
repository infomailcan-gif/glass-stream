"""12 MP fotograftan kesilen (yakinlastirilan) EKG'de ayrintili okuma ne kadar dogru?

Sunucu 6 piksel/mm altinda yalnizca kalp hizi + ritim duzeni veriyor. Hekimin durdugu yerden 12 MP fotograf
4,3-6 piksel/mm veriyor (gercek oturum 2026-12-25): esik indirilebilir mi? Burada o araliktaki goruntude
uretim yolunun TAM okumasi (araliklar, aks, siniflandirma modeli, kural bulgulari) gercek sinyalin ayni
olcumuyle karsilastirilir. Esik bu olcum icin kapatilir; uretim kodu degismez.

  python eval_zoom.py [--n 24] [--widths 1200 1350 1500 1660]
"""
from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from collections import Counter
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from eval_lowres import simulate  # noqa: E402
from make_detector_data import DS  # noqa: E402
from try_digitizer import LEADS, truth  # noqa: E402

import healthvision.ecg.pipeline as P  # noqa: E402
from healthvision.detector import DocumentDetector  # noqa: E402
from healthvision.ecg.digitizer import Segment  # noqa: E402
from healthvision.ecg.measure import measure  # noqa: E402
from healthvision.imaging import crop, encode_jpeg  # noqa: E402
from healthvision.workers import EcgService  # noqa: E402

KEYS = ("hr", "pr_ms", "qrs_ms", "qt_ms", "qtc_bazett", "axis_deg", "rr_cv", "beats", "quality", "p_present")
TOL = {"hr": 5, "pr_ms": 20, "qrs_ms": 20, "qt_ms": 30, "qtc_bazett": 30, "axis_deg": 20}


def kind(text: str) -> str:
    t = text.lower()
    return "AF" if "fibrilasyon" in t else "AFL" if "flutter" in t else "sinus" if "sinüs" in t else "belirsiz"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=24)
    ap.add_argument("--widths", type=int, nargs="+", default=[1200, 1350, 1500, 1660])
    a = ap.parse_args()
    det, svc, rng = DocumentDetector(), EcgService(), np.random.default_rng(5)
    P.LOWRES_PX_MM = 0.0  # yalnizca bu olcumde: esigin altinda tam okuma ne veriyor?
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
        segs = [Segment(l, i, 0.0, sig.shape[1] / 500, True) for i, l in enumerate(LEADS)]
        t = measure(sig, segs)
        mt = svc.clf.run(sig, segs)
        ref = {"m": {k: getattr(t, k) for k in KEYS}, "model": sorted(f["key"] for f in mt["findings"]), "evaluated": mt["evaluated"],
               "rules": sorted(f["key"] for f in P.rule_findings(t, 120)), "rhythm": kind(P.describe_rhythm(t, mt))}
        for w in a.widths:
            low = simulate(roi, w, 1.2, rng)
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    dig = svc.digitize("eval", encode_jpeg(low, 95), None)
                    out = svc.analyze(dig["rows"], dig["segments"], {**dig["meta"], "ms": dig["ms"], "device": dig["device"]}, [], {"speed": 25.0, "gain": 10.0})
            except Exception as ex:
                rows.append({"file": p.name, "w": w, "err": repr(ex)[:120]})
                continue
            m = out.get("measures") or {}
            fs_ = out.get("findings") or []
            rows.append({"file": p.name, "w": w, "status": out["status"], "px_mm": dig["meta"]["native_px_per_mm"], "cov": dig["meta"]["coverage"],
                         "issues": out.get("issues"), "m": {k: m.get(k) for k in KEYS}, "model": sorted(f["key"] for f in fs_ if f.get("source") != "measurement"),
                         "evaluated": out.get("evaluated"), "rules": sorted(f["key"] for f in fs_ if f.get("source") == "measurement"),
                         "rhythm": kind(out.get("rhythm") or ""), "reliability": out.get("reliability"), "ref": ref, "ms": dig["ms"]})
        print(p.name, flush=True)
    (DS / "eval_zoom.json").write_text(json.dumps(rows, indent=1))

    for w in a.widths:
        A = [r for r in rows if r["w"] == w]
        R = [r for r in A if r.get("status") == "ok"]
        px = np.median([r["px_mm"] for r in R if r["px_mm"]]) if R else 0
        print(f"\n== genislik {w} px ({px:.1f} piksel/mm): {len(R)}/{len(A)} okundu, durumlar {dict(Counter(r.get('status', 'hata') for r in A))} ==")
        for k, tol in TOL.items():
            pairs = [(r["m"][k], r["ref"]["m"][k], r["px_mm"]) for r in R if r["m"].get(k) is not None and r["ref"]["m"].get(k) is not None]
            miss = sum(1 for r in R if r["m"].get(k) is None and r["ref"]["m"].get(k) is not None)
            if not pairs:
                print(f"{k:11} olculemedi (gercekte var: {miss})")
                continue
            e = np.array([x - y for x, y, _ in pairs], float)
            line = (f"{k:11} olculdu {len(e)} (kacan {miss}) | sapma medyan {np.median(e):+.0f}, ceyrekler {np.percentile(e, 25):+.0f}/{np.percentile(e, 75):+.0f},"
                    f" uclar {e.min():+.0f}/{e.max():+.0f} | +-{tol} icinde {int((np.abs(e) <= tol).sum())}/{len(e)}")
            if k == "qrs_ms":
                c = np.array([x - 175.0 / max(p_, 1) - y for x, y, p_ in pairs], float)  # bulaniklik duzeltmesi (pipeline.QRS_BLUR_MS)
                line += f" | duzeltilince medyan {np.median(c):+.0f}, +-20 icinde {int((np.abs(c) <= 20).sum())}/{len(c)}, uclar {c.min():+.0f}/{c.max():+.0f}"
            print(line)
        q = [(r["m"]["qrs_ms"], r["ref"]["m"]["qrs_ms"]) for r in R if r["m"].get("qrs_ms") and r["ref"]["m"].get("qrs_ms")]
        if q:
            print("QRS (olculen>gercek):", " ".join(f"{int(x)}>{int(y)}" for x, y in sorted(q, key=lambda v: v[1])))
        for name in ("model", "rules"):
            keys = sorted({k for r in R for k in r[name] + r["ref"][name]})
            parts = []
            for k in keys:
                tp = sum(k in r[name] and k in r["ref"][name] for r in R)
                fp = sum(k in r[name] and k not in r["ref"][name] for r in R)
                fn = sum(k not in r[name] and k in r["ref"][name] for r in R)
                parts.append(f"{k} dogru {tp} / fazladan {fp} / kacan {fn}")
            print(f"{name:6}:", "; ".join(parts) or "bulgu yok")
        print("ritim (okunan>gercek):", dict(Counter(f"{r['rhythm']}>{r['ref']['rhythm']}" for r in R)))
        print("model girdisi:", dict(Counter(",".join(sorted(r.get("evaluated") or [])) or "-" for r in R).most_common(3)))
    print("BITTI")
