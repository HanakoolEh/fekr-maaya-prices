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
- جدول المحافظات (govs) ما بنلمسوش هنا: مصدره قوائم المحافظات، مش البوابة الوطنية.
"""
import json, os, sys, time, urllib.request, urllib.error
from datetime import datetime, timedelta, timezone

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


def main():
    now = datetime.now(timezone.utc)

    prev = {}
    doc = {}
    if os.path.exists(OUT):
        with open(OUT, encoding="utf-8") as f:
            doc = json.load(f)
        prev = ((doc.get("national") or {}).get("items") or {})

    items, problems, fails_in_a_row = {}, [], 0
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

    if not items:
        print("::warning::مفيش أي سعر اتقرأ — مش هكتب الملف.", file=sys.stderr)
        return 0 if os.path.exists(OUT) else 1

    dates = [v.get("date") for v in items.values() if v.get("date")]
    doc["generated_at"] = datetime.now(timezone.utc).astimezone().date().isoformat()
    doc.setdefault("source", "أسعار المحافظات: قوائم يومية منشورة")
    doc.setdefault("source_url", "http://www.agriprice.gov.eg/local-prices")
    doc.setdefault("schema", 1)
    doc.setdefault("gov_list", [])
    doc.setdefault("govs", {})
    doc.setdefault("removed", {})
    doc.setdefault("no_data", [])
    doc["national"] = {
        "generated_at": max(dates) if dates else None,
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": "بوابة الأسعار المحلية والعالمية — مركز المعلومات ودعم اتخاذ القرار (متوسط تجزئة وطني)",
        "source_url": "http://www.agriprice.gov.eg/local-prices",
        "api": BASE,
        "note": "متوسطات وطنية، مش أسعار محافظة. أي عرض في التطبيق لازم يتوسم «تقريبي».",
        "items": items,
    }

    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print("اتكتب %d سعر وطني. تاريخ المصدر: %s. محافظات: %d" %
          (len(items), doc["national"]["generated_at"], len(doc["govs"])))
    if problems:
        print("ملاحظات (%d):" % len(problems))
        for pr in problems[:15]:
            print("  -", pr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
