"""Encrypt / decrypt the private data folder.

data/ (campaigns, leads, messages, state) exists only inside a run; the repository holds data.enc,
AES-256-GCM encrypted with the DATA_KEY secret. Without the key the file is unreadable.

python -m outreach.crypt open   # data.enc -> data/
python -m outreach.crypt seal   # data/    -> data.enc
"""
import base64
import io
import os
import sys
import tarfile
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

ROOT = Path(__file__).resolve().parent.parent
ENC, DATA = ROOT / "data.enc", ROOT / "data"


def key():
    k = base64.b64decode(os.environ["DATA_KEY"].strip())
    if len(k) != 32:
        raise SystemExit("DATA_KEY must be 32 bytes, base64")
    return k


def seal():
    if not (DATA / ".opened").exists():                 # never overwrite data.enc after a failed open
        raise SystemExit("data was not opened; not sealing")
    (DATA / ".opened").unlink()
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        t.add(DATA, arcname="data")
    nonce = os.urandom(12)
    ENC.write_bytes(b"DFH1" + nonce + AESGCM(key()).encrypt(nonce, buf.getvalue(), b"dfh"))


def open_():
    if not ENC.exists():
        DATA.mkdir(exist_ok=True)
        (DATA / ".opened").touch()
        return
    raw = ENC.read_bytes()
    assert raw[:4] == b"DFH1", "unknown format"
    plain = AESGCM(key()).decrypt(raw[4:16], raw[16:], b"dfh")
    with tarfile.open(fileobj=io.BytesIO(plain), mode="r:gz") as t:
        t.extractall(ROOT, filter="data")
    (DATA / ".opened").touch()


if __name__ == "__main__":
    {"open": open_, "seal": seal}[sys.argv[1]]()
    print("ok")
