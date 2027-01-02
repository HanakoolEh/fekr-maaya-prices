#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""تحديث أسعار بوابة الأسعار المحلية والعالمية (مركز المعلومات ودعم اتخاذ القرار).

بيقرا من الـAPI الرسمي اللي البوابة نفسها بتقرا منه:
  http://app.prices.idsc.gov.eg/api

قواعد ثابتة:
- بناخد **سعر التجزئة** بس (retailAvgPrice). ممنوع سعر الجملة أو سعر الأرض أو سعر البورصة.
- بنرفض أي قيمة صفر أو سالبة.
- لو القيمة اتغيرت أكتر من الضعف في يوم واحد، بنحتفظ بالقيمة القديمة ونعلّم الجديدة "suspect_new" لحد مراجعة بشرية.
- لو آخر تحديث للمصدر أقدم من 7 أيام، بنعلّم السعر "stale" وما بنمسحهوش.
- جدول المحافظات (govs): المصدر الأول هو البوابة الوطنية (متوسطات). لو البوابة وقعت أو مردّتش أسعار، بنقرا جداول الأسعار المنشورة في الصحف اليومية (youm7 / almasryalyoum / gate.ahram / alnaharegypt / alwafd) وكل محافظة لازم يفضل معاها src و url وتاريخ المقال نفسه.
- ممنوع نكتب تاريخ النهاردة على أرقام قديمة: لو مفيش سعر جديد، الملف مش بيتكتب خالص.
"""
import html, json, os, re, sys, time, urllib.error, urllib.parse, urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta, timezone

BASE = "http://app.prices.idsc.gov.eg/api"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "prices.json")
HEADERS = {
    "Accept": "application/json",
    "Referer": "http://www.agriprice.gov.eg/local-prices",
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) fekr-maaya-prices/1.0",
}
# الفئات اللي تهم التطبيق: سلع أساسية، خضراوات، لحوم ودواجن، ألبان، حبوب وبقوليات، فاكهة، أسماك
CATEGORIES = {5, 1, 7, 8, 11, 2, 3}

# ربط معرّف السلعة في البوابة بمفتاح المكوّن في التطبيق (cid).
# بس للمفاتيح اللي اسمها ووحدتها مطابقة ومفيش سلعة تانية بنفس الاسم في نفس الفئة.
# اتأكدت من الربط بمقارنة أرقام البوابة بالجدول الوطني المدمج في ٠٫٩٫٧ (فرق أقل من ١٥٪) يوم ١٦ ديسمبر ٢٠٢٦.
CID = {
    65: "rice", 61: "flour", 63: "sugar", 77: "pasta", 68: "oil_sun", 69: "oil_corn",
    70: "foul", 72: "lentil_brown", 212: "lentil_yellow", 80: "cheese_white", 79: "milk",
    190: "eggs_red", 188: "eggs", 880: "chicken_whole", 877: "beef",
    2: "tomato", 1: "potato", 824: "onion", 341: "carrot", 236: "cucumber", 193: "eggplant",
    245: "pepper", 239: "chili", 164: "zucchini", 5: "lemon", 267: "cabbage", 237: "spinach",
    240: "molokhia", 162: "taro", 311: "beet", 242: "sweet_potato", 163: "green_beans",
    235: "peas", 234: "okra", 82: "banana", 830: "apple", 229: "cantaloupe", 273: "pineapple",
    290: "grapes",
}

STALE_DAYS = 7
DELAY = 2.5
MAX_SECONDS = int(os.environ.get("PRICE_MAX_SECONDS", "600"))
# الوحدة المتوقعة لكل مكوّن — لو البوابة غيّرت الوحدة بنرفض الرقم
UNITS = {k: ("لتر" if k in ("oil_sun", "oil_corn", "milk") else "بيضة" if k in ("eggs", "eggs_red") else "كيلو") for k in set(CID.values())}
SUSPECT_LOW, SUSPECT_HIGH = 0.5, 2.0


def get(path, timeout=30, attempts=2, backoff=(8, 20)):
    """طلب واحد مع إعادة محاولة. البوابة بترفض الطلبات المتكررة بسرعة (400)، فبنهدّي بين المحاولات."""
    last = None
    for i in range(attempts):
        try:
            req = urllib.request.Request(BASE + path, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            last = e
            if i < attempts - 1:
                time.sleep(backoff[min(i, len(backoff) - 1)])
    raise last


def gateway_national(prev, problems, now):
    """أسعار البوابة الوطنية (متوسط تجزئة). لو البوابة واقعة، بيرجع قاموس فاضي."""
    items, fails_in_a_row = {}, 0
    started = time.time()
    for mid in sorted(CID):
        if time.time() - started > MAX_SECONDS:
            problems.append("وصلنا لحد الوقت المسموح — باقي السلع اتخطّت والملف القديم بيفضل")
            break
        key = str(mid)
        if fails_in_a_row >= 3:
            problems.append("وقفنا بعد 3 محاولات فاشلة ورا بعض — الملف القديم بيفضل زي ما هو")
            break
        try:
            info = get("/Prices/GetSubIndicatorInfo/%d" % mid)
            time.sleep(DELAY)
            live = get("/PricesData/GetMainIndicatorData/%d" % mid)
            fails_in_a_row = 0
        except Exception as e:
            fails_in_a_row += 1
            problems.append("%s: %s" % (key, e))
            if key in prev:
                items[key] = prev[key]
            continue
        time.sleep(DELAY)

        unit = (info.get("unitName") or "").strip()
        name = (info.get("subIndicatorName") or "").strip()
        if unit and UNITS.get(CID[mid]) and unit != UNITS[CID[mid]]:
            problems.append("%s (%s): الوحدة اتغيرت (%s) — اتخطّى" % (key, name, unit))
            if key in prev:
                items[key] = prev[key]
            continue

        retail = live.get("retailAvgPrice") or 0
        if retail <= 0:  # مفيش سعر تجزئة النهاردة → منكتبش رقم من مصدر تاني
            if key in prev:
                items[key] = prev[key]
            continue

        raw_date = (live.get("insertionDate") or "")[:10]
        try:
            d = datetime.strptime(raw_date, "%Y-%m-%d").date()
        except Exception:
            d = None

        rec = {
            "cid": CID[mid],
            "name": name,
            "unit": unit,
            "retail_avg": round(float(retail), 2),
            "date": raw_date,
            "source": "بوابة الأسعار المحلية والعالمية — متوسط تجزئة",
        }

        old = prev.get(key)
        if old and old.get("retail_avg"):
            ratio = rec["retail_avg"] / float(old["retail_avg"])
            if ratio < SUSPECT_LOW or ratio > SUSPECT_HIGH:
                rec["retail_avg"] = old["retail_avg"]
                rec["date"] = old.get("date")
                rec["suspect_new"] = round(float(retail), 2)
                rec["suspect_date"] = raw_date
                problems.append("%s (%s): تغيّر مش منطقي %s ← %s، احتفظت بالقديم" %
                                (key, name, old["retail_avg"], retail))

        if d and (now.date() - d) > timedelta(days=STALE_DAYS):
            rec["stale"] = True
        items[key] = rec
    return items


# ===================== المصدر البديل: الأخبار =====================
# البوابة الأولى. لو وقعت، بنقرا جداول الأسعار المنشورة في الصحف اليومية.
# كل محافظة لازم يفضل معاها src و url، وممنوع نكتب تاريخ النهاردة على أرقام قديمة.

DOMAINS = ["youm7.com", "almasryalyoum.com", "gate.ahram.org.eg", "alnaharegypt.com", "alwafd.news"]

GOVS = ["الإسكندرية", "البحيرة", "الغربية", "المنوفية", "كفر الشيخ", "الدقهلية", "القليوبية", "المنيا",
        "بني سويف", "الفيوم", "بورسعيد", "دمياط", "مطروح", "الأقصر", "أسوان"]
NO_DATA = ["الإسماعيلية", "السويس", "أسيوط", "البحر الأحمر", "الوادي الجديد", "شمال سيناء", "جنوب سيناء"]
REMOVED = {
    "الشرقية": "المصري اليوم مكتوب فيه «أسعار تجار الجملة والتجزئة» — مختلط",
    "القاهرة": "المقال فيه قسم سوق العبور للجملة — مصدر مختلط",
    "الجيزة": "المقال فيه قسم سوق العبور للجملة — مصدر مختلط",
    "سوهاج": "قايمة مديرية التموين نزلت مرة واحدة — مصدر مش دوري",
    "قنا": "قايمة واحدة — مصدر مش دوري",
}

# الاسم في المقال -> مفتاح المكوّن
NAMES = [
    ("طماطم", "tomato"), ("بطاطس", "potato"), ("بصل أبيض", "onion"), ("بصل أحمر", "onion"), ("بصل", "onion"),
    ("جزر", "carrot"), ("خيار", "cucumber"), ("باذنجان", "eggplant"), ("كوسة", "zucchini"),
    ("فلفل رومي", "pepper"), ("فلفل بارد", "pepper"), ("فلفل أخضر", "pepper"), ("فلفل حلو", "pepper"),
    ("فلفل حامي", "chili"), ("فلفل حار", "chili"), ("شطة", "chili"),
    ("ليمون", "lemon"), ("ثوم", "garlic"), ("بامية", "okra"), ("بسلة", "peas"), ("فاصوليا خضراء", "green_beans"),
    ("فاصوليا", "green_beans"), ("ملوخية", "molokhia"), ("سبانخ", "spinach"), ("قلقاس", "taro"), ("بطاطا", "sweet_potato"),
    ("ورق عنب", "vine_leaves"), ("كرنب", "cabbage"), ("بنجر", "beet"), ("خس", "lettuce"), ("كابوتشا", "lettuce"),
    ("ذرة", "corn"), ("درة", "corn"), ("خرشوف", "artichoke"), ("زيتون", "olives"),
    ("موز", "banana"), ("تفاح", "apple"), ("برتقال", "orange"), ("يوسفي", "mandarin"), ("كلاماتا", "mandarin"),
    ("جوافة", "guava"), ("كمثرى", "pear"), ("عنب", "grapes"), ("مانجو", "mango"), ("مانجا", "mango"),
    ("فراولة", "strawberry"), ("رمان", "pomegranate"), ("كنتالوب", "cantaloupe"), ("كانتلوب", "cantaloupe"),
    ("بلح سماني", "dates"), ("كاكا", "persimmon"), ("أناناس", "pineapple"), ("اناناس", "pineapple"),
    ("أرز", "rice"), ("دقيق", "flour"), ("سكر", "sugar"), ("مكرونة", "pasta"), ("زيت عباد الشمس", "oil_sun"),
    ("فول", "foul"), ("جبن أبيض", "cheese_white"), ("لبن سائب", "milk"), ("فراخ بيضاء", "chicken_whole"),
    ("لحم كندوز", "beef"),
]

AR_D = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
MAX_BACK_DAYS = 2
# أقصى عمر نقبل بعده استبدال قايمة أوسع بقايمة أضيق (أيام)
NARROW_KEEP_DAYS = 7
# لو قايمة المحافظة أقدم من كده (أيام) ومفيش مرشح من صفحات الأقسام، نجرّب البحث بالاسم
SEARCH_FALLBACK_DAYS = 1
NEWS_MAX_SECONDS = int(os.environ.get("PRICE_NEWS_MAX_SECONDS", "420"))
NEWS_UA = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36",
    "Accept-Language": "ar,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

# إحصاء لكل نطاق — عشان «مفيش جديد» يبقى موثّق مش تخمين
STATS = {d: {"searches": 0, "search_fail": 0, "candidates": 0, "fetched": 0,
             "fetch_fail": 0, "govs": set(), "errors": [], "hub": "مش بيتفتح"} for d in DOMAINS}

# صفحات ثابتة على النطاقات نفسها (مش محرك بحث). المقالات اليومية بتظهر في الصفحة الرئيسية.
HUBS = ["https://www.youm7.com/", "https://www.almasryalyoum.com/", "https://gate.ahram.org.eg/",
        "https://www.alnaharegypt.com/", "https://www.alwafd.news/",
        # صفحات أقسام (أوسع من الرئيسية) — ٦٢٢ فيها مقالات المحافظات، ٣ الاقتصاد
        "https://www.almasryalyoum.com/section/index/622",
        "https://www.almasryalyoum.com/section/index/3"]
SEARCH_USED = {}


def dom_of(url):
    for d in DOMAINS:
        if d in (url or ""):
            return d
    return None


def _ascii_url(url):
    """روابط الصحف فيها عربي مش مشفّر — لازم يتشفّر قبل الطلب."""
    p = urllib.parse.urlsplit(url)
    path = urllib.parse.quote(p.path, safe="/%~:@&=+$,!*'()")
    q = urllib.parse.quote(p.query, safe="=&%~+")
    return urllib.parse.urlunsplit((p.scheme, p.netloc, path, q, ""))


def http_get(url, timeout=25):
    """GET عادي. بيرجع (الرابط النهائي بعد التحويلات، النص)."""
    req = urllib.request.Request(_ascii_url(url), headers=NEWS_UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.geturl(), r.read().decode("utf-8", "ignore")


def html_to_text(h):
    h = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", h)
    h = re.sub(r"(?i)<br\s*/?>", "\n", h)
    h = re.sub(r"(?i)</(p|div|li|tr|h\d|td)>", "\n", h)
    h = re.sub(r"(?s)<[^>]+>", " ", h)
    h = html.unescape(h)
    h = h.replace("\u00a0", " ")
    h = re.sub(r"[ \t]+", " ", h)
    h = re.sub(r"\n\s*\n+", "\n", h)
    return h.strip()


WHOLESALE_MARKS = ("الجملة", "العبور", "البورصة")


def html_paragraphs(h):
    """فقرات المقال. بنحتاجها عشان نقص عند أول قسم جملة."""
    body = h
    ps = re.findall(r"(?is)<p[^>]*>(.*?)</p>", body)
    out = []
    for p in ps:
        x = html_to_text(p)
        x = re.sub(r"\s+", " ", x).strip()
        if "أخبار متعلقة" in x:          # بلوك أخبار متعلقة بيتلزق جوه الفقرة
            x = x.split("أخبار متعلقة")[0].strip()
        if x:
            out.append(x)
    if len(out) < 4:
        out = [l for l in html_to_text(body).split("\n") if l.strip()]
    return out


def retail_prefix(paras):
    """بيرجّع (الفقرات المسموحة، عنوان القسم اللي اتقص عنده أو None).

    أي قسم عنوانه فيه «الجملة/العبور/البورصة» بيتقص من عنده لآخر المقال —
    عشان سعر الجملة ما يتسجلش كأنه تجزئة.
    """
    for i, p in enumerate(paras):
        if any(k in p for k in WHOLESALE_MARKS):
            return paras[:i], p[:80]
    return paras, None


def page_published(html_txt):
    """تاريخ نشر المقال من ميتا الصفحة نفسها (مش تاريخ النهاردة)."""
    for pat in (r'property="article:published_time"[^>]*content="(20\d{2}-\d{2}-\d{2})',
                r'"datePublished"\s*:\s*"(20\d{2}-\d{2}-\d{2})',
                r'itemprop="datePublished"\s+content="(20\d{2}-\d{2}-\d{2})'):
        m = re.search(pat, html_txt or "")
        if m:
            return m.group(1)
    return None


def _name_re(ar):
    """regex لاسم صنف: «ال» اختيارية قبل كل كلمة (الفلفل الحامي = فلفل حامي)."""
    words = [w for w in ar.split() if w]
    return r"\s+".join("(?:\u0627\u0644)?" + re.escape(w) for w in words)


def parse(text):
    """dict مفتاح المكوّن -> سعر، من القايمة المنشورة في المقال.

    - جملة فيها صنف واحد: أول اسم صنف + متوسط أول رقمين.
    - جملة فيها أكتر من صنف: كل صنف بياخد الأرقام اللي بينه وبين اللي بعده.
    - مستبعد: «للواحدة/بالواحدة» (بالقطعة)، و«سكري» مش سكر.
    """
    t = text.translate(AR_D)
    t = t.replace("\u0649", "\u064a").replace("\u0629", "\u0647")
    out = {}
    for seg in re.split(r"[.\n\u061B;]", t):
        seg = seg.strip()
        if "جنيه" not in seg:
            continue
        if any(k in seg for k in ("للواحدة", "بالواحدة", "للواحده", "للوحدة")):
            continue
        hits = []
        for ar, cid in NAMES:
            if ar == "سكر" and "سكري" in seg:
                continue
            ar2 = ar.replace("\u0629", "\u0647").replace("\u0649", "\u064a")
            for m in re.finditer(_name_re(ar2), seg):
                hits.append((m.start(), cid))
        if not hits:
            continue
        hits.sort()
        if seg.count("جنيه") == 1:
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", seg)]
            nums = [n for n in nums if 0 < n < 1000]
            cid = hits[0][1]
            if nums and cid not in out:
                out[cid] = round(sum(nums[:2]) / len(nums[:2]), 2) if len(nums) >= 2 else nums[0]
            continue
        for idx, (pos, cid) in enumerate(hits):
            if cid in out:
                continue
            end = hits[idx + 1][0] if idx + 1 < len(hits) else len(seg)
            chunk = seg[pos:end]
            nums = [float(x) for x in re.findall(r"\d+(?:\.\d+)?", chunk)]
            nums = [n for n in nums if 0 < n < 1000]
            if not nums:
                continue
            out[cid] = round(sum(nums[:2]) / len(nums[:2]), 2) if len(nums) >= 2 else nums[0]
    return out


def art_date(title, text, url, pub=""):
    """تاريخ المقال الحقيقي. ممنوع استخدام تاريخ النهاردة كبديل.

    الترتيب: pubDate من نتيجة البحث -> تاريخ في مسار الرابط -> تاريخ في العنوان -> None (يعني ارفض المقال).
    ممنوع نقرا تاريخ من نص المقال: هيدر الموقع فيه تاريخ النهاردة، وده بيكدب على كل مقال.
    """
    if pub:
        m = re.match(r"\s*(20\d{2}-\d{2}-\d{2})", pub)
        if m:
            return m.group(1)
        try:
            from email.utils import parsedate_to_datetime
            return parsedate_to_datetime(pub.strip()).date().isoformat()
        except Exception:
            pass
    m = re.search(r"/(20\d{2})/(\d{1,2})/(\d{1,2})(?:/|$)", url or "")
    if m:
        y, mo, d = m.groups()
        try:
            return date(int(y), int(mo), int(d)).isoformat()
        except Exception:
            pass
    m = re.search(r"(\d{1,2})\s*[\u2013\u2014\-/]\s*(\d{1,2})\s*[\u2013\u2014\-/]\s*(20\d{2})", title or "")
    if m:
        d, mo, y = m.groups()
        try:
            return date(int(y), int(mo), int(d)).isoformat()
        except Exception:
            pass
    return None


def _rss_items(xml_bytes):
    root = ET.fromstring(xml_bytes)
    out = []
    for it in root.findall(".//item"):
        out.append({
            "title": (it.findtext("title") or "").strip(),
            "url": (it.findtext("link") or "").strip(),
            "pub": (it.findtext("pubDate") or "").strip(),
        })
    return out


def hub_articles():
    """بيلقط روابط مقالات الأسعار من صفحات النطاقات نفسها. مفيش محرك بحث في السكة."""
    pool = []
    for hub in HUBS:
        d = dom_of(hub)
        try:
            final, html_txt = http_get(hub, timeout=20)
        except Exception as e:
            STATS[d]["hub"] = "فشل فتح: %s" % str(e)[:40]
            continue
        STATS[d]["hub"] = "اتفتح"
        n = 0
        for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html_txt, re.S):
            href, txt = m.group(1), html_to_text(m.group(2))
            if not href.startswith("http"):
                href = urllib.parse.urljoin(final, href)
            if dom_of(href) != d or "أسعار" not in txt:
                continue
            pool.append({"title": txt, "url": href, "domain": d, "pub": ""})
            n += 1
        STATS[d]["candidates"] += n
    return pool


def search_articles(query):
    """بحث بدون مفاتيح API. بيجرّب أكتر من واجهة، وأول واحدة بترجع نتايج من النطاقات المسموحة هي اللي تتسجل."""
    SEARCH_USED["queries"] = SEARCH_USED.get("queries", 0) + 1
    backends = [
        ("gnews", "https://news.google.com/rss/search?hl=ar-EG&gl=EG&ceid=EG:ar&q=" + urllib.parse.quote(query)),
        ("bing", "https://www.bing.com/search?format=rss&count=20&q=" + urllib.parse.quote(query)),
    ]
    for name, url in backends:
        if name in SEARCH_USED.get("dead", set()):
            continue
        try:
            req = urllib.request.Request(url, headers=NEWS_UA)
            with urllib.request.urlopen(req, timeout=15) as r:
                items = _rss_items(r.read())
        except Exception as e:
            SEARCH_USED.setdefault("fails", []).append("%s: %s" % (name, e))
            SEARCH_USED.setdefault("dead", set()).add(name)
            continue
        ok = []
        for it in items:
            u = it["url"]
            d = dom_of(u)
            if not d and "news.google.com" in u:
                try:
                    final, _ = http_get(u, timeout=20)
                    u = final
                    d = dom_of(u)
                except Exception:
                    d = None
            if d:
                ok.append({"title": it["title"], "url": u, "domain": d, "pub": it["pub"]})
        if ok:
            SEARCH_USED["backend"] = name
            return ok
    # آخر حل: صفحة بحث DuckDuckGo البسيطة (HTML)
    try:
        if "ddg" in SEARCH_USED.get("dead", set()):
            return []
        _, html_txt = http_get("https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(query), timeout=15)
        urls = re.findall(r'href="(https?://[^"]+)"', html_txt)
        ok = []
        for u in urls:
            d = dom_of(u)
            if d:
                ok.append({"title": "", "url": u, "domain": d, "pub": ""})
        if ok:
            SEARCH_USED["backend"] = "ddg"
            return ok
    except Exception as e:
        SEARCH_USED.setdefault("fails", []).append("ddg: %s" % e)
        SEARCH_USED.setdefault("dead", set()).add("ddg")
    return []


def news_govs(prev_govs, today, report):
    """بيمشي على المحافظات، ويحدّث اللي لقى له مقال جديد. اللي ملقاش بيفضل زي ما هو بتاريخه."""
    govs = {}
    started = time.time()
    pool = hub_articles()
    for gov in GOVS:
        if time.time() - started > NEWS_MAX_SECONDS:
            report.append((gov, "-", "وصلنا لحد وقت الأخبار — باقي المحافظات اتخطّت"))
            if gov in prev_govs:
                govs[gov] = prev_govs[gov]
            continue
        old_prev = prev_govs.get(gov, {})
        from_hub = [c for c in pool if gov in c["title"]]
        if from_hub:
            # نفس المقال بيتكرر في أكتر من صف في الصفحة — منفتحوش مرتين
            seen_urls = set()
            cands = []
            for c in from_hub:
                if c["url"] in seen_urls:
                    continue
                seen_urls.add(c["url"])
                cands.append(c)
        elif pool:
            cands = []   # الصفحات الثابتة اشتغلت ومفيش مقال للمحافظة دي
            # بس لو قايمة المحافظة بقت قديمة (أكتر من يوم) يبقى محتاجين البحث بالاسم
            # عشان محافظة زي مطروح مقالها بينزل الضهر وبيختفي من صفحات الأقسام قبل تشغيل المسا
            stale_days = 99
            if old_prev.get("date"):
                try:
                    stale_days = (today - date.fromisoformat(old_prev["date"])).days
                except Exception:
                    stale_days = 99
            if stale_days > SEARCH_FALLBACK_DAYS:
                cands = search_articles("%s أسعار الخضروات والفاكهة اليوم" % gov)
                for c in cands:
                    STATS[c["domain"]]["candidates"] += 1
        else:
            cands = search_articles("%s أسعار الخضروات والفاكهة اليوم" % gov)
            for c in cands:
                STATS[c["domain"]]["candidates"] += 1
        chosen = None
        rejected = 0
        valid = []
        for c in cands:
            d = c["domain"]
            try:
                final, body_html = http_get(c["url"], timeout=25)
            except Exception as e:
                STATS[d]["fetch_fail"] += 1
                STATS[d]["errors"].append("%s: %s" % (c["url"][:60], str(e)[:40]))
                continue
            STATS[d]["fetched"] += 1
            title = c["title"] or ""
            paras, cut_at = retail_prefix(html_paragraphs(body_html))
            body = "\n".join(paras)
            if gov not in (title + " " + body[:1500]):
                report.append((gov, c["url"], "مرفوض: المقال مش عن المحافظة دي")); rejected += 1
                continue
            if "جملة" in body:
                report.append((gov, c["url"], "مرفوض: جملة")); rejected += 1
                continue
            items = parse(body)
            if len(items) < 4:
                report.append((gov, c["url"], "مرفوض: أرقام قليلة (%d)" % len(items))); rejected += 1
                continue
            adate = art_date(title, body, c["url"], c.get("pub") or page_published(body_html))
            if not adate:
                report.append((gov, c["url"], "مرفوض: مفيش تاريخ للمقال وممنوع نفترض تاريخ النهاردة")); rejected += 1
                continue
            try:
                age = (today - date.fromisoformat(adate)).days
            except Exception:
                age = 99
            if age > MAX_BACK_DAYS:
                report.append((gov, c["url"], "مرفوض: المقال بتاريخ %s (أقدم من %d يوم)" % (adate, MAX_BACK_DAYS))); rejected += 1
                continue
            valid.append((c, items, adate, cut_at))
            continue
        # مفيش «أول مقال سليم» — بنختار الأحدث، ولو في أكتر من مقال بنفس اليوم بناخد الأوسع
        # (عشان مقال فاكهة بس ما يمسحش قايمة خضروات وفاكهة كاملة من نفس اليوم)
        if valid:
            valid.sort(key=lambda v: (v[2], len(v[1])), reverse=True)
            chosen = valid[0]
            if len(valid) > 1:
                report.append((gov, valid[0][0]["url"], "اخترت الأوسع من %d مقال سليم (%d صنف)" % (
                    len(valid), len(valid[0][1]))))
        old = prev_govs.get(gov, {})
        if not chosen:
            if gov in prev_govs:
                govs[gov] = old  # بنسيب القديم بتاريخه، مش بنمسحه
            if not rejected:
                report.append((gov, "-", "مفيش مقال صالح النهاردة"))
            continue
        c, items, adate, cut_at = chosen
        STATS[c["domain"]]["govs"].add(gov)
        if old.get("date") and adate <= old["date"]:
            govs[gov] = old
            report.append((gov, c["url"], "نفس اليوم أو أقدم — مفيش تغيير"))
            continue
        # ممنوع نستبدل قايمة أوسع بقايمة أضيق (مقال فاكهة بس مكان قايمة خضروات وفاكهة)
        # إلا لو القايمة القديمة عدّت ٧ أيام — ساعتها الأحدث أولى حتى لو أضيق.
        old_items_now = old.get("items") or {}
        if old_items_now and len(items) < len(old_items_now):
            try:
                gap = (date.fromisoformat(adate) - date.fromisoformat(old["date"])).days
            except Exception:
                gap = 99
            if gap <= NARROW_KEEP_DAYS:
                govs[gov] = old
                report.append((gov, c["url"], "رفضت الاستبدال: الجديد أضيق (%d < %d) والقديم %d يوم" % (
                    len(items), len(old_items_now), gap)))
                continue
        changes = dict(old.get("changes", {}))
        for cid, v in items.items():
            ov = (old.get("items") or {}).get(cid)
            if ov is not None and abs(ov - v) > 0.009:
                changes[cid] = {"from": ov, "to": v, "date": adate}
        rec = {"date": adate, "type": old.get("type", "غير محدد"),
               "src": c["domain"], "url": c["url"],
               "items": items, "dates": {cid: adate for cid in items}, "changes": changes}
        if cut_at:
            rec["mixed_dropped"] = True
            rec["dropped_from"] = cut_at
        govs[gov] = rec
        report.append((gov, c["url"], "اتحدّث: %d صنف%s" % (
            len(items), " (قصّيت قسم جملة)" if cut_at else "")))
    return govs


def print_source_log():
    print("لوج المصادر (%d):" % len(DOMAINS))
    for d in DOMAINS:
        st = STATS[d]
        errs = " · أخطاء: " + "، ".join(sorted(set(st["errors"]))[:2]) if st["errors"] else ""
        gov_txt = "، ".join(sorted(st["govs"])) if st["govs"] else "ولا محافظة"
        print("- %s: الصفحة الرئيسية %s · مرشح %d · اتفتح %d · فشل فتح %d · محافظات اتستخرجت: %s%s" % (
            d, st["hub"], st["candidates"], st["fetched"], st["fetch_fail"], gov_txt, errs))
    print("استعلامات البحث: %d · الواجهة اللي اشتغلت: %s" % (
        SEARCH_USED.get("queries", 0), SEARCH_USED.get("backend") or "مفيش — كل واجهات البحث فشلت"))
    for f in SEARCH_USED.get("fails", [])[:4]:
        print("  بحث فشل: %s" % f)


def main():
    now = datetime.now(timezone.utc)
    today = now.astimezone().date()

    doc = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            doc = json.load(f)
    prev_nat = ((doc.get("national") or {}).get("items") or {})
    prev_govs = (doc.get("govs") or {})

    problems = []
    nat_items = gateway_national(prev_nat, problems, now)
    print("البوابة: %d سعر وطني%s" % (len(nat_items), "" if nat_items else " — البوابة مش راجعة"))

    report = []
    govs = news_govs(prev_govs, today, report)

    # عدّاد المصادر المتوقفة
    stale = {}
    for g, row in govs.items():
        try:
            age = (today - date.fromisoformat(row.get("date", ""))).days
        except Exception:
            age = None
        if age is None or age > STALE_DAYS:
            stale[g] = {"date": row.get("date"), "age_days": age}

    # هل في حاجة جديدة فعلاً؟
    fresh = any((govs.get(g) or {}).get("date") != (prev_govs.get(g) or {}).get("date") for g in govs)
    nat_new = bool(nat_items) and any((nat_items.get(k) or {}).get("date") != (prev_nat.get(k) or {}).get("date")
                                      for k in nat_items)

    doc["govs"] = govs
    # محافظة بقت في govs ممنوع تفضل في removed (ده تغيير حقيقي في الملف)
    prev_removed = doc.get("removed") or REMOVED
    removed_fixed = any(k in prev_removed for k in govs)
    doc["removed"] = {k: v for k, v in prev_removed.items() if k not in govs}
    doc["no_data"] = doc.get("no_data") or NO_DATA
    doc["stale_sources"] = stale
    doc.setdefault("source", "أسعار المحافظات: قوائم يومية منشورة")
    doc.setdefault("source_url", "http://www.agriprice.gov.eg/local-prices")
    doc.setdefault("schema", 1)
    if nat_items:
        dates = [v.get("date") for v in nat_items.values() if v.get("date")]
        doc["national"] = {
            "generated_at": max(dates) if dates else None,
            "fetched_at": now.isoformat(timespec="seconds"),
            "source": "بوابة الأسعار المحلية والعالمية — مركز المعلومات ودعم اتخاذ القرار (متوسط تجزئة وطني)",
            "source_url": "http://www.agriprice.gov.eg/local-prices",
            "api": BASE,
            "note": "متوسطات وطنية، مش أسعار محافظة. أي عرض في التطبيق لازم يتوسم «تقريبي».",
            "items": nat_items,
        }

    for gov, url, why in report:
        u = url if len(url) <= 70 else url[:40] + "…" + url[-24:]
        print("%s | %s | %s" % (gov, u, why))
    print_source_log()
    if stale:
        print("مصدر متوقف (أكتر من %d يوم): %s" % (
            STALE_DAYS, "، ".join("%s (%s يوم)" % (g, v["age_days"]) for g, v in sorted(stale.items()))))

    if not (fresh or nat_new or removed_fixed):
        # ممنوع نكتب تاريخ النهاردة على أرقام قديمة
        print("::notice::مفيش أي سعر جديد النهاردة — الملف مش هيتكتب، وتواريخ المصادر زي ما هي.")
        return 0 if os.path.exists(OUT) else 1

    doc["generated_at"] = today.isoformat()
    doc["checked_at"] = now.isoformat(timespec="seconds")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print("اتكتب الملف: generated_at %s · محافظات %d · أقدم تاريخ %s · مصادر متوقفة %d" % (
        doc["generated_at"], len(govs),
        min([v.get("date") or "9999" for v in govs.values()] or ["-"]), len(stale)))
    if problems:
        print("ملاحظات البوابة (%d):" % len(problems))
        for pr in problems[:10]:
            print("  -", pr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
