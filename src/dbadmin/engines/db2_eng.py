from __future__ import annotations

from contextlib import contextmanager

from dbadmin.models import Profile


@contextmanager
def connection_db2(profile: Profile):
    try:
        import ibm_db_dbi  # type: ignore[import-untyped]
    except ImportError as e:
        raise RuntimeError(
            "DB2 support requires package 'ibm_db' and IBM Data Server Driver. "
            'Install: pip install "dbadmin[db2]"'
        ) from e

    dbname = profile.db2_database or profile.database
    if not dbname:
        raise ValueError("DB2 requires db2_database or database name in profile.")

    conn_str = (
        f"DATABASE={dbname};HOSTNAME={profile.host};PORT={profile.port};"
        f"PROTOCOL=TCPIP;UID={profile.user};PWD={profile.password};"
    )
    conn = ibm_db_dbi.connect(conn_str)
    try:
        yield conn
    finally:
        conn.close()
