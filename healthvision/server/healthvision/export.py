"""PDF / JSON / CSV / ZIP (WFDB) disa aktarma ve kayit karsilastirma."""

from __future__ import annotations

import io
import json
import time
import zipfile

from .archive import Archive
from .conversation import ContextBuilder, day
from .explain import fmt, lab_ref
from .pipeline import csv_bytes

ECG_ROWS = (("hr", "Kalp hızı", "/dk"), ("rr_ms", "RR", "ms"), ("pr_ms", "PR", "ms"), ("qrs_ms", "QRS", "ms"), ("qt_ms", "QT", "ms"), ("qtc_bazett", "QTc (Bazett)", "ms"),
            ("qtc_fridericia", "QTc (Fridericia)", "ms"), ("axis_deg", "Aks", "°"))
SOURCE = {"dat_photo": "Gözlük fotoğrafı (DAT)", "video_frame": "Video karesi (yüksek çözünürlüklü fotoğraf alınamadı)", "upload": "Elle yüklenen görüntü"}


def compare(ar: Archive, cur: dict, other: dict | None) -> dict:
    """Ayni turde ve (biliniyorsa) ayni kisiye ait onceki kayitla karsilastir."""
    if other is None:
        c = ContextBuilder(ar).same_person(ar.query(kind=cur["kind"], until=cur["created"] - 1, limit=40), cur)
        if cur["kind"] == "lab":
            keys = {x["key"] for x in cur["lab"]["results"]}
            c = [r for r in c if "lab" in r and keys & {x["key"] for x in r["lab"]["results"]}]
        else:
            c = [r for r in c if (r.get("ecg") or {}).get("measures")]
        other = c[0] if c else None
    if other is None:
        return {"previous": None, "rows": [], "message": "Karşılaştırılabilecek önceki kayıt yok."}
    unknown = not (cur.get("patient_key") and other.get("patient_key"))
    if not unknown and cur["patient_key"] != other["patient_key"]:
        return {"previous": None, "rows": [], "message": "Bu iki belge farklı kişilere ait görünüyor; karşılaştırılmadı."}
    rows = []
    if cur["kind"] == "lab":
        old = {x["key"]: x for x in other["lab"]["results"]}
        for x in cur["lab"]["results"]:
            o = old.get(x["key"])
            if not o or x["canonical"] is None or o["canonical"] is None:
                continue
            sure = all(v["flag"] not in ("needs_review", "unreadable") for v in (x, o))
            d = x["canonical"] - o["canonical"]
            rows.append({"key": x["key"], "name": x["name"], "unit": x["canonical_unit"], "previous": o["canonical"], "current": x["canonical"], "delta": round(d, 4),
                         "pct": round(100 * d / o["canonical"], 1) if o["canonical"] else None, "verified": sure, "flag": x["flag"]})
    else:
        a, b = (other["ecg"].get("measures") or {}), (cur["ecg"].get("measures") or {})
        for k, n, u in ECG_ROWS:
            if a.get(k) is not None and b.get(k) is not None:
                rows.append({"key": k, "name": n, "unit": u, "previous": a[k], "current": b[k], "delta": round(b[k] - a[k], 1), "pct": None, "verified": True, "flag": None})
    note = "Kişi bilgisi iki belgede de okunamadı; aynı kişiye ait olduklarını kontrol edin." if unknown else None
    return {"previous": other["id"], "previous_date": day(other["created"]), "rows": rows, "message": note}


def render(ar: Archive, r: dict, kind: str) -> tuple[bytes, str]:
    if kind == "json":
        x = {k: v for k, v in r.items() if k not in ("patient_key", "signal_meta")}
        return json.dumps(x, ensure_ascii=False, indent=1).encode("utf-8"), "application/json"
    if kind == "csv":
        return _csv(r), "text/csv; charset=utf-8"
    if kind == "zip":
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
            for f in ar.files(r["id"]):
                if f.startswith("signal."):  # WFDB basligi dosya adini .dat olarak bekler
                    z.writestr(r["id"] + f[6:], ar.get_file(r["id"], f))
                elif f.endswith(".jpg"):
                    z.writestr(f, ar.get_file(r["id"], f))
            z.writestr("kayit.json", render(ar, r, "json")[0])
        return b.getvalue(), "application/zip"
    return _pdf(ar, r), "application/pdf"


def _csv(r: dict) -> bytes:
    if r["kind"] == "lab":
        return csv_bytes([["Parametre", "Değer", "Birim", "Referans", "Durum", "OCR güveni", "Kullanıcı doğruladı"],
                          *[[x["name"], x["value_text"], x["unit"] or "", lab_ref(x), x["flag"], x["confidence"], x["user_verified"]] for x in r["lab"]["results"]]])
    m = (r.get("ecg") or {}).get("measures") or {}
    return csv_bytes([["Ölçüm", "Değer", "Birim"], *[[n, fmt(m[k]), u] for k, n, u in ECG_ROWS if m.get(k) is not None]])


STATUS = {"in_range": "Aralıkta", "high": "Yüksek", "low": "Düşük", "needs_review": "Doğrulanmalı", "unreadable": "Okunamadı", "no_reference": "Referans yok"}


def _pdf(ar: Archive, r: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_LEFT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    from xml.sax.saxutils import escape

    if "HV" not in pdfmetrics.getRegisteredFontNames():
        pdfmetrics.registerFont(TTFont("HV", "C:/Windows/Fonts/segoeui.ttf"))
        pdfmetrics.registerFont(TTFont("HVB", "C:/Windows/Fonts/segoeuib.ttf"))
    ink, mute, line = colors.HexColor("#101828"), colors.HexColor("#5B6676"), colors.HexColor("#D5DBE3")
    p = ParagraphStyle("p", fontName="HV", fontSize=9.5, leading=13.5, textColor=ink, alignment=TA_LEFT)
    h1, h2, sm = (ParagraphStyle("h1", p, fontName="HVB", fontSize=17, leading=22), ParagraphStyle("h2", p, fontName="HVB", fontSize=11, leading=16, spaceBefore=8),
                  ParagraphStyle("sm", p, fontSize=8, leading=11, textColor=mute))
    P = lambda t, s=p: Paragraph(escape(str(t)), s)  # noqa: E731
    out = [P({"ecg": "EKG ön değerlendirmesi", "lab": "Tahlil ön değerlendirmesi"}.get(r["kind"], "Sağlık belgesi"), h1),
           P(f"{r.get('subtype') or ''} · {day(r['created'])} · Görüntü kalitesi: {r.get('quality_label', '-')} · {SOURCE.get(r.get('source'), '')}", sm),
           P(f"Model: {r.get('model', '-')}", sm), Spacer(1, 3 * mm)]
    img = ar.get_file(r["id"], "original.jpg")
    if img:
        from PIL import Image as PI

        im = PI.open(io.BytesIO(img)).convert("RGB")
        if r.get("box"):
            b = r["box"]
            im = im.crop((int(b[0] * im.width), int(b[1] * im.height), int(b[2] * im.width), int(b[3] * im.height)))
        im.thumbnail((1800, 1800))
        bio = io.BytesIO()
        im.save(bio, "JPEG", quality=86)
        bio.seek(0)
        iw, ih = ImageReader(bio).getSize()
        bio.seek(0)
        k = min(180 * mm / iw, 105 * mm / ih)
        out += [Image(bio, iw * k, ih * k), P("Belgenin çekilen görüntüsü (kırpılmış, içerik değiştirilmemiştir)", sm), Spacer(1, 3 * mm)]
    base = [("FONT", (0, 0), (-1, 0), "HVB", 8.5), ("FONT", (0, 1), (-1, -1), "HV", 8.5), ("LINEBELOW", (0, 0), (-1, -1), 0.4, line), ("TEXTCOLOR", (0, 0), (-1, -1), ink),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]
    if r["kind"] == "lab" and r.get("lab"):
        tint = {"green": "#DDF3E6", "red": "#FBDFDD", "yellow": "#FBEFC9", "gray": "#E6E8EB"}
        rows = [["Parametre", "Sonuç", "Birim", "Referans", "Durum"]]
        for i, x in enumerate(r["lab"]["results"], 1):
            rows.append([x["name"], x["value_text"] or "?", x["unit"] or "", lab_ref(x), STATUS[x["flag"]]])
            base.append(("BACKGROUND", (4, i), (4, i), colors.HexColor(tint[x["color"]])))
        out.append(Table(rows, colWidths=[55 * mm, 25 * mm, 30 * mm, 40 * mm, 30 * mm], repeatRows=1, style=TableStyle(base)))
    elif r["kind"] == "ecg" and (r.get("ecg") or {}).get("measures"):
        m, dv = r["ecg"]["measures"], r["ecg"]["device"]["values"]
        dk = {"hr": "hr", "pr_ms": "pr", "qrs_ms": "qrs", "qt_ms": "qt", "qtc_bazett": "qtc"}
        rows = [["Ölçüm", "HealthVision", "Cihazın bastığı"]] + [[n, f"{fmt(m[k])} {u}" if m[k] is not None else "ölçülemedi", str(dv.get(dk.get(k, ""), "-"))] for k, n, u in ECG_ROWS]
        out.append(Table(rows, colWidths=[60 * mm, 50 * mm, 50 * mm], style=TableStyle(base)))
    ex = r.get("explanation") or {}
    if ex:
        out += [P("Yapay zekâ ön değerlendirmesi", h2), P(ex["summary"])]
        for s in ex["sections"]:
            out.append(P(s["title"], h2))
            out += [P(s["text"])] if s.get("text") else [P("•  " + i) for i in s.get("items", [])]
    for k, t in (("user_note", "Kullanıcı notu"), ("physician_note", "Hekim notu")):
        if r.get(k):
            out += [P(t, h2), P(r[k])]
    out += [Spacer(1, 4 * mm), P(ex.get("disclaimer", ""), sm), P(f"Kayıt no: {r['id']} · Oluşturma: {time.strftime('%d.%m.%Y %H:%M')}", sm)]
    b = io.BytesIO()
    SimpleDocTemplate(b, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm, topMargin=14 * mm, bottomMargin=14 * mm, title="HealthVision AI").build(out)
    return b.getvalue()
