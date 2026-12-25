"""Hareketli kamera: kareler arasi genel hareket (optik akis + RANSAC) ve hekimin adim ritmi."""

from __future__ import annotations

from collections import deque

import cv2
import numpy as np


class GlobalMotion:
    """Arka plandan kamera hareketi: koseler -> Lucas-Kanade akisi -> RANSAC'li benzerlik donusumu."""

    WIDTH = 288

    def __init__(self) -> None:
        self._prev: np.ndarray | None = None
        self.hist: deque[tuple[float, float, float, float, float]] = deque(maxlen=1200)  # t, dx, dy, olcek, donme (kare genisligi orani)
        self.inliers = 0.0

    def step(self, t: float, gray: np.ndarray, people: list[np.ndarray]) -> tuple[np.ndarray | None, float]:
        """Doner: (tam cozunurlukte 2x3 donusum, hareket siddeti: genislik orani / kare)."""
        k = self.WIDTH / gray.shape[1]
        # Yumusatma: los isikta sensor gurultusu kose takibini bozuyor, sabit kamera "hareketli" gorunuyordu
        g = cv2.GaussianBlur(cv2.resize(gray, None, fx=k, fy=k, interpolation=cv2.INTER_AREA), (0, 0), 1.6)
        prev, self._prev = self._prev, g
        if prev is None or prev.shape != g.shape:
            return None, 0.0
        mask = np.full(prev.shape, 255, np.uint8)
        for b in people:  # kisiler kendi basina hareket eder: kamera hareketi yalnizca arka plandan
            x1, y1, x2, y2 = (np.asarray(b) * k).astype(int)
            mask[max(0, y1):max(0, y2), max(0, x1):max(0, x2)] = 0
        if mask.mean() < 40:
            mask[:] = 255  # kadraji kisi dolduruyor: RANSAC'a birak
        p = cv2.goodFeaturesToTrack(prev, 160, 0.01, 7, mask=mask)
        M = None
        if p is not None and len(p) >= 12:
            q, st, _ = cv2.calcOpticalFlowPyrLK(prev, g, p, None, winSize=(15, 15), maxLevel=3)
            ok = st.ravel() == 1
            if ok.sum() >= 10:
                M, inl = cv2.estimateAffinePartial2D(p[ok], q[ok], method=cv2.RANSAC, ransacReprojThreshold=1.5)
                self.inliers = float(inl.mean()) if inl is not None else 0.0
                if self.inliers < 0.35:
                    M = None
        if M is None and self._still(prev, g):
            # Duz duvar / az kose: hareket kestirilemedi ama kareler neredeyse ayni, yani kamera duruyor
            M, self.inliers = np.array([[1.0, 0, 0], [0, 1.0, 0]]), 0.0
        if M is None:
            self.hist.append((t, np.nan, np.nan, np.nan, np.nan))
            return None, 1.0  # kestirilemedi: buyuk hareket ya da bulaniklik say
        h, w = g.shape
        c = np.array([w / 2, h / 2])
        d = M[:, :2] @ c + M[:, 2] - c
        s, r = float(np.hypot(M[0, 0], M[1, 0])), float(np.arctan2(M[1, 0], M[0, 0]))
        self.hist.append((t, d[0] / w, d[1] / w, s - 1, r))
        full = M.copy()
        full[:, 2] /= k
        return full, float(np.hypot(*d) / w)

    @staticmethod
    def _still(a: np.ndarray, b: np.ndarray) -> bool:
        """Kareler 36 piksele indirilince (gurultu ortalanir) neredeyse ayni mi?"""
        z = (36, max(8, round(36 * a.shape[0] / a.shape[1])))
        return float(cv2.absdiff(cv2.resize(a, z, interpolation=cv2.INTER_AREA), cv2.resize(b, z, interpolation=cv2.INTER_AREA)).mean()) < 1.3

    def cadence(self, t0: float, t1: float) -> list[tuple[float, float]]:
        """[t0, t1] icinde kameranin periyodik salinimi (adim, bas sallama): [(dakikadaki frekans, belirginlik 0-1)].

        Yuruyen hekimin adimi 90-130/dk'dir: tam nabiz bandinin ortasi. Bu frekanslar (ve yarisi / iki kati)
        nabiz ya da solunum olarak KABUL EDILMEZ.
        """
        from .signal import RESP_BAND, bandpass, peaks_of, spectrum

        a = np.array([x for x in self.hist if t0 - 0.05 <= x[0] <= t1 + 0.05 and np.isfinite(x[1])])
        if len(a) < 30 or a[-1, 0] - a[0, 0] < 3:
            return []
        fs, out = 15.0, []
        tt = np.arange(a[0, 0], a[-1, 0], 1 / fs)
        for c, floor in ((1, 0.0012), (2, 0.0012), (4, 0.0016)):  # yatay, dusey, donme
            x = np.interp(tt, a[:, 0], a[:, c])
            y = bandpass(x, fs, 0.6, 4.0)
            if y.std() < floor:
                continue  # ritim var gibi gorunse de goruntuyu etkilemeyecek kadar kucuk
            f, p = spectrum(y, fs, 36, 240)
            out += [(b, s) for b, s in peaks_of(f, p, 2) if s > 0.28]
            if a[-1, 0] - a[0, 0] > 12:
                z = bandpass(np.cumsum(x), fs, RESP_BAND[0], RESP_BAND[1])
                if z.std() > 0.004:
                    f, p = spectrum(z, fs, RESP_BAND[0] * 60, RESP_BAND[1] * 60)
                    out += [(b, s) for b, s in peaks_of(f, p, 1) if s > 0.45]
        return out

    def level(self, t0: float, t1: float) -> float:
        """Aralikta kareler arasi ortanca kamera hareketi (genislik orani); kestirilemeyen kareler buyuk sayilir."""
        a = [np.hypot(x[1], x[2]) if np.isfinite(x[1]) else 0.05 for x in self.hist if t0 <= x[0] <= t1]
        return float(np.median(a)) if a else 0.0
