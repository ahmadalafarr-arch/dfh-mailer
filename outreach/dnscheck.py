"""Check the sending domain's mail authentication (SPF, DKIM, DMARC, MX). Run: python -m outreach.dnscheck"""
import os
import dns.resolver


def txt(name):
    try:
        return [b"".join(r.strings).decode() for r in dns.resolver.resolve(name, "TXT", lifetime=15)]
    except Exception as e:
        return [f"(none: {type(e).__name__})"]


dom = os.environ.get("ZOHO_USER", "x@domainforgehub.com").split("@")[1]
try:
    print("MX   :", sorted(r.to_text() for r in dns.resolver.resolve(dom, "MX", lifetime=15)))
except Exception as e:
    print("MX   : none", type(e).__name__)
print("SPF  :", [t for t in txt(dom) if "spf" in t.lower()] or "MISSING")
print("DMARC:", txt("_dmarc." + dom))
for sel in ("zmail", "zoho", "default", "selector1"):
    print(f"DKIM {sel}:", [t[:80] for t in txt(f"{sel}._domainkey.{dom}")])
