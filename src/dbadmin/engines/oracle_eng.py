from __future__ import annotations

import re
from contextlib import contextmanager

import oracledb

from dbadmin.models import Profile

_thick_initialized = False


def _dsn(profile: Profile) -> str:
    svc = profile.oracle_service or profile.database
    sid = profile.oracle_sid
    if svc:
        return oracledb.makedsn(profile.host, profile.port, service_name=svc)
    if sid:
        return oracledb.makedsn(profile.host, profile.port, sid=sid)
    raise ValueError("Oracle requires oracle_service or oracle_sid (or database as SERVICE_NAME).")


def _connect(profile: Profile):
    dsn = _dsn(profile)
    return oracledb.connect(user=profile.user, password=profile.password, dsn=dsn)


def _init_thick(lib_dir: str | None) -> None:
    global _thick_initialized
    if _thick_initialized:
        return
    kw: dict = {}
    if lib_dir:
        kw["lib_dir"] = lib_dir
    oracledb.init_oracle_client(**kw)
    _thick_initialized = True


def _major_version_from_db(conn) -> int | None:
    for sql in (
        "SELECT version FROM v$instance",
        "SELECT banner FROM v$version WHERE ROWNUM = 1",
    ):
        try:
            cur = conn.cursor()
            cur.execute(sql)
            row = cur.fetchone()
            if not row or not row[0]:
                continue
            s = str(row[0]).strip()
            m = re.search(r"Release\s+(\d+)", s, re.I)
            if m:
                return int(m.group(1))
            first = s.split(".")[0]
            digits = "".join(ch for ch in first if ch.isdigit())
            if digits:
                return int(digits)
        except Exception:
            continue
    return None


@contextmanager
def connection_oracle(profile: Profile):
    lib = profile.oracle_instant_client_dir
    mode = (profile.oracle_connection_mode or "auto").strip().lower()
    if mode not in ("auto", "thin", "thick"):
        mode = "auto"
    force = bool(getattr(profile, "force_thick_cli", False))

    want_thick = force or mode == "thick"
    want_thin_only = mode == "thin" and not force

    if want_thick:
        _init_thick(lib)
        conn = _connect(profile)
        try:
            yield conn
        finally:
            conn.close()
        return

    if want_thin_only:
        conn = _connect(profile)
        try:
            yield conn
        finally:
            conn.close()
        return

    # auto: prefer thin; on failure or DB major < 12 use thick
    conn = None
    try:
        conn = _connect(profile)
    except oracledb.DatabaseError:
        _init_thick(lib)
        conn = _connect(profile)
        try:
            yield conn
        finally:
            conn.close()
        return

    major: int | None = None
    try:
        major = _major_version_from_db(conn)
    finally:
        pass

    if major is not None and major < 12:
        conn.close()
        conn = None
        _init_thick(lib)
        conn = _connect(profile)

    try:
        yield conn
    finally:
        if conn:
            conn.close()
