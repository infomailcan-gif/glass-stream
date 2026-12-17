"""Speech Recognition Service (ufakzeka-kulak, sherpa-onnx) ve Text-to-Speech Service (Windows Tolga).

Telefonda Apple'in cihaz ustu Turkce tanimasi varsa o kullanilir (ses telefondan cikmaz). Yoksa
telefon sesi TLS ile buraya gonderir; tanima tamamen bu bilgisayarda yapilir.
"""

from __future__ import annotations

import asyncio
import threading
import time

import numpy as np

from .config import MODELS

SR = 16000

# Tanima modelinin sik karistirdigi tibbi terimler. Yalnizca harf farki cok kucukse duzeltilir.
TERMS = ("troponin", "hemogram", "hemoglobin", "kalsiyum", "potasyum", "sodyum", "magnezyum", "kreatinin", "trigliserid", "kolesterol", "lökosit",
         "trombosit", "eritrosit", "hematokrit", "bilirubin", "albumin", "parathormon", "biyokimya", "derivasyon", "taşikardi", "bradikardi",
         "fibrilasyon", "referans", "tahlil", "glukoz", "ferritin", "vitamin")
PHRASES = (("e ke ge", "EKG"), ("e ka ge", "EKG"), ("eke ge", "EKG"), ("eka ge", "EKG"), ("ekage", "EKG"), ("ekege", "EKG"), ("ekliği", "EKG'yi"),
           ("ku er es", "QRS"), ("kü er es", "QRS"), ("kuyeres", "QRS"), ("küeres", "QRS"), ("ku te ce", "QTc"), ("kü te", "QT"), ("te se ha", "TSH"),
           ("ce re pe", "CRP"), ("el de el", "LDL"), ("ha de el", "HDL"))


def _distance(a: str, b: str) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[-1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def medicalize(text: str) -> str:
    import re

    for a, b in PHRASES:
        text = re.sub(rf"\b{a}(?=\b|')", b, text, flags=re.I)
    out = []
    for w in text.split(" "):
        low = w.lower()
        for t in TERMS:
            head = low[: len(t)]
            if len(head) == len(t) and head != t and head[0] == t[0] and _distance(head, t) <= (1 if len(t) < 9 else 2):
                w = (t.capitalize() if w[0].isupper() else t) + w[len(t):]
                break
        out.append(w)
    return " ".join(out)


class SpeechToText:
    def __init__(self) -> None:
        self._rec, self._lock, self.error, self.last_ms = None, threading.Lock(), None, None

    def load(self) -> None:
        with self._lock:
            if self._rec is not None:
                return
            import sherpa_onnx

            d = MODELS / "stt"
            self._rec = sherpa_onnx.OfflineRecognizer.from_transducer(
                encoder=str(d / "encoder.int8.onnx"), decoder=str(d / "decoder.int8.onnx"), joiner=str(d / "joiner.int8.onnx"), tokens=str(d / "tokens.txt"),
                num_threads=4, sample_rate=SR, feature_dim=80, model_type="nemo_transducer")

    def transcribe(self, pcm: np.ndarray) -> str:
        """pcm: float32 mono 16 kHz, -1..1"""
        if len(pcm) < SR // 4:
            return ""
        self.load()
        t0 = time.perf_counter()
        with self._lock:
            s = self._rec.create_stream()
            # Model karti: sherpa-onnx on ucunda giris 8 ile carpilmali; kenarlarda sessizlik payi
            x = np.concatenate([np.zeros(SR // 5, np.float32), pcm.astype(np.float32), np.zeros(SR // 3, np.float32)]) * 8
            s.accept_waveform(SR, x)
            self._rec.decode_stream(s)
            text = medicalize(s.result.text.strip())
        self.last_ms = int((time.perf_counter() - t0) * 1000)
        return text

    def health(self) -> dict:
        return {"ready": self._rec is not None, "error": self.error, "last_ms": self.last_ms}


class VoiceSession:
    """Tek konusma: PCM16 akisi -> ara metinler + cumle sonu. Basit uyarlanir enerji VAD'i."""

    def __init__(self, stt: SpeechToText, silence_s: float = 0.9, max_s: float = 30) -> None:
        self.stt, self.silence_s, self.max_s = stt, silence_s, max_s
        self.reset()

    def reset(self) -> None:
        self.buf = np.zeros(0, np.float32)
        self.noise, self.speech, self.quiet, self.last_partial = 0.004, False, 0.0, 0.0

    def feed(self, pcm16: bytes) -> str | None:
        """'partial' / 'final' isareti ya da None"""
        x = np.frombuffer(pcm16[: len(pcm16) // 2 * 2], np.int16).astype(np.float32) / 32768
        self.buf = np.concatenate([self.buf, x])
        dur = len(x) / SR
        rms = float(np.sqrt(np.mean(x**2))) if len(x) else 0.0
        if rms > max(0.008, 3.0 * self.noise):
            self.speech, self.quiet = True, 0.0
        else:
            self.noise = 0.95 * self.noise + 0.05 * rms
            self.quiet += dur
            if not self.speech and len(self.buf) > SR:  # konusma baslamadi: son 0,5 sn'yi tut
                self.buf = self.buf[-SR // 2:]
        total = len(self.buf) / SR
        if self.speech and (self.quiet >= self.silence_s or total >= self.max_s):
            return "final"
        if self.speech and total - self.last_partial >= 0.7:
            self.last_partial = total
            return "partial"
        return None


class TextToSpeech:
    """Windows'un yerlesik Turkce sesi (cevrimdisi). Panel ve testler icin; telefon kendi sesini kullanir."""

    def __init__(self) -> None:
        self.voice, self.error, self._v = None, None, None
        try:
            from winrt.windows.media.speechsynthesis import SpeechSynthesizer

            self._v = next((v for v in SpeechSynthesizer.all_voices if v.language.lower().startswith("tr")), None)
            self.voice = self._v.display_name if self._v else None
            if not self._v:
                self.error = "Windows'ta Türkçe ses paketi kurulu değil"
        except Exception as e:
            self.error = repr(e)

    async def wav(self, text: str) -> bytes | None:
        if not self._v:
            return None
        from winrt.windows.media.speechsynthesis import SpeechSynthesizer
        from winrt.windows.storage.streams import DataReader

        s = SpeechSynthesizer()
        s.voice = self._v
        st = await s.synthesize_text_to_stream_async(text[:1500])
        r = DataReader(st.get_input_stream_at(0))
        await r.load_async(st.size)
        buf = bytearray(st.size)
        r.read_bytes(buf)
        return bytes(buf)

    def health(self) -> dict:
        return {"ready": self._v is not None, "voice": self.voice, "error": self.error}


if __name__ == "__main__":  # python -m healthvision.speech : TTS -> STT gidis-donus denemesi
    import io
    import sys

    import soundfile as sf
    from scipy.signal import resample_poly

    tts, stt = TextToSpeech(), SpeechToText()
    print("TTS:", tts.health())
    stt.load()
    for t in sys.argv[1:] or ["Az önce taradığın EKG'yi detaylı açıkla.", "Kalsiyum değerim önceki sonuçlara göre değişmiş mi?",
                              "Troponin sonucumu açıkla.", "Son üç hemogram sonucumu karşılaştır.", "QRS süresi nasıl ölçüldü?"]:
        w = asyncio.run(tts.wav(t))
        if not w:
            break
        x, sr = sf.read(io.BytesIO(w), dtype="float32")
        x = x if x.ndim == 1 else x.mean(1)
        print(f"{t!r} -> {stt.transcribe(resample_poly(x, SR, sr).astype(np.float32))!r}  ({stt.last_ms} ms, ses {len(x) / sr:.1f} sn)")
