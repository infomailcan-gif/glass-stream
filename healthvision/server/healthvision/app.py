"""HealthVision Mobile API + panel.

Iki kapi:
  * 0.0.0.0:8443 (TLS)  telefon. Eslestirme disinda her istek cihaz jetonu ister.
  * 127.0.0.1:8101      bu bilgisayardaki panel. Jeton istemez ama yalnizca yerel Host/Origin kabul eder.
API dokumani: http://127.0.0.1:8101/docs
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import time
from pathlib import Path

import uvicorn
import websockets
from fastapi import Body, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import DISCLAIMER, __version__, export, hardware, modelstore
from .config import save_settings, settings
from .conversation import trend
from .explain import lab_explanation
from .hub import Hub
from .net import keep_listening
from .speech import VoiceSession

WEB = Path(__file__).resolve().parents[1] / "web"
MAX_IMAGE = 30 * 1024 * 1024
hub: Hub


@contextlib.asynccontextmanager
async def lifespan(_: FastAPI):
    hub.start()
    tasks = [asyncio.create_task(relay_client()), asyncio.create_task(state_ticker())]
    yield
    for t in tasks:
        t.cancel()
    hub.stop()


app = FastAPI(title="HealthVision AI", version=__version__, lifespan=lifespan,
              description="Yerel sağlık belgesi analiz sunucusu. " + DISCLAIMER)


# ---------------------------------------------------------------- yetki
LOCAL_HOSTS = {"127.0.0.1", "localhost"}


def _local_panel(scope, headers) -> bool:
    """Panel kapisindan ve gercekten yerel adla mi geldi? (DNS rebinding / yabanci sayfa korumasi)"""
    if (scope.get("server") or ("", 0))[1] != settings.panel_port or (scope.get("client") or ("",))[0] != "127.0.0.1":
        return False
    if headers.get("host", "").split(":")[0] not in LOCAL_HOSTS:
        return False
    org = headers.get("origin")
    return org is None or org in {f"http://{h}:{settings.panel_port}" for h in LOCAL_HOSTS}


def _authorized(scope, headers) -> bool:
    if _local_panel(scope, headers):
        return True
    a = headers.get("authorization", "")
    return a.startswith("Bearer ") and hub.devices.check(a[7:]) is not None


@app.middleware("http")
async def guard(req: Request, nxt):
    if req.url.path not in ("/api/pair", "/api/ping") and not _authorized(req.scope, req.headers):
        return JSONResponse({"detail": "Yetkisiz"}, 401)
    r = await nxt(req)
    r.headers["Cache-Control"] = "no-store"
    r.headers["X-Content-Type-Options"] = "nosniff"
    return r


@app.get("/api/ping")
def ping():
    return {"app": "healthvision", "version": __version__}


_pair_fail: list[float] = []


class PairBody(BaseModel):
    code: str = Field(max_length=100)
    name: str = Field("iPhone", max_length=60)


@app.post("/api/pair")
def pair(b: PairBody):
    now = time.time()
    _pair_fail[:] = [t for t in _pair_fail if now - t < 300]
    if len(_pair_fail) >= 10:
        raise HTTPException(429, "Çok fazla hatalı deneme; 5 dakika bekleyin")
    tok = hub.devices.pair(b.code, b.name)
    if not tok:
        _pair_fail.append(now)
        raise HTTPException(403, "Eşleştirme kodu geçersiz veya süresi dolmuş")
    return {"token": tok}


def lan_addresses() -> list[str]:
    import psutil

    out, up = [], psutil.net_if_stats()
    for name, addrs in psutil.net_if_addrs().items():
        if name in up and not up[name].isup:
            continue  # baglantisi kopmus arayuzun eski adresi QR'a girmesin
        for a in addrs:
            if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                out.append((0 if a.address.startswith("100.") else 1 if a.address.startswith("192.168.") else 2, a.address))
    return [a for _, a in sorted(out)]


@app.get("/api/pairing")
def pairing(req: Request, host: str | None = None):
    """Panelde gosterilen eslestirme QR'i (yalnizca yerel panel)."""
    if not _local_panel(req.scope, req.headers):
        raise HTTPException(403, "Yalnızca bu bilgisayardan")
    import io

    import segno

    hosts = lan_addresses()
    h = host if host in hosts else (hosts[0] if hosts else "127.0.0.1")
    url = f"healthvision://pair?host={h}&port={settings.tls_port}&fp={hub.fingerprint}&code={hub.devices.new_pairing_code()}"
    b = io.BytesIO()
    segno.make(url, error="m").save(b, kind="svg", scale=6, border=3, omitsize=True, dark="#0B1220", light="#FFFFFF")
    return {"url": url, "host": h, "hosts": hosts, "svg": b.getvalue().decode(), "expires_s": 600}


@app.get("/api/devices")
def devices():
    return hub.devices.list()


@app.delete("/api/devices/{did}")
def revoke(did: str):
    return {"ok": hub.devices.revoke(did)}


# ---------------------------------------------------------------- saglik / durum
@app.get("/api/health")
def health():
    s = hub.services()
    return {"ok": all(v.get("ready") for k, v in s.items() if k not in ("conversation", "speech_recognition", "text_to_speech", "visit")), "services": s}


@app.get("/api/health/{name}")
def health_one(name: str):
    s = hub.services().get(name)
    if s is None:
        raise HTTPException(404, "Böyle bir servis yok")
    return JSONResponse(s, 200 if s.get("ready") else 503)


@app.get("/api/status")
def status():
    return {**hub.state(), "hardware": hardware.snapshot(), "models": modelstore.status(), "addresses": lan_addresses(), "settings": settings.model_dump()}


class SettingsPatch(BaseModel):
    speech_detail: str | None = Field(None, pattern="^(short|detailed)$")
    relay_enabled: bool | None = None
    detect_fps: float | None = Field(None, ge=1, le=20)


@app.patch("/api/settings")
def patch_settings(p: SettingsPatch):
    for k, v in p.model_dump(exclude_none=True).items():
        setattr(settings, k, v)
    save_settings(settings)
    hub.push_state()
    return settings.model_dump()


# ---------------------------------------------------------------- tarama oturumu
@app.post("/api/session/start")
def session_start(source: str = "phone", mode: str | None = None):
    if source not in ("phone", "relay"):
        raise HTTPException(422, "Geçersiz kaynak")
    if mode not in (None, "ecg", "visit"):
        raise HTTPException(422, "Geçersiz mod")
    if source == "relay":
        settings.relay_enabled = True
    return hub.start_session(source, mode)


@app.post("/api/session/stop")
def session_stop():
    settings.relay_enabled = False
    hub.stop_session()
    return {"ok": True}


@app.post("/api/visit/start")
def visit_start(source: str = "phone"):
    """Vizit modu: EKG taramasi durur, gorulen kisinin nabzi olculur. Oturum yoksa baslatir."""
    if hub.session is None:
        session_start(source, "visit")
    return hub.set_visit(True)


@app.post("/api/visit/stop")
def visit_stop():
    """EKG taramasina doner; oturum surer."""
    return hub.set_visit(False)


async def _image(req: Request) -> bytes:
    data = bytearray()
    async for c in req.stream():
        data += c
        if len(data) > MAX_IMAGE:
            raise HTTPException(413, "Görüntü çok büyük")
    if not data:
        raise HTTPException(422, "Boş istek")
    return bytes(data)


@app.post("/api/capture/{cid}/photo")
async def capture_photo(cid: str, req: Request):
    """Telefon, hv_capture_request'e karsilik DAT fotografini ham JPEG olarak gonderir."""
    return {"accepted": await asyncio.to_thread(hub.photo, cid, await _image(req))}


@app.post("/api/capture/{cid}/failed")
def capture_failed(cid: str):
    hub.photo_failed(cid)
    return {"ok": True}


@app.post("/api/upload")
async def upload(req: Request, kind: str = "auto"):
    try:
        return {"capture": await asyncio.to_thread(hub.upload, await _image(req), kind)}
    except LookupError as e:
        raise HTTPException(404, str(e)) from None
    except ValueError as e:
        raise HTTPException(422, str(e)) from None
    except OverflowError as e:
        raise HTTPException(503, str(e)) from None


@app.get("/api/live.jpg")
def live_jpg():
    if not hub.last_jpeg:
        return Response(status_code=204)
    return Response(hub.last_jpeg, media_type="image/jpeg")


@app.get("/api/live.mjpg")
async def live_mjpg(req: Request):
    """Panel icin kesintisiz onizleme (MJPEG). Kareler telefondan geldigi anda iletilir, algilamayi BEKLEMEZ.

    Eskiden panel her algilama mesajinda /api/live.jpg'yi yeniden istiyordu: istek bitmeden yenisi gelince
    tarayici yarim kalan resmi atiyor, goruntu takiliyor ve algilama hizina (en cok 10 kare/sn) bagli kaliyordu.
    Yavas istemcide eski kareler atlanir: gecikme birikmez.
    """
    async def gen():
        last, idle = 0, 0.0
        hub.viewers += 1
        try:
            while not await req.is_disconnected():
                p = hub.preview
                if p is None or p[0] == last:
                    await asyncio.sleep(0.015)
                    idle += 0.015
                    if idle > 20 and hub.session is None:
                        return  # tarama kapali: baglantiyi acik tutma (panel oturum baslayinca yeniden baglanir)
                    continue
                last, idle = p[0], 0.0
                yield b"--hv\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(p[1])).encode() + b"\r\n\r\n" + p[1] + b"\r\n"
        finally:
            hub.viewers -= 1

    return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=hv")


# ---------------------------------------------------------------- kayitlar
def _rec(rid: str) -> dict:
    r = hub.archive.get(rid)
    if r is None:
        raise HTTPException(404, "Kayıt bulunamadı")
    return r


@app.get("/api/records")
def records(kind: str | None = None, subtype: str | None = None, since: float | None = None, until: float | None = None, archived: bool | None = None,
            limit: int = 50, offset: int = 0):
    return [hub.pipe.public(r) for r in hub.archive.query(kind, subtype, since, until, archived, limit, offset)]


@app.get("/api/records/{rid}")
def record(rid: str):
    r = _rec(rid)
    return {**hub.pipe.public(r), "text": r.get("text", "")}


class RecordPatch(BaseModel):
    archived: bool | None = None
    user_verified: bool | None = None
    physician_verified: bool | None = None
    physician_note: str | None = Field(None, max_length=4000)
    user_note: str | None = Field(None, max_length=4000)


@app.patch("/api/records/{rid}")
def patch_record(rid: str, p: RecordPatch):
    _rec(rid)
    r = hub.archive.patch(rid, p.model_dump(exclude_none=True))
    hub.emit({"type": "hv_record", "record": hub.pipe.public(r), "update": True})
    return hub.pipe.public(r)


@app.delete("/api/records/{rid}")
def delete_record(rid: str):
    _rec(rid)
    hub.engine.forget(rid)
    hub.archive.delete(rid)
    hub.emit({"type": "hv_deleted", "id": rid})
    return {"ok": True}


TYPES = {".jpg": "image/jpeg", ".csv": "text/csv; charset=utf-8", ".hea": "text/plain", ".dat": "application/octet-stream"}


@app.get("/api/records/{rid}/files/{name}")
def record_file(rid: str, name: str):
    if name not in hub.archive.files(rid):
        raise HTTPException(404, "Dosya yok")
    return Response(hub.archive.get_file(rid, name), media_type=TYPES.get(Path(name).suffix, "application/octet-stream"))


class Calibration(BaseModel):
    speed: float
    gain: float


@app.post("/api/records/{rid}/calibration")
async def calibrate(rid: str, c: Calibration):
    """Kagit hizi okunamadiysa kullanici onaylar; olcumler yeniden hesaplanir."""
    if c.speed not in (12.5, 25, 50, 100) or c.gain not in (5, 10, 20):
        raise HTTPException(422, "Desteklenmeyen kalibrasyon")
    r = _rec(rid)
    rows = hub.pipe.load_signal(rid)
    if r["kind"] != "ecg" or rows is None:
        raise HTTPException(409, "Bu kayıtta yeniden hesaplanabilecek sinyal yok")
    r.pop("files", None)
    await asyncio.to_thread(hub.pipe.finish_ecg, r, rows, c.model_dump())
    hub.archive.save(r)
    hub.emit({"type": "hv_record", "record": hub.pipe.public(r), "update": True})
    return hub.pipe.public(r)


class LabFix(BaseModel):
    value: str = Field(max_length=20)


@app.post("/api/records/{rid}/labs/{key}")
def verify_lab(rid: str, key: str, b: LabFix):
    """Kullanici okunan degeri belgeyle karsilastirip onaylar / duzeltir."""
    from .labs.catalog import BY_KEY, display_unit, norm_unit
    from .labs.parser import _paint, number_candidates

    r = _rec(rid)
    x = next((x for x in (r.get("lab") or {}).get("results", []) if x["key"] == key), None)
    v = number_candidates(b.value.lstrip("<>≤≥ "))
    if x is None or not v:
        raise HTTPException(422, "Parametre veya sayı geçersiz")
    p, val = BY_KEY[key], v[0]
    f = p.units.get(norm_unit(x["unit"])) if x["unit"] else None
    x.update(value=val, value_text=b.value.strip(), user_verified=True, issues=[i for i in x["issues"] if i.startswith(("ref", "unit"))],
             canonical=round(val * f, 5) if f else None, canonical_unit=display_unit(p.unit))
    lo, hi = x["ref_low"], x["ref_high"]
    x["flag"] = "no_reference" if lo is None and hi is None else "high" if hi is not None and val > hi else "low" if lo is not None and val < lo else "in_range"
    o = type("R", (), {"flag": x["flag"], "color": ""})()
    _paint(o)
    x["color"] = o.color
    r["explanation"] = lab_explanation(r["lab"])
    r.pop("files", None)
    hub.archive.save(r)
    hub.emit({"type": "hv_record", "record": hub.pipe.public(r), "update": True})
    return hub.pipe.public(r)


@app.get("/api/records/{rid}/compare")
def compare(rid: str, other: str | None = None):
    return export.compare(hub.archive, _rec(rid), _rec(other) if other else None)


@app.get("/api/trends/{key}")
def trends(key: str, record: str | None = None):
    return trend(hub.archive, key, _rec(record) if record else None)


@app.get("/api/records/{rid}/export.{fmt}")
def export_record(rid: str, fmt: str):
    r = _rec(rid)
    if fmt not in ("pdf", "json", "csv", "zip"):
        raise HTTPException(404, "Biçim yok")
    data, mime = export.render(hub.archive, r, fmt)
    return Response(data, media_type=mime, headers={"Content-Disposition": f'attachment; filename="{rid}.{fmt}"'})


# ---------------------------------------------------------------- konusma
@app.get("/api/tts")
async def tts(text: str):
    w = await hub.tts.wav(text)
    if w is None:
        raise HTTPException(503, hub.tts.error or "TTS yok")
    return Response(w, media_type="audio/wav")


async def _answer(ws_send, b: dict) -> None:
    cid = str(b.get("conversation") or "") or hub.conv.new()
    q = str(b.get("text") or "").strip()[:800]
    if not q:
        return
    await ws_send({"type": "hv_answer", "event": "question", "conversation": cid, "text": q})
    hub.answering += 1  # cevap uretilirken algilama hizi dusurulur, islemci LLM'e kalir
    try:
        async for ev in hub.conv.ask(cid, q, b.get("record"), bool(b.get("history", True))):
            await ws_send({"type": "hv_answer", "conversation": cid, **ev})
    finally:
        hub.answering -= 1


# ---------------------------------------------------------------- WebSocket'ler
async def _ws_open(ws: WebSocket) -> bool:
    if not _authorized(ws.scope, ws.headers):
        await ws.close(4401)
        return False
    await ws.accept()
    return True


@app.websocket("/ingest")
async def ingest(ws: WebSocket):
    """GlassBridge ile AYNI kare protokolu: {"type":"seq","n":N}, ardindan ikili JPEG; cevap {"type":"ack"}.

    Istege bagli "t": karenin telefondaki zamani (ms). Vizit'te nabiz bu zamana gore hesaplanir.
    """
    if not await _ws_open(ws):
        return
    hub.sources += 1
    hub.trace.log("ingest_open", sources=hub.sources)
    hub.push_state()
    seq = t_ms = None
    try:
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                break
            if (t := m.get("text")) is not None:
                with contextlib.suppress(ValueError, AttributeError):
                    d = json.loads(t)
                    if d.get("type") == "seq":
                        seq, t_ms = int(d["n"]), None
                        t_ms = float(d["t"]) if d.get("t") is not None else None
            elif (b := m.get("bytes")) and len(b) < 8 * 1024 * 1024:
                await ws.send_text('{"type":"ack"}')
                hub.on_frame(b, seq, t_ms)
                t_ms = None
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        hub.sources -= 1
        hub.trace.log("ingest_close", sources=hub.sources, received=hub.frames.received, dropped=hub.frames.dropped)
        hub.push_state()


@app.websocket("/ws/mobile")
async def ws_mobile(ws: WebSocket):
    """Olay ve komut kanali (telefon + panel)."""
    if not await _ws_open(ws):
        return
    me = {"q": asyncio.Queue(), "caps": set(), "panel": _local_panel(ws.scope, ws.headers)}
    hub.mobiles[id(me)] = me
    me["q"].put_nowait(json.dumps(hub.state(), ensure_ascii=False, default=str))

    async def pump() -> None:
        while True:
            await ws.send_text(await me["q"].get())

    async def send(o: dict) -> None:
        me["q"].put_nowait(json.dumps(o, ensure_ascii=False, default=str))

    p, asks = asyncio.create_task(pump()), set()
    try:
        while True:
            b = json.loads(await ws.receive_text())
            t = b.get("type")
            if t == "hello":
                me["caps"] = set(b.get("caps") or [])
                hub.trace.log("mobile_hello", caps=sorted(me["caps"]), panel=me["panel"], app=str(b.get("app") or "")[:40] or None)
            elif t == "status" and not me["panel"]:
                hub.client_status("phone", b)
            elif t == "ping":
                await send({"type": "pong", "t": b.get("t")})
            elif t == "ask":
                a = asyncio.create_task(_answer(send, b))
                asks.add(a)
                a.add_done_callback(asks.discard)
            elif t == "ask_cancel" and b.get("conversation"):
                hub.conv.cancel(b["conversation"])
            elif t == "conversation_new":
                await send({"type": "hv_answer", "event": "new", "conversation": hub.conv.new()})
            elif t == "session":
                session_start(b.get("source", "phone"), b.get("mode")) if b.get("on") else session_stop()
            elif t == "visit":
                visit_start() if b.get("on") else visit_stop()
            elif t == "photo_failed" and b.get("id"):
                hub.photo_failed(b["id"])
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass
    finally:
        p.cancel()
        hub.mobiles.pop(id(me), None)
        if not me["panel"]:
            hub.trace.log("mobile_bye", caps=sorted(me["caps"]))
        hub.push_state()


@app.websocket("/ws/voice")
async def ws_voice(ws: WebSocket):
    """Ses yedegi: PCM16 mono 16 kHz -> ara ve son metin. {"type":"end"} bas-konus birakildi demektir."""
    if not await _ws_open(ws):
        return
    v = VoiceSession(hub.stt)

    async def emit(kind: str) -> None:
        txt = await asyncio.to_thread(hub.stt.transcribe, v.buf.copy())
        await ws.send_text(json.dumps({"type": "hv_transcript", "final": kind == "final", "text": txt, "ms": hub.stt.last_ms}, ensure_ascii=False))
        if kind == "final":
            v.reset()

    try:
        while True:
            m = await ws.receive()
            if m["type"] == "websocket.disconnect":
                break
            if b := m.get("bytes"):
                if k := v.feed(b):
                    await emit(k)
            elif m.get("text") and json.loads(m["text"]).get("type") == "end":
                await emit("final")
    except (WebSocketDisconnect, RuntimeError, ValueError):
        pass


# ---------------------------------------------------------------- arka plan
async def relay_client() -> None:
    """Mevcut GlassBridge yayinini (node server.js /view) kaynak olarak dinle. Eski sistemde degisiklik yok."""
    while True:
        if not settings.relay_enabled or (hub.session or {}).get("source") != "relay":
            hub.relay_state = "off"
            await asyncio.sleep(0.7)
            continue
        try:
            async with websockets.connect(settings.relay_url, max_size=8 * 1024 * 1024, open_timeout=4) as ws:
                hub.relay_state = "connected"
                hub.push_state()
                while settings.relay_enabled and (hub.session or {}).get("source") == "relay":
                    try:
                        m = await asyncio.wait_for(ws.recv(), 2)
                    except asyncio.TimeoutError:
                        continue
                    if isinstance(m, bytes):
                        hub.on_frame(m, None)
        except (OSError, websockets.WebSocketException, asyncio.TimeoutError):
            hub.relay_state = "unreachable"
            hub.push_state()
            await asyncio.sleep(2)


async def state_ticker() -> None:
    while True:
        await asyncio.sleep(3)
        if hub.mobiles:
            hub.emit(await asyncio.to_thread(hub.state))


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/live.b64")
def live_b64():
    return {"jpeg": base64.b64encode(hub.last_jpeg).decode() if hub.last_jpeg else None}


@app.post("/api/ask")
async def ask_once(b: dict = Body(...)):
    """Tek seferlik soru (panel / test); akisli surum /ws/mobile uzerindedir."""
    out: list[dict] = []

    async def collect(o: dict) -> None:
        out.append(o)

    await _answer(collect, b)
    return {"text": " ".join(e["text"] for e in out if e.get("event") == "sentence"), "events": out}


async def serve() -> None:
    common = dict(log_level="warning", ws_max_size=8 * 1024 * 1024, ws_ping_interval=15, ws_ping_timeout=20)
    tls = uvicorn.Server(uvicorn.Config(app, host="0.0.0.0", port=settings.tls_port, ssl_certfile=str(hub.cert), ssl_keyfile=str(hub.cert_key), **common))
    panel = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=settings.panel_port, lifespan="off", **common))
    print(f"HealthVision AI {__version__}\n  Panel   : http://127.0.0.1:{settings.panel_port}\n  Telefon : " +
          ", ".join(f"{a}:{settings.tls_port}" for a in lan_addresses()) + "\n  Durdurmak icin Ctrl+C", flush=True)
    keep_listening(asyncio.get_running_loop(), lambda **k: hub.trace.log("accept_dropped", **k))
    t = asyncio.create_task(tls.serve())
    while not tls.started and not t.done():
        await asyncio.sleep(0.05)
    p = asyncio.create_task(panel.serve())
    await asyncio.wait({t, p}, return_when=asyncio.FIRST_COMPLETED)
    tls.should_exit = panel.should_exit = True
    await asyncio.gather(t, p, return_exceptions=True)


def main() -> None:
    global hub
    hub = Hub(settings)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve())


if __name__ == "__main__":
    import sys

    sys.modules["healthvision.app"] = sys.modules["__main__"]
    main()
