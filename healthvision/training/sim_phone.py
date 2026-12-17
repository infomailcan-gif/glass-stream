"""Telefon benzeticisi: gercek sunucuya karsi uctan uca butunlesme testi.

iPhone uygulamasinin yaptigini yapar: QR ile eslesir, sertifikayi sabitler, kareleri /ingest'e yollar
(ack geri basinci), foto istegini yanitlar, sonuclari ve sesli bildirimleri dinler, soru sorar.
Sunucu acikken: python sim_phone.py
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import ssl
import sys
import time
import urllib.parse
from pathlib import Path

import cv2
import httpx
import numpy as np
import websockets

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "server"))
from make_detector_data import DS, split  # noqa: E402
from synth import composite, make_lab  # noqa: E402

PANEL = "http://127.0.0.1:8101"
OK: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, note: str = "") -> None:
    OK.append((name, bool(ok), note))
    print(("GECTI  " if ok else "KALDI  ") + name + (f"  ({note})" if note else ""), flush=True)


class Scene:
    """Arka plan uzerinde belge; elde titreme ve JPEG ile 720x1280 kare + 1080x1440 'foto' uretir."""

    def __init__(self) -> None:
        self.rng = np.random.default_rng(42)
        self.bg = cv2.imread(str(sorted((DS / "coco" / "val2017").glob("*.jpg"))[4800]))
        self.doc, self.M = None, None

    def put(self, doc) -> None:
        self.doc = doc
        if doc is not None:
            self.M = composite(cv2.resize(self.bg, (1080, 1440)), doc, np.random.default_rng(int(self.rng.integers(1e6))), scale=(0.9, 0.97), hard=0.35)[2]

    def shot(self, w: int, h: int, jitter: bool) -> bytes:
        im = cv2.resize(self.bg, (w, h))
        if self.doc is not None:
            S = np.diag([w / 1080, h / 1440, 1.0])
            J = np.float32([[1, 0, self.rng.normal(0, 2.5)], [0, 1, self.rng.normal(0, 2.5)], [0, 0, 1]]) if jitter else np.eye(3)
            H = J @ S @ self.M
            m = cv2.warpPerspective(np.full(self.doc.shape[:2], 255, np.uint8), H, (w, h))
            im = np.where(m[..., None] > 127, cv2.warpPerspective(self.doc, H, (w, h), flags=cv2.INTER_AREA), im)
        im = np.clip(im + self.rng.normal(0, 2.5, im.shape), 0, 255).astype(np.uint8)
        return cv2.imencode(".jpg", im, [cv2.IMWRITE_JPEG_QUALITY, 62 if jitter else 90])[1].tobytes()


class Phone:
    def __init__(self, host: str, port: int, fp: str) -> None:
        self.base, self.fp, self.token = f"{host}:{port}", fp, ""
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname, self.ctx.verify_mode = False, ssl.CERT_NONE  # dogrulama: parmak izi (asagida)
        self.http = httpx.AsyncClient(base_url=f"https://{self.base}", verify=self.ctx, timeout=60)
        self.events: list[tuple[float, dict]] = []
        self.scene, self.sent, self.acked, self.run, self.photos, self.photo_ok = Scene(), 0, 0, True, 0, True

    @property
    def head(self) -> dict:
        return {"Authorization": f"Bearer {self.token}"}

    async def pin(self) -> bool:
        host, port = self.base.split(":")
        _, w = await asyncio.open_connection(host, int(port), ssl=self.ctx)
        der = w.get_extra_info("ssl_object").getpeercert(True)
        w.close()
        return hashlib.sha256(der).hexdigest() == self.fp

    async def events_loop(self) -> None:
        while self.run:
            try:
                async with websockets.connect(f"wss://{self.base}/ws/mobile", ssl=self.ctx, additional_headers=self.head, max_size=2**24) as ws:
                    self.ws = ws
                    await ws.send(json.dumps({"type": "hello", "caps": ["photo", "speech"]}))
                    async for m in ws:
                        d = json.loads(m)
                        self.events.append((time.time(), d))
                        if d["type"] == "hv_capture_request":
                            asyncio.create_task(self.photo(d["id"]))
            except (OSError, websockets.WebSocketException):
                await asyncio.sleep(0.5)

    async def photo(self, cid: str) -> None:
        self.photos += 1
        await asyncio.sleep(1.2)  # gercek cihazda 1,1-1,6 sn bildirildi
        if not self.photo_ok:
            await self.ws.send(json.dumps({"type": "photo_failed", "id": cid}))
            return
        await self.http.post(f"/api/capture/{cid}/photo", content=self.scene.shot(1080, 1440, False), headers=self.head)

    async def frames_loop(self) -> None:
        while self.run:
            try:
                async with websockets.connect(f"wss://{self.base}/ingest", ssl=self.ctx, additional_headers=self.head) as ws:
                    self.fws, fly = ws, 0

                    async def acks() -> None:
                        nonlocal fly
                        async for _ in ws:
                            fly -= 1
                            self.acked += 1

                    t = asyncio.create_task(acks())
                    while self.run and not t.done():
                        if fly < 2:
                            fly += 1
                            self.sent += 1
                            jpg = await asyncio.to_thread(self.scene.shot, 720, 1280, True)
                            await ws.send(json.dumps({"type": "seq", "n": self.sent}))
                            await ws.send(jpg)
                        await asyncio.sleep(0.05)
            except (OSError, websockets.WebSocketException):
                await asyncio.sleep(0.5)

    def got(self, since: float, typ: str, **kw) -> list[tuple[float, dict]]:
        return [(t, d) for t, d in self.events if t >= since and d["type"] == typ and all(d.get(k) == v for k, v in kw.items())]

    async def wait(self, since: float, typ: str, timeout: float, **kw):
        end = time.time() + timeout
        while time.time() < end:
            if g := self.got(since, typ, **kw):
                return g[0]
            await asyncio.sleep(0.1)
        return None


async def main() -> None:
    async with httpx.AsyncClient(timeout=30) as c:
        q = urllib.parse.parse_qs(urllib.parse.urlparse((await c.get(PANEL + "/api/pairing?host=127.0.0.1")).json()["url"]).query)
        r = await c.get(PANEL + "/api/records", headers={"Origin": "http://evil.example"})
        check("Yabancı web sayfası panele erişemez", r.status_code == 401)
        r = await c.get(PANEL + "/api/records", headers={"Host": "evil.example"})
        check("DNS rebinding engellenir", r.status_code == 401)
    ph = Phone("127.0.0.1", int(q["port"][0]), q["fp"][0])
    check("Sertifika parmak izi eşleşir", await ph.pin())
    check("Jetonsuz istek reddedilir", (await ph.http.get("/api/records")).status_code == 401)
    check("Telefon kapısından eşleştirme kodu üretilemez", (await ph.http.get("/api/pairing", headers={"Authorization": "Bearer x"})).status_code == 401)
    try:
        async with websockets.connect(f"wss://{ph.base}/ingest", ssl=ph.ctx):
            check("Jetonsuz WebSocket reddedilir", False)
    except websockets.WebSocketException:
        check("Jetonsuz WebSocket reddedilir", True)
    ph.token = (await ph.http.post("/api/pair", json={"code": q["code"][0], "name": "Simülatör"})).json()["token"]
    check("Eşleştirme", bool(ph.token))
    check("Kod ikinci kez kullanılamaz", (await ph.http.post("/api/pair", json={"code": q["code"][0], "name": "x"})).status_code == 403)

    tasks = [asyncio.create_task(ph.events_loop()), asyncio.create_task(ph.frames_loop())]
    made: list[str] = []
    try:
        await asyncio.sleep(3)
        st = [d for _, d in ph.events if d["type"] == "hv_state"]
        check("Oturum başlamadan kare işlenmez", not ph.got(0, "hv_live"), f"{ph.acked} kare geldi")
        await ph.ws.send(json.dumps({"type": "session", "on": True, "source": "phone"}))
        t0 = time.time()
        await asyncio.sleep(5)
        lv = ph.got(t0, "hv_live")
        check("Belge yokken yakalama yok", lv and not ph.got(t0, "hv_capture_request"), f"{len(lv) / 5:.1f} analiz/sn")

        # 1) EKG
        rid = next(r for r in split()["test"] if r.startswith("D2"))
        scan = cv2.imread(str(DS / "ecgdb" / "D2" / rid / f"{rid}_l00.jpg"))
        t1 = time.time()
        ph.scene.put(cv2.resize(scan, None, fx=0.3, fy=0.3, interpolation=cv2.INTER_AREA))
        cap = await ph.wait(t1, "hv_event", 12, event="captured")
        rec = await ph.wait(t1, "hv_record", 90)
        check("EKG kendiliğinden algılandı ve fotoğraflandı", cap and cap[1]["cls"] == "ecg" and cap[1]["source"] == "dat_photo", f"{cap[0] - t1:.1f} sn" if cap else "yok")
        e = rec[1]["record"] if rec else {}
        made += [e["id"]] if e else []
        m = (e.get("ecg") or {}).get("measures") or {}
        check("EKG analizi telefona ulaştı", e.get("kind") == "ecg" and (bool(m.get("hr")) or e.get("status") == "needs_calibration"), f"{rec[0] - cap[0]:.1f} sn, durum {e.get('status')}, hız {m.get('hr')}, kalibrasyon {(e.get('ecg') or {}).get('calibration')}" if rec and cap else "yok")
        after = ph.got((cap or [t1])[0] + 0.1, "hv_live")
        gaps = np.diff([t for t, _ in after]) if len(after) > 3 else np.array([99])
        check("Analiz sürerken canlı görüntü durmadı", gaps.max() < 2.0, f"en uzun ara {gaps.max():.2f} sn")
        await asyncio.sleep(12)
        check("Aynı EKG'ye bakmaya devam: tek kayıt", len(ph.got(t1, "hv_record")) == 1)
        check("Sesli bildirimler", len(ph.got(t1, "hv_speak")) >= 2, " | ".join(d["text"] for _, d in ph.got(t1, "hv_speak")))

        # 2) Tahlil
        ph.scene.put(None)
        await asyncio.sleep(2.5)
        lab, truth = make_lab(np.random.default_rng(3), (1240, 1300))
        t2 = time.time()
        ph.scene.put(lab)
        rec = await ph.wait(t2, "hv_record", 60)
        L = rec[1]["record"] if rec else {}
        made += [L["id"]] if L else []
        got = {x["key"]: x for x in (L.get("lab") or {}).get("results", [])}
        good = sum(x["key"] in got and got[x["key"]]["value"] == x["value"] for x in truth)
        silent = sum(x["key"] in got and got[x["key"]]["value"] != x["value"] and got[x["key"]]["flag"] not in ("needs_review", "unreadable") for x in truth)
        check("Tahlil kendiliğinden okundu", L.get("kind") == "lab" and good >= 0.8 * len(truth) and silent == 0, f"{good}/{len(truth)} doğru, sessiz hata {silent}, toplam {rec[0] - t2:.1f} sn" if rec else "yok")
        await asyncio.sleep(10)
        check("Aynı tahlile bakmaya devam: tek kayıt", len(ph.got(t2, "hv_record")) == 1)

        # 3) Ayni sablon, farkli degerler
        import synth

        orig, vr = synth._value, np.random.default_rng(99)
        synth._value = lambda r, k: (orig(r, k), orig(vr, k))[1]
        lab2 = make_lab(np.random.default_rng(3), (1240, 1300))[0]
        synth._value = orig
        ph.scene.put(None)
        await asyncio.sleep(1.5)
        t3 = time.time()
        ph.scene.put(lab2)
        rec = await ph.wait(t3, "hv_record", 40)
        made += [rec[1]["record"]["id"]] if rec else []
        check("Aynı şablonlu farklı tahlil atlanmadı", rec is not None, f"{rec[0] - t3:.1f} sn" if rec else "kayıt açılmadı")
        ph.scene.put(None)
        await asyncio.sleep(1.5)
        t4 = time.time()
        ph.scene.put(lab2)
        await asyncio.sleep(16)
        check("Aynı tahlile geri dönüş: yeni kayıt yok", not ph.got(t4, "hv_record"), f"sessiz yeniden okuma {len(ph.got(t4, 'hv_event', event='duplicate'))}")

        # 4) Foto alinamazsa video karesi
        ph.photo_ok = False
        ph.scene.put(None)
        await asyncio.sleep(1.5)
        t5 = time.time()
        rid2 = [r for r in split()["test"] if r.startswith("D2")][5]
        ph.scene.put(cv2.resize(cv2.imread(str(DS / "ecgdb" / "D2" / rid2 / f"{rid2}_p00.jpg")), None, fx=0.3, fy=0.3, interpolation=cv2.INTER_AREA))
        cap = await ph.wait(t5, "hv_event", 15, event="captured")
        rec = await ph.wait(t5, "hv_record", 90)
        made += [rec[1]["record"]["id"]] if rec else []
        check("Fotoğraf alınamazsa video karesi kullanıldı ve işaretlendi", cap and cap[1]["source"] == "video_frame", f"durum {rec[1]['record']['status']}" if rec else "kayıt yok")
        ph.photo_ok = True

        # 5) Kopma
        t6 = time.time()
        await ph.fws.close()
        await ph.ws.close()
        await asyncio.sleep(4)
        check("Bağlantı kopunca kendiliğinden geri geldi", len(ph.got(t6 + 1, "hv_live")) > 3)

        # 6) Asistan
        out = next((x for x in got.values() if x["flag"] in ("high", "low")), None) or next(iter(got.values()))
        for q_ in (f"{out['name'].split(' (')[0]} sonucumu açıkla.", "Magnezyum sonucum kaç?" if "MG" not in got else "Ferritin sonucum kaç?", "Önceki tahlille karşılaştır.",
                   "Az önce taradığın EKG'de kalp hızı kaçtı?", "Bu sonuç normal mi, hasta mıyım?"):
            t7 = time.time()
            await ph.ws.send(json.dumps({"type": "ask", "text": q_, "history": True, "record": made[2] if "karşılaştır" in q_ and len(made) > 2 else made[0] if "EKG" in q_ else L.get("id")}))
            first = await ph.wait(t7, "hv_answer", 60, event="sentence")
            done = await ph.wait(t7, "hv_answer", 90, event="done")
            text = " ".join(d["text"] for _, d in ph.got(t7, "hv_answer", event="sentence"))
            check(f"Asistan: {q_}", first and done and done[1]["engine"] == "llm", (f"ilk cümle {first[0] - t7:.1f} sn · " if first else "") + text)
        check("Kayıt dosyası şifresi çözülüp telefona geldi", (await ph.http.get(f"/api/records/{made[0]}/files/original.jpg", headers=ph.head)).content[:2] == b"\xff\xd8")
        for f in ("pdf", "json", "csv", "zip"):
            r = await ph.http.get(f"/api/records/{made[0]}/export.{f}", headers=ph.head)
            check(f"Dışa aktarma {f.upper()}", r.status_code == 200 and len(r.content) > 40, f"{len(r.content) / 1024:.0f} KB")
        r = (await ph.http.get(f"/api/records/{made[2] if len(made) > 2 else made[0]}/compare", headers=ph.head)).json()
        check("Karşılaştırma", "rows" in r, f"{len(r['rows'])} ortak parametre; {r.get('message') or ''}")
        await ph.ws.send(json.dumps({"type": "session", "on": False}))
        await asyncio.sleep(1)
        t8 = time.time()
        await asyncio.sleep(2)
        check("Oturum durunca işleme biter", not ph.got(t8, "hv_live"))
        print("gecikme:", [d for _, d in ph.events if d["type"] == "hv_live"][-1]["latency"], "| fps:", max(d["fps"]["in"] for _, d in ph.events if d["type"] == "hv_live"), st[-1]["version"])
    finally:
        ph.run = False
        for i in made:  # test kayitlarini arsivde birakma
            await ph.http.delete(f"/api/records/{i}", headers=ph.head)
        devs = (await ph.http.get("/api/devices", headers=ph.head)).json()
        for d in devs:
            if d["name"] == "Simülatör":
                await ph.http.delete(f"/api/devices/{d['id']}", headers=ph.head)
        for t in tasks:
            t.cancel()
    bad = [n for n, ok, _ in OK if not ok]
    (DS / "sim_phone.json").write_text(json.dumps(OK, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n{len(OK) - len(bad)}/{len(OK)} geçti", "| KALAN: " + ", ".join(bad) if bad else "")


if __name__ == "__main__":
    asyncio.run(main())
