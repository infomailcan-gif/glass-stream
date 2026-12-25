"""Vizit modu: sinyal kurallari, monitor ayristirma, takip, anons, EKG kilidi. Model dosyasi gerektirmez."""

from types import SimpleNamespace

import numpy as np

from healthvision.config import VisitSettings
from healthvision.labs.parser import Word
from healthvision.visit import signal as sig
from healthvision.visit.announce import INSUFFICIENT, Announcer
from healthvision.visit.monitor import Readings, parse
from healthvision.visit.service import FrameClock, VisitService
from healthvision.visit.track import ByteTracker


def skin(bpm: float, sec: float = 14, fps: float = 15, amp: float = 0.006, noise: float = 0.0008):
    rng = np.random.default_rng(1)
    t = np.sort(np.arange(0, sec, 1 / fps) + rng.uniform(-0.012, 0.012, int(np.ceil(sec * fps))))
    p = np.sin(2 * np.pi * bpm / 60 * t)[:, None, None] * np.array([0.33, 1.0, 0.55]) * amp
    return t, np.array([150.0, 110, 90]) * (1 + p + rng.normal(0, noise, (len(t), 3, 3)))


def test_heart_rate_follows_real_pulse_and_refuses_noise():
    for bpm in (58, 84, 132):
        e = sig.heart_rate(*skin(bpm))
        assert e.level == "valid" and abs(e.value - bpm) <= 3 and e.wave
    e = sig.heart_rate(*skin(80, amp=0.0))
    assert e.level != "valid"


def test_no_number_when_short_moving_or_in_step_rhythm():
    t, x = skin(100)
    assert sig.heart_rate(t[t < 2], x[t < 2]).value is None
    e = sig.heart_rate(t[t < 4], x[t < 4])
    assert e.level != "valid"  # 2-5 sn'lik sonuc en fazla on tahmindir
    assert sig.heart_rate(t, x, motion=0.1).reason == "hareket"
    e = sig.heart_rate(t, x, cadence=[(101, 0.6)])
    assert e.value is None and e.reason == "adim"
    assert sig.heart_rate(t, x, nn={"rhythmformer": (60, 0.8)}).level == "preliminary"  # model uyusmuyor


def test_nearest_estimate_is_low_confidence_and_from_the_signal():
    for bpm in (64, 138):  # normal nabza cekilmez
        b, (t, x) = sig.HrBelief(), skin(bpm, 30, amp=0.0012, noise=0.0012)
        for now in np.arange(8, 30, 0.7):
            k = (t <= now) & (t > now - 14)
            e = sig.heart_rate(t[k], x[k], motion=0.1)  # gecerli olcum yolu kapali
            assert e.value is None
            b.update(now, e)
            b.fill(e)
        assert e.level == "low" and abs(e.value - bpm) <= 4 and e.confidence <= 0.3 and e.reason == "hareket"
    e = sig.heart_rate(t[:8], x[:8])
    assert b.fill(e).value is None  # yeni goruntu yoksa eski tahmin tekrarlanmaz


def test_low_estimate_is_spoken_as_uncertain():
    a = Announcer()
    assert a.step(0, person(1, 88, "low"), {})[1] is None
    assert a.step(9, person(1, 88, "low"), {})[1] == ("Kesin değil, en yakın nabız 88.", "visit:low")
    assert a.step(20, person(1, 90, "low"), {})[1] is None and a.step(40, person(1, 90, "low"), {})[1][1] == "visit:low"


def test_gap_is_not_stitched():
    t, x = skin(90)
    t = t.copy()
    t[len(t) // 2:] += 5
    assert len(sig.segments(t)) == 2


def w(text, x, y, h, width=None):
    return Word(text, 0.95, (x, y, x + (width or 0.6 * h * len(text)), y + h), 0.0)


def test_monitor_values_need_labels():
    words = [w("HR", 10, 10, 14), w("108", 40, 12, 50), w("SpO2", 10, 90, 14), w("96", 60, 92, 50), w("RESP", 10, 170, 14), w("24", 60, 172, 50),
             w("NIBP", 10, 250, 14), w("128/76", 60, 252, 40), w("(93)", 90, 300, 26), w("14:32:08", 300, 5, 40), w("120", 300, 100, 14), w("50", 300, 120, 14)]
    r = parse(words)
    v = {k: x["value"] for k, x in r["values"].items()}
    assert r["monitor"] and v == {"hr": 108, "spo2": 96, "rr": 24, "sys": 128, "dia": 76, "map": 93}


def test_clock_and_unlabelled_numbers_are_not_vitals():
    assert parse([w("12:45:10", 10, 10, 60), w("108", 10, 100, 60), w("96", 10, 200, 60)]) == {"monitor": False, "values": {}, "labels": []}
    assert not parse([w("HR", 10, 10, 14), w("108", 40, 12, 50)])["monitor"]  # tek deger hasta monitoru kaniti degil


def test_reading_is_confirmed_only_by_second_consistent_read():
    r = Readings()
    r.add(0, {"hr": {"value": 108}})
    assert not r.view(0.5)["hr"]["confirmed"]
    r.add(1, {"hr": {"value": 180}})
    assert not r.view(1.5)["hr"]["confirmed"]
    r.add(2, {"hr": {"value": 179}})
    assert r.view(2.5)["hr"] == {"value": 179, "age_s": 0.5, "confirmed": True} and r.view(60) == {}


def person(i, hr=None, level="none", sec=9.0, **kw):
    return {"id": i, "hr": {"value": hr, "level": level, "seconds": sec, **kw}, "rr": {"value": None, "level": "none"}}


def test_announcer_priority_repeat_and_patient_change():
    a = Announcer()
    assert a.step(0, person(1, 90, "preliminary"), {})[1] is None  # on tahmin seslendirilmez
    assert a.step(1, person(1, 90, "valid"), {})[1] is None  # tek tahmin yetmez
    assert a.step(2, person(1, 91, "valid"), {})[1] == ("Kamera tahmini: Nabız 91.", "visit:camera")
    assert a.step(20, person(1, 92, "valid", 10), {})[1] is None  # her karede yinelenmez
    text = a.step(21, person(1, 92, "valid", 11), {5: {"hr": 108, "spo2": 96, "rr": 24}})[1][0]
    assert text == "Hasta monitöründen okunan değerler: Kalp hızı 108, satürasyon yüzde 96, solunum 24."
    assert a.step(22, person(2), {})[0] is True  # hasta degisti: suren cumle iptal
    assert a.step(60, person(2), {})[1] == (INSUFFICIENT, "visit:insufficient") and a.step(70, person(2), {})[1] is None


def test_tracks_stay_separate_and_unclear_return_gets_new_id():
    tr, look = ByteTracker(), np.ones(8) / 8
    for i in range(6):
        out = tr.update(i / 5, [[0, 0, 100, 300], [300, 0, 400, 300]], [0.9, 0.9], [look, look])
        tr.motion((i + 1) / 5, None)
    assert {k.id for k in out} == {1, 2}
    for i in range(6, 12):
        tr.motion(i / 5, None)
        tr.update(i / 5, [], [], [])
    for i in range(12, 16):  # iki kayip aday ayni giysi renginde: hangisi oldugu belirsiz
        tr.motion(i / 5, None)
        out = tr.update(i / 5, [[150, 0, 250, 300]], [0.9], [look])
    assert out and out[0].id == 3


def test_frame_clock_removes_network_jitter():
    c, rng = FrameClock(), np.random.default_rng(0)
    t = np.array([c(100 + i / 15 + 0.1 + rng.uniform(0, 0.05), (i / 15 + 7) * 1000) for i in range(100)])
    assert np.abs(np.diff(t[30:]) - 1 / 15).max() < 0.012 and c.source == "telefon"


def test_queue_is_bounded_and_drops_oldest():
    off = SimpleNamespace(state="stopped", call=None)
    s = VisitService(VisitSettings(queue_frames=4), off, lambda m: None, lambda a, b: None, lambda: None, lambda *a, **k: None)
    s.on_frame(b"x", 1.0)
    assert not s._q  # Vizit kapaliyken kare tutulmaz
    s.on = True
    for i in range(10):
        s.on_frame(bytes([i]), 1.0 + i)
    assert [j for _, j in s._q] == [bytes([i]) for i in range(6, 10)] and s.dropped == 6


def test_ecg_is_locked_out_during_visit():
    from healthvision.hub import Hub

    got, said = [], []
    h = SimpleNamespace(mode="visit", session={"source": "phone"}, mobiles={1: {"caps": {"photo"}}}, ingest_times=[], preview=None, last_jpeg=None,
                        visit=SimpleNamespace(on_frame=lambda *a: got.append(a)), frames=SimpleNamespace(put=lambda *a: said.append("EKG kuyrugu")),
                        trace=SimpleNamespace(log=lambda *a, **k: None), pipe=SimpleNamespace(submit=lambda c: said.append("analiz")), emit=lambda m: said.append(m), _said={})
    Hub.on_frame(h, b"j", 1, 5.0)
    assert len(got) == 1 and got[0][0] == b"j" and got[0][2] == 5.0
    assert Hub._can_photo(h) is False and Hub.photo(h, "ecg-1", b"x") is False
    Hub._on_capture(h, None)
    Hub.speak(h, "EKG algılandı.")
    assert said == []
    h.mode = "ecg"
    Hub.on_frame(h, b"j", 2)
    assert said == ["EKG kuyrugu"] and len(got) == 1 and Hub._can_photo(h) is True
