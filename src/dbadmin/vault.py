from __future__ import annotations

import json
import os
from pathlib import Path

from cryptography.fernet import Fernet


def default_data_dir() -> Path:
    return Path(os.environ.get("DBADMIN_HOME", Path.home() / ".dbadmin"))


def key_path() -> Path:
    return default_data_dir() / "key.bin"


def cred_path() -> Path:
    return default_data_dir() / "credentials.enc"


def ensure_data_dir() -> Path:
    d = default_data_dir()
    d.mkdir(parents=True, mode=0o700, exist_ok=True)
    return d


def load_or_create_fernet() -> Fernet:
    ensure_data_dir()
    kp = key_path()
    if not kp.exists():
        key = Fernet.generate_key()
        kp.write_bytes(key)
        kp.chmod(0o600)
    else:
        key = kp.read_bytes()
    return Fernet(key)


def encrypt_json(data: object) -> bytes:
    f = load_or_create_fernet()
    raw = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    return f.encrypt(raw)


def decrypt_json(blob: bytes) -> object:
    f = load_or_create_fernet()
    raw = f.decrypt(blob)
    return json.loads(raw.decode("utf-8"))
