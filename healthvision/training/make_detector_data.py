"""Belge algilayici egitim seti: sentetik kompozitler (YOLO bicimi).

Siniflar: 0 ecg, 1 lab, 2 document. Gercek EKG TARAMALARI yalnizca egitim bolumundeki kayitlardan
alinip arka plana yerlestirilir; gercek FOTOGRAFLAR hic egitime girmez, test icin ayrilir
(split.json). Boylece olculen basari, modelin gormedigi gercek fotograflar icindir.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import cv2
import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
DS = HERE / "datasets"
OUT = DS / "detector"


def split() -> dict:
    f = DS / "split.json"
    if f.exists():
        return json.loads(f.read_text())
    rng, out = random.Random(3), {"train": [], "test": []}
    for s in ("D0", "D2"):
        ids = sorted(d.name for d in (DS / "ecgdb" / s).iterdir() if d.is_dir())
        rng.shuffle(ids)
        k = int(len(ids) * 0.6)
        out["train"] += ids[:k]
        out["test"] += ids[k:]
    f.write_text(json.dumps(out))
    return out


def _scans() -> list[str]:
    """Egitim kayitlarinin kareyi dolduran taramalari (kutu = goruntunun tamami)."""
    keep = []
    for rid in split()["train"]:
        d = DS / "ecgdb" / rid[:2] / rid
        pats = ("*_04.jpeg", "*_12.jpeg", "*_13.jpeg") if rid.startswith("D0") else ("*_l00.jpg", "*_p00.jpg")
        keep += [str(p) for pat in pats for p in d.glob(pat)]
    return keep


_S: dict = {}


def _init() -> None:
    cv2.setNumThreads(1)
    _S["coco"] = sorted(str(p) for p in (DS / "coco" / "val2017").glob("*.jpg"))
    _S["ptb"] = sorted(str(p)[:-4] for p in (DS / "ptbxl" / "records500").rglob("*.dat"))
    _S["scan"] = _scans()


def _ptb(rng: np.random.Generator) -> np.ndarray:
    raw = np.fromfile(_S["ptb"][rng.integers(len(_S["ptb"]))] + ".dat", np.int16).reshape(-1, 12).T
    return raw / 1000.0


def one(a: tuple[int, str]) -> tuple[str, int]:
    from synth import composite, degrade, make_ecg, make_lab, make_textdoc

    i, part = a
    rng = np.random.default_rng((1 if part == "train" else 2) * 10_000_000 + i)
    W, H = [(504, 896), (720, 1280), (720, 960), (960, 720)][rng.choice(4, p=[0.45, 0.25, 0.15, 0.15])]
    bg = cv2.imread(_S["coco"][rng.integers(0, 4400) if part == "train" else rng.integers(4400, 5000)])
    k = max(W / bg.shape[1], H / bg.shape[0])
    bg = cv2.resize(bg, None, fx=k * 1.02, fy=k * 1.02)[:H, :W]
    labels, u = [], rng.random()
    if u < 0.24:
        img = degrade(bg, rng)  # negatif: COCO'da kitap, ekran, pano gibi zor ornekler de var
    else:
        if u < 0.60:
            c = 0
            if rng.random() < 0.45:
                doc = cv2.imread(_S["scan"][rng.integers(len(_S["scan"]))])
                doc = cv2.resize(doc, None, fx=1400 / doc.shape[1], fy=1400 / doc.shape[1], interpolation=cv2.INTER_AREA)
            else:
                doc, _ = make_ecg(rng, _ptb(rng), px_mm=float(rng.uniform(4, 5.5)))
        elif u < 0.88:
            c, doc = 1, make_lab(rng)[0]
        else:
            c, doc = 2, make_textdoc(rng)
        img, box, _ = composite(bg, doc, rng, scale=(0.4, 1.25), hard=float(rng.uniform(0.4, 1.3)))
        labels.append((c, box))
    s = 640 / max(W, H)
    img = cv2.resize(img, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    cv2.imwrite(str(OUT / "images" / part / f"{i:05d}.jpg"), img, [cv2.IMWRITE_JPEG_QUALITY, 88])
    (OUT / "labels" / part / f"{i:05d}.txt").write_text(
        "\n".join(f"{c} {(b[0] + b[2]) / 2:.5f} {(b[1] + b[3]) / 2:.5f} {b[2] - b[0]:.5f} {b[3] - b[1]:.5f}" for c, b in labels))
    return part, len(labels)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--train", type=int, default=7000)
    ap.add_argument("--val", type=int, default=700)
    ap.add_argument("--workers", type=int, default=10)
    a = ap.parse_args()
    split()
    for p in ("train", "val"):
        for k in ("images", "labels"):
            (OUT / k / p).mkdir(parents=True, exist_ok=True)
    jobs = [(i, "train") for i in range(a.train)] + [(i, "val") for i in range(a.val)]
    with ProcessPoolExecutor(a.workers, initializer=_init) as ex:
        for n, _ in enumerate(ex.map(one, jobs, chunksize=16), 1):
            if n % 1000 == 0:
                print(n, "/", len(jobs), flush=True)
    (OUT / "data.yaml").write_text(f"path: {OUT.as_posix()}\ntrain: images/train\nval: images/val\nnames: [ecg, lab, document]\n")
    print("bitti")
