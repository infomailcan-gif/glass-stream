"""Goruntu kalitesi, belge siniri, perspektif / egiklik duzeltme ve benzerlik.

Hicbir adim uretken degildir: yalnizca geometrik donusum ve kontrast ayari yapilir, eksik
piksel "tamamlanmaz". Orijinal goruntu her zaman degismeden saklanir.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import cv2
import numpy as np

Box = tuple[float, float, float, float]  # 0-1 arasi x1,y1,x2,y2


def decode(data: bytes) -> np.ndarray | None:
    return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)


def encode_jpeg(img: np.ndarray, q: int = 92) -> bytes:
    return cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])[1].tobytes()


def crop(img: np.ndarray, box: Box, pad: float = 0.0) -> np.ndarray:
    h, w = img.shape[:2]
    bw, bh = box[2] - box[0], box[3] - box[1]
    x1, y1 = max(0, int((box[0] - bw * pad) * w)), max(0, int((box[1] - bh * pad) * h))
    x2, y2 = min(w, int((box[2] + bw * pad) * w)), min(h, int((box[3] + bh * pad) * h))
    return img[y1:max(y2, y1 + 1), x1:max(x2, x1 + 1)]


# ---------------------------------------------------------------- yon
TURNS = (None, cv2.ROTATE_90_CLOCKWISE, cv2.ROTATE_180, cv2.ROTATE_90_COUNTERCLOCKWISE)  # 0 / 90 / 180 / 270 derece (saat yonu)


def turned(img: np.ndarray, turn: int | None) -> np.ndarray:
    return img if turn is None else cv2.rotate(img, turn)


def relative_turn(img: np.ndarray, ref: np.ndarray, min_points: int = 12) -> tuple[int | None, int]:
    """`img`i, ayni sahnenin DIK cekilmis `ref` fotografiyla ayni yone getiren donus. Doner: (TURNS ogesi, dayanak nokta sayisi).

    Nokta sayisi 0 ise karar verilemedi (ortak ayrinti az). Gozlugun 12 MP fotografi algilayicinin ham yonunde
    (yan) gelebiliyor; yan duran EKG'yi algilayici yine "EKG" diye isaretliyor ama sayisallastirici okuyamiyor
    (gercek oturum 2026-12-25: 4 fotografin 4'u). Yon, az once cekilen dik yayin fotografindan bulunur:
    ORB noktalari eslestirilir, benzerlik donusumunun acisi 90'in katina yuvarlanir. Gorus acisi ya da bas
    konumu biraz farkli olsa da calisir (olcek ve kayma donusumun icinde).
    """
    orb = cv2.ORB_create(1500, fastThreshold=8)

    def feats(a: np.ndarray):
        k = 1000 / max(a.shape[:2])
        g = cv2.cvtColor(cv2.resize(a, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else a, cv2.COLOR_BGR2GRAY)
        return orb.detectAndCompute(cv2.createCLAHE(2.0, (8, 8)).apply(g), None)

    (ka, da), (kb, db) = feats(img), feats(ref)
    if da is None or db is None or len(ka) < min_points or len(kb) < min_points:
        return None, 0
    pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(da, db, k=2)
    good = [m[0] for m in pairs if len(m) == 2 and m[0].distance < 0.78 * m[1].distance]
    if len(good) < min_points:
        return None, 0
    M, mask = cv2.estimateAffinePartial2D(np.float32([ka[m.queryIdx].pt for m in good]), np.float32([kb[m.trainIdx].pt for m in good]),
                                          method=cv2.RANSAC, ransacReprojThreshold=5.0)
    n = int(mask.sum()) if M is not None and mask is not None else 0
    if n < min_points:
        return None, 0
    ang = float(np.degrees(np.arctan2(M[1, 0], M[0, 0])))  # goruntu ekseninde (y asagi) arti aci = saat yonu
    q = round(ang / 90)
    if abs(ang - 90 * q) > 20:  # 90'in katina yakin degil: eslesme guvenilmez
        return None, 0
    return TURNS[q % 4], n


# ---------------------------------------------------------------- kalite
@dataclass
class Quality:
    score: float  # 0-1 genel skor
    sharpness: float
    glare: float  # parlama orani (0 iyi)
    exposure: float
    contrast: float
    resolution: float
    reasons: list[str]

    def dict(self) -> dict:
        return asdict(self)


def _ramp(v: float, lo: float, hi: float) -> float:
    return float(np.clip((v - lo) / (hi - lo), 0, 1))


def glare_ratio(img: np.ndarray) -> float:
    """Patlamis (>=252) ve komsulugunda ayrinti kalmamis bolgelerin orani."""
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    sat = (g >= 252).astype(np.uint8)
    k = max(3, min(g.shape) // 60) | 1
    blob = cv2.morphologyEx(sat, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    return float(blob.mean())


def bright_screen(img: np.ndarray, min_area: float = 0.06) -> tuple[Box, float] | None:
    """Kadrajda icerigi patlamis parlak bir dikdortgen (monitor) var mi? Doner: (kutu, dikdortgeni doldurma orani).

    Gozluk kamerasi pozlamayi sahnenin tamamina gore ayarlar: cevre lossa, beyaz zeminli belge acik monitor
    canli yayinda tamamen patlar (gercek oturum 2026-12-25: ekran bolgesinde mavi kanalin %85'i 255, yerel
    kontrast ~0) ve algilayici hicbir sey goremez. Karar o zaman fotografa birakilir (capture.CaptureEngine).
    Olcut en parlak KANALDIR: sicak ortam isiginda ekran mavi-yesile kayar, gri ortalamasi 200'de kalir.
    """
    h, w = img.shape[:2]
    k = 160 / max(h, w)
    s = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA) if k < 1 else img
    m = cv2.morphologyEx((s.max(2) >= 250).astype(np.uint8), cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))  # gercekten doymus
    n, _, st, _ = cv2.connectedComponentsWithStats(m, 8)
    if n < 2:
        return None
    x, y, bw, bh, area = (int(v) for v in st[1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))])
    if area < min_area * m.size or area < 0.55 * bw * bh or not 0.25 < bw / max(1, bh) < 4.0:
        return None  # kucuk (tavan lambasi), daginik (yansima) ya da serit bicimli: ekran degil
    sh, sw = m.shape
    return (x / sw, y / sh, (x + bw) / sw, (y + bh) / sh), round(area / (bw * bh), 3)


def assess(img: np.ndarray) -> Quality:
    """Belge kirpintisinin kalitesi. Esikler sentetik + gercek test goruntuleriyle secildi (docs/TEST_RAPORU.md)."""
    h, w = img.shape[:2]
    resolution = _ramp(max(h, w), 350, 1100)
    k = 800 / max(h, w)
    small = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR)
    g = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
    p5, p95 = np.percentile(g, (5, 95))
    spread = float(p95 - p5)
    # Keskinlik kontrasttan bagimsiz olsun: Laplace varyansi / parlaklik yayilimi^2
    lap = cv2.Laplacian(cv2.GaussianBlur(g, (3, 3), 0), cv2.CV_32F)
    sharp_raw = float(lap.var()) / max(spread, 20.0) ** 2 * 1e4
    sharpness = _ramp(np.log10(sharp_raw + 1e-3), 0.9, 2.4)
    glare = glare_ratio(small)
    mean = float(g.mean())
    exposure = min(_ramp(mean, 35, 95), 1 - _ramp(mean, 242, 254))
    contrast = _ramp(spread, 25, 110)
    score = (0.45 * sharpness + 0.25 * resolution + 0.15 * contrast + 0.15 * exposure) * (1 - min(1.0, glare * 4))
    reasons = []
    if sharpness < 0.35:
        reasons.append("bulanik")
    if resolution < 0.35:
        reasons.append("uzak")
    if glare > 0.06:
        reasons.append("parlama")
    if exposure < 0.4:
        reasons.append("karanlik" if mean < 120 else "asiri_aydinlik")
    if contrast < 0.3:
        reasons.append("dusuk_kontrast")
    return Quality(round(score, 3), round(sharpness, 3), round(glare, 3), round(exposure, 3),
                   round(contrast, 3), round(resolution, 3), reasons)


# ---------------------------------------------------------------- belge siniri
def _order(pts: np.ndarray) -> np.ndarray:
    pts = pts.reshape(4, 2).astype(np.float32)
    s, d = pts.sum(1), np.diff(pts, axis=1).ravel()
    return np.array([pts[s.argmin()], pts[d.argmin()], pts[s.argmax()], pts[d.argmax()]], np.float32)


def find_quad(img: np.ndarray, min_area: float = 0.25) -> np.ndarray | None:
    """Kagidin dort kosesi (sol-ust, sag-ust, sag-alt, sol-alt) piksel olarak; guvenilir degilse None."""
    h, w = img.shape[:2]
    k = 640 / max(h, w)
    s = cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(s, cv2.COLOR_BGR2LAB)
    L = cv2.GaussianBlur(lab[..., 0], (7, 7), 0)
    masks = [cv2.threshold(L, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)[1]]
    edges = cv2.dilate(cv2.Canny(L, 40, 120), np.ones((3, 3), np.uint8), iterations=2)
    masks.append(edges)
    best, best_area = None, min_area * s.shape[0] * s.shape[1]
    for m in masks:
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((15, 15), np.uint8))
        for c in cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
            hull = cv2.convexHull(c)
            area = cv2.contourArea(hull)
            if area < best_area:
                continue
            for eps in (0.02, 0.035, 0.05):
                ap = cv2.approxPolyDP(hull, eps * cv2.arcLength(hull, True), True)
                if len(ap) == 4 and cv2.isContourConvex(ap):
                    q = _order(ap)
                    qa = cv2.contourArea(q)
                    sides = [np.linalg.norm(q[i] - q[(i + 1) % 4]) for i in range(4)]
                    # Dortgen konturu gercekten ortmeli, karsilikli kenarlar benzer olmali
                    if qa > 0.88 * area and min(sides[0], sides[2]) > 0.5 * max(sides[0], sides[2]) \
                            and min(sides[1], sides[3]) > 0.5 * max(sides[1], sides[3]):
                        best, best_area = q, area
                    break
    return None if best is None else best / k


def warp_quad(img: np.ndarray, quad: np.ndarray) -> np.ndarray:
    tl, tr, br, bl = quad
    W = int(round(max(np.linalg.norm(tr - tl), np.linalg.norm(br - bl))))
    H = int(round(max(np.linalg.norm(bl - tl), np.linalg.norm(br - tr))))
    dst = np.array([[0, 0], [W - 1, 0], [W - 1, H - 1], [0, H - 1]], np.float32)
    M = cv2.getPerspectiveTransform(quad.astype(np.float32), dst)
    return cv2.warpPerspective(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def rotate(img: np.ndarray, deg: float) -> np.ndarray:
    h, w = img.shape[:2]
    M = cv2.getRotationMatrix2D((w / 2, h / 2), deg, 1.0)
    c, s = abs(M[0, 0]), abs(M[0, 1])
    W, H = int(h * s + w * c), int(h * c + w * s)
    M[0, 2] += W / 2 - w / 2
    M[1, 2] += H / 2 - h / 2
    return cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def adaptive_contrast(img: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lab[..., 0] = cv2.createCLAHE(2.0, (8, 8)).apply(lab[..., 0])
    return cv2.cvtColor(lab, cv2.COLOR_LAB2BGR)


# ---------------------------------------------------------------- benzerlik
def phash(img: np.ndarray) -> int:
    """64 bit algisal ozet (DCT)."""
    g = cv2.resize(cv2.cvtColor(img, cv2.COLOR_BGR2GRAY), (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32)
    d = cv2.dct(g)[:8, :8].ravel()
    bits = d > np.median(d[1:])
    return int("".join("1" if b else "0" for b in bits), 2)


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


class Fingerprint:
    """Belgenin gorsel parmak izi: pHash + ORB noktalari + kucuk gri kopya."""

    _orb = None

    def __init__(self, img: np.ndarray) -> None:
        if Fingerprint._orb is None:
            Fingerprint._orb = cv2.ORB_create(1200, fastThreshold=8)
        k = 900 / max(img.shape[:2])
        g = cv2.cvtColor(cv2.resize(img, None, fx=k, fy=k, interpolation=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR),
                         cv2.COLOR_BGR2GRAY)
        self.gray = cv2.createCLAHE(2.0, (8, 8)).apply(g)
        self.hash = phash(img)
        kp, self.desc = Fingerprint._orb.detectAndCompute(self.gray, None)
        self.pts = np.float32([p.pt for p in kp]) if kp else np.zeros((0, 2), np.float32)

    def similarity(self, other: "Fingerprint") -> float:
        """0-1. Iki goruntu hizalanir, sonra yerel korelasyon olculur.

        Yalnizca ortak sablon (ayni hastanenin antetli kagidi) yuksek puan vermesin diye puan,
        hizalanmis bloklarin ALT ceyreginden alinir: sonuc sutunu farkliysa puan duser.
        """
        if self.desc is None or other.desc is None or len(self.pts) < 12 or len(other.pts) < 12:
            return 1.0 if hamming(self.hash, other.hash) <= 4 else 0.0
        pairs = cv2.BFMatcher(cv2.NORM_HAMMING).knnMatch(self.desc, other.desc, k=2)
        good = [m[0] for m in pairs if len(m) == 2 and m[0].distance < 0.78 * m[1].distance]
        if len(good) < 15:
            return 0.0
        H, mask = cv2.findHomography(self.pts[[m.queryIdx for m in good]], other.pts[[m.trainIdx for m in good]],
                                     cv2.RANSAC, 4.0)
        if H is None or int(mask.sum()) < 15:
            return 0.0
        oh, ow = other.gray.shape
        a = cv2.GaussianBlur(cv2.warpPerspective(self.gray, H, (ow, oh)), (5, 5), 0).astype(np.float32)
        valid = cv2.warpPerspective(np.full_like(self.gray, 255), H, (ow, oh)) > 0
        if valid.mean() < 0.4:
            return 0.0
        b = cv2.GaussianBlur(other.gray, (5, 5), 0).astype(np.float32)
        scores, n = [], 10
        for i in range(n):
            for j in range(n):
                ys, xs = slice(i * oh // n, (i + 1) * oh // n), slice(j * ow // n, (j + 1) * ow // n)
                if valid[ys, xs].mean() < 0.95:
                    continue
                pa, pb = a[ys, xs], b[ys, xs]
                if pa.std() < 12 and pb.std() < 12:
                    continue  # bos blok bilgi tasimaz
                pa, pb = pa - pa.mean(), pb - pb.mean()
                scores.append(float((pa * pb).sum() / (np.sqrt((pa**2).sum() * (pb**2).sum()) + 1e-6)))
        if len(scores) < 6:
            return 0.0
        return float(np.clip(np.percentile(scores, 25), 0, 1))
