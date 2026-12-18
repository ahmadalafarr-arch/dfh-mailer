"""Shared helpers: campaign files, state, templates, Zoho SMTP/IMAP."""
import csv
import imaplib
import json
import os
import smtplib
import ssl
from datetime import date
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"                 # decrypted only inside the run; never committed
CAMPAIGNS = DATA / "campaigns"
STATE = DATA / "state"
LEAD_FIELDS = ["company", "website", "email", "angle", "line", "region", "check", "note"]
GENERIC = ("info", "contact", "hello", "sales", "office", "enquiries", "enquiry", "inquiries", "inquiry",
           "admin", "mail", "team", "support", "service", "reception", "booking", "bookings", "appointments",
           "kontakt", "partners", "business", "marketing", "media", "press")


def today():
    return date.today().isoformat()


def campaigns():
    return sorted(p.name for p in CAMPAIGNS.iterdir() if (p / "campaign.yml").exists())


def load_campaign(slug):
    d = CAMPAIGNS / slug
    cfg = yaml.safe_load((d / "campaign.yml").read_text(encoding="utf-8"))
    leads = list(csv.DictReader(open(d / "leads.csv", encoding="utf-8"))) if (d / "leads.csv").exists() else []
    for l in leads:
        for f in LEAD_FIELDS:
            l[f] = (l.get(f) or "").strip()
        l["_raw"] = l["email"]
        if l["email"] == "{REPORT_TO}":                    # test campaign: send to Ahmad's own inbox
            l["email"] = os.getenv("REPORT_TO", "").strip()
        l["email"] = l["email"].lower()
    return cfg, leads


def save_leads(slug, leads):
    p = CAMPAIGNS / slug / "leads.csv"
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LEAD_FIELDS, extrasaction="ignore")
        w.writeheader()
        for l in leads:
            row = dict(l)
            if row.get("_raw") == "{REPORT_TO}":            # never write Ahmad's address into the repo
                row["email"] = "{REPORT_TO}"
            w.writerow(row)


def load_state(slug):
    p = STATE / f"{slug}.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"leads": {}, "paused": ""}


def save_state(slug, st):
    STATE.mkdir(exist_ok=True)
    (STATE / f"{slug}.json").write_text(json.dumps(st, indent=1, ensure_ascii=False), encoding="utf-8")


def do_not_contact():
    p = STATE / "donotcontact.txt"
    return {x.strip().lower() for x in p.read_text().splitlines() if x.strip()} if p.exists() else set()


class _Safe(dict):
    def __missing__(self, k):
        return ""


def render(text, cfg, lead):
    vals = _Safe(domain=cfg.get("domain", ""), price=str(cfg.get("price", "") or ""),
                 company=lead.get("company", ""), line=lead.get("line", ""))
    out = text.format_map(vals)
    return "\n".join(l.rstrip() for l in out.strip().splitlines()) + "\n"


def steps_for(cfg, lead):
    a = (cfg.get("angles") or {}).get(lead.get("angle") or "default") or (cfg.get("angles") or {}).get("default")
    if not a:
        raise ValueError(f"no angle '{lead.get('angle')}' and no 'default' angle in campaign")
    subjects = a.get("subjects") or [a["subject"]]
    # a different subject per company, stable for the whole thread (follow-ups reuse it with "Re:")
    import hashlib
    i = int(hashlib.sha1((lead.get("email") or lead.get("company", "")).encode()).hexdigest(), 16) % len(subjects)
    return subjects[i], a["steps"]


# ---------- Zoho ----------
def _hosts():
    # custom-domain (organization) accounts use smtppro/imappro; Ahmad's account is on zoho.eu
    region = (os.getenv("ZOHO_REGION") or "").strip().lower()
    regions = [region] if region in ("eu", "com", "in", "com.au") else ["eu", "com"]
    return [(pre, r) for r in regions for pre in ("pro", "")]


def smtp():
    user, pw = os.environ["ZOHO_USER"].strip(), os.environ["ZOHO_APP_PASSWORD"].replace(" ", "").strip()
    last = None
    for pre, r in _hosts():
        try:
            s = smtplib.SMTP_SSL(f"smtp{pre}.zoho.{r}", 465, timeout=40, context=ssl.create_default_context())
            s.login(user, pw)
            os.environ["ZOHO_REGION"] = r
            return s
        except Exception as e:
            last = e
    raise RuntimeError(f"Zoho SMTP login failed: {type(last).__name__}: {last}")


def imap():
    user, pw = os.environ["ZOHO_USER"].strip(), os.environ["ZOHO_APP_PASSWORD"].replace(" ", "").strip()
    last = None
    for pre, r in _hosts():
        try:
            m = imaplib.IMAP4_SSL(f"imap{pre}.zoho.{r}", 993)
            m.login(user, pw)
            os.environ["ZOHO_REGION"] = r
            return m
        except Exception as e:
            last = e
    raise RuntimeError(f"Zoho IMAP login failed (is IMAP enabled?): {type(last).__name__}: {last}")
