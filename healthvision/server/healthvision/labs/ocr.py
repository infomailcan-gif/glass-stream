"""Laboratory OCR Service: PP-OCRv6 (RapidOCR / ONNX) + bagimsiz ikinci okuma (Tesseract, Turkce)."""

from __future__ import annotations

import os
import threading
import time

import cv2
import numpy as np

from ..config import MODELS
from .parser import Rect, Word


class OcrEngine:
    """Modeller bir kez yuklenir ve surecte kalir. Ayni anda tek istek calisir."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rapid = None
        self._tess = None
        self._tess_error: str | None = None
        self.last_ms: int | None = None

    # ------------------------------------------------------------ yukleme
    def load(self) -> None:
        with self._lock:
            self._ensure()

    def _ensure(self) -> None:
        if self._rapid is None:
            from rapidocr import ModelType, OCRVersion, RapidOCR

            # Olculdu (docs/BENCHMARK.md): SMALL ~1 sn, MEDIUM 13-21 sn / sayfa; sayisal dogruluk farki yok
            size = ModelType.MEDIUM if os.environ.get("HV_OCR_MODEL") == "medium" else ModelType.SMALL

            self._rapid = RapidOCR(params={
                "Det.ocr_version": OCRVersion.PPOCRV6, "Det.model_type": size, "Det.lang_type": "tr",
                "Rec.ocr_version": OCRVersion.PPOCRV6, "Rec.model_type": size, "Rec.lang_type": "tr",
                # Varsayilanlar buyuk taramayi kucultuyor ve zayif satiri SESSIZCE atiyor: ikisini de kapat
                "Global.max_side_len": 4000, "Global.text_score": 0.0,
                # Yon siniflandirici kisa hucreleri 180 derece ceviriyordu: "99,0" -> "066", "g/dL" -> "7p/6".
                # Sayida 6/9 karisikligi demek; kapali. Sayfa yonu belge duzeyinde ele alinir.
                "Global.use_cls": False,
                "EngineConfig.onnxruntime.intra_op_num_threads": 8,
            })
        if self._tess is None and self._tess_error is None:
            try:
                import tesserocr

                self._tess = tesserocr.PyTessBaseAPI(path=str(MODELS / "tessdata"), lang="tur",
                                                     psm=tesserocr.PSM.SINGLE_LINE, oem=tesserocr.OEM.LSTM_ONLY)
                self._tess.SetVariable("tessedit_char_whitelist", "0123456789.,<>")
            except Exception as e:  # ikinci motor yoksa degerler "dogrulanmadi" olur
                self._tess_error = repr(e)

    @property
    def second_available(self) -> bool:
        return self._tess is not None

    def health(self) -> dict:
        return {"ready": self._rapid is not None, "second_engine": self.second_available, "error": self._tess_error,
                "last_ms": self.last_ms}

    # ------------------------------------------------------------ okuma
    def read(self, img: np.ndarray) -> list[Word]:
        """Goruntudeki satirlar (metin, guven, kutu)."""
        with self._lock:
            self._ensure()
            t0 = time.perf_counter()
            # Kucuk metin icin buyut: uzun kenar 1600 pikselin altindaysa 2 kata kadar
            k = float(np.clip(1600 / max(img.shape[:2]), 1.0, 2.0))
            src = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC) if k > 1.05 else img
            k = src.shape[1] / img.shape[1]
            out = self._rapid(src)
            self.last_ms = int((time.perf_counter() - t0) * 1000)
        if out is None or out.boxes is None:
            return []
        words = []
        for box, text, score in zip(out.boxes, out.txts, out.scores):
            b = np.asarray(box, np.float32) / k
            if str(text).strip():
                tl, tr, br, bl = b
                dx = float((tr[0] - tl[0]) + (br[0] - bl[0]))
                slope = float((tr[1] - tl[1]) + (br[1] - bl[1])) / dx if dx > 1 else 0.0
                # Egik kutuda eksen hizali sinirlar komsu satira tasar: gercek yukseklik kullanilir
                cy, hh = float(b[:, 1].mean()), float((np.linalg.norm(bl - tl) + np.linalg.norm(br - tr)) / 2)
                words.append(Word(str(text).strip(), float(score), (float(b[:, 0].min()), cy - hh / 2, float(b[:, 0].max()), cy + hh / 2), slope))
        return words

    def second_reader(self, img: np.ndarray):
        """Deger hucresini Tesseract ile yeniden okuyan islev (parser'a verilir)."""
        if self._tess is None:
            return None

        def read(box: Rect) -> str | None:
            from PIL import Image

            h, w = img.shape[:2]
            bh = box[3] - box[1]
            x1, y1 = max(0, int(box[0] - 0.35 * bh)), max(0, int(box[1] - 0.12 * bh))
            x2, y2 = min(w, int(box[2] + 0.35 * bh)), min(h, int(box[3] + 0.12 * bh))
            c = img[y1:y2, x1:x2]
            if c.size == 0:
                return None
            k = 48 / max(1, c.shape[0])
            g = cv2.cvtColor(cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC), cv2.COLOR_BGR2GRAY)
            g = cv2.copyMakeBorder(g, 14, 14, 14, 14, cv2.BORDER_REPLICATE)
            with self._lock:
                self._tess.SetImage(Image.fromarray(g))
                return self._tess.GetUTF8Text().strip() or None

        return read
