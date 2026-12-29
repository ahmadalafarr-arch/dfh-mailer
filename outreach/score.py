"""Buyer scoring: rank a campaign's leads by how likely and able they are to buy, from free public signals.

Signals (homepage + registry, nothing paid):
  - advertising: Google Ads tag (AW-, googleadservices), Meta pixel, Google Analytics / Tag Manager
  - takes money online: booking, cart/checkout, Stripe/Square/Shopify/WooCommerce, "book now"
  - current domain weakness: not .com, hyphen, digits, long name (the upgrade reason)
  - business age: registration date of their domain (RDAP)
Result: data/campaigns/<slug>/scores.json (kept encrypted with the rest) and an Arabic report e-mail to REPORT_TO.

Run: python -m outreach.score <campaign>[,<campaign>...]
"""
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from email.mime.text import MIMEText

import requests

from .common import CAMPAIGNS, load_campaign, smtp

UA = {"User-Agent": "Mozilla/5.0 (compatible; DFH buyer research)"}
ADS = re.compile(r"(AW-\d{6,}|googleadservices\.com|googleads\.g\.doubleclick|gclid)", re.I)
META = re.compile(r"(fbq\(\s*['\"]init|connect\.facebook\.net/[^\"']*fbevents)", re.I)
ANALYTICS = re.compile(r"(googletagmanager\.com/gtag|googletagmanager\.com/gtm|G-[A-Z0-9]{6,}|GTM-[A-Z0-9]{4,})")
PAY = re.compile(r"(book now|reserve now|booking|checkout|add to cart|cart\b|stripe\.com|squareup|square\.site|"
                 r"shopify|woocommerce|calendly|acuityscheduling|getquote|get a quote|request a quote)", re.I)
RDAP = "https://rdap.org/domain/"


def host(url):
    u = (url or "").strip().lower()
    u = re.sub(r"^https?://", "", u).split("/")[0]
    return u[4:] if u.startswith("www.") else u


def age_years(h):
    try:
        js = requests.get(RDAP + h, headers=UA, timeout=20).json()
        for e in js.get("events", []):
            if e.get("eventAction") == "registration":
                return round((date.today() - date.fromisoformat(e["eventDate"][:10])).days / 365, 1)
    except Exception:
        pass
    return None


def inspect(lead):
    h = host(lead.get("website"))
    out = {"company": lead.get("company", ""), "website": h, "email": lead.get("email", ""), "signals": [],
           "score": 0}
    if not h:
        out["signals"].append("لا موقع")
        return out
    html = ""
    for scheme in ("https://", "http://"):
        try:
            r = requests.get(scheme + h, headers=UA, timeout=15, allow_redirects=True)
            if r.status_code < 400:
                html = r.text[:400000]
                break
        except Exception:
            continue
    pts, sig = 0, out["signals"]
    if not html:
        sig.append("الموقع لا يفتح")
    else:
        if ADS.search(html):
            pts += 30; sig.append("يعلن على Google Ads")
        if META.search(html):
            pts += 15; sig.append("يعلن على Facebook/Instagram")
        if ANALYTICS.search(html):
            pts += 5; sig.append("يقيس الزيارات (Analytics)")
        if PAY.search(html):
            pts += 15; sig.append("يبيع أو يحجز أونلاين")
    sld, _, tld = h.partition(".")
    if tld != "com":
        pts += 15; sig.append(f"دومينه ليس .com (.{tld})")
    if "-" in sld:
        pts += 10; sig.append("في دومينه شرطة")
    if re.search(r"\d", sld):
        pts += 5; sig.append("في دومينه أرقام")
    if len(sld) > 18:
        pts += 5; sig.append("دومينه طويل")
    yrs = age_years(h)
    if yrs is not None:
        out["age"] = yrs
        if yrs >= 5:
            pts += 10; sig.append(f"عمر الشركة على الإنترنت {yrs} سنة")
        elif yrs >= 2:
            pts += 5; sig.append(f"عمر دومينها {yrs} سنة")
    out["score"] = min(100, pts)
    return out


def report(slug, cfg, rows):
    to = os.getenv("REPORT_TO", "").strip()
    if not to:
        return
    tr = "".join(
        f"<tr><td style='padding:6px;border-bottom:1px solid #eee'><b>{r['score']}</b></td>"
        f"<td style='padding:6px;border-bottom:1px solid #eee' dir='ltr'>{r['company']}<br><small>{r['website']}</small></td>"
        f"<td style='padding:6px;border-bottom:1px solid #eee;font-size:13px'>{'، '.join(r['signals']) or '—'}</td></tr>"
        for r in rows)
    html = (f"<div dir='rtl' style='font-family:Arial,sans-serif;font-size:15px'>"
            f"<h2>تقييم المشترين: {cfg.get('domain', slug)}</h2>"
            "<p>الترتيب من الأقوى إلى الأضعف. الإعلان على Google يعني ميزانية تسويق، وهو أقوى حجة لدومين الكلمات المطابقة. "
            "الدرجة مؤشر فقط وليست حكماً.</p>"
            f"<table style='border-collapse:collapse;width:100%'><tr><th>الدرجة</th><th>الشركة</th><th>المؤشرات</th></tr>{tr}</table></div>")
    msg = MIMEText(html, "html", "utf-8")
    msg["Subject"] = f"تقييم المشترين: {cfg.get('domain', slug)} ({len(rows)} شركة)"
    msg["From"], msg["To"] = os.environ["ZOHO_USER"].strip(), to
    s = smtp()
    try:
        s.sendmail(msg["From"], [to], msg.as_string())
    finally:
        s.quit()


def main(slug):
    cfg, leads = load_campaign(slug)
    seen, uniq = set(), []
    for l in leads:
        h = host(l.get("website"))
        key = h or l.get("email")
        if key and key not in seen:
            seen.add(key)
            uniq.append(l)
    with ThreadPoolExecutor(max_workers=6) as ex:
        rows = list(ex.map(inspect, uniq))
    rows.sort(key=lambda r: -r["score"])
    (CAMPAIGNS / slug / "scores.json").write_text(json.dumps(rows, ensure_ascii=False, indent=1), encoding="utf-8")
    report(slug, cfg, rows)
    print(f"{slug}: scored {len(rows)} leads")


if __name__ == "__main__":
    for s in sys.argv[1].split(","):
        try:
            main(s.strip())
        except Exception as e:
            print(f"{s}: score failed: {type(e).__name__}: {e}")
