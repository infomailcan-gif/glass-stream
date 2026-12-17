"""Tahlil OCR dogrulugu (sentetik Turkce raporlar, yer gercegi bilinir).

Sayi ve birim AYRI olculur. En onemli olcut "sessiz hata": yanlis okunan ve uyari verilmeyen deger.
  python eval_labs.py --n 20 --mode flat|photo|glasses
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
from synth import composite, make_lab  # noqa: E402

from healthvision.imaging import assess, crop, encode_jpeg  # noqa: E402
from healthvision.labs.catalog import norm_unit  # noqa: E402
from healthvision.workers import OcrService  # noqa: E402

SIZES = {"photo": (1440, 1080), "glasses": (896, 504), "glasses_hd": (1280, 720)}  # (Y, G)


def render(i: int, mode: str):
    rng = np.random.default_rng(900_000 + i)
    doc, truth = make_lab(rng)
    if mode == "flat":
        return doc, None, truth
    H, W = SIZES[mode]
    cocos = sorted((HERE / "datasets" / "coco" / "val2017").glob("*.jpg"))
    bg = cv2.resize(cv2.imread(str(cocos[4400 + i % 600])), (W, H))
    img, box, _ = composite(bg, doc, rng, scale=(0.9, 1.0), hard=0.6)
    return img, box, truth


def run(svc: OcrService, img, box):
    """Sunucudaki yolun aynisi (JPEG -> OcrService.lab)"""
    from types import SimpleNamespace

    r = svc.lab(encode_jpeg(img, 93), box)
    return SimpleNamespace(**{**r, "results": [SimpleNamespace(**x) for x in r["results"]]})

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--mode", default="flat")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--out")
    a = ap.parse_args()
    eng, T = OcrService(), {k: 0 for k in ("total", "found", "value", "unit", "flag", "flag_n", "review", "review_ok", "silent", "wrong", "false_param")}
    ms, bad, qs = [], [], []
    for i in range(a.n):
        img, box, truth = render(i, a.mode)
        t = time.perf_counter()
        rep = run(eng, img, box)
        ms.append((time.perf_counter() - t) * 1000)
        qs.append(assess(crop(img, box) if box else img).score)
        got = {r.key: r for r in rep.results}
        T["false_param"] += len(set(got) - {x["key"] for x in truth})
        for x in truth:
            T["total"] += 1
            r = got.get(x["key"])
            if r is None:
                bad.append((i, x["key"], x["value_text"], "BULUNAMADI"))
                continue
            T["found"] += 1
            T["unit"] += norm_unit(r.unit or "") == norm_unit(x["unit"])
            ok = r.value is not None and abs(r.value - x["value"]) < 1e-9
            T["value"] += ok
            if r.flag in ("needs_review", "unreadable"):
                T["review"] += 1
                T["review_ok"] += ok
            else:
                T["flag_n"] += 1
                T["flag"] += r.flag == x["flag"]
                if not ok:
                    T["silent"] += 1
            if not ok:
                T["wrong"] += 1
                bad.append((i, x["key"], x["value_text"], r.value_text, r.second_read, r.flag, r.issues))
    n, f = T["total"], max(1, T["found"])
    rep = {"mod": a.mode, "rapor": a.n, "parametre": n, "bulunan": round(T["found"] / n, 4), "deger_dogru": round(T["value"] / f, 4),
           "birim_dogru": round(T["unit"] / f, 4), "durum_dogru": round(T["flag"] / max(1, T["flag_n"]), 4), "inceleme_istenen": round(T["review"] / f, 4),
           "sessiz_hata": T["silent"], "sessiz_hata_orani": round(T["silent"] / f, 5), "uydurma_parametre": T["false_param"], "medyan_ms": int(np.median(ms)),
           "medyan_kalite": round(float(np.median(qs)), 2)}
    print(json.dumps(rep, ensure_ascii=False))
    for b in bad[: 40 if a.verbose else 14]:
        print("  ", b)
    if a.out:
        Path(a.out).write_text(json.dumps(rep, ensure_ascii=False))
