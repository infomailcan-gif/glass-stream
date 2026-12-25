"""Medical Explanation Service: olcumlerden deterministik Turkce aciklama ve sesli bildirim metni.

Kart metni LLM'e bagli degildir: her cumle olculmus bir degere dayanir. LLM yalnizca "Prompt Ver"
sohbetinde bu yapilandirilmis veriyi aciklamak icin kullanilir (conversation.py).
"""

from __future__ import annotations

import re

from . import DISCLAIMER
from .labs.catalog import BY_KEY
from .labs.parser import ISSUE_TR

NO_ABSENCE = ("Listede yer almayan bir bulgunun olmadığı anlamına gelmez. ST değişikliği algılaması deneyseldir; göğüs ağrısı, nefes darlığı veya "
              "bayılma varsa sonucu beklemeden 112'yi arayın.")

ECG_ISSUE = {
    "calibration_unknown": "Kâğıt hızı okunamadı", "gain_unknown": "Kazanç (mm/mV) okunamadı; genlik ve ST ölçümü yapılmadı",
    "layout_uncertain": "Derivasyon yerleşimi kesin değil", "layout_unknown": "Derivasyon yerleşimi tanınmadı; yalnızca hız ve ritim düzeni değerlendirildi",
    "row_count_mismatch": "Bazı satırlar okunamadı; derivasyon adları güvenilir değil", "low_signal_quality": "Sinyal kalitesi düşük; sınıflandırma modeli çalıştırılmadı",
    "leads_unknown": "Derivasyon adları belirlenemedi", "qrs_unclear": "QRS sınırları net değil; aralıklar ölçülmedi", "no_trace": "EKG çizgisi bulunamadı",
    "too_short": "Kayıt ölçüm için çok kısa", "few_beats": "Yeterli atım yok", "upside_down": "Kâğıt ters görünüyor",
    "hr_implausible": "Hesaplanan hız olası değil", "grid_scale_uncertain": "Kâğıttaki kare ölçeği doğrulanamadı",
    "grid_scale_corrected": "Kare ölçeği sayfanın kendi ızgarasından yeniden hesaplandı",
    "enhanced_retry": "İlk okuma başarısızdı; fotoğraf keskinleştirilip kontrastı artırılarak yeniden okundu",
    "scale_from_page_width": "Kareler seçilemedi; sayfanın standart 12 derivasyon çıktısı (iz 250 mm) olduğu VARSAYILDI. Kalp hızı yaklaşıktır",
    "calibration_assumed": "Kâğıt hızı okunamadı; standart 25 mm/sn VARSAYILDI. Kayıt 50 mm/sn ise gerçek hız bunun iki katı, süreler yarısıdır",
    "qrs_approximate": "Orta çözünürlük: QRS süresi olduğundan 15-25 ms geniş ölçülebilir; 'geniş QRS' eşiği 140 ms alındı",
    "low_resolution": "Görüntü çözünürlüğü düşük; yalnızca kalp hızı ve ritim düzeni ölçüldü (aralıklar, aks ve morfoloji için daha yakından bakın)",
}


def _join(x: list[str]) -> str:
    return x[0] if len(x) == 1 else ", ".join(x[:-1]) + " ve " + x[-1] if x else ""


def lead_type(n: int) -> str:
    return "12 derivasyonlu EKG" if n == 12 else "Tek derivasyonlu EKG" if n == 1 else f"{n} derivasyonlu EKG" if n else "EKG (derivasyonlar belirlenemedi)"


def ecg_explanation(e: dict) -> dict:
    """{'summary', 'sections': [{title, text|items}], 'disclaimer'}"""
    if e["status"] != "ok":
        return {"summary": e["message"], "sections": [{"title": "Belirsiz alanlar", "items": [ECG_ISSUE.get(i, i) for i in e["issues"]]}], "disclaimer": DISCLAIMER}
    m, sec = e["measures"], []
    parts = []
    if m["hr"]:
        parts.append(f"ventriküler hız {m['hr']:.0f}/dk")
    for k, nm in (("pr_ms", "PR"), ("qrs_ms", "QRS"), ("qt_ms", "QT"), ("qtc_fridericia", "QTc (Fridericia)")):
        if m[k]:
            parts.append(f"{nm} {m[k]:.0f} ms")
    if m["axis_deg"] is not None:
        parts.append(f"elektriksel aks {m['axis_deg']}°")
    cal = e["calibration"]
    src = {"paper_text": "kâğıttan okundu", "user": "kullanıcı onayladı", "device_rate": "cihazın bastığı kalp hızıyla eşleştirildi",
           "assumed": "OKUNAMADI, standart değer varsayıldı; farklıysa kalibrasyonu düzeltin"}.get(cal["source"], "")
    sec.append({"title": "Ölçümler", "text": f"{len(m['r_times'])} atım üzerinden: " + ", ".join(parts) + f". Kalibrasyon {cal['speed']:g} mm/sn"
                + (f", {cal['gain']:g} mm/mV" if cal["gain"] else "") + f" ({src})."})
    sec.append({"title": "Ritim", "text": e["rhythm"] + "."})
    f = e["findings"]
    if f:
        sec.append({"title": "Potansiyel bulgular", "items": [x["name"] + (f" — {x['reason']}" if x.get("reason") else
                    f" — model puanı {x['score']:.2f} (test duyarlılığı %{100 * x['test_sensitivity']:.0f}, özgüllüğü %{100 * x['test_specificity']:.0f})")
                    + (" [deneysel]" if x.get("experimental") else "") for x in f]})
    elif e.get("limited"):
        sec.append({"title": "Potansiyel bulgular", "text": "Bu çözünürlükte bulgu değerlendirmesi yapılmadı. Ayrıntılı ölçüm için EKG'ye daha yakından bakın."})
    else:
        sec.append({"title": "Potansiyel bulgular", "text": "Değerlendirilen bulgulardan eşiği geçen olmadı."})
    if e["cross_check"]:
        sec.append({"title": "Kaynakların karşılaştırılması", "items": [c["text"] for c in e["cross_check"]]})
    unc = [ECG_ISSUE.get(i, i) for i in e["issues"]]
    if e["lead_count"] < 12:
        unc.append(f"Görünen derivasyon sayısı {e['lead_count']}; 12 derivasyon gerektiren bulgular değerlendirilmedi")
    miss = [n for k, n in (("pr_ms", "PR"), ("qrs_ms", "QRS"), ("qt_ms", "QT")) if not m[k]]
    if miss:
        unc.append(f"{_join(miss)} güvenilir biçimde ölçülemedi")
    sec.append({"title": "Belirsiz alanlar ve sınırlar", "items": [*unc, NO_ABSENCE]})
    n = len(f)
    s = e["rhythm"] + (f", hız {m['hr']:.0f}/dk" if m["hr"] else "") + ". " + (f"Doğrulanması gereken {n} bulgu var." if n else "Eşiği geçen bulgu yok; bu, EKG'nin normal olduğu anlamına gelmez.")
    if e.get("limited"):
        qc = {"narrow": " QRS dar görünüyor (kaba sınıflama; süre ölçülmedi).", "wide": " QRS geniş görünüyor (kaba sınıflama; süre ölçülmedi).",
              "borderline": " QRS genişliği sınırda; bu çözünürlükte ayırt edilemedi."}.get((e.get("qrs_estimate") or {}).get("class"), "")
        s = (f"Kalp hızı yaklaşık {m['hr']:.0f}/dk, " if m["hr"] else "") + e["rhythm"] + "." + qc + " Çözünürlük düşük: aralıklar ve bulgular değerlendirilmedi."
    if cal["source"] == "assumed":
        s += " Kâğıt hızı 25 mm/sn varsayıldı."
    return {"summary": s, "sections": sec, "disclaimer": DISCLAIMER}


# ---------------------------------------------------------------- tahlil
def fmt(v: float | None) -> str:
    return "" if v is None else f"{v:g}".replace(".", ",")


def lab_ref(r: dict) -> str:
    lo, hi = r["ref_low"], r["ref_high"]
    return f"{fmt(lo)} - {fmt(hi)}" if lo is not None and hi is not None else f"< {fmt(hi)}" if hi is not None else f"> {fmt(lo)}" if lo is not None else "okunamadı"


def lab_param(r: dict) -> dict:
    """Tek parametrenin acilan ayrinti metni."""
    p = BY_KEY[r["key"]]
    val = f"{r['value_text']} {r['unit'] or ''}".strip()
    if r["flag"] == "unreadable":
        st = "Değer okunamadı ve tahmin edilmedi. Belgeden kontrol edip elle girebilirsiniz."
    elif r["flag"] == "needs_review":
        st = f"Okunan değer {val}; doğrulanması gerekiyor: " + "; ".join(ISSUE_TR.get(i, i).lower() for i in r["issues"]) + "."
    elif r["flag"] == "no_reference":
        st = f"Değer {val}. Belgede referans aralığı okunamadığı için karşılaştırma yapılmadı."
    elif r["flag"] == "in_range":
        st = f"Değer {val}, belgedeki referans aralığında ({lab_ref(r)}). Bu, tek başına hastalık bulunmadığı anlamına gelmez."
    else:
        st = f"Değer {val}, belgedeki referans aralığının {'üstünde' if r['flag'] == 'high' else 'altında'} ({lab_ref(r)})."
    causes = None
    if r["flag"] in ("high", "low"):
        causes = f"{'Yüksekliğin' if r['flag'] == 'high' else 'Düşüklüğün'} genel olası nedenleri: {p.high if r['flag'] == 'high' else p.low}."
    return {"about": p.desc, "status": st, "causes": causes}


def lab_explanation(lab: dict) -> dict:
    rs = lab["results"]
    out = [r for r in rs if r["flag"] in ("high", "low")]
    rev = [r for r in rs if r["flag"] in ("needs_review", "unreadable")]
    ok = [r for r in rs if r["flag"] == "in_range"]
    sec = []
    if out:
        sec.append({"title": "Referans dışındaki değerler", "items": [f"{r['name']}: {r['value_text']} {r['unit'] or ''} ({'yüksek' if r['flag'] == 'high' else 'düşük'}, "
                    f"referans {lab_ref(r)}). Olası nedenler: {BY_KEY[r['key']].high if r['flag'] == 'high' else BY_KEY[r['key']].low}." for r in out]})
    if rev:
        sec.append({"title": "Doğrulanması gereken değerler", "items": [f"{r['name']}: {r['value_text'] or 'okunamadı'} — " + "; ".join(ISSUE_TR.get(i, i) for i in r["issues"][:3]) for r in rev]})
    pat = _patterns({r["key"]: r for r in rs})
    if pat:
        sec.append({"title": "Birlikte değerlendirme", "items": pat})
    sec.append({"title": "Sınırlar", "items": [*lab["warnings"], *([f"{len(lab['unmapped'])} satır tanınmadı ve değerlendirmeye alınmadı"] if lab["unmapped"] else []),
               "Referans aralığında olmak hastalık bulunmadığını göstermez; referans dışı olmak da tek başına hastalık ya da acil durum anlamına gelmez."]})
    s = f"{len(rs)} parametre okundu: {len(ok)} referans aralığında, {len(out)} referans dışında" + (f", {len(rev)} doğrulanmalı" if rev else "") + "."
    return {"summary": s, "sections": sec, "disclaimer": DISCLAIMER}


def _patterns(r: dict) -> list[str]:
    f = lambda k: r[k]["flag"] if k in r else None  # noqa: E731
    out = []
    if f("HGB") == "low":
        if f("MCV") == "low":
            out.append("Hemoglobin ve MCV birlikte düşük: küçük hücreli kansızlık örüntüsü; demir parametreleriyle değerlendirilmesi uygun olabilir.")
        elif f("MCV") == "high":
            out.append("Hemoglobin düşük, MCV yüksek: büyük hücreli kansızlık örüntüsü; B12 ve folat düzeyiyle değerlendirilmesi uygun olabilir.")
    if f("TSH") == "high" and f("FT4") == "low":
        out.append("TSH yüksek, serbest T4 düşük: tiroid bezinin az çalışmasıyla uyumlu örüntü.")
    if f("TSH") == "low" and f("FT4") == "high":
        out.append("TSH düşük, serbest T4 yüksek: tiroid bezinin fazla çalışmasıyla uyumlu örüntü.")
    if f("CREA") == "high" and f("EGFR") == "low":
        out.append("Kreatinin yüksek, eGFR düşük: böbrek süzme işlevinde azalmayla uyumlu; önceki değerlerle karşılaştırılması önemlidir.")
    if f("CA") == "high" and f("PTH") == "high":
        out.append("Kalsiyum ve parathormon birlikte yüksek: paratiroid bezinin fazla çalışmasıyla uyumlu örüntü.")
    if f("WBC") == "high" and f("CRP") == "high":
        out.append("Lökosit ve CRP birlikte yüksek: enfeksiyon veya iltihapla uyumlu olabilir.")
    return out


# ---------------------------------------------------------------- sesli bildirim
_NUM = {1: "bir", 2: "iki", 3: "üç", 4: "dört", 5: "beş", 6: "altı", 7: "yedi", 8: "sekiz", 9: "dokuz", 10: "on"}


def say_detected(cls: str) -> str:
    return {"ecg": "EKG okunuyor.", "lab": "Tahlil okunuyor."}.get(cls, "Belge okunuyor.")  # kisa: sonuc anonsunu geciktirmesin


def say_known(kind: str) -> str:
    """Ayni belge yeniden cekildi: yeni kayit acilmaz, hekim neden sonuc gelmedigini bilsin."""
    return {"ecg": "Bu EKG'ye daha önce bakıldı.", "lab": "Bu tahlile daha önce bakıldı."}.get(kind, "Bu belgeye daha önce bakıldı.")


def say_retry(kind: str) -> str:
    """Ilk okunamayista hekimden bir sey istenmez (kirmizi alanda dusunecek vakit yok): sistem kendisi yeniden ceker."""
    return {"ecg": "EKG net çıkmadı, yeniden çekiyorum.", "lab": "Tahlil net çıkmadı, yeniden çekiyorum."}.get(kind, "Belge net çıkmadı, yeniden çekiyorum.")


def _spoken(name: str) -> str:
    """Bulgu adinin okunacak hali: parantez ici aciklamalar (esik, derivasyon listesi) sesli okunmaz."""
    return re.sub(r"\s*\([^)]*\)", "", name).strip()


def say_result(rec: dict, detail: str = "short") -> str:
    """Kisa bildirim deger ve tani icermez; ayrintili secenekte olculen degerler okunur."""
    if rec["kind"] == "ecg":
        e = rec["ecg"]
        if e["status"] == "needs_calibration":
            return "EKG tarandı ama kâğıt hızı okunamadı. Ölçüm için uygulamada kalibrasyonu onaylayın."
        if e["status"] != "ok":
            return "EKG okunamadı. Biraz yaklaşın ve düz bakın."
        m, n = e["measures"], len(e["findings"])
        assumed = " Kâğıt hızı yirmi beş varsayıldı." if (e.get("calibration") or {}).get("source") == "assumed" else ""
        if e.get("limited"):  # dusuk cozunurluk: yalnizca hiz ve duzen
            reg = "düzenli" if (m.get("rr_cv") or 0) < 0.08 else "hafif değişken" if (m.get("rr_cv") or 0) < 0.15 else "düzensiz"
            # QRS / PR / QT bu cozunurlukte milisaniye olarak VERILMEZ: tam sayfa EKG'de (3,9 piksel/mm) QRS medyan +45 ms
            # genis olculuyor, yanlilik duzeltilse bile %19'u 25 ms'den fazla sapiyor (eval_qrs_lowres.py). Yalnizca kaba
            # sinif soylenir (ecg.pipeline.coarse_qrs). Anons kisa tutulur (kirmizi alanda 8 saniyelik cumle dinlenmiyor) ama
            # kagit hizi varsayimi ATILMAZ: kayit 50 mm/sn ise soylenen hiz gercegin yarisidir, hekim bunu duymali.
            # "QRS icin yaklasin" her anonsta yineleniyordu ve hekimi oyaliyordu (2026-12-25): olculemeyen sey SOYLENMEZ,
            # olculebilen her sey soylenir: hiz sinifi, ritim duzeni, secilebildiyse QRS dar / genis.
            rate = "bradikardi" if m["hr"] < 60 else "taşikardi" if m["hr"] > 100 else "normal aralıkta"
            q = {"narrow": " QRS dar görünüyor.", "wide": " QRS geniş görünüyor."}.get((e.get("qrs_estimate") or {}).get("class"), "")
            return f"Kalp hızı yaklaşık {m['hr']:.0f}, {rate}. Ritim {reg}.{q}{assumed}"
        if detail != "detailed":
            return ("EKG okundu. " + (f"Doğrulanması gereken {_NUM.get(n, n)} bulgu mevcut." if n else "Eşiği geçen bulgu yok; bu, EKG'nin normal olduğu anlamına gelmez.")
                    + assumed + " Ayrıntıları uygulamada inceleyebilirsiniz.")
        t = (f"Kalp hızı {m['hr']:.0f}. " if m["hr"] else "") + _spoken(e["rhythm"]) + ". "  # vizitte once sonuc: giris cumlesi yok
        iv = [f"{nm} {m[k]:.0f}" for k, nm in (("pr_ms", "PR"), ("qrs_ms", "QRS"), ("qt_ms", "QT"), ("qtc_fridericia", "QTc")) if m.get(k)]
        if iv:
            t += ", ".join(iv) + " milisaniye. "
        t += (f"{_NUM.get(n, n).capitalize() if n in _NUM else n} bulgu: " + _join([_spoken(f["name"]) for f in e["findings"][:5]]) + "." if n
              else "Eşiği geçen bulgu yok; bu, EKG'nin normal olduğu anlamına gelmez.")
        return t + assumed
    if rec["kind"] == "lab":
        rs = rec["lab"]["results"]
        if not rs:
            return "Tahlil okunamadı. Yaklaşın ya da ekranı büyütün."
        out, rev = [r for r in rs if r["flag"] in ("high", "low")], [r for r in rs if r["flag"] in ("needs_review", "unreadable")]
        t = "Tahlil tarandı. " + (f"{_NUM.get(len(out), len(out)).capitalize() if len(out) in _NUM else len(out)} parametre belge üzerindeki referans aralığının dışında. "
                                  if out else "Okunan değerler belgedeki referans aralığında. " if not rev else "")
        if detail == "detailed" and out:
            t += _join([f"{r['name'].split(' (')[0]} {'yüksek' if r['flag'] == 'high' else 'düşük'}" for r in out[:6]]) + ". "
        if rev:
            t += f"{_NUM.get(len(rev), len(rev)).capitalize() if len(rev) in _NUM else len(rev)} değerin doğrulanması gerekiyor."
        return t.strip()
    return "Sağlık belgesi tarandı ve metni kaydedildi."


def say_low_quality(reasons: list[str]) -> str:
    if "ekran_parlak" in reasons:  # monitor hem yayinda hem fotografta patlak: icerik secilemiyor
        return "Ekran çok parlak, içerik seçilemiyor. Biraz yaklaşın ya da ekran parlaklığını kısın."
    if "parlama" in reasons:
        return "Belgede parlama var. Açıyı biraz değiştirin."
    if "karanlik" in reasons:
        return "Ortam karanlık. Belgeyi daha aydınlık bir yerde görüntüleyin."
    if "uzak" in reasons:
        return "Çok uzak. Biraz yaklaşın."
    return "Görüntü bulanık. Başınızı kısa süre sabit tutun."
