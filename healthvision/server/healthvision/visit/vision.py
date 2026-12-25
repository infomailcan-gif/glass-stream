"""Algilayicilar: YOLO26n (kisi, ekran), MediaPipe Face / Pose Landmarker. Hepsi CPU'da calisir; EKG'nin VRAM'ine dokunmaz."""

from __future__ import annotations

import sys

import cv2
import numpy as np

from ..config import MODELS, ROOT

DIR = MODELS / "visit-track"
PACKAGES = ROOT / ".vizit-packages"  # MediaPipe yalnizca Vizit surecinde gorunur: EKG ortamina kurulmaz
PERSON, SCREENS = 0, {62: "tv", 63: "laptop"}  # COCO; hasta monitoru sinifi yok: ekran bulunur, monitor oldugunu OCR kanitlar

# Yuz agi noktalari (MediaPipe 478): ten bolgeleri ve cizilecek seyrek nokta kumesi
FOREHEAD = [109, 10, 338, 299, 296, 336, 9, 107, 66, 69]
CHEEK_R = [50, 101, 118, 117, 123, 147, 187, 205]  # goruntude solda
CHEEK_L = [280, 330, 347, 346, 352, 376, 411, 425]
SKIN = (FOREHEAD, CHEEK_R, CHEEK_L)
OVAL = [10, 338, 297, 332, 284, 251, 389, 356, 454, 323, 361, 288, 397, 365, 379, 378, 400, 377, 152, 148, 176, 149, 150, 136, 172, 58, 132, 93, 234, 127, 162, 21, 54, 103, 67, 109]
HOLES = ([33, 160, 158, 133, 153, 144, 70, 105, 107], [362, 385, 387, 263, 373, 380, 300, 334, 336], [61, 40, 0, 270, 291, 405, 17, 181])  # goz-kas, goz-kas, agiz
DRAW = [10, 338, 297, 284, 389, 454, 361, 397, 378, 152, 149, 172, 132, 234, 162, 54, 67, 109, 33, 160, 158, 133, 153, 144, 362, 385, 387, 263, 373, 380,
        70, 105, 107, 336, 334, 300, 168, 6, 4, 98, 327, 61, 40, 0, 270, 291, 405, 17, 181]


class Yolo:
    def __init__(self, threads: int = 4) -> None:
        import onnxruntime as ort

        so = ort.SessionOptions()
        so.intra_op_num_threads, so.inter_op_num_threads, so.log_severity_level = threads, 1, 3
        so.add_session_config_entry("session.intra_op.allow_spinning", "0")  # bosta beklerken islemciyi mesgul etme
        self.s = ort.InferenceSession(str(DIR / "yolo26n.onnx"), so, providers=["CPUExecutionProvider"])
        self.i = self.s.get_inputs()[0].name

    def __call__(self, img: np.ndarray, conf: float = 0.12) -> np.ndarray:
        """Doner: (N, 6) x1 y1 x2 y2 guven sinif (piksel). Model uctan uca egitilmis: NMS gerekmez."""
        h, w = img.shape[:2]
        k = 640 / max(h, w)
        nw, nh = int(round(w * k)), int(round(h * k))
        x = np.full((640, 640, 3), 114, np.uint8)
        dx, dy = (640 - nw) // 2, (640 - nh) // 2
        x[dy:dy + nh, dx:dx + nw] = cv2.resize(img, (nw, nh), interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)
        o = self.s.run(None, {self.i: x[:, :, ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255})[0][0]
        o = o[(o[:, 4] >= conf) & np.isin(o[:, 5].astype(int), [PERSON, *SCREENS])].astype(float)
        o[:, [0, 2]] = np.clip((o[:, [0, 2]] - dx) / k, 0, w)
        o[:, [1, 3]] = np.clip((o[:, [1, 3]] - dy) / k, 0, h)
        return o


def _mediapipe():
    if str(PACKAGES) not in sys.path:
        sys.path.append(str(PACKAGES))  # SONA eklenir: ortak paketlerde EKG ortaminin surumleri gecerli kalir
    import mediapipe as mp
    from mediapipe.tasks.python import BaseOptions, vision

    return mp, BaseOptions, vision


class Landmarks:
    def __init__(self, face: bool = True, pose: bool = True) -> None:
        self.mp, base, vision = _mediapipe()
        asset = lambda n: base(model_asset_buffer=(DIR / n).read_bytes())  # noqa: E731  (tampon: Turkce karakterli yol sorunu olmaz)
        self._face = vision.FaceLandmarker.create_from_options(vision.FaceLandmarkerOptions(
            base_options=asset("face_landmarker.task"), num_faces=1, min_face_detection_confidence=0.45, min_face_presence_confidence=0.5)) if face else None
        self._pose = vision.PoseLandmarker.create_from_options(vision.PoseLandmarkerOptions(
            base_options=asset("pose_landmarker_lite.task"), num_poses=1, min_pose_detection_confidence=0.5)) if pose else None

    def _image(self, bgr: np.ndarray):
        return self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)))

    @staticmethod
    def _crop(img: np.ndarray, box, size: int) -> tuple[np.ndarray, np.ndarray, float]:
        x1, y1, x2, y2 = (int(round(v)) for v in box)
        c = img[max(0, y1):max(0, y2), max(0, x1):max(0, x2)]
        if min(c.shape[:2]) < 16:
            return c[:0], np.zeros(2), 1.0
        k = size / max(c.shape[:2])
        return cv2.resize(c, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR), np.array([max(0, x1), max(0, y1)], float), k

    def face(self, img: np.ndarray, box, turn: int = 0) -> np.ndarray | None:
        """Kirpintida yuz agi. turn: yatan hasta icin 90 derecelik adimlarla donus. Doner: (478, 2) tam kare pikseli."""
        c, org, k = self._crop(img, box, 256)
        if not c.size or self._face is None:
            return None
        h, w = c.shape[:2]
        r = self._face.detect(self._image(np.ascontiguousarray(np.rot90(c, turn)) if turn else c)).face_landmarks
        if not r:
            return None
        p = np.array([(q.x, q.y) for q in r[0]])
        # np.rot90 (saat yonunun tersi) geri alinir
        p = {0: p, 1: np.stack([1 - p[:, 1], p[:, 0]], 1), 2: 1 - p, 3: np.stack([p[:, 1], 1 - p[:, 0]], 1)}[turn]
        return p * (w, h) / k + org

    def pose(self, img: np.ndarray, box) -> np.ndarray | None:
        """(33, 3): x, y (tam kare pikseli), gorunurluk."""
        c, org, k = self._crop(img, box, 256)
        if not c.size or self._pose is None:
            return None
        r = self._pose.detect(self._image(c)).pose_landmarks
        if not r:
            return None
        h, w = c.shape[:2]
        p = np.array([(q.x * w / k + org[0], q.y * h / k + org[1], q.visibility or 0.0) for q in r[0]])
        return p


def torso(pose: np.ndarray, shape: tuple[int, int]) -> tuple[np.ndarray, np.ndarray] | None:
    """Omuz ve kalcadan gogus ve karin kutulari. Omuzlar guvenilir degilse None."""
    if min(pose[11, 2], pose[12, 2]) < 0.6:
        return None
    a, b = pose[11, :2], pose[12, :2]
    top, width = (a + b) / 2, float(np.hypot(*(a - b)))
    if width < 24:
        return None
    hips = (pose[23, :2] + pose[24, :2]) / 2 if min(pose[23, 2], pose[24, 2]) > 0.4 else top + np.array([0, 1.35 * width])
    v = hips - top
    n = float(np.hypot(*v))
    if n < 0.5 * width:  # omuz-kalca kisalmis: govde bize dogru egik
        v, n = np.array([0, 1.35 * width]), 1.35 * width
    h, w = shape
    out = []
    for lo, hi in ((0.05, 0.42), (0.48, 0.88)):
        c, s = top + v * (lo + hi) / 2, np.array([0.8 * width, (hi - lo) * n]) if abs(v[1]) >= abs(v[0]) else np.array([(hi - lo) * n, 0.8 * width])
        out.append(np.array([np.clip(c[0] - s[0] / 2, 0, w), np.clip(c[1] - s[1] / 2, 0, h), np.clip(c[0] + s[0] / 2, 0, w), np.clip(c[1] + s[1] / 2, 0, h)]))
    return out[0], out[1]


def skin_means(img: np.ndarray, lm: np.ndarray) -> tuple[np.ndarray, float]:
    """Alin ve iki yanagin ortalama RGB'si (3, 3) ve kullanilabilir piksel orani. Parlama ve golge pikselleri atilir."""
    out, used = np.full((3, 3), np.nan), []
    h, w = img.shape[:2]
    for i, idx in enumerate(SKIN):
        q = cv2.convexHull(lm[idx].astype(np.float32))
        x, y, bw, bh = cv2.boundingRect(q)
        x1, y1, x2, y2 = max(0, x), max(0, y), min(w, x + bw), min(h, y + bh)
        if x2 - x1 < 4 or y2 - y1 < 4 or cv2.contourArea(q) < 24:
            continue
        m = np.zeros((y2 - y1, x2 - x1), np.uint8)
        cv2.fillConvexPoly(m, np.round(q - (x1, y1)).astype(np.int32), 1)
        px = img[y1:y2, x1:x2][m == 1].astype(np.float32)
        top, low = px.max(1), px.min(1)
        g = px[(top < 250) & (top > 25) & (low > 4)]
        used.append(len(g) / max(1, len(px)))
        if len(g) >= 20 and used[-1] > 0.4:
            med = np.median(g, 0)
            g = g[np.abs(g - med).max(1) < 45]  # sac, gozluk, maske kenari
            if len(g) >= 16:
                out[i] = g.mean(0)[::-1]
    return out, float(np.mean(used)) if used else 0.0


def whole_face(img: np.ndarray, lm: np.ndarray) -> np.ndarray:
    """Yuzun tamaminin (goz, kas ve agiz haric) ortalama RGB'si. Cok piksel: sikistirma gurultusu daha iyi ortalanir."""
    q = lm[OVAL]
    c = q.mean(0)
    q = (c + (q - c) * 0.9).astype(np.float32)
    x, y, bw, bh = cv2.boundingRect(q)
    h, w = img.shape[:2]
    x1, y1, x2, y2 = max(0, x), max(0, y), min(w, x + bw), min(h, y + bh)
    if x2 - x1 < 8 or y2 - y1 < 8:
        return np.full(3, np.nan)
    m = np.zeros((y2 - y1, x2 - x1), np.uint8)
    cv2.fillConvexPoly(m, np.round(cv2.convexHull(q)[:, 0] - (x1, y1)).astype(np.int32), 1)
    for z in HOLES:
        cv2.fillConvexPoly(m, np.round(cv2.convexHull(lm[z].astype(np.float32))[:, 0] - (x1, y1)).astype(np.int32), 0)
    p = img[y1:y2, x1:x2][m == 1].astype(np.float32)
    if len(p) < 60:
        return np.full(3, np.nan)
    top = p.max(1)
    p = p[(np.abs(p - np.median(p, 0)).max(1) < 45) & (top < 250) & (top > 25)]
    return p.mean(0)[::-1] if len(p) >= 60 else np.full(3, np.nan)


def look(img: np.ndarray, box: np.ndarray) -> np.ndarray | None:
    """Giysi rengi histogrami (govdenin ortasi). Yuz bolgesi ve biyometrik ozellik KULLANILMAZ."""
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    c = img[int(max(0, y1 + 0.4 * h)):int(max(0, y1 + 0.85 * h)), int(max(0, x1 + 0.2 * w)):int(max(0, x2 - 0.2 * w))]
    if min(c.shape[:2]) < 8:
        return None
    hsv = cv2.cvtColor(cv2.resize(c, (48, 48), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
    a = cv2.calcHist([hsv], [0, 1, 2], None, [12, 4, 4], [0, 180, 0, 256, 0, 256]).ravel()
    return a / (a.sum() + 1e-9)
