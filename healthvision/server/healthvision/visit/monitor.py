"""Hasta monitoru okuma: yazi kutulari -> etiketli yasamsal degerler + ust uste okumayla dogrulama.

Ilkeler:
  * ETIKETSIZ SAYI HICBIR ZAMAN deger sayilmaz (saat, yatak no, alarm siniri...).
  * En az iki farkli yasamsal etiket degeriyle bulunmadan ekran "hasta monitoru" sayilmaz.
  * Deger, kisa arayla iki tutarli okumadan sonra dogrulanmis olur; yalnizca o zaman seslendirilir.
  * Degerler EKRANA aittir. Hangi hastaya ait oldugu goruntuden kanitlanamaz: hastaya ATANMAZ.
"""

from __future__ import annotations

import re
import unicodedata

import cv2
import numpy as np

NAMES = {"hr": "Kalp hızı", "spo2": "SpO2", "rr": "Solunum", "sys": "Sistolik", "dia": "Diyastolik", "map": "Ortalama basınç", "temp": "Sıcaklık", "etco2": "EtCO2"}
UNITS = {"hr": "/dk", "spo2": "%", "rr": "/dk", "sys": "mmHg", "dia": "mmHg", "map": "mmHg", "temp": "°C", "etco2": "mmHg"}
RANGE = {"hr": (20, 300), "spo2": (40, 100), "rr": (3, 80), "sys": (40, 280), "dia": (15, 180), "map": (20, 220), "temp": (28, 43), "etco2": (5, 100)}
SAME = {"hr": 6, "spo2": 2, "rr": 4, "sys": 4, "dia": 4, "map": 4, "temp": 0.3, "etco2": 4}  # iki okuma arasi kabul edilen fark

# Etiketler (Turkce harfler sadelestirilmis, buyuk harf). Uzun olan once denenir.
LABELS = [
    ("etco2", r"ET\s*C[O0]\s*[2Z]|C[O0]2"), ("spo2", r"S[PA]?[O0][2Z]|%\s*SP[O0]2|SATURASYON|SAT"), ("bp", r"NIBP|NBP|ABP|IBP|ART|TANSIYON|KAN BASINCI|TA|KB"),
    ("map", r"MAP|OAB|MEAN"), ("temp", r"TEMP|SICAKLIK|ATES|T[12]|TCORE|TSKIN"), ("rr", r"RESP|RR|SOLUNUM|AWRR|SS"),
    ("hr", r"HR|KH|KAH|KALP HIZI|NABIZ|ECG|EKG|HEART RATE"), ("pr", r"PR|PULSE"),
]
_LABEL = [(k, re.compile(rf"^(?:{p})(?![A-Z])")) for k, p in LABELS]
_NUM = re.compile(r"^(\d{1,3}(?:[.,]\d)?)$")
_BP = re.compile(r"(\d{2,3})\s*[/|]\s*(\d{2,3})(?:\s*[(\[]?\s*(\d{2,3})\s*[)\]]?)?")
_NOISE = re.compile(r"BPM|/?\s*MIN|/?\s*DK|MM\s*HG|RPM|ADULT|%|°\s*C|ºC")


def fold(s: str) -> str:
    s = s.replace("ı", "i").replace("İ", "I")
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().upper()


def _hue(img: np.ndarray | None, b) -> float | None:
    """Yazinin rengi (derece); beyaz / gri yazida None. Monitorlerde etiket ve degeri ayni renktedir."""
    if img is None:
        return None
    c = img[max(0, int(b[1])):int(b[3]) + 1, max(0, int(b[0])):int(b[2]) + 1]
    if c.size < 30:
        return None
    hsv = cv2.cvtColor(c, cv2.COLOR_BGR2HSV).reshape(-1, 3).astype(float)
    m = (hsv[:, 1] > 90) & (hsv[:, 2] > max(90.0, 0.6 * np.percentile(hsv[:, 2], 97)))
    if m.mean() < 0.04:
        return None
    a = hsv[m, 0] * 2 * np.pi / 180
    return float(np.degrees(np.arctan2(np.sin(a).mean(), np.cos(a).mean())) % 360)


def _tokens(words, img) -> tuple[list[dict], list[dict], list[dict]]:
    labels, nums, bps = [], [], []
    for w in words:
        if w.score < 0.6:
            continue
        raw, b = fold(w.text), w.box
        if re.search(r"\d\s*:\s*\d", raw) or re.search(r"\d{1,2}[./-]\d{1,2}[./-]\d{2,4}", raw):
            continue  # saat / tarih
        s = raw
        for k, rx in _LABEL:
            m = rx.match(s)
            if m:
                labels.append({"k": k, "b": b, "h": w.h, "hue": _hue(img, b), "text": raw})
                s = s[m.end():].strip(" :=-.")
                break
        bp = _BP.search(s)
        rest = _NOISE.sub("", s).strip(" :=()[]")
        # Etiketle ayni kutuda okunan deger ("HR 108"): kutu iki parcaya bolunmez, etikete dogrudan baglanir
        own = labels[-1] if len(s) < len(raw) and labels and labels[-1]["b"] is b else None
        if bp:
            bps.append({"v": tuple(int(x) if x else None for x in bp.groups()), "b": b, "h": w.h, "hue": _hue(img, b), "own": own, "score": w.score})
        elif m := _NUM.match(rest):
            nums.append({"v": float(m[1].replace(",", ".")), "b": b, "h": w.h, "hue": _hue(img, b), "own": own, "score": w.score, "paren": raw.startswith("(")})
        elif own is None and re.fullmatch(r"[(\[]\s*\d{2,3}\s*[)\]]", raw):
            nums.append({"v": float(re.sub(r"\D", "", raw)), "b": b, "h": w.h, "hue": _hue(img, b), "own": None, "score": w.score, "paren": True})
    return labels, nums, bps


def _cost(lb: dict, n: dict) -> float:
    """Etiket - deger yakinligi (deger yazi yuksekligi biriminde). Deger etiketin saginda ya da altinda olur."""
    if n["own"] is lb:
        return 0.0
    if n["own"] is not None:
        return 99.0
    a, b, H = lb["b"], n["b"], max(n["h"], lb["h"])
    dx, dy = max(b[0] - a[2], a[0] - b[2], 0) / H, max(b[1] - a[3], a[1] - b[3], 0) / H
    cy = ((b[1] + b[3]) - (a[1] + a[3])) / 2 / H
    if b[2] < a[0] or cy < -0.75 or dx > 2.6 or dy > 0.9 or (dx > 0.8 and dy > 0.25):
        return 99.0
    if n["h"] < 1.15 * lb["h"]:
        return 99.0 if dx > 1.2 or dy > 0.3 else 2.5  # etiketten kucuk / esit yazi cogunlukla alarm siniridir
    c = dx + 1.2 * dy + 0.25 * abs(cy - 0.3)
    if lb["hue"] is not None and n["hue"] is not None:
        d = abs(lb["hue"] - n["hue"])
        c += 1.6 * (min(d, 360 - d) > 35)
    return c


def parse(words, img: np.ndarray | None = None) -> dict:
    """Doner: {"monitor": bool, "values": {ad: {"value", "score", "box"}}, "labels": [...]}. Suphede deger YOK sayilir."""
    labels, nums, bps = _tokens(words, img)
    out: dict[str, dict] = {}

    def put(k: str, v: float, n: dict) -> None:
        lo, hi = RANGE[k]
        if lo <= v <= hi and (k not in out or n["h"] > out[k]["h"]):
            out[k] = {"value": int(v) if k != "temp" else round(v, 1), "score": round(float(n["score"]), 2), "box": [float(x) for x in n["b"]], "h": n["h"]}

    bl = [x for x in labels if x["k"] == "bp"]
    for n in bps:
        s, d, m = n["v"]
        c = min((_cost(x, n) for x in bl), default=99.0)
        if c > 3 or s <= d + 5:
            continue
        put("sys", s, n)
        put("dia", d, n)
        if m is None:  # parantez icindeki ortalama ayri kutuda okunmus olabilir: basincin hemen sagi / alti
            near = [q for q in nums if q["paren"] and abs((q["b"][0] + q["b"][2]) / 2 - (n["b"][0] + n["b"][2]) / 2) < 3 * n["h"]
                    and -0.5 * n["h"] < q["b"][1] - n["b"][1] < 2.2 * n["h"]]
            if len(near) == 1:
                m, near[0]["used"] = int(near[0]["v"]), True
        if m is not None and d < m < s:
            put("map", m, n)
    pairs = sorted(((_cost(x, n), i, j) for i, x in enumerate(labels) if x["k"] != "bp" for j, n in enumerate(nums) if not n.get("used") and not n["paren"]), key=lambda x: x[0])
    ul, un = set(), set()
    for c, i, j in pairs:
        if c > 3.2 or i in ul or j in un:
            continue
        k, v = labels[i]["k"], nums[j]["v"]
        if k != "temp" and v != int(v):
            continue
        # Ayni etikete neredeyse esit yakinlikta, benzer boyda baska bir FARKLI sayi varsa belirsizdir: okunmaz
        rivals = [q for q in pairs if q[1] == i and q[2] != j and q[2] not in un and q[0] - c < 0.25 and nums[q[2]]["h"] > 0.8 * nums[j]["h"] and nums[q[2]]["v"] != v]
        lo, hi = RANGE["hr" if k == "pr" else k]
        if not lo <= v <= hi:
            continue
        ul.add(i)
        if rivals:
            continue
        un.add(j)
        if k == "pr":
            if "hr" not in out and not any(x["k"] == "hr" for x in labels):
                put("hr", v, nums[j])
        else:
            put(k, v, nums[j])
    if "map" in out and "sys" in out and not out["dia"]["value"] < out["map"]["value"] < out["sys"]["value"]:
        del out["map"]
    kinds = {("bp" if k in ("sys", "dia", "map") else k) for k in out}
    for v in out.values():
        del v["h"]
    return {"monitor": len(kinds) >= 2, "values": out if len(kinds) >= 2 else {}, "labels": sorted({x["k"] for x in labels})}


class Readings:
    """Bir ekranin ardisik okumalari -> dogrulanmis degerler."""

    CONFIRM_S, KEEP_S = 8.0, 15.0

    def __init__(self) -> None:
        self.last: dict[str, tuple[float, float]] = {}  # son ham okuma: (zaman, deger)
        self.ok: dict[str, tuple[float, float]] = {}  # dogrulanmis: (goruntu zamani, deger)

    def add(self, t: float, values: dict[str, dict]) -> None:
        for k, v in values.items():
            x, prev = v["value"], self.last.get(k)
            if prev and 0 < t - prev[0] <= self.CONFIRM_S and abs(prev[1] - x) <= SAME[k]:
                self.ok[k] = (t, x)
            self.last[k] = (t, x)

    def view(self, now: float) -> dict[str, dict]:
        """Ekrana: dogrulanmis degerler + yasi. Eskiyen deger GOSTERILMEZ, normal degerle doldurulmaz."""
        out = {}
        for k in NAMES:
            if k in self.ok and now - self.ok[k][0] <= self.KEEP_S:
                out[k] = {"value": self.ok[k][1], "age_s": round(now - self.ok[k][0], 1), "confirmed": True}
            elif k in self.last and now - self.last[k][0] <= 4:
                out[k] = {"value": self.last[k][1], "age_s": round(now - self.last[k][0], 1), "confirmed": False}
        return out
