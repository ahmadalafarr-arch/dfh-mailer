"""Encrypt / decrypt the private data folder (public-key scheme).

- data.enc holds data/ (campaigns, leads, messages, state), encrypted so that only the private key can open it.
- The PUBLIC key (pubkey.txt, safe to publish) is all that is needed to encrypt; the PRIVATE key lives only in
  the repository secret DATA_KEY. So new campaign files can be added from outside as incoming/*.enc without
  ever knowing the secret, and nobody can read them except the workflow.

Format: b"DFH2" + ephemeral X25519 public key (32) + nonce (12) + AES-256-GCM ciphertext of a tar.gz.

python -m outreach.crypt open             # data.enc (+ incoming/*.enc overlays) -> data/
python -m outreach.crypt seal             # data/ -> data.enc
python -m outreach.crypt pack DIR OUT     # tar DIR as "data/..." overlay and encrypt to OUT (needs only pubkey.txt)
"""
import base64
import io
import os
import sys
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

ROOT = Path(__file__).resolve().parent.parent
ENC, DATA, INCOMING = ROOT / "data.enc", ROOT / "data", ROOT / "incoming"
PUB = ROOT / "pubkey.txt"


def _kdf(shared):
    return HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=b"dfh-mailer").derive(shared)


def _pub():
    return X25519PublicKey.from_public_bytes(base64.b64decode(PUB.read_text().strip()))


def _priv():
    return X25519PrivateKey.from_private_bytes(base64.b64decode(os.environ["DATA_KEY"].strip()))


def encrypt(plain):
    eph = X25519PrivateKey.generate()
    nonce = os.urandom(12)
    ct = AESGCM(_kdf(eph.exchange(_pub()))).encrypt(nonce, plain, b"dfh")
    return b"DFH2" + eph.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw) + nonce + ct


def decrypt(raw):
    assert raw[:4] == b"DFH2", "unknown format"
    eph = X25519PublicKey.from_public_bytes(raw[4:36])
    return AESGCM(_kdf(_priv().exchange(eph))).decrypt(raw[36:48], raw[48:], b"dfh")


def _tar(folder, arc):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        t.add(folder, arcname=arc)
    return buf.getvalue()


def _untar(blob):
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as t:
        t.extractall(ROOT, filter="data")


def open_():
    if ENC.exists():
        _untar(decrypt(ENC.read_bytes()))
    DATA.mkdir(exist_ok=True)
    for f in sorted(INCOMING.glob("*.enc")) if INCOMING.exists() else []:
        _untar(decrypt(f.read_bytes()))                    # overlay new/updated campaign files
        f.unlink()
    (DATA / ".opened").touch()


def seal():
    if not (DATA / ".opened").exists():                 # never overwrite data.enc after a failed open
        raise SystemExit("data was not opened; not sealing")
    (DATA / ".opened").unlink()
    ENC.write_bytes(encrypt(_tar(DATA, "data")))


def keygen():
    """Create a fresh key pair inside the run: public key -> pubkey.txt (committed),
    private key -> e-mailed only to Ahmad (REPORT_TO) so he can store it as the DATA_KEY secret.
    Nobody else ever sees the private key; old data.enc (other key) is removed."""
    from email.mime.text import MIMEText
    from .common import smtp
    k = X25519PrivateKey.generate()
    from cryptography.hazmat.primitives.serialization import NoEncryption, PrivateFormat
    priv = base64.b64encode(k.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).decode()
    PUB.write_text(base64.b64encode(k.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).decode() + "\n")
    if ENC.exists():
        ENC.unlink()
    to = os.environ["REPORT_TO"].strip()
    body = ("<div dir='rtl' style='font-family:Arial;font-size:15px'><p>هذا مفتاح التشفير الخاص بأداة الإرسال dfh-mailer.</p>"
            "<p>انسخه كما هو، وضعه في GitHub في سرّ جديد اسمه <b>DATA_KEY</b> في مستودع dfh-mailer، ثم احذف هذا الإيميل.</p>"
            f"<p dir='ltr' style='font-family:monospace;font-size:16px;background:#f3f4f6;padding:10px'>{priv}</p></div>")
    msg = MIMEText(body, "html", "utf-8")
    msg["Subject"], msg["From"], msg["To"] = "مفتاح DATA_KEY لأداة الإرسال", os.environ["ZOHO_USER"].strip(), to
    s = smtp()
    try:
        s.sendmail(msg["From"], [to], msg.as_string())
    finally:
        s.quit()


def pack(folder, out):
    Path(out).write_bytes(encrypt(_tar(folder, "data")))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "open":
        open_()
    elif cmd == "seal":
        seal()
    elif cmd == "keygen":
        keygen()
    elif cmd == "pack":
        pack(sys.argv[2], sys.argv[3])
    print("ok")
