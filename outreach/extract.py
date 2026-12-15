"""Prepare a campaign before approval.

For every lead: open the company site (home, contact, about, imprint, privacy pages), judge whether the site is
live and active, pick a GENERIC published e-mail (info@, contact@ ...) when none is given, check that the e-mail's
domain accepts mail (MX), optionally verify with MillionVerifier (MV_API_KEY), then write leads.csv and preview.md
(every e-mail of the campaign, ready for Ahmad's review).

Run: python -m outreach.extract <campaign>
"""
import re
import sys
import os
from datetime import date
from urllib.parse import urljoin, urlparse

import dns.resolver
import requests

from .common import CAMPAIGNS, GENERIC, load_campaign, render, save_leads, steps_for

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126 Safari/537.36",
      "Accept-Language": "en,de;q=0.8"}
PAGES = ("", "contact", "contact-us", "contactus", "kontakt", "about", "about-us", "impressum", "imprint",
         "legal", "privacy", "privacy-policy", "datenschutz")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
PARKED = ("domain is for sale", "buy this domain", "this domain may be for sale", "parked free", "sedoparking",
          "afternic", "dan.com", "hugedomains", "domain parking", "related searches", "coming soon",
          "welcome to nginx", "apache2 ubuntu default page", "account suspended", "service suspended",
          "website is under construction", "index of /")


def base_host(url):
    h = urlparse(url if "://" in url else "https://" + url).netloc.lower().split(":")[0]
    return h[4:] if h.startswith("www.") else h


def fetch(url):
    try:
        r = requests.get(url, headers=UA, timeout=20, allow_redirects=True)
        return r.status_code, r.url, r.text[:600000]
    except Exception as e:
        return None, url, type(e).__name__


def site_check(website):
    host = base_host(website)
    start = f"https://{host}"
    code, final, html = fetch(start)
    if code is None:
        code, final, html = fetch(f"http://{host}")
    if code is None:
        return host, "unverified", f"site did not open ({html})", ""
    low = html.lower()
    if code >= 400:
        hint = "blocked by bot protection" if code in (401, 403, 429, 503) else f"HTTP {code}"
        return host, "unverified", hint, ""
    if base_host(final) != host and not base_host(final).endswith("." + host):
        note = f"redirects to {base_host(final)}"
    else:
        note = ""
    if any(p in low for p in PARKED) or len(re.sub(r"<[^>]+>", " ", low).split()) < 40:
        return host, "doubtful", (note + "; " if note else "") + "parked, for sale, empty or suspended", html
    years = [int(y) for y in re.findall(r"(?:©|&copy;|copyright)\s*(?:\d{4}\s*[-–]\s*)?(20\d\d)", low)]
    yr = max(years) if years else None
    if yr and yr < date.today().year - 2:
        return host, "doubtful", (note + "; " if note else "") + f"copyright {yr} (maybe inactive)", html
    t = re.search(r"<title[^>]*>(.*?)</title>", html, re.I | re.S)
    title = re.sub(r"\s+", " ", t.group(1)).strip()[:90] if t else ""
    return host, "active", (note + "; " if note else "") + (f"copyright {yr}" if yr else "live site") + (f"; title: {title}" if title else ""), html


def find_emails(host, first_html):
    found = []
    seen_pages = set()
    for i, page in enumerate(PAGES):
        url = f"https://{host}/{page}" if page else f"https://{host}/"
        if url in seen_pages:
            continue
        seen_pages.add(url)
        html = first_html if i == 0 else (fetch(url)[2] or "")
        for m in EMAIL.findall(html.replace("&#64;", "@").replace("[at]", "@").replace("(at)", "@")):
            m = m.lower().strip(".")
            dom = m.split("@", 1)[1]
            if m.endswith((".png", ".jpg", ".webp", ".svg", ".gif")) or "sentry" in dom or "wixpress" in dom:
                continue
            if not (dom == host or dom.endswith("." + host) or host.endswith("." + dom)):
                continue                                    # only e-mails on the company's own domain
            if m.split("@")[0] in GENERIC and m not in found:
                found.append(m)
        if found and i >= 2:
            break
    found.sort(key=lambda e: GENERIC.index(e.split("@")[0]))
    return found


def has_mx(email):
    dom = email.split("@", 1)[1]
    try:
        return len(dns.resolver.resolve(dom, "MX", lifetime=15)) > 0
    except Exception:
        try:
            dns.resolver.resolve(dom, "A", lifetime=15)      # RFC: A record can receive mail too
            return True
        except Exception:
            return False


def millionverifier(email):
    key = os.getenv("MV_API_KEY", "").strip()
    if not key:
        return ""
    try:
        r = requests.get("https://api.millionverifier.com/api/v3/", params={"api": key, "email": email}, timeout=30)
        return (r.json().get("result") or "").lower()
    except Exception:
        return ""


def prepare(slug):
    global slug_now
    slug_now = slug
    cfg, leads = load_campaign(slug)
    seen = set()
    redo = os.getenv("RECHECK") == "1"
    for l in leads:
        if l["check"] and not redo:                        # already checked earlier: keep result
            if l["email"]:
                seen.add(l["email"])
            continue
        notes = []
        if l["website"]:
            host, status, note, html = site_check(l["website"])
            l["check"] = status
            notes.append(note)
            if not l["email"] and status != "unverified":
                emails = find_emails(host, html)
                if emails:
                    l["email"] = emails[0]
                    notes.append("e-mail found on site")
                else:
                    notes.append("no generic e-mail on site: use contact form")
        if l["email"]:
            if l["email"] in seen:
                notes.append("duplicate e-mail, skipped")
                l["check"] = "skip"
            seen.add(l["email"])
            if not has_mx(l["email"]):
                notes.append("e-mail domain has no mail server")
                l["check"] = "skip"
            mv = millionverifier(l["email"])
            if mv:
                notes.append(f"verifier: {mv}")
                if mv in ("invalid", "disposable"):
                    l["check"] = "skip"
        l["note"] = "; ".join(n for n in notes if n)
    save_leads(slug, leads)
    write_preview(slug, cfg, leads)
    ok = sum(1 for l in leads if l["email"] and l["check"] != "skip")
    print(f"prepared: {len(leads)} leads, {ok} sendable")
    mail_preview(cfg)
    from .sample import main as sample
    sample(slug)                                          # every campaign: a real example to Gmail + Zoho


def mail_preview(cfg):
    """E-mail the review page to Ahmad (the repository itself only holds encrypted data)."""
    to = os.getenv("REPORT_TO", "").strip()
    if not to:
        return
    from email.mime.application import MIMEApplication
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from .common import smtp
    md = (CAMPAIGNS / slug_now / "preview.md").read_bytes()
    msg = MIMEMultipart()
    msg["Subject"] = f"مراجعة حملة {cfg.get('domain')} — بانتظار موافقتك"
    msg["From"], msg["To"] = os.environ["ZOHO_USER"].strip(), to
    msg.attach(MIMEText("<div dir='rtl' style='font-family:Arial'>ملف المراجعة مرفق: كل الرسائل، ثم نماذج التواصل اليدوية في آخره. "
                        "لا يُرسل شيء قبل موافقتك.</div>", "html", "utf-8"))
    att = MIMEApplication(md, Name="review.md")
    att["Content-Disposition"] = 'attachment; filename="review.md"'
    msg.attach(att)
    s = smtp()
    try:
        s.sendmail(msg["From"], [to], msg.as_string())
    finally:
        s.quit()


def write_preview(slug, cfg, leads):
    days = cfg.get("followup_days", [5, 12])
    lab = ["الرسالة الأولى"] + [f"متابعة بعد {d} أيام" for d in days]
    out = [f"# {cfg.get('domain')} — مراجعة الحملة", "",
           f"إيميلات تُرسل آلياً: {sum(1 for l in leads if l['email'] and l['check'] != 'skip')} · نماذج يدوية: {sum(1 for l in leads if not l['email'])} · "
           "كل إيميل يُرسل بتوقيعك الكامل (Ahmad Alafar · Founder | DomainForgeHub · Domain Acquisition & Branding · الروابط).", "",
           f"الحالة: {cfg.get('status')} · الحد اليومي: {cfg.get('daily_limit', 15)} · السعر: {cfg.get('price') or '—'}", ""]
    form = [l for l in leads if not l["email"]]
    for n, l in enumerate([l for l in leads if l["email"]], 1):
        subj, steps = steps_for(cfg, l)
        mark = {"active": "🟢 يعمل ونشط", "doubtful": "🟠 مشكوك في نشاطه", "unverified": "⚪ لم يُتحقق منه",
                "skip": "⛔ لن يُرسل"}.get(l["check"], "⚪ لم يُتحقق منه")
        out += [f"## {n}. {l['company']} — {l['_raw'] if l.get('_raw') == '{REPORT_TO}' else l['email']}", f"{mark} · {l['website']} · الزاوية: {l['angle'] or 'default'}"
                + (f" · {l['note']}" if l["note"] else ""), ""]
        for i, body in enumerate(steps[: len(days) + 1]):
            s = subj if i == 0 else "Re: " + subj
            out += [f"**{lab[i]}** — Subject: {render(s, cfg, l).strip()}", "", "```", render(body, cfg, l).rstrip(), "```", ""]
    if form:
        out += ["---", "", f"# نماذج التواصل ({len(form)}): أرسلها بنفسك", "",
                "لكل جهة رابط موقعها والرسالة الجاهزة. الصقها في نموذج التواصل، وأضف توقيعك في آخرها.", ""]
        for n, l in enumerate(form, 1):
            subj, steps = steps_for(cfg, l)
            out += [f"## {n}. {l['company']} — https://{l['website']}", f"الزاوية: {l['angle']}", "",
                    "```", render(steps[0], cfg, l).rstrip(), "", "Ahmad Alafar", "DomainForgeHub", "hello@domainforgehub.com", "```", ""]
    (CAMPAIGNS / slug / "preview.md").write_text("\n".join(out) + "\n", encoding="utf-8")


if __name__ == "__main__":
    try:
        prepare(sys.argv[1])
    except Exception as e:                                  # public logs: no addresses or names
        print(f"prepare failed: {type(e).__name__}")
        sys.exit(1)
