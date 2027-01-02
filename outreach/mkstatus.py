"""Write marketing.enc: per-domain campaign status for the private dashboard.

Encrypted with the dashboard's PUBLIC key (dash_pubkey.txt, same scheme as the dashboard's finance ledger),
so only the dashboard workflow can read it. Contains no e-mail addresses or company names, only counts and dates.
python -m outreach.mkstatus
"""
import base64
import json
import os
from datetime import date

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from .common import campaigns, load_campaign, load_state
from .run import est_end

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _enc(plain):
    pub = X25519PublicKey.from_public_bytes(base64.b64decode(open(os.path.join(ROOT, "dash_pubkey.txt")).read().strip()))
    eph, nonce = X25519PrivateKey.generate(), os.urandom(12)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"dash-fin").derive(eph.exchange(pub))
    return b"DFN1" + eph.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) + nonce + AESGCM(key).encrypt(nonce, plain, b"fin")


def main():
    out = {}
    for slug in campaigns():
        if slug.startswith("_"):
            continue
        cfg, leads = load_campaign(slug)
        st = load_state(slug)
        steps = len(cfg.get("followup_days", [5, 12])) + 1
        live = [l for l in leads if l.get("email") and l.get("check") != "skip"]
        S = [st["leads"].get(l["email"], {}) for l in live]
        sent = [s for s in S if s.get("sent")]
        finished = sum(1 for s in sent if s.get("stopped") or len(s["sent"]) >= steps)
        todo = len(live) - len(sent)
        firsts = sorted(s["sent"][0]["at"][:10] for s in sent)
        lasts = sorted(s["sent"][-1]["at"][:10] for s in sent)
        status = cfg.get("status")
        if sent and todo == 0 and finished == len(sent):
            m = "done"
        elif sent:
            m = "running"
        elif status == "approved":
            m = "scheduled"
        else:
            m = "draft"
        d = str(cfg.get("domain", "")).lower()
        row = {"m": m, "start": firsts[0] if firsts else str(cfg.get("start") or ""), "last": lasts[-1] if lasts else "",
               "leads": len(live), "contacted": len(sent), "msgs": sum(len(s.get("sent", [])) for s in S),
               "replies": sum(1 for s in sent if s.get("stopped") == "replied"),
               "end": "" if m in ("done", "draft") else est_end(cfg, firsts, todo).split(" (")[0].replace("حوالي ", ""),
               "price": str(cfg.get("price") or "")}
        rank = {"running": 3, "scheduled": 2, "done": 1, "draft": 0}
        if d not in out or rank[m] > rank[out[d]["m"]]:
            out[d] = row
    with open(os.path.join(ROOT, "marketing.enc"), "wb") as f:
        f.write(_enc(json.dumps({"at": date.today().isoformat(), "domains": out}).encode()))
    print("marketing status:", {k: v["m"] for k, v in out.items()})


if __name__ == "__main__":
    main()
