"""Sentetik belge uretici: Turkce tahlil raporu, EKG ciktisi, duz belge + kamera bozulmalari.

Uretilen her tahlil raporunun yer gercegi (parametre, deger metni, birim, referans) bilinir; boylece
OCR dogrulugu SAYI ve BIRIM icin ayri olculebilir. Kisi adlari rastgele uretilmistir.
"""

from __future__ import annotations

import sys
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))

FONTS = [f for f in ("arial.ttf", "calibri.ttf", "tahoma.ttf", "verdana.ttf", "segoeui.ttf", "times.ttf", "consola.ttf",
                     "cour.ttf", "micross.ttf") if (Path("C:/Windows/Fonts") / f).exists()]
BOLD = {"arial.ttf": "arialbd.ttf", "calibri.ttf": "calibrib.ttf", "tahoma.ttf": "tahomabd.ttf", "verdana.ttf": "verdanab.ttf",
        "segoeui.ttf": "segoeuib.ttf", "times.ttf": "timesbd.ttf", "consola.ttf": "consolab.ttf", "cour.ttf": "courbd.ttf"}


def font(name: str, size: int, bold: bool = False):
    return ImageFont.truetype(f"C:/Windows/Fonts/{BOLD.get(name, name) if bold else name}", size)


AD = "Ayşe Mehmet Fatma Ali Zeynep Hüseyin Elif Mustafa Çiğdem Oğuz Şule İbrahim Gülşen Uğur Özlem Yiğit".split()
SOY = "Yılmaz Kaya Demir Çelik Şahin Yıldız Öztürk Aydın Özdemir Arslan Doğan Kılıç Güneş Işık Uçar Ağaoğlu".split()
HAST = ["T.C. Sağlık Bakanlığı Şehir Hastanesi", "Özel Örnek Tıp Merkezi", "Üniversite Hastanesi Merkez Laboratuvarı",
        "Devlet Hastanesi Biyokimya Laboratuvarı", "Aile Sağlığı Merkezi", "Özel Güneş Laboratuvarı"]

# key: (yazilislar, birimler, alt, ust, ondalik basamak)
K3 = ["10^3/uL", "10³/µL", "x10^3/uL", "K/uL", "10^9/L"]
SPEC = {
    "WBC": (["WBC", "Lökosit (WBC)", "Lökosit"], K3, 4.0, 10.5, 2),
    "RBC": (["RBC", "Eritrosit (RBC)", "Eritrosit"], ["10^6/uL", "10⁶/µL", "M/uL"], 3.9, 5.7, 2),
    "HGB": (["HGB", "Hemoglobin", "Hemoglobin (HGB)"], ["g/dL"], 12.0, 17.0, 1),
    "HCT": (["HCT", "Hematokrit", "Hematokrit (HCT)"], ["%"], 36.0, 50.0, 1),
    "PLT": (["PLT", "Trombosit (PLT)", "Trombosit"], K3, 150, 400, 0),
    "MCV": (["MCV"], ["fL"], 80.0, 99.0, 1), "MCH": (["MCH"], ["pg"], 27.0, 33.5, 1), "MCHC": (["MCHC"], ["g/dL"], 31.5, 36.0, 1),
    "RDW": (["RDW", "RDW-CV"], ["%"], 11.5, 14.5, 1),
    "NEU": (["NEU#", "Nötrofil#"], K3, 1.8, 7.5, 2), "NEU_PCT": (["NEU%", "Nötrofil%"], ["%"], 40.0, 75.0, 1),
    "LYM": (["LYM#", "Lenfosit#"], K3, 1.0, 4.0, 2), "MONO": (["MONO#", "Monosit#"], K3, 0.2, 1.0, 2),
    "EOS": (["EOS#", "Eozinofil#"], K3, 0.0, 0.5, 2), "BASO": (["BASO#", "Bazofil#"], K3, 0.0, 0.1, 2),
    "GLU": (["Glukoz", "Glukoz (Açlık)", "Açlık Kan Şekeri"], ["mg/dL"], 74, 106, 0),
    "CREA": (["Kreatinin"], ["mg/dL"], 0.7, 1.2, 2), "UREA": (["Üre"], ["mg/dL"], 17, 43, 0),
    "EGFR": (["eGFR"], ["mL/dk/1.73m²", "mL/dk/1.73m2"], 90, None, 0),
    "AST": (["AST", "AST (SGOT)"], ["U/L", "IU/L"], None, 35, 0), "ALT": (["ALT", "ALT (SGPT)"], ["U/L", "IU/L"], None, 45, 0),
    "GGT": (["GGT"], ["U/L"], 8, 61, 0), "CRP": (["CRP", "C-Reaktif Protein"], ["mg/L"], 0, 5, 1),
    "TBIL": (["Total Bilirubin", "Bilirubin, Total"], ["mg/dL"], 0.3, 1.2, 2), "ALB": (["Albümin", "Albumin"], ["g/dL"], 3.5, 5.2, 1),
    "TP": (["Total Protein"], ["g/dL"], 6.6, 8.3, 1),
    "NA": (["Sodyum", "Sodyum (Na)"], ["mmol/L", "mEq/L"], 136, 146, 0), "K": (["Potasyum", "Potasyum (K)"], ["mmol/L", "mEq/L"], 3.5, 5.1, 1),
    "CA": (["Kalsiyum", "Kalsiyum (Ca)"], ["mg/dL"], 8.8, 10.6, 1), "MG": (["Magnezyum"], ["mg/dL"], 1.8, 2.6, 2),
    "P": (["Fosfor"], ["mg/dL"], 2.5, 4.5, 1),
    "TSH": (["TSH"], ["µIU/mL", "mIU/L", "uIU/mL"], 0.27, 4.2, 2), "FT3": (["Serbest T3", "FT3"], ["pg/mL", "ng/L"], 2.0, 4.4, 2),
    "FT4": (["Serbest T4", "FT4"], ["ng/dL"], 0.93, 1.7, 2), "PTH": (["Parathormon (PTH)", "PTH"], ["pg/mL", "ng/L"], 15, 65, 1),
    "VITD": (["25-OH Vitamin D", "Vitamin D (25-OH)"], ["ng/mL", "µg/L"], 30, 100, 1), "B12": (["Vitamin B12"], ["pg/mL", "ng/L"], 197, 771, 0),
    "FOL": (["Folat", "Folik Asit"], ["ng/mL", "µg/L"], 4.6, 18.7, 1), "HBA1C": (["HbA1c"], ["%"], 4.0, 6.0, 1),
    "LDL": (["LDL Kolesterol"], ["mg/dL"], None, 130, 0), "HDL": (["HDL Kolesterol"], ["mg/dL"], 40, None, 0),
    "CHOL": (["Total Kolesterol", "Kolesterol, Total"], ["mg/dL"], None, 200, 0), "TG": (["Trigliserid"], ["mg/dL"], None, 150, 0),
    "HSTN": (["hs-Troponin I", "Yüksek Duyarlıklı Troponin I"], ["ng/L", "pg/mL"], None, 34, 1), "TNI": (["Troponin I"], ["ng/mL"], None, 0.04, 3),
    "CKMB": (["CK-MB"], ["ng/mL", "U/L"], None, 5.2, 1), "NTPROBNP": (["NT-proBNP"], ["pg/mL"], None, 125, 0), "BNP": (["BNP"], ["pg/mL"], None, 100, 0),
}
HEMO = ["WBC", "RBC", "HGB", "HCT", "MCV", "MCH", "MCHC", "RDW", "PLT", "NEU", "NEU_PCT", "LYM", "MONO", "EOS", "BASO"]
OTHER = [k for k in SPEC if k not in HEMO]


def _num(v: float, d: int, comma: bool) -> str:
    s = f"{v:.{d}f}"
    return s.replace(".", ",") if comma else s


def _value(rng, key: str) -> float:
    _, _, lo, hi, d = SPEC[key]
    lo2 = lo if lo is not None else 0.0
    hi2 = hi if hi is not None else lo2 * 1.6
    u = rng.random()
    span = hi2 - lo2
    if u < 0.62:
        v = lo2 + span * rng.uniform(0.05, 0.95)
    elif u < 0.85:
        v = hi2 + span * rng.uniform(0.05, 1.2)
    else:
        v = max(lo2 - span * rng.uniform(0.05, 0.5), lo2 * 0.55)
    return round(max(v, 10**-d if d else 1), d)


def make_lab(rng: np.random.Generator, size: tuple[int, int] | None = None) -> tuple[np.ndarray, list[dict]]:
    """A4 benzeri tahlil raporu (BGR) ve yer gercegi."""
    W, H = size or (1240, int(rng.choice([1000, 1300, 1754])))
    fn = str(rng.choice(FONTS))
    im = Image.new("RGB", (W, H), tuple(int(x) for x in rng.integers(246, 256, 3)))
    d = ImageDraw.Draw(im)
    comma = bool(rng.random() < 0.6)
    fs = int(rng.integers(19, 25))
    f, fb, ft = font(fn, fs), font(fn, fs, True), font(fn, int(fs * 1.5), True)
    ink = tuple(int(x) for x in rng.integers(0, 50, 3))
    y = 50
    d.text((60, y), str(rng.choice(HAST)), font=ft, fill=ink)
    y += int(fs * 2.4)
    dt = f"{rng.integers(1, 29):02d}.{rng.integers(1, 13):02d}.{rng.integers(2023, 2027)}"
    name = f"{rng.choice(AD)} {rng.choice(SOY)}"
    for a, b in ((f"Adı Soyadı : {name}", f"Numune Alma Tarihi : {dt} 08:{rng.integers(10, 60)}"),
                 (f"T.C. Kimlik No : {rng.integers(10**10, 10**11)}", f"Sonuç Tarihi : {dt} 14:{rng.integers(10, 60)}")):
        d.text((60, y), a, font=f, fill=ink)
        d.text((W * 0.52, y), b, font=f, fill=ink)
        y += int(fs * 1.6)
    y += fs
    order = ["value", "unit", "ref"] if rng.random() < 0.8 else ["value", "ref", "unit"]
    flag_col = rng.random() < 0.4
    xs = {"name": 60, order[0]: int(W * 0.42), order[1]: int(W * 0.57), order[2]: int(W * 0.75)}
    head = {"name": str(rng.choice(["Test", "Tahlil", "Tetkik Adı", "Parametre"])), "value": "Sonuç",
            "unit": str(rng.choice(["Birim", "Sonuç Birimi"])), "ref": str(rng.choice(["Referans Aralığı", "Referans Değeri", "Normal Değerler"]))}
    band = tuple(int(x) for x in rng.integers(205, 240, 3))
    if rng.random() < 0.6:
        d.rectangle((50, y - 6, W - 50, y + fs + 10), fill=band)
    for k, x in xs.items():
        d.text((x, y), head[k], font=fb, fill=ink)
    y += int(fs * 2)
    r = rng.random()
    keys = HEMO if r < 0.4 else list(rng.choice(OTHER, size=min(len(OTHER), int(rng.integers(8, 22))), replace=False))
    lines, zebra, gap, truth = rng.random() < 0.4, rng.random() < 0.3, rng.uniform(1.55, 2.1), []
    for i, key in enumerate(keys):
        if y > H - 90:
            break
        names, units, lo, hi, dec = SPEC[key]
        nm, unit, v = str(rng.choice(names)), str(rng.choice(units)), _value(rng, key)
        vt = _num(v, dec, comma)
        ref = f"{_num(lo, dec, comma)} - {_num(hi, dec, comma)}" if lo is not None and hi is not None else (
            f"< {_num(hi, dec, comma)}" if lo is None else f"> {_num(lo, dec, comma)}")
        fl = "high" if hi is not None and v > hi else "low" if lo is not None and v < lo else "in_range"
        if zebra and i % 2:
            d.rectangle((50, y - 4, W - 50, y + fs + 6), fill=band)
        bold = fl != "in_range" and rng.random() < 0.5
        d.text((xs["name"], y), nm, font=f, fill=ink)
        d.text((xs["value"], y), vt, font=fb if bold else f, fill=ink)
        if flag_col and fl != "in_range":
            d.text((xs["value"] + d.textlength(vt, font=fb) + 18, y), {"high": "Y", "low": "D"}[fl], font=fb, fill=ink)
        d.text((xs["unit"], y), unit, font=f, fill=ink)
        d.text((xs["ref"], y), ref, font=f, fill=ink)
        if lines:
            d.line((50, y + fs + 8, W - 50, y + fs + 8), fill=(170, 170, 170))
        truth.append({"key": key, "name": nm, "value": v, "value_text": vt, "unit": unit, "low": lo, "high": hi, "flag": fl})
        y += int(fs * gap)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR), truth


LOREM = ("Hastanın genel durumu iyi olup yapılan muayenede belirgin özellik saptanmamıştır. Önerilen tedavi planı ve kontrol tarihi "
         "aşağıda belirtilmiştir. Toplantı gündemi, sözleşme maddeleri ve ödeme koşulları taraflarca değerlendirilmiştir. Ekokardiyografi "
         "raporunda kapak yapıları doğal izlendi. Bu belge bilgilendirme amacıyla düzenlenmiştir. Ürün teslim tarihi ve fatura bilgileri ektedir.").split()


def make_textdoc(rng: np.random.Generator) -> np.ndarray:
    W, H = 1240, int(rng.choice([1000, 1500, 1754]))
    im = Image.new("RGB", (W, H), tuple(int(x) for x in rng.integers(240, 256, 3)))
    d, fn, fs = ImageDraw.Draw(im), str(rng.choice(FONTS)), int(rng.integers(18, 34))
    f, y = font(fn, fs), 70
    d.text((80, y), " ".join(rng.choice(LOREM, 4)).title(), font=font(fn, int(fs * 1.6), True), fill=(20, 20, 20))
    y += fs * 3
    while y < H - 80:
        line = ""
        while d.textlength(line, font=f) < W - 330:
            line += str(rng.choice(LOREM)) + " "
        if rng.random() < 0.1:
            y += fs
        d.text((80, y), line, font=f, fill=(25, 25, 25))
        y += int(fs * 1.5)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


# ---------------------------------------------------------------- EKG cizimi
LEADS = ["I", "II", "III", "aVR", "aVL", "aVF", "V1", "V2", "V3", "V4", "V5", "V6"]
GRID = [((200, 200, 255), (150, 150, 245)), ((205, 215, 250), (160, 175, 240)), ((215, 235, 215), (170, 205, 170)),
        ((225, 225, 225), (190, 190, 190)), ((190, 205, 255), (130, 160, 250))]  # BGR (ince, kalin)


def make_ecg(rng: np.random.Generator, sig: np.ndarray, fs: int = 500, layout: str | None = None, px_mm: float = 5.0,
             speed: float = 25.0, gain: float = 10.0, labels: bool = True, header: bool = True) -> tuple[np.ndarray, dict]:
    """sig: (12, N) mV. Doner: goruntu ve duzen bilgisi (her derivasyonun hangi sure araliginda cizildigi)."""
    layout = layout or str(rng.choice(["3x4_1r", "3x4_1r", "3x4_3r", "6x2", "12x1"]))
    grids = {"3x4_1r": [[0, 3, 6, 9], [1, 4, 7, 10], [2, 5, 8, 11], [1]], "3x4_3r": [[0, 3, 6, 9], [1, 4, 7, 10], [2, 5, 8, 11], [1], [6], [10]],
             "6x2": [[i, i + 6] for i in range(6)], "12x1": [[i] for i in range(12)]}[layout]
    dur, rows = 10.0, len(grids)
    row_mm = 27 if rows <= 4 else 22 if rows == 6 else 14
    mx, top = 8, 25 if header else 8
    Wmm, Hmm = dur * speed + 2 * mx + 8, rows * row_mm + top + 12
    W, H = int(Wmm * px_mm), int(Hmm * px_mm)
    img = np.full((H, W, 3), [int(x) for x in rng.integers(244, 256, 3)], np.uint8)
    thin, thick = GRID[rng.integers(len(GRID))]
    for i in range(int(Wmm) + 1):
        cv2.line(img, (int(i * px_mm), 0), (int(i * px_mm), H), thick if i % 5 == 0 else thin, 1 if i % 5 else 2)
    for i in range(int(Hmm) + 1):
        cv2.line(img, (0, int(i * px_mm)), (W, int(i * px_mm)), thick if i % 5 == 0 else thin, 1 if i % 5 else 2)
    ink, lw, info = tuple(int(x) for x in rng.integers(0, 60, 3)), 2 if px_mm >= 4 else 1, {"layout": layout, "segments": [], "px_mm": px_mm}
    fnt, t0x = cv2.FONT_HERSHEY_SIMPLEX, (mx + 6) * px_mm
    for r, row in enumerate(grids):
        base = (top + row_mm * (r + 0.55)) * px_mm
        n = len(row)
        # 1 mV kalibrasyon darbesi
        pts = np.array([[mx * px_mm, base], [(mx + 1) * px_mm, base], [(mx + 1) * px_mm, base - gain * px_mm],
                        [(mx + 5) * px_mm, base - gain * px_mm], [(mx + 5) * px_mm, base], [t0x, base]], np.int32)
        cv2.polylines(img, [pts], False, ink, lw, cv2.LINE_AA)
        for c, li in enumerate(row):
            a, b = int(c * dur / n * fs), int((c + 1) * dur / n * fs)
            s = np.nan_to_num(sig[li, a:b])
            x = t0x + (np.arange(a, a + len(s)) / fs) * speed * px_mm
            yy = np.clip(base - s * gain * px_mm, 2, H - 3)
            cv2.polylines(img, [np.stack([x, yy], 1).round().astype(np.int32)], False, ink, lw, cv2.LINE_AA)
            if labels:
                cv2.putText(img, LEADS[li], (int(x[0] + 1.2 * px_mm), int(base - 11 * px_mm)), fnt, 0.16 * px_mm, ink, lw, cv2.LINE_AA)
            info["segments"].append({"lead": LEADS[li], "row": r, "start": a / fs, "end": b / fs, "rhythm": n == 1 and layout != "12x1"})
    if header:
        cv2.putText(img, f"25 mm/s  10 mm/mV   {rng.integers(50, 120)} bpm   ID {rng.integers(1000, 99999)}", (int(10 * px_mm), int(9 * px_mm)),
                    fnt, 0.17 * px_mm, ink, lw, cv2.LINE_AA)
    return img, info


# ---------------------------------------------------------------- kamera benzetimi
def composite(bg: np.ndarray, doc: np.ndarray, rng: np.random.Generator, scale: tuple[float, float] = (0.45, 1.0),
              hard: float = 1.0) -> tuple[np.ndarray, tuple[float, float, float, float], np.ndarray]:
    """Belgeyi perspektifle arka plana yerlestir. Doner: goruntu, 0-1 kutu, homografi."""
    H, W = bg.shape[:2]
    h, w = doc.shape[:2]
    if rng.random() < 0.12 * hard:
        doc, (h, w) = cv2.rotate(doc, int(rng.integers(0, 3))), (w, h) if rng.random() < 0 else doc.shape[:2]
        h, w = doc.shape[:2]
    k = rng.uniform(*scale) * min(W / w, H / h)
    ang = np.deg2rad(rng.normal(0, 7 * hard))
    c, s = np.cos(ang), np.sin(ang)
    cor = np.array([[-w / 2, -h / 2], [w / 2, -h / 2], [w / 2, h / 2], [-w / 2, h / 2]]) * k
    cor = cor @ np.array([[c, s], [-s, c]]) + rng.normal(0, 0.035 * hard * min(w, h) * k, (4, 2))
    half = np.abs(cor).max(0)
    ctr = np.array([rng.uniform(min(half[0], W / 2), max(W - half[0], W / 2)), rng.uniform(min(half[1], H / 2), max(H - half[1], H / 2))])
    quad = (cor + ctr).astype(np.float32)
    M = cv2.getPerspectiveTransform(np.float32([[0, 0], [w, 0], [w, h], [0, h]]), quad)
    warped = cv2.warpPerspective(doc, M, (W, H), flags=cv2.INTER_AREA)
    mask = cv2.GaussianBlur(cv2.warpPerspective(np.full((h, w), 255, np.uint8), M, (W, H)), (3, 3), 0)[..., None] / 255.0
    # Isik: dogrusal gradyan + yumusak golge, yalnizca belge uzerinde
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    th = rng.uniform(0, 2 * np.pi)
    grad = 1 + 0.22 * hard * ((np.cos(th) * xx / W + np.sin(th) * yy / H) - 0.4)
    warped = np.clip(warped * (grad * rng.uniform(0.62, 1.02))[..., None] * (1 + rng.normal(0, 0.04, 3)), 0, 255)
    out = bg * (1 - mask) + warped * mask
    out = degrade(np.clip(out, 0, 255).astype(np.uint8), rng, hard)
    x1, y1 = np.clip(quad.min(0) / [W, H], 0, 1)
    x2, y2 = np.clip(quad.max(0) / [W, H], 0, 1)
    return out, (float(x1), float(y1), float(x2), float(y2)), M


def degrade(img: np.ndarray, rng: np.random.Generator, hard: float = 1.0) -> np.ndarray:
    if rng.random() < 0.35 * hard:  # hareket bulanikligi
        n = int(rng.integers(3, 8))
        k = np.zeros((n, n), np.float32)
        cv2.line(k, (0, int(rng.integers(0, n))), (n - 1, int(rng.integers(0, n))), 1)
        img = cv2.filter2D(img, -1, k / k.sum())
    elif rng.random() < 0.4 * hard:
        img = cv2.GaussianBlur(img, (0, 0), rng.uniform(0.4, 1.4))
    img = np.clip(img.astype(np.float32) + rng.normal(0, rng.uniform(1, 7) * hard, img.shape), 0, 255).astype(np.uint8)
    q = int(rng.integers(45, 92))
    return cv2.imdecode(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, q])[1], cv2.IMREAD_COLOR)
