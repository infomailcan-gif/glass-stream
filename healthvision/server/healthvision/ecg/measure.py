"""EKG olcumleri: kalp hizi, RR, PR, QRS, QT/QTc, aks, ST ve derivasyon bazli degerler.

Girdi, ayni sutunu ayni ana karsilik gelen satirlar (mV, 500 Hz) ve derivasyon segmentleridir. 3x4
baskida her derivasyon 2,5 sn gorunur; bu yuzden olcumler tum satirlardan bulunan ortak atimlara
hizalanmis MEDYAN ATIM uzerinde yapilir. Dogruluk PTB-XL+ (GE 12SL) ile olculur: docs/TEST_RAPORU.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.signal import butter, find_peaks, sosfiltfilt

FS = 500
PRE, POST = int(0.42 * FS), int(0.64 * FS)  # medyan atim penceresi (R etrafinda)

# Dalga siniri esikleri: PTB-XL'in AYAR yarisinda (cift kimlikler) 12SL'e gore secildi; basari TEK
# kimliklerde raporlanir (training/tune_measure.py).
# t_add: teget yontemi T sonunu, 12SL'in esik yonteminden ~23 ms erken bulur (yontem farki).
TH = {"on": 0.03, "off": 0.07, "t_pct": 70.0, "t_add": 0.023, "p": 0.20}


@dataclass
class Measures:
    hr: float | None = None
    rr_ms: float | None = None
    rr_cv: float | None = None  # RR degiskenlik katsayisi
    beats: int = 0
    pr_ms: float | None = None
    qrs_ms: float | None = None
    qt_ms: float | None = None
    qtc_bazett: float | None = None
    qtc_fridericia: float | None = None
    axis_deg: float | None = None
    p_present: bool | None = None
    premature: int = 0  # erken gelen atim sayisi
    premature_wide: int = 0  # erken + morfolojisi farkli
    leads: dict = field(default_factory=dict)  # derivasyon -> {r, s, st_j60, t, beats}
    quality: float = 0.0  # 0-1 sinyal kalitesi
    issues: list[str] = field(default_factory=list)
    r_times: list[float] = field(default_factory=list)


def _fill(x: np.ndarray) -> np.ndarray:
    ok = np.isfinite(x)
    if ok.all():
        return x.astype(float)
    if ok.sum() < 2:
        return np.zeros(len(x))
    return np.interp(np.arange(len(x)), np.flatnonzero(ok), x[ok])


def _band(x: np.ndarray, lo: float | None, hi: float | None, order: int = 3) -> np.ndarray:
    w = [f / (FS / 2) for f in (lo, hi) if f]
    sos = butter(order, w if len(w) > 1 else w[0], "bandpass" if lo and hi else "highpass" if lo else "lowpass", output="sos")
    return sosfiltfilt(sos, x, axis=-1, padlen=min(x.shape[-1] - 1, 3 * FS // 2))


# ---------------------------------------------------------------- QRS bulma
def detect_beats(rows: np.ndarray, segments=()) -> tuple[np.ndarray, np.ndarray]:
    """Tum satirlarin birlesik QRS enerjisinden atim konumlari. Doner: (indeksler, zarf)"""
    env = np.zeros(rows.shape[1])
    used = 0
    for i, r in enumerate(rows):
        if np.isfinite(r).mean() < 0.5:
            continue
        x = _band(_fill(r), 7, 30)
        e = np.convolve(np.gradient(x) ** 2, np.ones(int(0.09 * FS)) / int(0.09 * FS), "same") ** 0.5
        # Her derivasyon kendi genligine gore olceklenir: montajda QRS'i kucuk derivasyonun atimlari kacmasin
        cuts = sorted({0, len(e), *(int(s.start * FS) for s in segments if s.row == i)})
        for a, b in zip(cuts[:-1], cuts[1:]):
            if b - a < FS // 2:
                continue
            e[a:b] = np.minimum(e[a:b] / max(np.percentile(e[a:b], 97), 1e-6), 1.4)
        # Ritim seridi kesintisizdir: en guvenilir satir
        k = 2.0 if any(s.rhythm and s.row == i for s in segments) else 1.0
        env += k * e
        used += k
    if not used:
        return np.array([], int), env
    env /= used
    pk, pr = find_peaks(env, distance=int(0.24 * FS), prominence=0.12)
    if len(pk) == 0:
        return pk, env
    h = env[pk]
    ref = np.median(np.sort(h)[-max(3, len(h) // 2):])
    floor = np.median(env)
    keep = h > floor + 0.38 * (ref - floor)
    pk = pk[keep]
    # Cok yakin ciftlerde (T dalgasi) zayif olani at
    out: list[int] = []
    for p in pk:
        if out and p - out[-1] < 0.36 * FS and min(env[p], env[out[-1]]) < 0.62 * max(env[p], env[out[-1]]):
            if env[p] > env[out[-1]]:
                out[-1] = int(p)
            continue
        out.append(int(p))
    return np.array(out, int), env


def _refine(rows: np.ndarray, beats: np.ndarray, env: np.ndarray) -> np.ndarray:
    """Atimlari QRS enerji zarfinin sablonuna gore +-40 ms icinde hizala."""
    w, lag = int(0.1 * FS), int(0.04 * FS)
    ok = [b for b in beats if b - w - lag >= 0 and b + w + lag < len(env)]
    if len(ok) < 3:
        return beats
    for _ in range(2):
        tpl = np.median([env[b - w:b + w] for b in ok], axis=0)
        tpl = tpl - tpl.mean()
        new = []
        for b in ok:
            c = [float(np.dot(env[b + d - w:b + d + w] - env[b + d - w:b + d + w].mean(), tpl)) for d in range(-lag, lag + 1)]
            new.append(b + int(np.argmax(c)) - lag)
            new[-1] = min(max(new[-1], w + lag), len(env) - w - lag - 1)
        ok = new
    edge = [b for b in beats if not (b - w - lag >= 0 and b + w + lag < len(env))]
    return np.array(sorted({*ok, *edge}), int)


def _fill_missed(env: np.ndarray, beats: np.ndarray) -> np.ndarray:
    """Beklenenin ~2 kati RR'nin ortasinda zayif ama belirgin bir tepe varsa atim kacmistir (sutun gecisi)."""
    if len(beats) < 5:
        return beats
    rr = np.diff(beats)
    med, floor = float(np.median(rr)), float(np.median(env))
    ref, add = float(np.median(env[beats])), []
    for a, d in zip(beats[:-1], rr):
        if 1.75 * med < d < 2.25 * med:
            c, w = a + d // 2, int(0.14 * med)
            k = int(np.argmax(env[c - w:c + w])) + c - w
            if abs(k - c) < w - 1 and env[k] > floor + 0.15 * (ref - floor):
                add.append(k)
    return np.array(sorted([*beats, *add]), int)

# ---------------------------------------------------------------- medyan atim
def median_beats(rows: np.ndarray, segments, beats: np.ndarray, skip: set[int]) -> dict[str, tuple[np.ndarray, int]]:
    """Derivasyon -> (medyan atim, kullanilan atim sayisi). Segment disina tasan ornekler NaN'dir."""
    out: dict[str, tuple[np.ndarray, int]] = {}
    for s in sorted(segments, key=lambda s: not s.rhythm):  # ritim seridi (uzun) once
        a, b = int(s.start * FS), min(int(s.end * FS), rows.shape[1])
        if s.lead == "?" or b - a < FS:
            continue
        seg = rows[s.row, a:b]
        guard = int(0.03 * FS)  # sutun sinirindaki ayrac / etiket kalintisi
        cut = []
        for i, r in enumerate(beats):
            if i in skip or not (a + guard + int(0.06 * FS) <= r <= b - guard - int(0.08 * FS)):
                continue
            w = np.full(PRE + POST, np.nan)
            x0, x1 = max(a + guard, r - PRE), min(b - guard, r + POST)
            w[x0 - (r - PRE):x1 - (r - PRE)] = seg[x0 - a:x1 - a]
            iso = w[PRE - int(0.10 * FS):PRE - int(0.05 * FS)]
            base = np.nanmedian(iso) if np.isfinite(iso).any() else np.nanmedian(w)
            cut.append(w - base)
        if not cut:
            continue
        with np.errstate(all="ignore"):
            m = np.nanmedian(np.stack(cut), axis=0)
        if s.lead not in out or len(cut) > out[s.lead][1]:
            out[s.lead] = (m, len(cut))
    return out


# ---------------------------------------------------------------- dalga sinirlari
def _edge(v: np.ndarray, start: int, step: int, thr: float, hold: int, limit: int) -> int | None:
    """v, start'tan step yonunde `hold` ornek boyunca thr altina indigi ilk nokta."""
    i, run = start, 0
    while 0 <= i < len(v) and abs(i - start) <= limit:
        run = run + 1 if v[i] < thr else 0
        if run >= hold:
            return i - step * (hold - 1)
        i += step
    return None


def delineate(med: dict[str, tuple[np.ndarray, int]], rr: float | None) -> dict:
    """Cok derivasyonlu medyan atimdan P baslangici, QRS baslangic/bitisi ve T sonu (ornek indeksi)."""
    names = [k for k, (m, _) in med.items() if np.isfinite(m[PRE - 60:PRE + 80]).mean() > 0.9]
    if not names:
        return {}
    M = np.stack([_band(_fill(med[k][0]), None, 40) for k in names])
    D = np.gradient(M, axis=1) * FS  # mV/sn
    v = np.convolve(np.sqrt((D**2).mean(0)), np.ones(5) / 5, "same")
    c = PRE - int(0.06 * FS) + int(np.argmax(v[PRE - int(0.06 * FS):PRE + int(0.06 * FS)]))
    peak = v[PRE - int(0.07 * FS):PRE + int(0.09 * FS)].max()
    pre = v[max(0, PRE - int(0.12 * FS)):PRE - int(0.05 * FS)]
    noise = float(np.percentile(pre, 30)) if len(pre) else 0.0
    thr = noise + TH["on"] * (peak - noise)
    on = _edge(v, c, -1, thr, 4, int(0.13 * FS))
    thr2 = noise + TH["off"] * (peak - noise)
    off = _edge(v, c, 1, thr2, 6, int(0.17 * FS))
    if on is None or off is None or not 0.045 * FS <= off - on <= 0.24 * FS:
        return {"names": names, "M": M}
    out = {"names": names, "M": M, "on": on, "off": off}

    # --- T sonu: en belirgin T'li derivasyonlarda teget yontemi
    lim = PRE + POST - 8 if not rr else min(PRE + POST - 8, PRE + int(0.72 * rr * FS))
    a, ends = off + int(0.07 * FS), []
    if lim - a > int(0.1 * FS):
        for m, name in zip(M, names):
            fin = np.isfinite(med[name][0])
            stop = lim if fin[:lim].all() else int(np.argmin(fin[a:lim]) + a)
            if stop - a < int(0.12 * FS):
                continue
            w = m[a:stop] - np.median(m[on - int(0.03 * FS):on])
            i = int(np.argmax(np.abs(w)))
            amp = w[i]
            if abs(amp) < 0.09 or i > len(w) - int(0.04 * FS) or i < 3:
                continue
            d = np.gradient(w) * -np.sign(amp)
            j = i + int(np.argmax(d[i:min(len(d), i + int(0.16 * FS))]))
            if d[j] <= 0:
                continue
            tail = w[min(len(w) - 1, j + int(0.05 * FS)):]
            base = np.median(tail[: int(0.08 * FS)]) if len(tail) > 10 else 0.0
            base = float(np.clip(base, -0.25 * abs(amp), 0.25 * abs(amp)))
            e = j + abs(w[j] - base) / d[j]
            if e < len(w) + int(0.03 * FS):
                ends.append((abs(amp), a + e))
    if ends:
        ends.sort(reverse=True)
        top = [e for _, e in ends[: max(3, len(ends) // 2)]]
        if len(top) < 2 or np.std(top) < 0.035 * FS:
            out["t_end"] = float(np.percentile(top, TH["t_pct"]) + TH["t_add"] * FS)

    # --- P dalgasi
    a = max(5, on - int(0.35 * FS))
    if rr:  # onceki atimin T dalgasiyla karismasin
        prev_t = out["t_end"] - rr * FS if "t_end" in out else on - 0.5 * rr * FS
        a = max(a, int(prev_t + 0.02 * FS), on - int(0.62 * rr * FS))
    w = M[:, a:on - int(0.012 * FS)]
    if w.shape[1] > int(0.08 * FS):
        x = np.arange(w.shape[1])
        k = max(3, int(0.012 * FS))
        l0, l1 = np.median(w[:, :k], 1), np.median(w[:, -k:], 1)
        flat = w - (l0[:, None] + (l1 - l0)[:, None] * x / max(1, w.shape[1] - 1))
        rms = np.sqrt((flat**2).mean(0))
        i = int(np.argmax(rms))
        ii = flat[names.index("II")] if "II" in names else flat[int(np.argmax(np.abs(flat[:, i])))]
        amp = abs(ii[i])
        out["p_amp"] = float(amp)
        if 4 < i < len(rms) - 4 and (rms[i] > 0.028 or amp > 0.05):
            pv = np.convolve(np.sqrt((np.gradient(w, axis=1) ** 2).mean(0)) * FS, np.ones(7) / 7, "same")
            pk = pv[max(0, i - int(0.07 * FS)):i + 1].max()
            n0 = float(np.percentile(pv, 15))
            pon = _edge(pv, max(0, i - int(0.07 * FS)) + int(np.argmax(pv[max(0, i - int(0.07 * FS)):i + 1])), -1,
                        n0 + TH["p"] * (pk - n0), 4, int(0.12 * FS))
            out["p_peak"] = a + i
            if pon is not None:
                out["p_on"] = a + pon
    return out


# ---------------------------------------------------------------- ana islev
def measure(rows: np.ndarray, segments) -> Measures:
    m = Measures()
    if rows.size == 0 or rows.shape[1] < 2 * FS:
        m.issues.append("too_short")
        return m
    beats, env = detect_beats(rows, segments)
    beats = _fill_missed(env, _refine(rows, beats, env))
    m.beats, m.r_times = len(beats), [round(b / FS, 3) for b in beats]
    if len(beats) < 3:
        m.issues.append("few_beats")
        return m
    rr = np.diff(beats) / FS
    m.rr_ms, m.hr = round(float(rr.mean() * 1000)), round(60 / float(rr.mean()), 1)
    m.rr_cv = round(float(rr.std() / rr.mean()), 3)
    if not 20 <= m.hr <= 300:
        m.issues.append("hr_implausible")
        m.hr = None

    # Erken atimlar: onceki RR'ye gore >%18 kisa; QRS zarfi sablondan farkliysa "genis/farkli"
    w = int(0.09 * FS)
    good = [b for b in beats if w <= b < len(env) - w]
    tpl = np.median([env[b - w:b + w] for b in good], axis=0) if len(good) >= 3 else None
    med_rr, skip = float(np.median(rr)), set()
    for i in range(1, len(beats)):
        early = rr[i - 1] < 0.82 * med_rr and (i >= len(rr) or rr[i] > 1.02 * med_rr)
        b = beats[i]
        corr = 1.0
        if tpl is not None and w <= b < len(env) - w:
            corr = float(np.corrcoef(env[b - w:b + w], tpl)[0, 1])
        if early:
            m.premature += 1
            skip.add(i)
            if corr < 0.86:
                m.premature_wide += 1
    if len(beats) - len(skip) < 2:
        skip = set()

    med = median_beats(rows, segments, beats, skip)
    if not med:  # derivasyon adi yok: yalnizca hiz / ritim duzeni guvenilir
        m.issues.append("leads_unknown")
        m.quality = round(_snr_quality(rows, beats), 2)
        return m
    d = delineate(med, float(np.median(rr)))
    m.quality = round(_snr_quality(rows, beats), 2)
    if "on" in d:
        on, off = d["on"], d["off"]
        m.qrs_ms = round((off - on) * 1000 / FS)
        if "t_end" in d:
            qt = (d["t_end"] - on) / FS
            rrs = m.rr_ms / 1000
            if 0.2 < qt < 0.72:
                m.qt_ms = round(qt * 1000)
                m.qtc_bazett, m.qtc_fridericia = round(qt * 1000 / rrs**0.5), round(qt * 1000 / rrs ** (1 / 3))
        m.p_present = "p_on" in d or "p_peak" in d
        if "p_on" in d:
            pr = (on - d["p_on"]) * 1000 / FS
            if 70 <= pr <= 400:
                m.pr_ms = round(pr)
        for name, row in zip(d["names"], d["M"]):
            base = float(np.median(row[on - int(0.03 * FS):on]))
            q = row[on:off] - base
            t_lo, t_hi = off + int(0.07 * FS), int(d.get("t_end", min(len(row) - 1, off + int(0.35 * FS))))
            tw = row[t_lo:max(t_lo + 1, t_hi)] - base
            j = min(len(row) - 1, off + int(0.06 * FS))
            m.leads[name] = {"r": round(float(max(q.max(), 0)), 2), "s": round(float(min(q.min(), 0)), 2),
                             "st_j60": round(float(np.median(row[j - 4:j + 5]) - base), 3),
                             "st_j": round(float(np.median(row[off + 4:off + 11]) - base), 3),
                             "t": round(float(tw[np.argmax(np.abs(tw))]), 2), "net": round(float(q.sum() / FS * 1000), 1),
                             "beats": med[name][1]}
        if "I" in m.leads and "aVF" in m.leads:
            x, y = m.leads["I"]["net"], m.leads["aVF"]["net"] * 2 / 3**0.5
            if abs(x) + abs(y) > 2:
                m.axis_deg = round(float(np.degrees(np.arctan2(y, x))))
    else:
        m.issues.append("qrs_unclear")
    return m


def _snr_quality(rows: np.ndarray, beats: np.ndarray) -> float:
    """Atimlar arasi tekrarlanabilirlik: her satirda QRS penceresinin sablonla korelasyonu."""
    w, cs = int(0.08 * FS), []
    for r in rows:
        x = _band(_fill(r), 1, 40)
        n = rows.shape[1]
        for k in range(4):  # montajda derivasyon ceyrekte bir degisir
            bb = [b for b in beats if max(w, k * n // 4) <= b < min((k + 1) * n // 4, n - w)]
            if len(bb) < 2:
                continue
            S = np.stack([x[b - w:b + w] for b in bb])
            t = np.median(S, 0)
            if t.std() > 0.015:
                cs += [float(np.corrcoef(s, t)[0, 1]) for s in S]
    return float(np.clip(np.median(cs), 0, 1)) if cs else 0.0
