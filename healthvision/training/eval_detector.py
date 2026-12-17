"""Algilayici: egitimde HIC kullanilmayan gercek EKG fotograflari + gercek negatifler (COCO).

Calisma esigi sunucudakiyle ayni (Settings.detect_min_conf). Gozluk benzetimi icin fotograflar 720 px'e indirilir.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from make_detector_data import DS, split  # noqa: E402
from synth import composite, make_lab, make_textdoc  # noqa: E402

from healthvision.config import Settings  # noqa: E402
from healthvision.detector import DocumentDetector  # noqa: E402

if __name__ == "__main__":
    det, thr = DocumentDetector(), Settings().detect_min_conf
    out: dict = {"esik": thr}

    def run(im):
        k = 1280 / max(im.shape[:2])
        im = cv2.resize(im, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else im
        d = [x for x in det(im) if x.conf >= thr]
        return d[0].cls if d else None, det.last_ms

    ms = []
    for name, pats, pre in (("D0_telefon_fotografi", ("*_05.jpeg", "*_06.jpeg", "*_10.jpeg"), "D0"), ("D0_ekran_fotografi", ("*_07.jpeg",), "D0"),
                            ("D2_klinik_fotograf", ("*_l01.jpg", "*_l02.jpg", "*_p01.jpg", "*_p02.jpg"), "D2"), ("D2_klinik_tarama", ("*_l00.jpg", "*_p00.jpg"), "D2")):
        r = []
        for rid in split()["test"]:
            if rid.startswith(pre):
                for p in (x for g in pats for x in (DS / "ecgdb" / pre / rid).glob(g)):
                    c, t = run(cv2.imread(str(p)))
                    r.append(c)
                    ms.append(t)
        out[name] = {"n": len(r), "ekg_bulundu": round(float(np.mean([c == "ecg" for c in r])), 3), "yanlis_sinif": round(float(np.mean([c not in (None, "ecg") for c in r])), 3)}
    cocos = sorted((DS / "coco" / "val2017").glob("*.jpg"))[4400:]
    r = [run(cv2.imread(str(p)))[0] for p in cocos]
    out["negatif_coco"] = {"n": len(r), "yanlis_alarm": round(float(np.mean([c is not None for c in r])), 4), "ekg_lab_yanlis_alarm": round(float(np.mean([c in ("ecg", "lab") for c in r])), 4)}
    rng, conf = np.random.default_rng(77), {"lab": [], "document": []}
    for i in range(200):
        k = "lab" if i % 2 else "document"
        doc = make_lab(rng)[0] if k == "lab" else make_textdoc(rng)
        conf[k].append(run(composite(cv2.resize(cv2.imread(str(cocos[i])), (720, 1280)), doc, rng, scale=(0.5, 1.0))[0])[0])
    for k, v in conf.items():
        out[f"sentetik_{k}"] = {"n": len(v), "dogru": round(float(np.mean([c == k for c in v])), 3), "ekg_sanilan": round(float(np.mean([c == "ecg" for c in v])), 3)}
    out["medyan_ms"] = float(np.median(ms))
    (DS / "eval_detector.json").write_text(json.dumps(out, indent=1))
    for k, v in out.items():
        print(f"{k:24s}", v)
