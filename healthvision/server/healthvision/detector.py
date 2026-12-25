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


def _same(a: Detection, b: Detection) -> bool:
    """Kesisim, kucuk kutunun yarisindan fazlaysa ayni belgedir."""
    ix = max(0.0, min(a.box[2], b.box[2]) - max(a.box[0], b.box[0]))
    iy = max(0.0, min(a.box[3], b.box[3]) - max(a.box[1], b.box[1]))
    small = min((a.box[2] - a.box[0]) * (a.box[3] - a.box[1]), (b.box[2] - b.box[0]) * (b.box[3] - b.box[1]))
    return small > 0 and ix * iy > 0.5 * small


def merge(full: list[Detection], tiles: list[Detection]) -> list[Detection]:
    """Tam kare ve pencere algilamalarini birlestir.

    Tam karede gorulen belgenin KUTUSU degismez (pencere yalnizca guveni yukseltir): birlesim kutusu gorev
    cubugunu / ekran cercevesini de icine aliyor ve sayisallastirici cizgiyi bulamiyordu (gercek foto, 2026-12-25).
    Yalnizca pencerelerde gorulen belgede, kenarda kesilmis parcalar birlesim kutusuyla toplanir.
    """
    out = list(full)
    extra: list[Detection] = []
    for d in sorted(tiles, key=lambda d: -d.conf):
        i = next((i for i, o in enumerate(out) if _same(d, o)), None)
        if i is not None:
            out[i] = Detection(out[i].cls, max(out[i].conf, d.conf), out[i].box)
            continue
        j = next((j for j, o in enumerate(extra) if _same(d, o)), None)
        if j is None:
            extra.append(d)
        else:
            o = extra[j]
            extra[j] = Detection(o.cls, o.conf, (min(d.box[0], o.box[0]), min(d.box[1], o.box[1]), max(d.box[2], o.box[2]), max(d.box[3], o.box[3])))
    return sorted(out + extra, key=lambda d: -d.conf)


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
        self._rr, self._sticky = 0, None  # canli akista pencere sirasi / belgenin bulundugu pencere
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

    def scan(self, img: np.ndarray, conf: float = 0.25, rotate: bool = False) -> list[Detection]:
        """Tam kare + kare pencereler. Gozluk karesi dikeydir (504x896 / 720x1280) ve ekrandaki EKG yataydir:
        kare 640'a sigdirilinca belge ~340 piksele iner ve ag onu goremez (gercek oturum 2026-12-25: tam karede
        algilama yok, orta pencerede 0,64). Pencerelerdeki kutular tam kare koordinatina cevrilip birlestirilir.

        Pencerelerden yalnizca EKG alinir: 600 belgesiz karede pencereler 7 yanlis "tahlil" uretti (tam kare 0),
        EKG'de 2 (tam kare 0). `rotate` (canli akis): kare basina tek pencere, sirayla; belge bulunan pencerede
        kalinir. Boylece kare basina 2 gecis (~50-70 ms) yeter. Fotografta tum pencereler taranir.
        """
        t0 = time.perf_counter()
        h, w = img.shape[:2]
        full, out = list(self(img, conf)), []
        s, n = min(h, w), max(h, w)
        if n >= 1.3 * s:
            offs = (0, (n - s) // 2, n - s)
            order = range(3) if not rotate else (self._sticky if self._sticky is not None else self._rr,)
            hit = None
            for i in order:
                o = offs[i]
                tile = img[o:o + s] if h > w else img[:, o:o + s]
                for d in self(tile, conf):
                    if d.cls != "ecg":
                        continue
                    hit = i
                    b = d.box
                    out.append(Detection(d.cls, d.conf, (b[0], (o + b[1] * s) / h, b[2], (o + b[3] * s) / h) if h > w else
                                         ((o + b[0] * s) / w, b[1], (o + b[2] * s) / w, b[3])))
            if rotate:
                self._sticky, self._rr = hit, (self._rr + 1) % 3 if hit is None else self._rr
        self.last_ms = round((time.perf_counter() - t0) * 1000, 1)
        return merge(full, out)

    def health(self) -> dict:
        return {"ready": True, "last_ms": self.last_ms, "base": self.meta.get("base"), "val_map50": self.meta.get("val_map50")}
