"""Turkce laboratuvar raporu ayristirici.

OCR hucrelerinden (metin + konum + guven) satir/sutun yapisini kurar ve her tahlil icin yapilandirilmis
deger uretir. Ilke: supheli rakam DUZELTILMEZ ve TAHMIN EDILMEZ; `needs_review` olarak isaretlenir.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from typing import Callable

from .catalog import ALIASES, ALL_UNITS, BY_KEY, PANELS, Param, display_unit, norm, norm_unit

Rect = tuple[float, float, float, float]


@dataclass
class Word:
    text: str
    score: float
    box: Rect  # x1,y1,x2,y2 piksel
    slope: float = 0.0  # satirin egimi (dy/dx); genis kutularda guvenilir
    off: float = 0.0  # ait oldugu satirin merkezinden sapma (satir araligina oran)

    @property
    def cx(self) -> float:
        return (self.box[0] + self.box[2]) / 2

    @property
    def cy(self) -> float:
        return (self.box[1] + self.box[3]) / 2

    @property
    def h(self) -> float:
        return self.box[3] - self.box[1]


@dataclass
class Result:
    key: str
    name: str
    group: str
    value: float | None
    value_text: str
    comparator: str | None  # "<" / ">" (olcum sinirinin altinda / ustunde)
    unit: str | None
    ref_low: float | None
    ref_high: float | None
    ref_text: str | None
    flag: str  # in_range | high | low | no_reference | needs_review | unreadable
    color: str  # green | red | yellow | gray
    confidence: float
    issues: list[str]
    raw: str
    box: Rect | None
    canonical: float | None = None  # gecmisle karsilastirma icin kanonik birimde
    canonical_unit: str | None = None
    second_read: str | None = None
    user_verified: bool = False

    def dict(self) -> dict:
        return asdict(self)


@dataclass
class Report:
    results: list[Result]
    unmapped: list[str]
    subtype: str
    sample_date: str | None
    result_date: str | None
    patient: dict
    text: str
    warnings: list[str] = field(default_factory=list)


ISSUE_TR = {
    "value_missing": "Değer okunamadı",
    "garbled": "Değerde okunamayan karakter var",
    "low_confidence": "OCR güveni düşük",
    "ocr_mismatch": "İki OCR motoru farklı okudu",
    "second_read_failed": "İkinci okuma doğrulayamadı",
    "implausible": "Değer fizyolojik sınırların dışında; ondalık hatası olabilir",
    "decimal_suspect": "Ondalık ayracı kaybolmuş olabilir",
    "ambiguous_separator": "Nokta binlik mi ondalık mı belli değil",
    "unit_missing": "Birim okunamadı",
    "unit_unknown": "Birim tanınmadı",
    "ref_missing": "Referans aralığı okunamadı",
    "ref_ambiguous": "Birden fazla referans aralığı var (yaş / cinsiyet); otomatik seçilmedi",
    "ref_invalid": "Referans aralığı tutarsız okundu",
    "flag_conflict": "Belgedeki işaret (Y/D) ile hesaplanan durum uyuşmuyor",
    "row_uncertain": "Değerin hangi satıra ait olduğu kesin değil",
    "small_text": "Yazı çok küçük; daha yakından çekilmeli",
    "inconsistent": "İlişkili değerlerle matematiksel olarak uyuşmuyor",
}

_ALIAS = {}
for _a, _p in ALIASES:
    _ALIAS.setdefault(_a, _p)
# Anlami degistiren ekler: bunlar varsa katalogdaki parametre DEGILDIR
_BLOCK = {"idrar", "idrarda", "spot", "saat", "saatlik", "klirens", "klirensi", "oran", "orani", "anti", "antikor", "indirekt",
          "iyonize", "duzeltilmis", "tokluk", "ogtt", "pleura", "bos", "non", "vldl", "risk", "hedef", "ortalama"}
_NUM = re.compile(r"^([<>≤≥]?)\s*(\d[\d.,]*)([*↑↓HLYD]?)$")
_NUMLIKE = re.compile(r"^[<>≤≥]?[\dOoIl|SsBZ][\dOoIl|SsBZ.,]*$")
_FLAGS = {"h": "high", "y": "high", "yuksek": "high", "high": "high", "↑": "high", "l": "low", "d": "low", "dusuk": "low",
          "low": "low", "↓": "low"}
_DASH = "-–—~一－ー"
_RANGE = re.compile(rf"(\d[\d.,]*)\s*[{_DASH}]\s*(\d[\d.,]*)")
_PAIR = re.compile(r"^\s*(\d[\d.,]*)\s+(\d[\d.,]*)\s*$")  # tire okunamamis "12,0 17,0"
_UPTO = re.compile(r"(?:<|≤|en fazla|up to)\s*=?\s*(\d[\d.,]*)", re.I)
_FROM = re.compile(r"(?:>|≥|en az)\s*=?\s*(\d[\d.,]*)", re.I)


# ---------------------------------------------------------------- sayi
def number_candidates(t: str) -> list[float]:
    """Metindeki sayinin olasi okunuslari. '1.234' -> [1.234, 1234]; '4,5' -> [4.5]."""
    t = t.strip(" .,")
    if not re.fullmatch(r"\d[\d.,]*", t):
        return []
    dots, commas = t.count("."), t.count(",")
    try:
        if dots and commas:
            dec = max(t.rfind("."), t.rfind(","))
            th = "," if t[dec] == "." else "."
            if t.count(t[dec]) > 1 or not all(len(g) == 3 for g in t[:dec].split(th)[1:]):
                return []
            return [float(t[:dec].replace(th, "") + "." + t[dec + 1:])]
        if dots + commas == 0:
            return [float(t)]
        sep = "." if dots else ","
        parts = t.split(sep)
        if len(parts) > 2:
            return [float("".join(parts))] if all(len(p) == 3 for p in parts[1:]) else []
        dec = float(parts[0] + "." + parts[1])
        if len(parts[1]) == 3 and parts[0] != "0" and len(parts[0]) <= 3:
            return [dec, float(parts[0] + parts[1])]
        return [dec]
    except ValueError:
        return []


def _pick(cands: list[float], ok: Callable[[float], bool]) -> tuple[float | None, bool]:
    """(deger, belirsiz_mi)"""
    good = [c for c in cands if ok(c)]
    if len(good) == 1:
        return good[0], False
    if len(good) > 1:
        return good[0], True
    return (cands[0], False) if cands else (None, False)


# ---------------------------------------------------------------- yerlesim
def _line_y(words: list[Word]) -> list[float]:
    """Her hucrenin satir konumu: egik / perspektifli sayfada satiri izleyip ortak bir dusey eksene tasir.

    Yalnizca merkez y'sine bakmak egik fotografta bir ust/alt satirin degerini aliyordu (sessiz hata).
    Egim sayfa boyunca degistigi icin s(x, y) = c0 + c1*x + c2*y olarak, genis kutulardan kestirilir.
    """
    import numpy as np

    W = max(w.box[2] for w in words)
    H = max(w.box[3] for w in words)
    wide = [w for w in words if w.box[2] - w.box[0] > 2.5 * w.h]
    c = np.zeros(3)
    if len(wide) >= 4:
        A = np.array([[1, w.cx / W, w.cy / H] for w in wide])
        y = np.array([w.slope for w in wide])
        k = np.array([w.box[2] - w.box[0] for w in wide], float)
        use = np.ones(len(wide), bool)
        for _ in range(3):
            if use.sum() < 4:
                break
            AA = A * k[:, None]
            # Hafif duzenlilestirme: az kutuda egim modeli ucmasin
            c = np.linalg.solve(AA[use].T @ AA[use] + np.diag([0, 1, 1]) * (k[use] ** 2).sum() * 0.01, AA[use].T @ (y * k)[use])
            r = np.abs(A @ c - y)
            use = r <= max(0.01, 2.5 * np.median(r[use]))
    ref = W / 2
    out = []
    for w in words:
        mid = (w.cx + ref) / 2
        out.append(w.cy + (ref - w.cx) * float(c @ [1, mid / W, w.cy / H]))
    return out


def group_rows(words: list[Word]) -> list[list[Word]]:
    if not words:
        return []
    ys = _line_y(words)
    order = sorted(range(len(words)), key=lambda i: ys[i])
    rows: list[list[int]] = []
    for i in order:
        if rows:
            last = rows[-1]
            c = sum(ys[j] for j in last) / len(last)
            h = min(words[i].h, sum(words[j].h for j in last) / len(last))
            # Yatayda ust uste binen iki hucre ayni satirda olamaz
            clash = any(min(words[i].box[2], words[j].box[2]) - max(words[i].box[0], words[j].box[0]) > 0.5 * h for j in last)
            if abs(ys[i] - c) < 0.55 * h and not clash:
                last.append(i)
                continue
        rows.append([i])
    cen = [sum(ys[j] for j in r) / len(r) for r in rows]
    for k, r in enumerate(rows):
        gaps = [abs(cen[k] - cen[q]) for q in (k - 1, k + 1) if 0 <= q < len(rows)]
        pitch = min(gaps) if gaps else 1e9
        for j in r:
            words[j].off = (ys[j] - cen[k]) / max(pitch, 1e-6)
    return [sorted((words[j] for j in r), key=lambda w: w.box[0]) for r in rows]

def _split(cells: list[Word]) -> list[Word]:
    """Hucreleri kelimelere bol (konumu karakter oraniyla paylastir)."""
    out = []
    for c in cells:
        x1, y1, x2, y2 = c.box
        n = max(1, len(c.text))
        for m in re.finditer(r"\S+", c.text):
            out.append(Word(m.group(), c.score, (x1 + (x2 - x1) * m.start() / n, y1, x1 + (x2 - x1) * m.end() / n, y2), c.slope, c.off))
    return out


def _header(row: list[Word]) -> dict[str, Rect] | None:
    cols: dict[str, Rect] = {}
    for c in row:
        t = norm(c.text)
        kind = None
        if "onceki" in t or "eski" in t:
            kind = "prev"
        elif "birim" in t or t in ("unit", "units"):
            kind = "unit"
        elif "referans" in t or "normal" in t or "reference" in t or "aralik" in t:
            kind = "ref"
        elif "durum" in t or "flag" in t or "isaret" in t:
            kind = "flag"
        elif "sonuc" in t or t in ("deger", "result", "olculen"):
            kind = "value"
        elif any(k in t for k in ("test", "tahlil", "tetkik", "parametre", "islem adi", "analiz")):
            kind = "name"
        if kind and kind not in cols:
            cols[kind] = c.box
    return cols if "value" in cols and len(cols) >= 3 else None


def _column(w: Word, cols: dict[str, Rect]) -> str:
    def dist(b: Rect) -> float:
        ov = min(w.box[2], b[2]) - max(w.box[0], b[0])
        return -ov if ov > 0 else min(abs(w.box[0] - b[0]), abs(w.cx - (b[0] + b[2]) / 2))
    return min(cols, key=lambda k: dist(cols[k]))


# ---------------------------------------------------------------- satir
def match_name(words: list[Word]) -> tuple[Param, int] | None:
    """Satir basindaki parametre adi -> (parametre, tuketilen kelime sayisi)."""
    start = 1 if words and re.fullmatch(r"\d{1,2}[.)]|[*•\-]", words[0].text) else 0
    ws = words[start:]
    for k in range(min(7, len(ws)), 0, -1):
        s = norm(" ".join(w.text for w in ws[:k]))
        p = _ALIAS.get(s)
        if not p:
            continue
        # Adin devaminda (ilk sayiya kadar) anlami degistiren ek var mi?
        tail = []
        for w in ws[k:]:
            if _NUM.match(w.text):
                break
            tail.append(w)
        tn = norm(" ".join(w.text for w in tail)).split()
        if any(t in _BLOCK for t in tn) or any(w.text.startswith("/") for w in tail[:1]):
            return None
        # Tek/iki harfli kisaltmalar (K, P, Na) yalnizca tam hucre ise kabul edilir
        if len(s) <= 2 and tail and norm_unit(tail[0].text) not in ALL_UNITS and norm(tail[0].text) not in _ALIAS:
            return None
        return p, start + k
    return None


def _units(words: list[Word]) -> tuple[str | None, set[int]]:
    for i in range(len(words)):
        for n in (3, 2, 1):
            if i + n <= len(words):
                u = norm_unit("".join(w.text for w in words[i:i + n]))
                if u in ALL_UNITS:
                    return u, set(range(i, i + n))
    return None, set()


def _reference(text: str, ok: Callable[[float], bool]) -> tuple[float | None, float | None, str | None]:
    """Doner: (alt, ust, sorun)"""
    ranges = _RANGE.findall(text) or _PAIR.findall(text)
    if len(ranges) > 1 and len({tuple(r) for r in ranges}) > 1:
        return None, None, "ref_ambiguous"
    if ranges:
        (lo, _), (hi, _) = _pick(number_candidates(ranges[0][0]), ok), _pick(number_candidates(ranges[0][1]), ok)
        if lo is None or hi is None or lo >= hi:
            return None, None, "ref_invalid"
        return lo, hi, None
    up, fr = _UPTO.findall(text), _FROM.findall(text)
    if len(up) + len(fr) > 1:
        return None, None, "ref_ambiguous"
    if up:
        return None, _pick(number_candidates(up[0]), ok)[0], None
    if fr:
        return _pick(number_candidates(fr[0]), ok)[0], None, None
    return None, None, "ref_missing"


def parse_row(words: list[Word], cols: dict[str, Rect] | None,
              second_read: Callable[[Rect], str | None] | None) -> Result | None:
    m = match_name(words)
    if not m:
        return None
    p, used = m
    rest = words[used:]
    raw = " ".join(w.text for w in words)
    issues: list[str] = []

    # Onceki sonuc sutunu bu belgenin sonucu degildir
    if cols and "prev" in cols:
        rest = [w for w in rest if _column(w, cols) != "prev"]

    # 1) Deger: sutun basligi varsa o sutundan, yoksa addan sonraki ilk sayi
    vi = None
    if cols:
        vi = next((i for i, w in enumerate(rest) if _column(w, cols) == "value" and _NUMLIKE.match(w.text.rstrip("*↑↓HLYD"))), None)
    if vi is None:
        for i, w in enumerate(rest):
            if _RANGE.match(w.text) or (i + 1 < len(rest) and rest[i + 1].text in _DASH and _NUM.match(w.text)):
                break  # referans araligina geldik: deger yok
            if _NUMLIKE.match(w.text.rstrip("*↑↓HLYD")) and norm_unit(w.text) not in ALL_UNITS:
                vi = i
                break
            if w.text in "<>≤≥" and i + 1 < len(rest) and _NUM.match(rest[i + 1].text):
                rest[i + 1] = Word(w.text + rest[i + 1].text, rest[i + 1].score, rest[i + 1].box, 0.0, rest[i + 1].off)
                vi = i + 1
                break
    tail = rest[vi + 1:] if vi is not None else rest

    # 2) Birim
    unit, ui = _units(tail)
    if unit is None and any(re.search(r"[a-zA-Zµμ%]/|/[a-zA-Z]", w.text) for w in tail[:2]):
        issues.append("unit_unknown")
    elif unit is None:
        issues.append("unit_missing")
    factor = p.units.get(unit) if unit else None
    if unit and factor is None:
        issues.append("unit_unknown")
    f = factor if factor is not None else 1.0
    lo_p, hi_p = p.plaus
    plausible = lambda v: lo_p <= v * f <= hi_p  # noqa: E731

    # 3) Belgedeki isaret ve referans
    left = [w for i, w in enumerate(tail) if i not in ui]
    doc_flag = next((_FLAGS[norm(w.text) or w.text] for w in left[:2] if (norm(w.text) or w.text) in _FLAGS), None)
    ref_text = " ".join(w.text for w in left if (norm(w.text) or w.text) not in _FLAGS).strip(" *()") or None
    # Referans sinirlari da degerle ayni olcekte okunmali: "150.000" /uL -> 150000, 150,0 degil
    ref_ok = (lambda v: lo_p * 0.5 <= v * f <= hi_p * 1.5) if factor is not None else (lambda v: True)
    ref_lo, ref_hi, ref_issue = _reference(ref_text or "", ref_ok)
    if ref_issue:
        issues.append(ref_issue)

    base = dict(key=p.key, name=p.name, group=p.group, ref_low=ref_lo, ref_high=ref_hi, ref_text=ref_text,
                unit=display_unit(unit), raw=raw)
    if vi is None:
        return Result(**base, value=None, value_text="", comparator=None, flag="unreadable", color="gray", confidence=0.0,
                      issues=["value_missing", *issues], box=None)
    vw = rest[vi]
    nm = _NUM.match(vw.text)
    if not nm:  # harf karismis (O, l, S...): tahmin edilmez
        return Result(**base, value=None, value_text=vw.text, comparator=None, flag="unreadable", color="gray",
                      confidence=round(vw.score, 3), issues=["garbled", *issues], box=vw.box)
    comp, num, mark = nm.groups()
    if mark in ("↑", "H", "Y"):
        doc_flag = "high"
    elif mark in ("↓", "L", "D"):
        doc_flag = "low"

    # 4) Ondalik / binlik ayraci: belirsizlik olabilirlik siniriyla cozulur, cozulmezse isaretlenir
    cands = number_candidates(num)
    value, ambiguous = _pick(cands, plausible if factor is not None else (lambda v: True))
    if value is None:
        issues.append("garbled")
    else:
        if ambiguous:
            issues.append("ambiguous_separator")
        if factor is not None and not plausible(value):
            issues.append("implausible")
        ref_mid = ref_hi or ref_lo
        if "." not in num and "," not in num and ref_text and re.search(r"\d[.,]\d", ref_text) and ref_mid and len(num) >= 2:
            # Referans ondalikli, deger degil: 10'a bolununce araliga giriyorsa ayrac kaybolmus olabilir
            inside = lambda v: (ref_lo or 0) <= v <= (ref_hi or math.inf)  # noqa: E731
            if not inside(value) and (inside(value / 10) or inside(value / 100)):
                issues.append("decimal_suspect")
        if len(num) > 1 and num[0] == "0" and num[1].isdigit():
            issues.append("decimal_suspect")
    # Deger ile parametre adi ayni satirda mi? Suphede yanindaki satirin degeri olabilir
    if abs(vw.off - words[0].off) > 0.34:
        issues.append("row_uncertain")
    if vw.score < 0.85:
        issues.append("low_confidence")

    # 5) Ikinci OCR motoru ayni hucreyi bagimsiz okur
    second = second_read(vw.box) if second_read else None
    if second_read:
        digits = lambda s: re.sub(r"[^\d.,]", "", s or "").strip(".,").replace(",", ".")  # noqa: E731
        if not digits(second):
            if vw.score < 0.97:
                issues.append("second_read_failed")
        elif digits(second) != digits(num):
            issues.append("ocr_mismatch")

    # 6) Durum
    flag = "no_reference"
    if value is not None and (ref_lo is not None or ref_hi is not None):
        if ref_hi is not None and value > ref_hi and comp != "<":
            flag = "high"
        elif ref_lo is not None and value < ref_lo and comp != ">":
            flag = "low"
        else:
            flag = "in_range"
        if doc_flag and doc_flag != flag:
            issues.append("flag_conflict")
    blocking = {"garbled", "low_confidence", "ocr_mismatch", "second_read_failed", "implausible", "decimal_suspect",
                "ambiguous_separator", "flag_conflict", "row_uncertain", "unit_unknown", "unit_missing", "small_text"}
    r = Result(**base, value=value, value_text=comp + num, comparator=comp or None, flag=flag, color="", confidence=round(vw.score, 3),
               issues=issues, box=vw.box, second_read=second,
               canonical=round(value * factor, 5) if value is not None and factor is not None else None,
               canonical_unit=display_unit(p.unit))
    if value is None:
        r.flag = "unreadable"
    elif blocking & set(issues):
        r.flag = "needs_review"
    _paint(r)
    return r


def _paint(r: Result) -> None:
    r.color = {"in_range": "green", "high": "red", "low": "red", "unreadable": "gray"}.get(r.flag, "yellow")


# ---------------------------------------------------------------- belge duzeyi
def _consistency(rs: dict[str, Result], warnings: list[str]) -> None:
    """Hemogram denklemleri ve toplamlar: bagimsiz ucuncu kontrol."""
    def v(k: str) -> float | None:
        r = rs.get(k)
        return r.canonical if r and r.canonical is not None and r.comparator is None else None

    def check(keys: tuple[str, ...], calc: float, got: float, tol: float, label: str) -> None:
        if abs(calc - got) > tol * abs(got):
            warnings.append(f"{label}: hesaplanan {calc:.1f}, okunan {got:g}")
            for k in keys:
                if "inconsistent" not in rs[k].issues:
                    rs[k].issues.append("inconsistent")
                rs[k].flag = "needs_review"
                _paint(rs[k])

    rbc, hct, hgb = v("RBC"), v("HCT"), v("HGB")
    if rbc and hct and v("MCV"):
        check(("RBC", "HCT", "MCV"), hct / rbc * 10, v("MCV"), 0.06, "MCV = HCT/RBC")
    if rbc and hgb and v("MCH"):
        check(("RBC", "HGB", "MCH"), hgb / rbc * 10, v("MCH"), 0.06, "MCH = HGB/RBC")
    if hct and hgb and v("MCHC"):
        check(("HCT", "HGB", "MCHC"), hgb / hct * 100, v("MCHC"), 0.06, "MCHC = HGB/HCT")
    pct = ("NEU_PCT", "LYM_PCT", "MONO_PCT", "EOS_PCT", "BASO_PCT")
    if all(v(k) is not None for k in pct):
        check(pct, sum(v(k) for k in pct), 100.0, 0.05, "Lökosit yüzdeleri toplamı")
    if v("TP") and v("ALB") and v("ALB") > v("TP"):
        check(("TP", "ALB"), v("ALB"), v("TP"), 0.0, "Albumin total proteinden büyük")
    if v("TBIL") and v("DBIL") and v("DBIL") > v("TBIL") * 1.02:
        check(("TBIL", "DBIL"), v("DBIL"), v("TBIL"), 0.0, "Direkt bilirubin totalden büyük")


_DATE = r"(\d{1,2}[./-]\d{1,2}[./-]\d{4})(?:\s+(\d{1,2}:\d{2}))?"


def _dates(lines: list[str]) -> tuple[str | None, str | None]:
    def find(keys: tuple[str, ...]) -> str | None:
        for ln in lines:
            n = norm(ln)
            for k in keys:
                i = n.find(k)
                if i < 0:
                    continue
                # Ayni satirda birden fazla tarih olabilir: etiketten sonrakini al
                frac = ln[int(len(ln) * i / max(1, len(n))):]
                m = re.search(_DATE, frac) or re.search(_DATE, ln)
                if m:
                    d, mo, y = re.split(r"[./-]", m.group(1))
                    if 1 <= int(d) <= 31 and 1 <= int(mo) <= 12 and 1990 <= int(y) <= 2100:
                        return f"{y}-{int(mo):02d}-{int(d):02d}" + (f"T{m.group(2).zfill(5)}" if m.group(2) else "")
        return None
    return (find(("numune alma", "numune tarih", "numune alim", "ornek alma", "ornek tarih", "kan alma", "numune kabul")),
            find(("sonuc tarih", "rapor tarih", "onay tarih", "sonuc onay", "uzman onay")))


def _patient(lines: list[str]) -> dict:
    out: dict = {}
    for ln in lines:
        m = re.search(r"(?:ad[ıi]?\s*(?:ve\s*)?soyad[ıi]?|hasta(?:\s+ad[ıi])?)\s*[:;]\s*([A-Za-zÇĞİÖŞÜçğıöşü*. ]{4,40})", ln, re.I)
        if m and "name" not in out:
            name = re.split(r"\s{2,}|\b(?:T\.?C|Ya[sş]|Cins|Do[gğ]um|Protokol|Dosya|Tarih)\b", m.group(1).strip())[0].strip(" .")
            if len(name) >= 4:
                out["name"] = name
        m = re.search(r"(?:T\.?\s?C\.?|kimlik)[^\d*]{0,20}([\d*]{11})\b", ln, re.I)
        if m and "national_id" not in out:
            out["national_id"] = m.group(1)
    return out


def parse_report(cells: list[Word], second_read: Callable[[Rect], str | None] | None = None) -> Report:
    rows = group_rows(cells)
    lines = ["  ".join(c.text for c in r) for r in rows]
    cols, results, unmapped, warnings = None, {}, [], []
    for row, line in zip(rows, lines):
        h = _header(row)
        if h:
            cols = h
            continue
        words = _split(row)
        r = parse_row(words, cols, second_read)
        if r is None:
            if re.search(r"\d", line) and re.search(r"[A-Za-z]{2}", line) and any(norm_unit(w.text) in ALL_UNITS for w in words):
                unmapped.append(line)
            continue
        # "Notrofil 62 %" satiri mutlak sayi degil yuzdedir
        if r.unit == "%" and r.key + "_PCT" in BY_KEY:
            q = parse_row([Word(BY_KEY[r.key + "_PCT"].aliases[0].replace(" ", ""), 1.0, words[0].box),
                           *words[match_name(words)[1]:]], cols, second_read)
            if q:
                q.raw = r.raw
                r = q
        old = results.get(r.key)
        if old is None or (old.value is None and r.value is not None):
            results[r.key] = r
        elif r.value is not None and r.value != old.value:
            warnings.append(f"{r.name} belgede birden fazla kez geçiyor ({old.value_text} / {r.value_text})")
            old.issues.append("ocr_mismatch")
            old.flag = "needs_review"
            _paint(old)
    _consistency(results, warnings)
    s, d = _dates(lines)
    text = "\n".join(lines)
    return Report(list(results.values()), unmapped, _subtype(list(results.values()), norm(text)), s, d, _patient(lines), text, warnings)


def _subtype(rs: list[Result], text: str) -> str:
    if not rs:
        if any(k in text for k in ("dansite", "urobilinojen", "tam idrar", "idrar tetkik")):
            return "İdrar tahlili"
        if "pco2" in text or "kan gazi" in text:
            return "Kan gazı"
        return "Bilinmiyor"
    counts: dict[str, int] = {}
    for r in rs:
        counts[PANELS[r.group]] = counts.get(PANELS[r.group], 0) + 1
    top, n = max(counts.items(), key=lambda t: t[1])
    return top if n >= 0.7 * len(rs) else "Karma panel"
