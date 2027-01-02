"""Daily sender. Runs several times a day (one run per region's business morning).

1. Reads the Zoho inbox: any reply from a lead's domain stops that lead; bounce notices mark the address bad.
2. Pauses a campaign whose bounce rate passes 5% (after 10 sends) and alerts Ahmad.
3. Sends what is due for leads of this run's region, only for campaigns with status: approved —
   first e-mail, then follow-ups (same thread) after followup_days without a reply.
   Limits: campaign daily_limit and a global DAILY_CAP (default 25) per day; random 25-70 s gaps.
4. Last run of the day (--report) e-mails Ahmad an Arabic summary.

Run: python -m outreach.run --region EU [--report]
"""
import argparse
import email
import json
import os
import random
import re
import time
from datetime import date, datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape

SIG_TEXT = """
--
Ahmad Alafar
Founder | DomainForgeHub
Domain Acquisition & Branding
domainforgehub.com | hello@domainforgehub.com | linkedin.com/in/ahmadalafar
"""
SIG_HTML = """
<table cellpadding="0" cellspacing="0" border="0" style="margin-top:18px;font-family:Arial,Helvetica,sans-serif">
 <tr>
  <td style="padding-right:14px;vertical-align:top;white-space:nowrap">
   <div style="font-size:16px;font-weight:bold;color:#111827;line-height:1.2;white-space:nowrap">Ahmad Alafar</div>
   <div style="font-size:13px;color:#4b5563;margin-top:2px">Founder</div>
  </td>
  <td style="border-left:3px solid #2563eb;padding-left:14px;vertical-align:top">
   <div style="font-size:17px;font-weight:bold;line-height:1.2;white-space:nowrap"><span style="color:#111827">Domain</span><span style="color:#2563eb">Forge</span><span style="color:#06b6d4">Hub</span></div>
   <div style="font-size:13px;color:#4b5563;margin-top:2px">Domain Acquisition &amp; Branding</div>
   <div style="font-size:13px;margin-top:4px">
    <a href="https://domainforgehub.com" style="color:#2563eb;text-decoration:none">domainforgehub.com</a> <span style="color:#9ca3af">|</span>
    <a href="mailto:hello@domainforgehub.com" style="color:#2563eb;text-decoration:none">hello@domainforgehub.com</a> <span style="color:#9ca3af">|</span>
    <a href="https://www.linkedin.com/in/ahmadalafar" style="color:#2563eb;text-decoration:none">LinkedIn</a>
   </div>
  </td>
 </tr>
</table>
"""


def to_html(body, sig=True):
    paras = [p for p in body.strip().split("\n\n")]
    out = "".join(f'<p style="margin:0 0 14px 0">{"<br>".join(escape(x) for x in p.splitlines())}</p>' for p in paras)
    return f'<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#111827;line-height:1.5">{out}{SIG_HTML if sig else ""}</div>'
from email.utils import formataddr, formatdate, make_msgid

from .common import (STATE, do_not_contact, imap, load_campaign, load_state, campaigns, render, save_state, smtp,
                     steps_for, today)

DAILY_CAP = int(os.getenv("DAILY_CAP", "40"))
# business-hour windows in UTC for each lead region (weekdays)
WINDOWS = {"APAC": (0, 7), "ME": (4, 11), "EU": (7, 16), "US": (13, 21)}
FREEMAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
            "me.com", "aol.com", "gmx.de", "gmx.net", "web.de", "t-online.de", "proton.me", "protonmail.com",
            "zoho.com", "yandex.com", "mail.ru", "qq.com", "163.com"}


def lead_key(l):
    return l["email"]


def check_inbox(active):
    """active: {slug: (cfg, leads, state)}. Marks replies and bounces in state."""
    pending = [(slug, l) for slug, (cfg, leads, st) in active.items() for l in leads
               if st["leads"].get(lead_key(l), {}).get("sent") and not st["leads"][lead_key(l)].get("stopped")]
    if not pending:
        return []
    events = []
    m = imap()
    try:
        m.select("INBOX", readonly=True)
        first = min(datetime.fromisoformat(st["leads"][lead_key(l)]["sent"][0]["at"]).date()
                    for slug, l in pending for st in [active[slug][2]])
        since = (first - timedelta(days=1)).strftime("%d-%b-%Y")
        own = os.environ["ZOHO_USER"].split("@")[1].lower()
        # replies: anything from the lead's domain (another person at the same company counts too).
        # Automatic answers (out-of-office, "we received your message", ticket systems) do NOT stop follow-ups.
        recheck = [(slug, l) for slug, (cfg, leads, st) in active.items() for l in leads
                   if st["leads"].get(lead_key(l), {}).get("stopped") == "replied"
                   and not st["leads"][lead_key(l)].get("reply_checked")]
        doms = {}
        for slug, l in pending + recheck:
            doms.setdefault(l["email"].split("@")[1], []).append((slug, l))
        for dom, items in doms.items():
            if dom == own:
                continue
            groups = [(f"@{dom}", items)] if dom not in FREEMAIL else [(l["email"], [(sl, l)]) for sl, l in items]
            for who, grp in groups:
                typ, data = m.search(None, f'(SINCE {since} FROM "{who}")')
                ids = data[0].split() if typ == "OK" else []
                if not ids:
                    continue
                kinds = [classify(m, i) for i in ids]
                human = any(k == "human" for k in kinds)
                bounced = not human and any(k == "bounce" for k in kinds)
                for slug, l in grp:
                    s = active[slug][2]["leads"][lead_key(l)]
                    s["reply_checked"] = True
                    if bounced:
                        if s.get("stopped") != "bounced":
                            s["stopped"], s["stopped_at"] = "bounced", today()
                            events.append(("bounce", slug, l))
                    elif human:
                        if s.get("stopped") != "replied":
                            s["stopped"], s["stopped_at"] = "replied", today()
                            events.append(("reply", slug, l))
                    else:
                        if s.get("stopped") == "replied":           # earlier run counted an auto-reply: undo
                            s.pop("stopped", None)
                            s.pop("stopped_at", None)
                        if not s.get("auto_reply"):
                            s["auto_reply"] = today()
                            events.append(("auto", slug, l))
        # test leads (Ahmad's own address): a reply is any message from that exact address with "Re:"
        for slug, l in pending:
            s = active[slug][2]["leads"][lead_key(l)]
            if l["email"] == os.getenv("REPORT_TO", "").lower() and not s.get("stopped"):
                typ, data = m.search(None, f'(SINCE {since} FROM "{l["email"]}" SUBJECT "Re:")')
                if typ == "OK" and data[0].split():
                    s["stopped"], s["stopped_at"] = "replied", today()
                    events.append(("reply", slug, l))
        # bounces
        ids = []
        for sender in ("mailer-daemon", "postmaster", "mail delivery"):
            typ, data = m.search(None, f'(SINCE {since} FROM "{sender}")')
            if typ == "OK":
                ids += data[0].split()
        for i in set(ids):
            typ, msg = m.fetch(i, "(RFC822)")
            if typ != "OK":
                continue
            body = email.message_from_bytes(msg[0][1]).as_string().lower()
            # "delayed" warnings (4.x.x, server still retrying) are not bounces; only a final failure counts
            if ("action: delayed" in body or "warning message only" in body) and "action: failed" not in body:
                continue
            for slug, l in pending:
                s = active[slug][2]["leads"][lead_key(l)]
                if l["email"] in body and s.get("stopped") != "bounced":
                    s["stopped"], s["stopped_at"] = "bounced", today()
                    events.append(("bounce", slug, l))
    finally:
        try:
            m.logout()
        except Exception:
            pass
    return events


AUTO_SUBJECT = re.compile(
    r"(auto(matic)?[ -]?(reply|response|antwort)|out of (the )?office|abwesen|away from|on (annual )?leave|"
    r"vacation|holiday|we (have )?received your|thank(s| you) for (contacting|reaching|your (e-?mail|message|enquiry|inquiry))|"
    r"(ticket|case|request) (#|no|number|id|received|created)|\[#|\(#|has been received|delivery (status|notification))", re.I)
AUTO_BODY = re.compile(
    r"(this is an automated|auto-?generated|do not reply to this|please do not reply|we('ve| have) received your (e-?mail|message|request)|"
    r"one of our (team|agents|representatives) will|will get back to you (shortly|soon|within)|your (ticket|request) (number|id|#)|"
    r"currently out of (the )?office|i am (currently )?(away|on leave|out of))", re.I)


LIST_REJECT = re.compile(r"(mailing list|non-?member|members-only|held (until|for)|moderator|not allowed to post|"
                         r"undeliverable|delivery (has )?failed|address not found|no such user|mailbox (unavailable|full))", re.I)


def classify(m, msg_id):
    """'bounce' for mailing-list rejections / delivery failures (the address never reaches a person),
    'auto' for out-of-office / acknowledgement / ticket-system answers, else 'human'."""
    typ, d = m.fetch(msg_id, "(BODY.PEEK[HEADER] BODY.PEEK[TEXT]<0.3000>)")
    if typ != "OK":
        return "human"
    raw = b"".join(x[1] for x in d if isinstance(x, tuple))
    msg = email.message_from_bytes(raw)
    h = {k.lower(): str(v).lower() for k, v in msg.items()}
    sender = h.get("from", "") + " " + h.get("sender", "") + " " + h.get("return-path", "")
    subj0 = h.get("subject", "")
    low = raw.decode("utf-8", "ignore").lower()
    if ("action: delayed" in low or "warning message only" in low) and "action: failed" not in low:
        return "auto"
    if re.search(r"(-owner@|-bounces@|mailer-daemon|postmaster@)", sender) or \
            ("list-id" in h and LIST_REJECT.search(subj0 + " " + raw.decode("utf-8", "ignore")[:3000])) or \
            re.search(r"(request to mailing list .* rejected|held for moderation|undeliverable|delivery status notification)", subj0):
        return "bounce"
    if h.get("auto-submitted", "no") not in ("", "no") or "x-autoreply" in h or "x-autorespond" in h \
            or h.get("precedence", "") in ("auto_reply", "bulk", "junk", "list") or "x-autoreply-from" in h \
            or any(k.startswith("x-zendesk") or k.startswith("x-freshdesk") or k.startswith("x-hubspot") for k in h):
        return "auto"
    subj = h.get("subject", "")
    try:
        from email.header import decode_header, make_header
        subj = str(make_header(decode_header(msg.get("subject", "")))).lower()
    except Exception:
        pass
    text = raw.decode("utf-8", "ignore")
    if AUTO_SUBJECT.search(subj) or AUTO_BODY.search(text):
        return "auto"
    return "human"


def other_busy(active, slug, now):
    """True if another live campaign (older = listed in 'priority' before this one) sent today or has e-mails due today."""
    me = active[slug][0].get("priority", 0)
    for other, (cfg, leads, st) in active.items():
        if other == slug or cfg.get("status") != "approved" or st.get("paused") or cfg.get("priority", 0) > me:
            continue
        if cfg.get("start") and today() < str(cfg["start"]):
            continue                       # not started yet: does not block anyone
        if sent_today([st]):
            return True
        for l in leads:
            s = st["leads"].get(l["email"]) if l.get("email") else None
            if l.get("email") and l.get("check") != "skip" and due(cfg, l, s or {"sent": []}) is not None:
                return True
    return False


def sent_today(states):
    t = today()
    return sum(1 for st in states for s in st["leads"].values() for x in s.get("sent", []) if x["at"][:10] == t)


def due(cfg, l, s):
    """Return the step index due now, or None."""
    days = cfg.get("followup_days", [5, 12])
    n = len(s.get("sent", []))
    if s.get("stopped") or n > len(days):
        return None
    if n == 0:
        return 0
    last = datetime.fromisoformat(s["sent"][0]["at"]).date()
    return n if (date.today() - last).days >= days[n - 1] else None


def send_one(server, cfg, l, s, step):
    subj, steps = steps_for(cfg, l)
    if step >= len(steps):
        return None
    subject = render(subj, cfg, l).strip()
    body = render(steps[step], cfg, l)
    msg = MIMEMultipart("alternative")
    sig = cfg.get("signature", True)          # campaign option: signature: false -> no signature block
    msg.attach(MIMEText(body.rstrip() + ("\n" + SIG_TEXT if sig else "\n"), "plain", "utf-8"))
    msg.attach(MIMEText(to_html(body, sig), "html", "utf-8"))
    user = os.environ["ZOHO_USER"].strip()
    msg["From"] = formataddr((os.getenv("FROM_NAME", "Ahmad Alafar"), user))
    msg["To"] = l["email"]
    msg["Date"] = formatdate(localtime=False)
    mid = make_msgid(domain=user.split("@")[1])
    msg["Message-ID"] = mid
    if step == 0:
        msg["Subject"] = subject
    else:
        first = s["sent"][0]["id"]
        msg["Subject"] = "Re: " + subject
        msg["In-Reply-To"] = first
        msg["References"] = " ".join(x["id"] for x in s["sent"])
    server.sendmail(user, [l["email"]], msg.as_string())
    return {"step": step, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "id": mid}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--region", default="EU")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--slot", action="store_true", help="send at most MAX_PER_RUN e-mails to leads whose window is open")
    a = ap.parse_args()
    region = a.region.upper()
    now = datetime.now(timezone.utc)
    meta_p = STATE / "_meta.json"
    meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
    if a.slot and now.weekday() < 5 and now.hour * 60 + now.minute >= 15 * 60 + 40 and meta.get("report") != today():
        a.report = True                                   # once a day, after the last sending window
        meta["report"] = today()
        STATE.mkdir(parents=True, exist_ok=True)
        meta_p.write_text(json.dumps(meta))
    max_run = int(os.getenv("MAX_PER_RUN", "1")) if a.slot else 10 ** 6

    active = {}
    for slug in campaigns():
        cfg, leads = load_campaign(slug)
        if cfg.get("status") in ("approved", "paused", "done") or load_state(slug)["leads"]:
            active[slug] = (cfg, leads, load_state(slug))
    if not active:
        print("no campaigns")
        return

    # inbox check at most once an hour (each IMAP login from GitHub's US servers makes Zoho send a login notice)
    last = meta.get("inbox_at", "")
    if not a.slot or a.report or not last or (now - datetime.fromisoformat(last)).total_seconds() >= 3600:
        events = check_inbox(active)
        meta["inbox_at"] = now.isoformat(timespec="seconds")
        STATE.mkdir(parents=True, exist_ok=True)
        meta_p.write_text(json.dumps(meta))
    else:
        events = []
    alerts = []
    # one-time repair: a "delayed" warning (not a real bounce) for info@uniteonline.co on 18 Dec
    if not meta.get("fix_delayed_1"):
        for slug, (cfg, leads, st) in active.items():
            for l in leads:
                if (l.get("email") or "").lower() == "info@uniteonline.co":
                    s = st["leads"].get(lead_key(l), {})
                    if s.get("stopped") == "bounced":
                        s.pop("stopped", None); s.pop("stopped_at", None)
                        if str(st.get("paused", "")).startswith("bounce rate"):
                            st.pop("paused", None)
        meta["fix_delayed_1"] = True
        meta_p.write_text(json.dumps(meta))
    for slug, (cfg, leads, st) in active.items():
        sent = [s for s in st["leads"].values() if s.get("sent")]
        bounced = sum(1 for s in sent if s.get("stopped") == "bounced")
        if len(sent) >= 10 and bounced / len(sent) > 0.05 and not st.get("paused"):
            st["paused"] = f"bounce rate {bounced}/{len(sent)}"
            alerts.append(f"أوقفت حملة {cfg.get('domain')} تلقائياً: نسبة الرسائل المرتدّة {bounced} من {len(sent)}.")

    dnc = do_not_contact()
    total_today = sent_today([v[2] for v in active.values()])
    queue = []
    for slug, (cfg, leads, st) in active.items():
        if cfg.get("status") != "approved" or st.get("paused"):
            continue
        if cfg.get("start") and today() < str(cfg["start"]):
            continue                       # campaign start date (YYYY-MM-DD) not reached
        if cfg.get("exclusive") and other_busy(active, slug, now):
            continue                       # never share a day with an earlier campaign (its sends/follow-ups win)
        limit = int(cfg.get("daily_limit", 15))
        camp_today = sent_today([st])
        for l in leads:
            if not l["email"] or l.get("check") == "skip" or l["email"] in dnc:
                continue
            reg = (l.get("region") or "EU").upper()
            if a.slot:
                lo, hi = WINDOWS.get(reg, WINDOWS["EU"])
                if now.weekday() >= 5 or not (lo <= now.hour < hi):     # weekdays, business hours only
                    continue
            elif reg != region:
                continue
            s = st["leads"].setdefault(lead_key(l), {"company": l["company"], "sent": []})
            step = due(cfg, l, s)
            if step is None:
                continue
            queue.append((0 if step else 1, slug, l, s, step))   # follow-ups first (they are time-sensitive)
        queue_slug = [q for q in queue if q[1] == slug]
        if len(queue_slug) > max(0, limit - camp_today):
            keep = set(id(q) for q in sorted(queue_slug, key=lambda q: q[0])[: max(0, limit - camp_today)])
            queue = [q for q in queue if q[1] != slug or id(q) in keep]
    queue.sort(key=lambda q: q[0])
    queue = queue[: max(0, min(DAILY_CAP - total_today, max_run))]

    sent_now = []
    if queue:
        server = smtp()
        try:
            for n, (_, slug, l, s, step) in enumerate(queue):
                cfg = active[slug][0]
                try:
                    rec = send_one(server, cfg, l, s, step)
                except Exception as e:
                    print(f"send failed: {type(e).__name__}")
                    alerts.append(f"فشل الإرسال إلى {l['email']}: {type(e).__name__}")
                    if "SMTPSenderRefused" in type(e).__name__ or "554" in str(e) or "550" in str(e)[:5]:
                        break                                    # Zoho refused us: stop for today
                    continue
                if rec:
                    s["sent"].append(rec)
                    sent_now.append((slug, l, step))
                    print(f"sent step {step}")
                if n < len(queue) - 1:
                    time.sleep(random.randint(25, 70))
        finally:
            try:
                server.quit()
            except Exception:
                pass

    for slug, (cfg, leads, st) in active.items():
        save_state(slug, st)
    print(f"{'slot' if a.slot else 'region ' + region}: {len(sent_now)} sent, {len(events)} inbox events, today {total_today + len(sent_now)}")

    if a.report or alerts or any(e[0] == "reply" for e in events):
        report(active, events, sent_now, alerts, full=a.report)


def add_workdays(d, n):
    while n > 0:
        d += timedelta(days=1)
        if d.weekday() < 5:
            n -= 1
    return d


def est_end(cfg, firsts, todo):
    """Rough end date: remaining first e-mails at daily_limit on weekdays, then the last follow-up."""
    last_gap = max(cfg.get("followup_days", [5, 12]))
    limit = max(1, int(cfg.get("daily_limit", 15)))
    base = date.today()
    st = cfg.get("start")
    if st and str(st) > today():
        base = date.fromisoformat(str(st)) - timedelta(days=1)
    if todo:
        last_first = add_workdays(base, -(-todo // limit))
    elif firsts:
        last_first = date.fromisoformat(firsts[-1])
    else:
        return "—"
    end = last_first + timedelta(days=last_gap)
    while end.weekday() >= 5:
        end += timedelta(days=1)
    if end < date.today():
        return "انتهت"
    return f"حوالي {end.isoformat()} (قد تتأخر إذا كانت حملة أسبق تعمل في نفس الأيام)"


def report(active, events, sent_now, alerts, full):
    import smtplib
    lines = []
    for x in alerts:
        lines.append(f"<p style='color:#b91c1c'><b>تنبيه:</b> {x}</p>")
    for kind, slug, l in events:
        if kind == "auto":
            lines.append(f"<p>🤖 رد آلي (غياب أو تأكيد استلام) من {l['company']} على حملة {active[slug][0].get('domain')}. "
                         "المتابعات مستمرة، لا تحتاج إلى فعل شيء.</p>")
        if kind == "reply":
            lines.append(f"<p>✉️ <b>رد جديد</b> من {l['company']} ({l['email']}) على حملة {active[slug][0].get('domain')}. "
                         f"افتح بريدك في Zoho وتعامل معه.</p>")
    if full:
        for slug, (cfg, leads, st) in active.items():
            S = st["leads"].values()
            sent = [s for s in S if s.get("sent")]
            rep = sum(1 for s in sent if s.get("stopped") == "replied")
            auto = sum(1 for s in sent if s.get("auto_reply") and s.get("stopped") != "replied")
            bnc = sum(1 for s in sent if s.get("stopped") == "bounced")
            done = sum(1 for s in sent if not s.get("stopped") and len(s["sent"]) > len(cfg.get("followup_days", [5, 12])))
            waiting = len(sent) - rep - bnc - done
            todo = sum(1 for l in leads if l["email"] and l.get("check") != "skip" and not st["leads"].get(l["email"], {}).get("sent"))
            today_n = sum(1 for s in S for x in s.get("sent", []) if x["at"][:10] == today())
            state = "موقوفة: " + st["paused"] if st.get("paused") else cfg.get("status")
            firsts = sorted(s["sent"][0]["at"][:10] for s in sent)
            started = firsts[0] if firsts else None
            start_txt = f"بدأت في {started}" if started else f"تبدأ في {cfg.get('start') or 'أول يوم متاح'}"
            total_msgs = sum(len(s.get("sent", [])) for s in S)
            n_leads = sum(1 for l in leads if l["email"] and l.get("check") != "skip")
            steps = len(cfg.get("followup_days", [5, 12])) + 1
            end = est_end(cfg, firsts, todo)
            lines.append(f"<h3 dir='ltr' style='text-align:right'>{cfg.get('domain')}</h3><ul>"
                         f"<li><b>البداية:</b> {start_txt}</li>"
                         f"<li><b>الإيميلات المرسلة:</b> {total_msgs} من أصل {n_leads * steps} "
                         f"({n_leads} عميلاً × {steps} رسائل)</li>"
                         f"<li><b>النهاية المتوقعة:</b> {end}</li>"
                         f"<li>السعر: {cfg.get('price') or '—'} · الحد اليومي: {cfg.get('daily_limit', 15)}</li>"
                         f"<li>الحالة: {state}</li><li>أُرسل اليوم: {today_n}</li>"
                         f"<li>راسلنا حتى الآن: {len(sent)} · ردّ: {rep} · رد آلي: {auto} · مرتد: {bnc} · ينتظر متابعة: {waiting} · "
                         f"انتهت متابعاته بلا رد: {done} · لم يُراسل بعد: {todo}</li></ul>")
    if not lines:
        return
    to = os.getenv("REPORT_TO", "").strip()
    if not to:
        print("REPORT_TO not set; report skipped")
        return
    html = "<div dir='rtl' style='font-family:Arial,sans-serif;font-size:15px'><h2>تقرير التسويق</h2>" + "".join(lines) + "</div>"
    msg = MIMEText(html, "html", "utf-8")
    msg["Subject"] = "تقرير التسويق · " + today() + (" · رد جديد" if any(e[0] == "reply" for e in events) else "")
    msg["From"] = os.environ["ZOHO_USER"].strip()
    msg["To"] = to
    s = smtp()
    try:
        s.sendmail(msg["From"], [to], msg.as_string())
    finally:
        s.quit()


if __name__ == "__main__":
    import sys
    try:
        main()
    except Exception as e:                                  # public logs: no addresses or names
        print(f"run failed: {type(e).__name__}")
        sys.exit(1)
