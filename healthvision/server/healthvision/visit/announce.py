"""Vizit sesli bildirimleri: ne, ne zaman, hangi oncelikle soylenir.

Bekleyen cumle KUYRUKTA ESKIMEZ: her adimda guncel durumdan adaylar uretilir, en oncelikli olani soylenir. Oncelik:
hasta monitoru > gecerli kamera olcumu > en yakin tahmin ("kesin degil" denerek) > "goruntu yetersiz" (hic deger yoksa).
"""

from __future__ import annotations

SAY = {"hr": "kalp hızı {}", "spo2": "satürasyon yüzde {}", "rr": "solunum {}", "bp": "tansiyon {} bölü {}", "map": "ortalama basınç {}", "temp": "sıcaklık {}",
       "etco2": "end-tidal karbondioksit {}"}
STEP = {"hr": 10, "spo2": 3, "rr": 6, "sys": 15, "dia": 12, "map": 12, "temp": 0.6, "etco2": 8}  # yeniden soylemeye deger degisim


def say_monitor(v: dict[str, float]) -> str:
    parts = []
    for k in ("hr", "spo2", "rr"):
        if k in v:
            parts.append(SAY[k].format(int(v[k])))
    if "sys" in v and "dia" in v:
        parts.append(SAY["bp"].format(int(v["sys"]), int(v["dia"])))
    if "map" in v:
        parts.append(SAY["map"].format(int(v["map"])))
    if "temp" in v:
        parts.append(SAY["temp"].format(str(round(v["temp"], 1)).replace(".", " virgül ")))
    if "etco2" in v:
        parts.append(SAY["etco2"].format(int(v["etco2"])))
    s = ", ".join(parts)
    return f"Hasta monitöründen okunan değerler: {s[0].upper()}{s[1:]}."


def say_camera(hr: float | None, rr: float | None) -> str:
    return "Kamera tahmini: " + ", ".join([*([f"Nabız {round(hr)}"] if hr else []), *([f"{'solunum' if hr else 'Solunum'} {round(rr)}"] if rr else [])]) + "."


def say_low(hr: float) -> str:
    return f"Kesin değil, en yakın nabız {round(hr)}."


INSUFFICIENT = "Güvenilir kamera ölçümü için görüntü yetersiz."


class Announcer:
    REPEAT_S, CHANGE_S, POOR_S, POOR_AFTER_S = 60.0, 30.0, 60.0, 15.0
    LOW_AFTER_S, LOW_REPEAT_S = 8.0, 30.0

    def __init__(self, insufficient: bool = True) -> None:
        self.insufficient = insufficient
        self.reset()

    def reset(self) -> None:
        self.focus: int | None = None
        self.focus_since = self.quiet = 0.0
        self.poor_said = -1e9
        self.said: dict[tuple, tuple[float, dict]] = {}  # (tur, numara) -> (zaman, soylenen degerler)
        self.seen: dict[int, tuple[float, int]] = {}  # hasta -> (son gecerli nabiz, ust uste kac ayri tahmin)

    def _due(self, key: tuple, now: float, v: dict[str, float]) -> bool:
        if key not in self.said:
            return True
        t, old = self.said[key]
        changed = any(k not in old or abs(old[k] - x) >= STEP.get(k, 10) for k, x in v.items())
        return changed and now - t >= self.CHANGE_S or now - t >= self.REPEAT_S and v.keys() != set()

    def step(self, now: float, focus: dict | None, monitors: dict[int, dict]) -> tuple[bool, tuple[str, str] | None]:
        """focus: odaktaki kisi (motor raporu); monitors: ekran -> dogrulanmis degerler. Doner: (iptal, (metin, ad))."""
        cancel, fid = False, focus["id"] if focus else None
        if fid is not None and fid != self.focus:
            cancel = self.focus is not None and now < self.quiet  # onceki hastanin cumlesi yeni hastaya bakarken okunmasin
            self.focus, self.focus_since = fid, now
            if cancel:
                self.quiet = now + 0.3
        if now < self.quiet:
            return cancel, None
        for sid, v in monitors.items():
            if v and self._due(("mon", sid), now, v):
                return cancel, self._say(now, ("mon", sid), v, say_monitor(v), "visit:monitor")
        if focus is None or any(monitors.values()):
            return cancel, None  # monitor okunuyorken kamera tahmini araya girmez (ekranda ayri gosterilir)
        hr, rr = focus["hr"], focus["rr"]
        v = {k: e["value"] for k, e in (("hr", hr), ("rr", rr)) if e["level"] == "valid"}
        if "hr" in v:
            old = self.seen.get(fid)
            # Ust uste iki AYRI tahmin birbirini tutmadan soylenmez
            n = 1 if old is None or abs(old[0] - v["hr"]) > 6 else old[1] + (old[0] != v["hr"] or hr["seconds"] != old[2])
            self.seen[fid] = (v["hr"], n, hr["seconds"])
            if n < 2:
                return cancel, None
        elif hr["level"] == "none":
            self.seen.pop(fid, None)
        if v and self._due(("cam", fid), now, v):
            return cancel, self._say(now, ("cam", fid), v, say_camera(v.get("hr"), v.get("rr")), "visit:camera")
        if not v and hr["value"] is not None and now - self.focus_since >= self.LOW_AFTER_S:
            t = max(self.said.get((k, fid), (-1e9,))[0] for k in ("cam", "low"))
            if now - t >= self.LOW_REPEAT_S:
                return cancel, self._say(now, ("low", fid), {}, say_low(hr["value"]), "visit:low")
            return cancel, None
        if (self.insufficient and not v and ("cam", fid) not in self.said and now - self.focus_since >= self.POOR_AFTER_S and now - self.poor_said >= self.POOR_S
                and hr["level"] == "none" and hr.get("last_valid") is None):
            self.poor_said = now
            return cancel, self._say(now, ("poor", fid), {}, INSUFFICIENT, "visit:insufficient")
        return cancel, None

    def _say(self, now: float, key: tuple, v: dict, text: str, tag: str) -> tuple[str, str]:
        self.said = {k: x for k, x in self.said.items() if now - x[0] < 600}
        self.said[key] = (now, dict(v))
        self.quiet = now + 1.0 + len(text) / 14  # ~14 harf/sn: cumle bitmeden yenisi baslamaz
        return text, tag
