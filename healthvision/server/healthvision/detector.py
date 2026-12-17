"""Medical Document Detection Service: surekli calisan hafif algilayici (ONNX, CPU).

Her kareye buyuk model verilmez; bu ag ~10-20 ms'de EKG / tahlil / duz belge arar. Agir analiz
yalnizca Smart Medical Capture Engine belgeyi sabit ve net bulunca tetiklenir.
"""

from __future__ import annotations

import json
import time

import cv2
import numpy as np

from .capture import Detection
from .config import MODELS

DIR = MODELS / "doc-detector"


class DocumentDetector:
    def __init__(self, threads: int = 4) -> None:
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads, so.inter_op_num_threads, so.log_severity_level = threads, 1, 3
        self.sess = ort.InferenceSession(str(DIR / "model.onnx"), so, providers=["CPUExecutionProvider"])
        self.meta = json.loads((DIR / "meta.json").read_text(encoding="utf-8"))
        self.names, self.size = self.meta["names"], self.meta["imgsz"]
        self.input = self.sess.get_inputs()[0].name
        self.last_ms: float | None = None
        self(np.zeros((640, 360, 3), np.uint8))  # isinma

    def __call__(self, img: np.ndarray, conf: float = 0.25) -> list[Detection]:
        t0 = time.perf_counter()
        h, w = img.shape[:2]
        k = self.size / max(h, w)
        nw, nh = int(round(w * k)), int(round(h * k))
        x = np.full((self.size, self.size, 3), 114, np.uint8)
        dx, dy = (self.size - nw) // 2, (self.size - nh) // 2
        x[dy:dy + nh, dx:dx + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)
        blob = x[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255
        out = self.sess.run(None, {self.input: blob})[0][0]  # (4 + sinif, 8400): merkez x/y, en, boy, sinif puanlari
        scores = out[4:].max(0)
        keep = np.flatnonzero(scores >= conf)
        dets = []
        if len(keep):
            cls, sc = out[4:, keep].argmax(0), scores[keep]
            cx, cy, bw, bh = out[:4, keep]
            xywh = np.stack([cx - bw / 2, cy - bh / 2, bw, bh], 1)
            # Siniflar arasi NMS: ayni kagida iki farkli etiket verilmesin
            for i in np.asarray(cv2.dnn.NMSBoxes(xywh.tolist(), sc.tolist(), conf, 0.5)).ravel():
                x, y, ww, hh = xywh[i]
                b = ((x - dx) / nw, (y - dy) / nh, (x + ww - dx) / nw, (y + hh - dy) / nh)
                b = tuple(float(np.clip(v, 0, 1)) for v in b)
                if (b[2] - b[0]) * (b[3] - b[1]) > 0.01:
                    dets.append(Detection(self.names[int(cls[i])], float(sc[i]), b))
        self.last_ms = round((time.perf_counter() - t0) * 1000, 1)
        return sorted(dets, key=lambda d: -d.conf)
    def health(self) -> dict:
        return {"ready": True, "last_ms": self.last_ms, "base": self.meta.get("base"), "val_map50": self.meta.get("val_map50")}
