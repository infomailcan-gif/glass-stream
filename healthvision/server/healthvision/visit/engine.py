"""Vizit motoru ("visit" isci sureci): kare -> takip -> hastaya ozel tampon -> nabiz / solunum tahmini.

Kare diske YAZILMAZ; tamponlar yalnizca bellektedir, hasta izi bitince ya da Vizit kapaninca silinir.
"""

from __future__ import annotations

import time
from collections import deque

import cv2
import numpy as np

from . import signal as sig
from .motion import GlobalMotion
from .track import ByteTracker, Track

CLIP = 128  # sinir agi girdisi
MIN_FACE = 40  # piksel; altinda ten bolgesi 20 pikselin altina iniyor
HOLD_S = 20.0  # gecerli olcum ekranda en cok bu kadar tutulur (yasi gosterilir)


class Patient:
    """Tek bir izin bagimsiz analiz tamponu. Baska izin verisi buraya HICBIR yoldan girmez."""

    def __init__(self, tid: int, t: float) -> None:
        self.id, self.born = tid, t
        self.rgb: deque = deque(maxlen=900)  # (t, 4x3 RGB: alin, iki yanak, yuzun tamami)
        self.chest: deque = deque(maxlen=1200)  # (t, gogus, karin) birikimli yer degistirme
        self.face_clip: deque = deque(maxlen=330)  # (t, 128x128 RGB)
        self.body_clip: deque = deque(maxlen=700)
        self.shift: deque = deque(maxlen=900)  # (t, yuzun kameraya gore hareketi / yuz genisligi)
        self.lm: np.ndarray | None = None
        self.skin_lm: tuple[float, int, np.ndarray] | None = None  # (t, yon, titremesi sondurulmus noktalar)
        self.face_box = self.body_box = None
        self.face_t = self.pose_t = self.want_t = -1e9
        self.turn, self.miss = 0, 0
        self.torso: tuple | None = None
        self.acc = np.zeros(2)
        self.hr, self.rr = sig.Estimate(reason="kisa"), sig.Estimate(reason="kisa")
        self.belief = sig.HrBelief()
        self.last: dict[str, tuple[float, sig.Estimate]] = {}  # son GECERLI olcum ve zamani
        self.nn: dict[str, tuple[float, float, float]] = {}  # ad -> (deger, kalite, zaman)
        self.est_t = -1e9
        self.face_px = 0.0

    def fresh_nn(self, t: float, names: tuple[str, ...], max_age: float) -> dict:
        return {k: (v[0], v[1]) for k, v in self.nn.items() if k in names and t - v[2] <= max_age}


class VisitEngine:
    def __init__(self, cfg: dict | None = None) -> None:
        from .vision import Landmarks, Yolo

        self.cfg = {"max_patients": 3, "person_every": 3, "face_model": True, "pose_model": True, **(cfg or {})}
        cv2.setNumThreads(4)
        self.yolo, self.marks = Yolo(), Landmarks(self.cfg["face_model"], self.cfg["pose_model"])
        self.reset()

    def health(self) -> dict:
        return {"frames": self.n}

    def warm(self) -> None:
        self.yolo(np.zeros((896, 504, 3), np.uint8))

    def reset(self) -> None:
        self.motion = GlobalMotion()
        self.people, self.screens = ByteTracker(), ByteTracker(keep_s=2.0, resume_s=2.0)
        self.pat: dict[int, Patient] = {}
        self.crops: dict[int, tuple[float, float, np.ndarray, np.ndarray]] = {}  # ekran -> (keskinlik, t, kirpinti, kutu)
        self.whole: tuple[float, float, np.ndarray] | None = None
        self.prev: np.ndarray | None = None
        self.n, self.focus, self.focus_t = 0, None, 0.0
        self.ms: dict[str, float] = {}
        self.t0 = None

    # ------------------------------------------------------------ kare
    def step(self, frames: list[tuple[float, bytes]]) -> dict | None:
        out = None
        for i, (t, jpeg) in enumerate(frames):
            img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
            if img is not None:
                out = self.frame(t, img, last=i == len(frames) - 1)
        return out

    def _took(self, name: str, t0: float) -> float:
        now = time.perf_counter()
        ms = (now - t0) * 1000
        self.ms[name] = round(0.9 * self.ms.get(name, ms) + 0.1 * ms, 1)
        return now

    def frame(self, t: float, img: np.ndarray, last: bool = True) -> dict | None:
        c0 = c = time.perf_counter()
        self.n += 1
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        if self.prev is not None and self.prev.shape != gray.shape:
            # Gozluk cozunurlugu kendisi degistirdi (504p <-> 360p): izler olceklenir, akis gecmisi sifirlanir
            k = gray.shape[1] / self.prev.shape[1]
            for tr in (*self.people.tracks, *self.screens.tracks):
                tr.kf.x *= k
            for p in self.pat.values():
                p.lm, p.torso, p.face_box, p.body_box, p.skin_lm = None, None, None, None, None
            self.prev = None
        M, mag = self.motion.step(t, gray, [k.box for k in self.people.tracks])
        c = self._took("motion", c)
        self.people.motion(t, M)
        self.screens.motion(t, M)
        if self.n % self.cfg["person_every"] == 1 or self.cfg["person_every"] == 1:
            from .vision import PERSON, look

            d = self.yolo(img)
            pp, ss = d[d[:, 5] == PERSON], d[d[:, 5] != PERSON]
            ppl = self.people.update(t, pp[:, :4], pp[:, 4], [look(img, b) if s >= 0.45 else None for b, s in zip(pp[:, :4], pp[:, 4])])
            # Ekran guveni dusuk olabilir (hasta monitoru COCO'da ayri sinif degil): esik asagi cekilir, kararı OCR verir
            self.screens.update(t, ss[:, :4], np.clip(ss[:, 4] * 1.8, 0, 1))
            c = self._took("person", c)
        else:
            ppl = [k for k in self.people.tracks if k.state == "active"]
        self._sync(t, ppl)
        chosen = sorted(ppl, key=lambda k: -self._weight(k, img.shape))[: self.cfg["max_patients"]]
        for i, k in enumerate(chosen):
            self._face(t, img, self.pat[k.id], k, i)
        c = self._took("face", c)
        for k in chosen:
            self._chest(t, img, gray, self.pat[k.id], k, M)
        c = self._took("chest", c)
        self._screens(t, img, gray)
        self.prev = gray
        due = [self.pat[k.id] for k in chosen if t - self.pat[k.id].est_t >= 0.7]
        if due:
            self._estimate(t, max(due, key=lambda p: t - p.est_t))  # kare basina en cok bir hasta: gecikme dagilir
            c = self._took("signal", c)
        self._pick(t, chosen, img.shape)
        self._took("total", c0)
        return self._report(t, img.shape, chosen, mag) if last else None

    def _weight(self, k: Track, shape) -> float:
        h, w = shape[:2]
        b = k.box
        area = max(0.0, (b[2] - b[0]) * (b[3] - b[1])) / (w * h)
        off = np.hypot((b[0] + b[2]) / 2 / w - 0.5, 0.6 * ((b[1] + b[3]) / 2 / h - 0.5))
        p = self.pat.get(k.id)
        return float(np.sqrt(area) * (1.2 - off) * (1.25 if p and p.lm is not None else 1.0) * (1.2 if k.id == self.focus else 1.0))

    def _sync(self, t: float, ppl: list[Track]) -> None:
        for k in ppl:
            if k.id not in self.pat:
                self.pat[k.id] = Patient(k.id, t)
        alive = {k.id for k in self.people.tracks}
        for i in [i for i in self.pat if i not in alive]:
            del self.pat[i]  # iz bitti: olcum gecmisi ve kirpintilar bellekten silinir

    def _face(self, t: float, img: np.ndarray, p: Patient, k: Track, rank: int) -> None:
        from .vision import skin_means, whole_face

        if not self.cfg["face_model"]:
            return
        h, w = img.shape[:2]
        b = k.box
        known = p.face_box is not None and t - p.face_t < 0.6
        if known:
            x1, y1, x2, y2 = p.face_box
            m = 0.45 * max(x2 - x1, y2 - y1)
            roi, turn = (x1 - m, y1 - m, x2 + m, y2 + m), p.turn
        else:
            p.miss += 1
            if p.miss % (2 + 2 * rank):  # yuzu bulunmayan kisi her karede aranmaz
                return
            bw, bh = b[2] - b[0], b[3] - b[1]
            s = min(max(bw, 0.45 * bh), bh)
            # Ayakta / oturan: bas ustte. Yatan (kutu yatay): bas uclardan birinde, yuz donuk olabilir
            opts = [((b[0] + b[2]) / 2 - 0.55 * s, b[1] - 0.08 * s, (b[0] + b[2]) / 2 + 0.55 * s, b[1] + 1.02 * s, 0)]
            if bw > 1.15 * bh or p.miss > 8:
                s = min(bh * 1.1, bw)
                opts += [(b[0], b[1], b[0] + s, b[1] + s, a) for a in (1, 3)] + [(b[2] - s, b[1], b[2], b[1] + s, a) for a in (3, 1)]
                opts += [(b[0], b[1], b[2], b[3], 0), (b[0], b[1], b[2], b[3], 2)]
            *roi, turn = opts[(p.miss // (2 + 2 * rank)) % len(opts)]
        lm = self.marks.face(img, roi, turn)
        if lm is None:
            if t - p.face_t > 0.6:
                p.lm = p.face_box = None
            return
        x1, y1 = lm.min(0)
        x2, y2 = lm.max(0)
        c = np.array([(x1 + x2) / 2, (y1 + y2) / 2])
        # Yuz baska birinin kutusuna aitse (ust uste binen kisiler) KULLANILMAZ
        owners = [q.id for q in self.people.tracks if q.state == "active" and q.box[0] <= c[0] <= q.box[2] and q.box[1] - 5 <= c[1] <= q.box[3]]
        if p.id not in owners or any(o != p.id and (q := self.pat.get(o)) is not None and q.lm is not None and np.hypot(*(q.lm.mean(0) - c)) < 0.5 * (x2 - x1)
                                     for o in owners):
            p.lm = None
            return
        box = np.array([x1, y1, x2, y2])
        if p.face_box is not None and known:
            old, s = p.face_box, max(20.0, x2 - x1)
            move = float(np.hypot(*((box[:2] + box[2:]) / 2 - (old[:2] + old[2:]) / 2)) / s)
            p.shift.append((t, move))
            box = box if move > 0.35 else 0.6 * box + 0.4 * old  # kutu titremesini sondur, hizli harekette izle
        p.lm, p.face_box, p.face_t, p.turn, p.miss = lm, box, t, turn, 0
        p.face_px = float(min(x2 - x1, y2 - y1))
        if p.face_px < MIN_FACE:
            return
        # Nokta titremesi ten bolgesini her karede oynatip sahte dalga uretir: yuz durgunken sondurulur, hareket edince izlenir
        s = lm
        if p.skin_lm is not None and t - p.skin_lm[0] < 0.6 and p.skin_lm[1] == turn:
            old = p.skin_lm[2]
            a = float(np.clip(np.median(np.hypot(*(lm - old).T)) / max(20.0, x2 - x1) / 0.04, 0.08, 1.0))
            s = a * lm + (1 - a) * old
        p.skin_lm = (t, turn, s)
        rgb, used = skin_means(img, s)
        rgb = np.vstack([rgb, whole_face(img, s)])
        if np.isfinite(rgb).all(1).sum() >= 2 and used > 0.5:
            rgb = np.where(np.isfinite(rgb), rgb, np.nanmean(rgb, 0))
            p.rgb.append((t, rgb))
        # Sinir agi girdisi: yuzun 1,5 kati kare (egitimdeki on isleme ile ayni)
        cx, cy, s = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2, 0.75 * max(box[2] - box[0], box[3] - box[1])
        p.face_clip.append((t, self._square(img, cx, cy, s, turn)))

    @staticmethod
    def _square(img: np.ndarray, cx: float, cy: float, half: float, turn: int = 0) -> np.ndarray:
        k = CLIP / (2 * half)
        M = np.array([[k, 0, CLIP / 2 - k * cx], [0, k, CLIP / 2 - k * cy]], np.float32)
        c = cv2.warpAffine(img, M, (CLIP, CLIP), flags=cv2.INTER_AREA if k < 1 else cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        c = cv2.cvtColor(c, cv2.COLOR_BGR2RGB)
        return np.ascontiguousarray(np.rot90(c, turn)) if turn else c

    def _chest(self, t: float, img: np.ndarray, gray: np.ndarray, p: Patient, k: Track, M: np.ndarray | None) -> None:
        """Gogus ve karnin dusey hareketi, kamera hareketi cikarilarak (nokta takibi)."""
        from .vision import torso

        if self.cfg["pose_model"] and t - p.want_t >= (0.35 if p.torso is None else 0.6):
            p.want_t = t
            b = k.box
            m = 0.06 * (b[3] - b[1])
            q = self.marks.pose(img, (b[0] - m, b[1] - m, b[2] + m, b[3] + m))
            z = torso(q, gray.shape) if q is not None else None
            if z is not None:
                p.torso, p.pose_t = (z if p.torso is None else tuple(0.5 * a + 0.5 * o for a, o in zip(z, p.torso))), t
            elif t - p.pose_t > 2.5:
                p.torso = None
        if p.torso is None or self.prev is None:
            return
        if M is None:
            p.chest.append((t, np.nan, np.nan))  # kamera hareketi bilinmiyor: ornek GECERSIZ
            return
        scale = max(20.0, p.torso[0][2] - p.torso[0][0])
        vals = []
        for b in p.torso:
            vals.append(self._flow(gray, b, M))
        if np.isfinite(vals[0]):
            p.acc += np.nan_to_num(np.array(vals) / scale)
            p.chest.append((t, *p.acc))
        # Govde kirpintisi (RAFT -> CliffPhys): kamera hareketiyle birlikte kayan sabit cerceve
        x1, y1, x2, y2 = p.torso[0][0], p.torso[0][1] - 0.5 * scale, p.torso[0][2], p.torso[1][3]
        want = np.array([(x1 + x2) / 2, (y1 + y2) / 2, 0.55 * max(x2 - x1, y2 - y1)])
        if p.body_box is None or np.abs(want[:2] - p.body_box[:2]).max() > 0.5 * p.body_box[2]:
            p.body_box = want
        else:
            p.body_box[:2] = M[:, :2] @ p.body_box[:2] + M[:, 2]
            p.body_box = 0.98 * p.body_box + 0.02 * want
        if not p.body_clip or t - p.body_clip[-1][0] >= 0.045:
            p.body_clip.append((t, self._square(img, *p.body_box)))

    def _flow(self, gray: np.ndarray, b: np.ndarray, M: np.ndarray) -> float:
        x1, y1, x2, y2 = (int(v) for v in b)
        if x2 - x1 < 24 or y2 - y1 < 16:
            return np.nan
        m = 12
        ox, oy = max(0, x1 - m), max(0, y1 - m)
        a, g = self.prev[oy:y2 + m, ox:x2 + m], gray[oy:y2 + m, ox:x2 + m]
        q = cv2.goodFeaturesToTrack(a[y1 - oy:y2 - oy, x1 - ox:x2 - ox], 40, 0.01, 5)
        if q is None or len(q) < 6:
            return np.nan
        q = q + np.float32([x1 - ox, y1 - oy])
        r, st, _ = cv2.calcOpticalFlowPyrLK(a, g, q, None, winSize=(15, 15), maxLevel=2)
        ok = st.ravel() == 1
        if ok.sum() < 6:
            return np.nan
        s, e = q[ok].reshape(-1, 2) + (ox, oy), r[ok].reshape(-1, 2) + (ox, oy)
        return float(np.median(e[:, 1] - (s @ M[:, :2].T + M[:, 2])[:, 1]))

    # ------------------------------------------------------------ ekranlar
    def _screens(self, t: float, img: np.ndarray, gray: np.ndarray) -> None:
        h, w = gray.shape
        live = {k.id for k in self.screens.tracks}
        self.crops = {i: v for i, v in self.crops.items() if i in live and t - v[1] < 3}
        for k in self.screens.tracks:
            if k.state != "active" or t - k.last > 0.5:
                continue
            b = k.box
            mx, my = 0.04 * (b[2] - b[0]), 0.04 * (b[3] - b[1])
            x1, y1, x2, y2 = int(max(0, b[0] - mx)), int(max(0, b[1] - my)), int(min(w, b[2] + mx)), int(min(h, b[3] + my))
            if x2 - x1 < 60 or y2 - y1 < 40:
                continue
            s = self._sharp(gray[y1:y2, x1:x2])
            if k.id not in self.crops or s > self.crops[k.id][0]:
                self.crops[k.id] = (s, t, img[y1:y2, x1:x2].copy(), np.array([x1, y1, x2, y2], float))
        s = self._sharp(gray)
        if self.whole is None or s > self.whole[0] or t - self.whole[1] > 2:
            self.whole = (s, t, img)

    @staticmethod
    def _sharp(g: np.ndarray) -> float:
        k = 240 / max(g.shape)
        return float(cv2.Laplacian(cv2.resize(g, None, fx=k, fy=k) if k < 1 else g, cv2.CV_32F).var())

    def monitor_job(self, whole: bool) -> dict | None:
        """OCR icin en keskin ekran kirpintisi (whole: ekran bulunamadiysa kadrajin tamami)."""
        if self.crops:
            i = max(self.crops, key=lambda i: self.crops[i][2].size)
            _, t, c, b = self.crops.pop(i)
        elif whole and self.whole is not None:
            _, t, c = self.whole
            i, b, self.whole = 0, np.array([0, 0, c.shape[1], c.shape[0]], float), None
        else:
            return None
        return {"screen": i, "t": t, "jpeg": cv2.imencode(".jpg", c, [cv2.IMWRITE_JPEG_QUALITY, 95])[1].tobytes(), "box": b.tolist()}

    # ------------------------------------------------------------ tahmin
    def _estimate(self, t: float, p: Patient) -> None:
        p.est_t = t
        t0 = t - sig.HrRules.window_s
        cad = self.motion.cadence(t0, t)
        if len(p.rgb) >= 10 and t - p.rgb[-1][0] < 1.0:
            a = [x for x in p.rgb if x[0] >= t0]
            tt = np.array([x[0] for x in a])
            shift = [x[1] for x in p.shift if x[0] >= t - 6]
            mot = max(self.motion.level(t - 6, t), 0.12 * float(np.median(shift)) if shift else 0.0)
            nn = p.fresh_nn(t, ("rhythmformer",), 6)
            p.hr = sig.heart_rate(tt, np.array([x[1] for x in a]), cad, mot, nn)
            p.belief.update(t, p.hr, nn.get("rhythmformer"))
            p.belief.fill(p.hr)
        else:
            p.hr = sig.Estimate(reason="yuz_yok" if p.lm is None else "uzak" if p.face_px < MIN_FACE else "isik")
        c = [x for x in p.chest if x[0] >= t - 30]
        if len(c) >= 30 and t - c[-1][0] < 1.5:
            a = np.array(c)
            ok = np.isfinite(a[:, 1])
            p.rr = sig.respiration(a[ok, 0], a[ok, 1:], self.motion.cadence(t - 30, t), self.motion.level(t - 15, t),
                                   p.fresh_nn(t, ("bigsmall", "cliffphys"), 10))
            if p.rr.value is None and p.rr.reason in ("zayif_sinyal", "az_dongu"):
                p.rr.value, p.rr.level, p.rr.confidence = round(p.rr.best, 1), "low", min(0.3, p.rr.confidence)
        else:
            p.rr = sig.Estimate(reason="govde_yok")
        for k, e in (("hr", p.hr), ("rr", p.rr)):
            if e.level == "valid":
                p.last[k] = (t, e)

    def neural_job(self) -> dict | None:
        """Odaktaki hastanin sinir agi girdileri (yalnizca kesintisiz son bolum)."""
        p = self.pat.get(self.focus) if self.focus is not None else None
        if p is None:
            return None
        out: dict = {"patient": p.id}
        for name, clip, sec, gap in (("face", p.face_clip, 11.0, 0.45), ("body", p.body_clip, 21.0, 0.6)):
            if len(clip) < 40:
                continue
            tt = np.array([x[0] for x in clip])
            s = sig.segments(tt, gap, 5.0)
            if not s or s[-1].stop != len(tt):
                continue
            s = s[-1]
            i = [j for j in range(s.start, s.stop) if tt[j] >= tt[-1] - sec]
            if tt[i[-1]] - tt[i[0]] >= 5.4:
                out[name] = (tt[i], np.stack([clip[j][1] for j in i]))
        return out if len(out) > 1 else None

    def neural_result(self, patient: int, res: dict) -> None:
        """Sonuc yalnizca hala izlenen AYNI hastaya yazilir."""
        p = self.pat.get(patient)
        if p is not None:
            t = self.motion.hist[-1][0] if self.motion.hist else 0.0
            p.nn.update({k: (v[0], v[1], t) for k, v in res.items()})

    # ------------------------------------------------------------ odak ve rapor
    def _pick(self, t: float, chosen: list[Track], shape) -> None:
        """Hekimin baktigi hasta. Kisa bakislarda degismez (0,8 sn)."""
        face = [k for k in chosen if self.pat[k.id].lm is not None] or chosen
        best = max(face, key=lambda k: self._weight(k, shape)).id if face else None
        if best == self.focus:
            self.focus_t = t
        elif self.focus not in {k.id for k in chosen} and (best is not None or t - self.focus_t > 1.5) or t - self.focus_t > 0.8:
            self.focus, self.focus_t = best, t

    def _report(self, t: float, shape, chosen: list[Track], mag: float) -> dict:
        from .vision import DRAW, SKIN

        h, w = shape[:2]
        nb = lambda b: [round(float(np.clip(v, 0, 1)), 4) for v in (b[0] / w, b[1] / h, b[2] / w, b[3] / h)]  # noqa: E731
        pts = lambda a: [[round(float(x) / w, 4), round(float(y) / h, 4)] for x, y in a]  # noqa: E731
        people = []
        for k in chosen:
            p = self.pat[k.id]
            show = p.lm is not None and t - p.face_t < 0.3
            d = {"id": k.id, "box": nb(k.box), "conf": round(k.conf, 2), "focus": k.id == self.focus, "resumed": k.resumed, "seen_s": round(t - p.born, 1),
                 "face": nb(p.face_box) if show else None, "face_px": round(p.face_px) if show else None,
                 "landmarks": pts(p.lm[DRAW]) if show else [], "skin": [pts(cv2.convexHull(p.lm[i].astype(np.float32))[:, 0]) for i in SKIN] if show else [],
                 "torso": [nb(b) for b in p.torso] if p.torso is not None else []}
            for name, e in (("hr", p.hr), ("rr", p.rr)):
                x, last = e.dict(), p.last.get(name)
                x["age_s"] = 0.0 if e.level == "valid" else None
                if e.level != "valid" and last and t - last[0] <= HOLD_S:
                    x["last_valid"], x["age_s"] = last[1].value, round(t - last[0], 1)
                d[name] = x
            people.append(d)
        return {"t": t, "size": [w, h], "people": people, "focus": self.focus, "motion": round(mag, 4), "others": max(0, len(self.pat) - len(chosen)),
                "screens": [{"id": k.id, "box": nb(k.box), "conf": round(k.conf, 2)} for k in self.screens.tracks if k.state == "active"], "ms": self.ms}
