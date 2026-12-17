"""Laboratuvar parametre katalogu.

`plaus` bir referans araligi DEGILDIR: OCR hatasini (kaymis ondalik, eksik rakam) yakalamak icin
insanda olculebilecek uc sinirlardir. Yorum her zaman belgenin kendi referans araligiyla yapilir.
`high` / `low` genel bilgilendirmedir, tani degildir.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass


@dataclass(frozen=True)
class Param:
    key: str
    name: str
    group: str
    aliases: tuple[str, ...]
    units: dict[str, float]  # normalize birim -> kanonik birime carpan (ilk anahtar kanonik)
    plaus: tuple[float, float]  # kanonik birimde
    desc: str
    high: str
    low: str

    @property
    def unit(self) -> str:
        return next(iter(self.units))


_TR = str.maketrans({"ı": "i", "İ": "i", "I": "i", "ş": "s", "Ş": "s", "ğ": "g", "Ğ": "g", "ü": "u", "Ü": "u",
                     "ö": "o", "Ö": "o", "ç": "c", "Ç": "c", "â": "a", "Â": "a", "î": "i", "û": "u"})


def norm(s: str) -> str:
    """Karsilastirma icin: kucuk harf, Turkce karaktersiz, yalnizca harf/rakam/#/%."""
    s = unicodedata.normalize("NFKC", s).translate(_TR).lower()
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9#% ]+", " ", s)).strip()


_SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


def norm_unit(u: str) -> str:
    """'10³/µL', 'x10^3/uL', 'K/uL', 'bin/mm3' -> '10^3/ul' gibi tek bicim."""
    u = u.translate(_SUP).replace("µ", "u").replace("μ", "u").replace("İ", "i").replace("I", "i").replace("ı", "i")
    u = u.lower().replace(" ", "").replace("×", "x").replace("*", "^").strip(".,;:()[]")
    u = u.replace("mm^3", "ul").replace("mm3", "ul").replace("cumm", "ul").replace("mcl", "ul").replace("mci", "ui")
    m = re.fullmatch(r"(?:x|e)?(?:10\^?|10e)([369])/(ul|l)", u)
    if m:
        p, v = int(m.group(1)), m.group(2)
        if v == "l":  # 10^9/L = 10^3/uL, 10^12/L = 10^6/uL
            p = {9: 3}.get(p, p)
        return f"10^{p}/ul"
    if re.fullmatch(r"x?10\^?12/l", u):
        return "10^6/ul"
    if u in ("k/ul", "bin/ul", "g/l.wbc"):
        return "10^3/ul"
    if u in ("m/ul", "mil/ul", "milyon/ul"):
        return "10^6/ul"
    if re.fullmatch(r"ml/(dk|dak|min)(/1[.,]73\s*m\^?2?)?", u):
        return "ml/dk/1.73m2"
    return {"iu/l": "u/l", "ui/l": "u/l", "uiu/ml": "uiu/ml", "uu/ml": "uiu/ml", "ulu/ml": "uiu/ml", "pIU/ml": "uiu/ml", "mlu/l": "uiu/ml", "lu/l": "u/l", "miu/l": "uiu/ml", "mu/l": "uiu/ml",
            "meq/l": "meq/l", "mcg/dl": "ug/dl", "mcg/l": "ug/l", "gr/dl": "g/dl", "mgr/dl": "mg/dl",
            "/ul": "/ul", "fl": "fl", "pg": "pg", "yuzde": "%"}.get(u, u)


UNIT_DISPLAY = {"10^3/ul": "10³/µL", "10^6/ul": "10⁶/µL", "/ul": "/µL", "g/dl": "g/dL", "g/l": "g/L", "mg/dl": "mg/dL",
                "mg/l": "mg/L", "mmol/l": "mmol/L", "meq/l": "mEq/L", "u/l": "U/L", "ng/ml": "ng/mL", "ng/l": "ng/L",
                "pg/ml": "pg/mL", "pg/dl": "pg/dL", "ng/dl": "ng/dL", "uiu/ml": "µIU/mL", "pmol/l": "pmol/L",
                "nmol/l": "nmol/L", "umol/l": "µmol/L", "fl": "fL", "pg": "pg", "%": "%", "ug/dl": "µg/dL",
                "ug/l": "µg/L", "ml/dk/1.73m2": "mL/dk/1.73 m²", "mmol/mol": "mmol/mol"}

P = Param
_K3 = {"10^3/ul": 1, "/ul": 0.001}

CATALOG: list[Param] = [
    # ---------------- Kardiyoloji
    P("TNI", "Troponin I", "Kardiyoloji", ("troponin i", "tni", "ctni", "kardiyak troponin i"),
      {"ng/ml": 1, "ng/l": 0.001, "pg/ml": 0.001, "ug/l": 1}, (0, 500),
      "Kalp kası hücresi hasarında kana geçen protein.",
      "kalp kası hasarı, kalp yetmezliği, aritmi, böbrek yetmezliği, sepsis, pulmoner emboli; seri ölçüm ve klinikle birlikte değerlendirilir",
      "düşük değer tek başına akut koroner sendromu dışlamaz; örnekleme zamanı önemlidir"),
    P("TNT", "Troponin T", "Kardiyoloji", ("troponin t", "tnt", "ctnt", "kardiyak troponin t"),
      {"ng/ml": 1, "ng/l": 0.001, "pg/ml": 0.001, "ug/l": 1}, (0, 100),
      "Kalp kası hücresi hasarında kana geçen protein.",
      "kalp kası hasarı, kronik böbrek hastalığı, kalp yetmezliği, miyokardit",
      "düşük değer tek başına akut koroner sendromu dışlamaz"),
    P("HSTN", "hs-Troponin", "Kardiyoloji", ("hs troponin", "hs troponin i", "hs troponin t", "hstni", "hstnt", "hs tni",
      "hs tnt", "yuksek duyarlikli troponin", "yuksek duyarlikli troponin i", "troponin i hs", "troponin t hs",
      "high sensitive troponin", "high sensitive troponin i", "yuksek hassasiyetli troponin i"),
      {"ng/l": 1, "pg/ml": 1, "ng/ml": 1000}, (0, 500000),
      "Yüksek duyarlıklı troponin; kalp kası hasarını çok düşük düzeyde saptar.",
      "kalp kası hasarı, kalp yetmezliği, böbrek yetmezliği, ağır egzersiz; tek değerden çok saatler içindeki değişim önemlidir",
      "düşük değer tek başına akut koroner sendromu dışlamaz"),
    P("CKMB", "CK-MB", "Kardiyoloji", ("ck mb", "ckmb", "ck mb kutle", "ck mb mass", "kreatin kinaz mb", "ck mb aktivite"),
      {"ng/ml": 1, "ug/l": 1, "u/l": 1}, (0, 2000),
      "Kalp kasında yoğun bulunan kreatin kinaz alt tipi.",
      "kalp kası hasarı, iskelet kası hasarı, yoğun egzersiz", "klinik önemi genellikle yoktur"),
    P("NTPROBNP", "NT-proBNP", "Kardiyoloji", ("nt probnp", "nt pro bnp", "ntprobnp", "n terminal probnp", "pro bnp", "probnp"),
      {"pg/ml": 1, "ng/l": 1}, (0, 200000),
      "Kalp duvarı gerildiğinde salgılanan hormonun öncül parçası.",
      "kalp yetmezliği, atriyal fibrilasyon, böbrek yetmezliği, ileri yaş", "obezitede beklenenden düşük olabilir"),
    P("BNP", "BNP", "Kardiyoloji", ("bnp", "beyin natriuretik peptid", "b tipi natriuretik peptid"),
      {"pg/ml": 1, "ng/l": 1}, (0, 50000),
      "Kalp duvarı gerildiğinde salgılanan hormon.",
      "kalp yetmezliği, atriyal fibrilasyon, böbrek yetmezliği", "obezitede beklenenden düşük olabilir"),
    # ---------------- Hemogram
    P("WBC", "Lökosit (WBC)", "Hemogram", ("wbc", "lokosit", "lokosit wbc", "beyaz kure", "akyuvar", "wbc lokosit", "lokosit sayisi"),
      _K3, (0.05, 500), "Bağışıklık sisteminin beyaz kan hücreleri.",
      "enfeksiyon, iltihap, stres, kortizon kullanımı, kan hastalıkları",
      "viral enfeksiyon, bazı ilaçlar, kemik iliği baskılanması"),
    P("RBC", "Eritrosit (RBC)", "Hemogram", ("rbc", "eritrosit", "eritrosit rbc", "alyuvar", "rbc eritrosit", "eritrosit sayisi"),
      {"10^6/ul": 1}, (0.5, 10), "Oksijen taşıyan kırmızı kan hücreleri.",
      "su kaybı, sigara, yüksek irtifa, kronik akciğer hastalığı", "kansızlık, kanama, böbrek hastalığı"),
    P("HGB", "Hemoglobin (HGB)", "Hemogram", ("hgb", "hb", "hemoglobin", "hemoglobin hgb", "hgb hemoglobin", "hemoglobin hb"),
      {"g/dl": 1, "g/l": 0.1}, (2, 26), "Kanda oksijen taşıyan protein.",
      "su kaybı, sigara, yüksek irtifa, kronik akciğer hastalığı",
      "demir, B12 veya folat eksikliği, kanama, kronik hastalık"),
    P("HCT", "Hematokrit (HCT)", "Hemogram", ("hct", "htc", "hematokrit", "hematokrit hct", "hct hematokrit"),
      {"%": 1, "l/l": 100}, (6, 75), "Kanın hücrelerden oluşan yüzdesi.",
      "su kaybı, sigara, yüksek irtifa", "kansızlık, kanama, fazla sıvı"),
    P("PLT", "Trombosit (PLT)", "Hemogram", ("plt", "trombosit", "trombosit plt", "platelet", "plt trombosit", "trombosit sayisi"),
      _K3, (1, 3000), "Pıhtılaşmayı sağlayan kan hücreleri.",
      "iltihap, demir eksikliği, kemik iliği hastalıkları", "viral enfeksiyon, ilaçlar, bağışıklık kaynaklı yıkım; EDTA kümelenmesi yalancı düşüklük yapabilir"),
    P("MCV", "MCV", "Hemogram", ("mcv", "ortalama eritrosit hacmi"), {"fl": 1}, (40, 160),
      "Kırmızı kan hücrelerinin ortalama büyüklüğü.", "B12 veya folat eksikliği, alkol, karaciğer hastalığı",
      "demir eksikliği, talasemi taşıyıcılığı"),
    P("MCH", "MCH", "Hemogram", ("mch",), {"pg": 1}, (10, 55), "Hücre başına ortalama hemoglobin miktarı.",
      "B12 veya folat eksikliği", "demir eksikliği, talasemi taşıyıcılığı"),
    P("MCHC", "MCHC", "Hemogram", ("mchc",), {"g/dl": 1, "g/l": 0.1, "%": 1}, (18, 45),
      "Hücre içindeki hemoglobin yoğunluğu.", "sferositoz, örnekle ilgili teknik etkenler", "demir eksikliği"),
    P("RDW", "RDW", "Hemogram", ("rdw", "rdw cv", "eritrosit dagilim genisligi"), {"%": 1}, (8, 40),
      "Kırmızı kan hücrelerinin büyüklük farklılığı.", "demir, B12 veya folat eksikliği, karma kansızlık",
      "klinik önemi genellikle yoktur"),
    P("NEU", "Nötrofil (mutlak)", "Hemogram", ("neu", "neu#", "neu #", "notrofil", "notrofil#", "notrofil #", "ne#", "neut#", "neut #", "notrofil sayisi", "netrofil"),
      _K3, (0, 400), "Bakteriyel enfeksiyonlarla savaşan beyaz kan hücreleri.",
      "bakteriyel enfeksiyon, iltihap, stres, kortizon", "viral enfeksiyon, ilaçlar, kemik iliği baskılanması"),
    P("NEU_PCT", "Nötrofil (%)", "Hemogram", ("neu%", "neu %", "notrofil%", "notrofil %", "ne%", "neut%", "neut %"), {"%": 1}, (0, 100),
      "Nötrofillerin beyaz kan hücreleri içindeki yüzdesi.", "bakteriyel enfeksiyon, stres, kortizon", "viral enfeksiyon"),
    P("LYM", "Lenfosit (mutlak)", "Hemogram", ("lym", "lym#", "lym #", "lenfosit", "lenfosit#", "lenfosit #", "ly#", "lymph#", "lenfosit sayisi"),
      _K3, (0, 400), "Virüslere karşı savunma ve bağışıklık belleği hücreleri.",
      "viral enfeksiyon, bazı kan hastalıkları", "stres, kortizon, bağışıklık baskılanması"),
    P("LYM_PCT", "Lenfosit (%)", "Hemogram", ("lym%", "lym %", "lenfosit%", "lenfosit %", "ly%", "lymph%"), {"%": 1}, (0, 100),
      "Lenfositlerin beyaz kan hücreleri içindeki yüzdesi.", "viral enfeksiyon", "stres, kortizon, bakteriyel enfeksiyon"),
    P("MONO", "Monosit (mutlak)", "Hemogram", ("mono", "mono#", "mono #", "monosit", "monosit#", "monosit #", "mo#", "mon#"),
      _K3, (0, 100), "Doku temizliği ve bağışıklıkta görevli hücreler.", "kronik enfeksiyon, iyileşme dönemi, iltihap",
      "klinik önemi genellikle sınırlıdır"),
    P("MONO_PCT", "Monosit (%)", "Hemogram", ("mono%", "mono %", "monosit%", "monosit %", "mo%", "mon%"), {"%": 1}, (0, 100),
      "Monositlerin yüzdesi.", "kronik enfeksiyon, iyileşme dönemi", "klinik önemi genellikle sınırlıdır"),
    P("EOS", "Eozinofil (mutlak)", "Hemogram", ("eos", "eos#", "eos #", "eozinofil", "eozinofil#", "eozinofil #", "eo#"),
      _K3, (0, 100), "Alerji ve parazitlere karşı görevli hücreler.", "alerji, astım, parazit, ilaç reaksiyonu",
      "stres, kortizon"),
    P("EOS_PCT", "Eozinofil (%)", "Hemogram", ("eos%", "eos %", "eozinofil%", "eozinofil %", "eo%"), {"%": 1}, (0, 100),
      "Eozinofillerin yüzdesi.", "alerji, astım, parazit, ilaç reaksiyonu", "stres, kortizon"),
    P("BASO", "Bazofil (mutlak)", "Hemogram", ("baso", "baso#", "baso #", "bazofil", "bazofil#", "bazofil #", "ba#", "bas#"),
      _K3, (0, 50), "En az bulunan beyaz kan hücresi türü.", "alerji, bazı kan hastalıkları", "klinik önemi genellikle yoktur"),
    P("BASO_PCT", "Bazofil (%)", "Hemogram", ("baso%", "baso %", "bazofil%", "bazofil %", "ba%", "bas%"), {"%": 1}, (0, 100),
      "Bazofillerin yüzdesi.", "alerji, bazı kan hastalıkları", "klinik önemi genellikle yoktur"),
    # ---------------- Biyokimya
    P("GLU", "Glukoz", "Biyokimya", ("glukoz", "glucose", "glu", "aclik kan sekeri", "glukoz aclik", "aclik glukozu", "kan sekeri", "aks", "glukoz serum plazma"),
      {"mg/dl": 1, "mmol/l": 18.016}, (10, 2000), "Kan şekeri; açlık durumuna göre yorumlanır.",
      "tokluk, diyabet, stres, kortizon", "uzun açlık, diyabet ilaçları; titreme ve bilinç bulanıklığı varsa hızlı değerlendirme gerekir"),
    P("CREA", "Kreatinin", "Biyokimya", ("kreatinin", "creatinine", "krea", "kreatinin serum", "cre", "crea"),
      {"mg/dl": 1, "umol/l": 0.01131}, (0.05, 40), "Böbreklerin süzdüğü kas kaynaklı atık madde.",
      "böbrek işlev azalması, su kaybı, yüksek kas kütlesi, bazı ilaçlar", "düşük kas kütlesi, gebelik"),
    P("UREA", "Üre", "Biyokimya", ("ure", "urea", "kan ure", "ure serum"), {"mg/dl": 1, "mmol/l": 6.006}, (1, 700),
      "Protein yıkımı sonucu oluşan, böbrekten atılan madde.", "su kaybı, böbrek işlev azalması, yüksek protein alımı, sindirim sistemi kanaması",
      "düşük protein alımı, gebelik, karaciğer hastalığı"),
    P("BUN", "BUN", "Biyokimya", ("bun", "kan ure azotu"), {"mg/dl": 1}, (0.5, 330), "Üre içindeki azot miktarı.",
      "su kaybı, böbrek işlev azalması", "düşük protein alımı, karaciğer hastalığı"),
    P("EGFR", "eGFR", "Biyokimya", ("egfr", "e gfr", "gfr", "tahmini gfr", "egfr ckd epi", "glomeruler filtrasyon hizi"),
      {"ml/dk/1.73m2": 1}, (1, 200), "Böbreklerin dakikada süzdüğü tahmini kan miktarı.",
      "genellikle sorun göstermez", "böbrek işlev azalması; üç aydan uzun sürerse kronik böbrek hastalığı açısından değerlendirilir"),
    P("AST", "AST", "Biyokimya", ("ast", "sgot", "ast sgot", "aspartat aminotransferaz", "aspartat transaminaz"), {"u/l": 1}, (1, 20000),
      "Karaciğer, kalp ve kasta bulunan enzim.", "karaciğer hastalığı, kas hasarı, alkol, ilaçlar", "klinik önemi genellikle yoktur"),
    P("ALT", "ALT", "Biyokimya", ("alt", "sgpt", "alt sgpt", "alanin aminotransferaz", "alanin transaminaz"), {"u/l": 1}, (1, 20000),
      "Ağırlıklı olarak karaciğerde bulunan enzim.", "karaciğer yağlanması, hepatit, ilaçlar, alkol", "klinik önemi genellikle yoktur"),
    P("GGT", "GGT", "Biyokimya", ("ggt", "gama glutamil transferaz", "gamma gt", "gama gt"), {"u/l": 1}, (1, 10000),
      "Karaciğer ve safra yolu enzimi.", "safra yolu hastalığı, alkol, ilaçlar, yağlanma", "klinik önemi genellikle yoktur"),
    P("CRP", "CRP", "Biyokimya", ("crp", "c reaktif protein", "hs crp", "crp turbidimetrik", "c reaktif protein crp"),
      {"mg/l": 1, "mg/dl": 10}, (0, 1000), "Vücuttaki iltihap belirteci.", "enfeksiyon, iltihap, doku hasarı, ameliyat sonrası",
      "klinik önemi yoktur"),
    P("TBIL", "Total Bilirubin", "Biyokimya", ("total bilirubin", "bilirubin total", "bilirubin", "t bilirubin", "bilirubin total serum"),
      {"mg/dl": 1, "umol/l": 0.0585}, (0.01, 60), "Alyuvar yıkım ürünü; karaciğerden atılır.",
      "Gilbert sendromu, karaciğer veya safra yolu hastalığı, alyuvar yıkımı", "klinik önemi yoktur"),
    P("DBIL", "Direkt Bilirubin", "Biyokimya", ("direkt bilirubin", "bilirubin direkt", "d bilirubin", "konjuge bilirubin"),
      {"mg/dl": 1, "umol/l": 0.0585}, (0, 50), "Karaciğerde işlenmiş bilirubin.", "safra yolu tıkanıklığı, karaciğer hastalığı",
      "klinik önemi yoktur"),
    P("ALB", "Albumin", "Biyokimya", ("albumin", "alb", "albumin serum"), {"g/dl": 1, "g/l": 0.1}, (0.5, 8),
      "Karaciğerde üretilen ana kan proteini.", "su kaybı", "karaciğer hastalığı, böbrekten kayıp, iltihap, yetersiz beslenme"),
    P("TP", "Total Protein", "Biyokimya", ("total protein", "protein total", "t protein"), {"g/dl": 1, "g/l": 0.1}, (2, 15),
      "Kandaki tüm proteinlerin toplamı.", "su kaybı, kronik iltihap, bazı kan hastalıkları", "karaciğer veya böbrek hastalığı, yetersiz beslenme"),
    # ---------------- Elektrolitler
    P("NA", "Sodyum", "Elektrolitler", ("sodyum", "sodyum na", "na", "sodium", "na sodyum"), {"mmol/l": 1, "meq/l": 1}, (90, 200),
      "Vücudun su dengesini belirleyen mineral.", "su kaybı, yetersiz su alımı", "fazla sıvı, idrar söktürücüler, kalp, böbrek veya hormon sorunları"),
    P("K", "Potasyum", "Elektrolitler", ("potasyum", "potasyum k", "k", "potassium", "k potasyum"), {"mmol/l": 1, "meq/l": 1}, (1, 12),
      "Kalp ve kas çalışması için kritik mineral.", "böbrek işlev azalması, bazı tansiyon ilaçları; hemolizli örnek yalancı yükseklik yapabilir",
      "kusma, ishal, idrar söktürücüler"),
    P("CA", "Kalsiyum", "Elektrolitler", ("kalsiyum", "kalsiyum ca", "ca", "calcium", "total kalsiyum", "ca kalsiyum"),
      {"mg/dl": 1, "mmol/l": 4.008}, (3, 22), "Kemik, sinir ve kas için gerekli mineral; albümin düzeyiyle birlikte yorumlanır.",
      "paratiroid bezinin fazla çalışması, D vitamini fazlalığı, bazı kanserler", "D vitamini eksikliği, paratiroid yetmezliği, düşük albumin"),
    P("MG", "Magnezyum", "Elektrolitler", ("magnezyum", "magnezyum mg", "mg", "magnesium"), {"mg/dl": 1, "mmol/l": 2.431}, (0.2, 12),
      "Kas, sinir ve kalp ritmi için gerekli mineral.", "böbrek işlev azalması, magnezyum takviyesi", "yetersiz alım, ishal, idrar söktürücüler, alkol"),
    P("P", "Fosfor", "Elektrolitler", ("fosfor", "fosfor p", "phosphorus", "inorganik fosfor", "fosfat"), {"mg/dl": 1, "mmol/l": 3.097}, (0.2, 25),
      "Kemik ve enerji metabolizması minerali.", "böbrek işlev azalması", "yetersiz beslenme, D vitamini eksikliği"),
    # ---------------- Endokrinoloji
    P("TSH", "TSH", "Endokrinoloji", ("tsh", "tiroid stimulan hormon", "tiroid uyarici hormon", "tsh 3 nesil"), {"uiu/ml": 1}, (0, 500),
      "Tiroid bezini çalıştıran hipofiz hormonu.", "tiroid bezinin az çalışması", "tiroid bezinin fazla çalışması, tiroid ilacı fazlalığı"),
    P("FT3", "Serbest T3", "Endokrinoloji", ("ft3", "serbest t3", "free t3", "s t3", "serbest triiyodotironin", "t3 serbest"),
      {"pg/ml": 1, "ng/l": 1, "pmol/l": 0.651, "ng/dl": 10}, (0.1, 50), "Etkin tiroid hormonu.", "tiroid bezinin fazla çalışması",
      "ağır hastalık, tiroid bezinin az çalışması"),
    P("FT4", "Serbest T4", "Endokrinoloji", ("ft4", "serbest t4", "free t4", "s t4", "serbest tiroksin", "t4 serbest"),
      {"ng/dl": 1, "pmol/l": 0.0777, "ng/l": 0.1, "pg/ml": 0.1}, (0.02, 15), "Tiroid bezinin ana hormonu.", "tiroid bezinin fazla çalışması",
      "tiroid bezinin az çalışması"),
    P("PTH", "Parathormon (PTH)", "Endokrinoloji", ("pth", "parathormon", "paratiroid hormon", "intakt pth", "parathormon pth", "ipth"),
      {"pg/ml": 1, "ng/l": 1, "pmol/l": 9.43}, (0.5, 6000), "Kalsiyum dengesini ayarlayan hormon.",
      "paratiroid bezinin fazla çalışması, D vitamini eksikliği, böbrek hastalığı", "paratiroid yetmezliği, kalsiyum yüksekliği"),
    P("VITD", "Vitamin D (25-OH)", "Endokrinoloji", ("vitamin d", "25 oh vitamin d", "25 hidroksi vitamin d", "d vitamini", "25 oh d vitamini",
      "vitamin d 25 oh", "25 hidroksi d vitamini", "25 oh vitamin d3", "vitamin d3"), {"ng/ml": 1, "ug/l": 1, "nmol/l": 0.4006}, (1, 400),
      "Kemik ve kas sağlığı için gerekli vitaminin depo hali.", "fazla takviye kullanımı", "az güneşlenme, yetersiz alım, emilim bozukluğu"),
    P("B12", "Vitamin B12", "Endokrinoloji", ("vitamin b12", "b12", "b12 vitamini", "kobalamin", "vit b12", "vitamin b 12"),
      {"pg/ml": 1, "ng/l": 1, "pmol/l": 1.355}, (20, 20000), "Kan yapımı ve sinir sistemi için gerekli vitamin.",
      "takviye kullanımı, karaciğer hastalığı", "vejetaryen beslenme, emilim bozukluğu, mide ilaçları, metformin"),
    P("FOL", "Folat", "Endokrinoloji", ("folat", "folik asit", "folic acid", "folat serum", "serum folat"), {"ng/ml": 1, "ug/l": 1, "nmol/l": 0.4413}, (0.2, 100),
      "Kan hücresi yapımı için gerekli vitamin.", "takviye kullanımı", "yetersiz beslenme, alkol, bazı ilaçlar"),
    P("HBA1C", "HbA1c", "Endokrinoloji", ("hba1c", "hb a1c", "hemoglobin a1c", "glikozile hemoglobin", "a1c", "glikolize hemoglobin", "hba1c ngsp"),
      {"%": 1}, (2.5, 22), "Son 2-3 ayın ortalama kan şekerini yansıtır.", "diyabet veya yetersiz şeker kontrolü",
      "alyuvar ömrünü kısaltan durumlar, kan kaybı"),
    # ---------------- Lipid paneli
    P("LDL", "LDL Kolesterol", "Lipid paneli", ("ldl", "ldl kolesterol", "kolesterol ldl", "ldl c", "ldl kolesterol direkt", "ldl cholesterol"),
      {"mg/dl": 1, "mmol/l": 38.67}, (1, 900), "Damar duvarında birikebilen kolesterol; hedef değer kişisel riske göre belirlenir.",
      "beslenme, kalıtım, tiroid bezinin az çalışması", "ilaç tedavisi, yetersiz beslenme"),
    P("HDL", "HDL Kolesterol", "Lipid paneli", ("hdl", "hdl kolesterol", "kolesterol hdl", "hdl c", "hdl cholesterol"),
      {"mg/dl": 1, "mmol/l": 38.67}, (2, 200), "Kolesterolü karaciğere geri taşıyan parçacık.", "genellikle sorun göstermez",
      "hareketsizlik, sigara, insülin direnci, yüksek trigliserid"),
    P("CHOL", "Total Kolesterol", "Lipid paneli", ("total kolesterol", "kolesterol total", "kolesterol", "t kolesterol", "cholesterol", "total cholesterol"),
      {"mg/dl": 1, "mmol/l": 38.67}, (20, 1200), "Kandaki toplam kolesterol.", "beslenme, kalıtım, tiroid bezinin az çalışması",
      "yetersiz beslenme, karaciğer hastalığı"),
    P("TG", "Trigliserid", "Lipid paneli", ("trigliserid", "trigliserit", "triglycerides", "tg", "triglyceride"), {"mg/dl": 1, "mmol/l": 88.57}, (5, 15000),
      "Kandaki yağ; açlık durumuna göre yorumlanır.", "tokluk, şekerli beslenme, alkol, diyabet, kalıtım", "yetersiz beslenme"),
]

BY_KEY = {p.key: p for p in CATALOG}
# En uzun ad once eslesir: "hs troponin i" -> HSTN (TNI degil), "nt probnp" -> NTPROBNP (BNP degil)
ALIASES: list[tuple[str, Param]] = sorted(((norm(a), p) for p in CATALOG for a in p.aliases), key=lambda t: -len(t[0]))
ALL_UNITS = {u for p in CATALOG for u in p.units} | {"mmol/mol", "sn", "mm/h", "mm/saat", "ng/dl", "ug/dl", "pg/dl"}

PANELS = {"Hemogram": "Hemogram", "Biyokimya": "Biyokimya", "Elektrolitler": "Biyokimya", "Lipid paneli": "Lipid paneli",
          "Endokrinoloji": "Hormon / vitamin", "Kardiyoloji": "Kardiyak belirteçler"}


def display_unit(u: str | None) -> str | None:
    return UNIT_DISPLAY.get(u, u) if u else None
