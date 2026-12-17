"""Belge algilayiciyi egit ve ONNX'e aktar.

Mevcut vision ortamiyla (Ultralytics + torch cu118) calisir:
    %USERPROFILE%\\.glass-venv\\Scripts\\python.exe train_detector.py
Cikti: healthvision/models/doc-detector/model.onnx (calisma zamaninda Ultralytics GEREKMEZ).
Lisans: Ultralytics YOLO AGPL-3.0; bkz. docs/MODEL_REGISTRY.md.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
from pathlib import Path

os.environ.setdefault("YOLO_AUTOINSTALL", "False")
HERE = Path(__file__).resolve().parent

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="yolo26n.pt")
    ap.add_argument("--epochs", type=int, default=25)
    ap.add_argument("--batch", type=int, default=12)
    a = ap.parse_args()
    from ultralytics import YOLO

    runs = HERE / "runs"
    runs.mkdir(exist_ok=True)
    os.chdir(runs)
    m = YOLO(a.base)
    m.train(data=str(HERE / "datasets" / "detector" / "data.yaml"), epochs=a.epochs, imgsz=640, batch=a.batch, device=0, workers=6,
            project=str(runs), name="doc", exist_ok=True, fliplr=0.0, flipud=0.0, degrees=8, perspective=0.0003, mosaic=0.4,
            close_mosaic=6, scale=0.3, hsv_h=0.02, hsv_s=0.5, hsv_v=0.4, patience=8, plots=False, amp=True)
    best = YOLO(str(runs / "doc" / "weights" / "best.pt"))
    r = best.val(data=str(HERE / "datasets" / "detector" / "data.yaml"), imgsz=640, device=0, plots=False)
    onnx = best.export(format="onnx", imgsz=640, opset=17, simplify=False, device="cpu")
    out = HERE.parent / "models" / "doc-detector"
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy(onnx, out / "model.onnx")
    (out / "meta.json").write_text(json.dumps({"names": ["ecg", "lab", "document"], "imgsz": 640, "base": a.base,
                                               "val_map50": float(r.box.map50), "val_map5095": float(r.box.map)}, indent=1))
    print("map50", r.box.map50, "map50-95", r.box.map)
