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


def pack(folder, out):
    Path(out).write_bytes(encrypt(_tar(folder, "data")))


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "open":
        open_()
    elif cmd == "seal":
        seal()
    elif cmd == "pack":
        pack(sys.argv[2], sys.argv[3])
    print("ok")
