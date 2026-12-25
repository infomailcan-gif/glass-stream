"""ByteTrack (Zhang ve ark., ECCV 2022) + kamera hareketi telafisi. Numpy / SciPy ile yazildi.

Numara (id) GERCEK HASTA KIMLIGI DEGILDIR: yalnizca kesintisiz izlenen goruntuyu adlandirir. Yuz tanima ya da
biyometrik eslestirme yapilmaz. Kisa sure kaybolan kisi, kamera hareketi telafi edilmis konumu VE giysi rengi
tek adaya uyuyorsa ayni numarayi alir; belirsizse yeni numara verilir (olcum gecmisi sifirdan baslar).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

HIGH, LOW, NEW = 0.45, 0.15, 0.5  # ByteTrack'in iki asamali guven esikleri / yeni iz acma esigi


def iou(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """(N,4) x (M,4) xyxy -> (N,M)"""
    if not len(a) or not len(b):
        return np.zeros((len(a), len(b)))
    tl, br = np.maximum(a[:, None, :2], b[None, :, :2]), np.minimum(a[:, None, 2:], b[None, :, 2:])
    inter = np.prod(np.clip(br - tl, 0, None), 2)
    area = lambda x: np.prod(np.clip(x[:, 2:] - x[:, :2], 0, None), 1)  # noqa: E731
    return inter / (area(a)[:, None] + area(b)[None] - inter + 1e-9)


class Kalman:
    """Sabit hizli kutu suzgeci: durum (cx, cy, w, h, vx, vy, vw, vh), piksel ve saniye biriminde."""

    def __init__(self, box: np.ndarray) -> None:
        x1, y1, x2, y2 = box
        self.x = np.array([(x1 + x2) / 2, (y1 + y2) / 2, x2 - x1, y2 - y1, 0, 0, 0, 0], float)
        h = max(8.0, y2 - y1)
        self.P = np.diag([(h * 0.1) ** 2] * 4 + [(h * 0.6) ** 2] * 4)

    def predict(self, dt: float) -> None:
        F = np.eye(8)
        F[range(4), range(4, 8)] = dt
        h = max(8.0, self.x[3])
        self.x = F @ self.x
        self.x[2:4] = np.maximum(self.x[2:4], 4)
        self.P = F @ self.P @ F.T + np.diag([(h * 0.05) ** 2] * 4 + [(h * 0.25) ** 2] * 4) * max(dt, 0.01)

    def warp(self, M: np.ndarray) -> None:
        """Kamera hareketi (2x3 benzerlik donusumu): onceki kare koordinatlari -> yeni kare."""
        s = float(np.hypot(M[0, 0], M[1, 0]))
        self.x[:2] = M[:, :2] @ self.x[:2] + M[:, 2]
        self.x[2:4] *= s
        self.x[4:6] = M[:, :2] @ self.x[4:6]

    def update(self, box: np.ndarray, conf: float) -> None:
        z = np.array([(box[0] + box[2]) / 2, (box[1] + box[3]) / 2, box[2] - box[0], box[3] - box[1]])
        h = max(8.0, self.x[3])
        R = np.eye(4) * (h * 0.05 * (1.6 - conf)) ** 2
        S = self.P[:4, :4] + R
        K = np.linalg.solve(S, self.P[:4, :]).T
        self.x += K @ (z - self.x[:4])
        self.P -= K @ self.P[:4, :]

    @property
    def box(self) -> np.ndarray:
        cx, cy, w, h = self.x[:4]
        return np.array([cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2])


@dataclass
class Track:
    id: int
    kf: Kalman
    conf: float
    first: float
    last: float
    hits: int = 1
    state: str = "new"  # new -> active -> lost
    look: np.ndarray | None = None  # giysi rengi histogrami (yuz DEGIL)
    resumed: int = 0
    info: dict = field(default_factory=dict)

    @property
    def box(self) -> np.ndarray:
        return self.kf.box


def look_similarity(a: np.ndarray | None, b: np.ndarray | None) -> float:
    """Histogram kesisimi, 0-1."""
    return float(np.minimum(a, b).sum()) if a is not None and b is not None else 0.0


class ByteTracker:
    def __init__(self, keep_s: float = 1.2, resume_s: float = 4.0, resume_look: float = 0.72, resume_margin: float = 0.12) -> None:
        self.keep_s, self.resume_s, self.resume_look, self.resume_margin = keep_s, resume_s, resume_look, resume_margin
        self.tracks: list[Track] = []
        self._next, self._t = 1, None
        self.ambiguous = 0  # belirsiz oldugu icin yeni numara verilen donusler

    def motion(self, t: float, M: np.ndarray | None) -> None:
        """Her karede: zaman ilerlet, kamera hareketini telafi et."""
        dt = 0.0 if self._t is None else max(0.0, t - self._t)
        self._t = t
        for k in self.tracks:
            if M is not None:
                k.kf.warp(M)
            k.kf.predict(dt)

    @staticmethod
    def _match(cost: np.ndarray, limit: float) -> list[tuple[int, int]]:
        if not cost.size:
            return []
        r, c = linear_sum_assignment(cost)
        return [(int(i), int(j)) for i, j in zip(r, c) if cost[i, j] <= limit]

    def update(self, t: float, boxes: np.ndarray, conf: np.ndarray, looks: list[np.ndarray | None] | None = None) -> list[Track]:
        """Algilama yapilan karede. Doner: su an gorulen (active) izler."""
        boxes, conf = np.asarray(boxes, float).reshape(-1, 4), np.asarray(conf, float).ravel()
        looks = looks or [None] * len(boxes)
        hi, lo = np.flatnonzero(conf >= HIGH), np.flatnonzero((conf >= LOW) & (conf < HIGH))
        seen = [k for k in self.tracks if t - k.last <= self.keep_s]
        used: set[int] = set()
        # 1. asama: yuksek guvenli kutular
        rest = list(range(len(seen)))
        if seen and len(hi):
            c = 1 - iou(np.array([k.box for k in seen]), boxes[hi])
            for i, j in self._match(c, 0.8):
                self._hit(seen[i], t, boxes[hi[j]], conf[hi[j]], looks[hi[j]])
                used.add(int(hi[j]))
                rest.remove(i)
        # 2. asama: kalan izler dusuk guvenli kutularla (ortulme / bulaniklik): ByteTrack'in ozu
        left = [seen[i] for i in rest if seen[i].state == "active"]
        if left and len(lo):
            c = 1 - iou(np.array([k.box for k in left]), boxes[lo])
            for i, j in self._match(c, 0.5):
                self._hit(left[i], t, boxes[lo[j]], conf[lo[j]], None)
        # 3. yeni gorunen kutular: once yakinda kaybolan TEK uygun iz, yoksa yeni numara
        for j in hi:
            if int(j) in used or conf[j] < NEW:
                continue
            k = self._resume(t, boxes[j], looks[j])
            if k is not None:
                k.resumed += 1
                k.kf = Kalman(boxes[j])
                self._hit(k, t, boxes[j], conf[j], looks[j])
            else:
                self.tracks.append(Track(self._next, Kalman(boxes[j]), float(conf[j]), t, t, look=looks[j]))
                self._next += 1
        for k in self.tracks:
            if k.last < t and k.state == "active" and t - k.last > 0.6:
                k.state = "lost"
        self.tracks = [k for k in self.tracks if t - k.last <= (self.resume_s if k.hits >= 3 else 0.6)]
        return [k for k in self.tracks if k.state == "active"]

    def _hit(self, k: Track, t: float, box: np.ndarray, conf: float, look: np.ndarray | None) -> None:
        k.kf.update(box, float(conf))
        k.conf, k.last, k.hits = float(conf), t, k.hits + 1
        if look is not None:
            k.look = look if k.look is None else 0.9 * k.look + 0.1 * look
        if k.hits >= 3:
            k.state = "active"

    def _resume(self, t: float, box: np.ndarray, look: np.ndarray | None) -> Track | None:
        """Goruse yeniden giren kisi. Yalnizca acik ara tek aday varsa eslestirilir."""
        cand = [(look_similarity(k.look, look), k) for k in self.tracks if k.hits >= 3 and t - k.last > 0.25]
        cand = sorted((c for c in cand if c[0] > 0), key=lambda c: -c[0])
        if not cand:
            return None
        s, k = cand[0]
        d = np.hypot((box[0] + box[2]) / 2 - k.kf.x[0], (box[1] + box[3]) / 2 - k.kf.x[1]) / max(20.0, k.kf.x[3])
        rival = cand[1][0] if len(cand) > 1 else 0.0
        if s >= self.resume_look and s - rival >= self.resume_margin and d < 0.9:
            return k
        self.ambiguous += s >= self.resume_look
        return None
