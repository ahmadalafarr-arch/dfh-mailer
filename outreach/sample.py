"""Send one finished example e-mail of a campaign (first message of its first lead, with signature)
to Ahmad's Gmail (REPORT_TO) and to his professional inbox (ZOHO_USER), so he sees the real formatting.

Run: python -m outreach.sample <campaign>
"""
import os
import sys

from .common import load_campaign, smtp
from .run import send_one


def main(slug):
    cfg, leads = load_campaign(slug)
    lead = next((l for l in leads if l["email"] and l.get("check") != "skip"), None) or (leads[0] if leads else None)
    if not lead:
        print("no leads")
        return
    targets = [t for t in (os.getenv("REPORT_TO", "").strip(), os.environ["ZOHO_USER"].strip()) if t]
    server = smtp()
    try:
        for t in targets:
            send_one(server, cfg, dict(lead, email=t), {"sent": []}, 0)
    finally:
        server.quit()
    print(f"sample sent to {len(targets)} inboxes")


if __name__ == "__main__":
    try:
        for slug in sys.argv[1].split(","):          # several campaigns: c003-x,c004-y
            main(slug.strip())
    except Exception as e:
        print(f"sample failed: {type(e).__name__}")
        sys.exit(1)
