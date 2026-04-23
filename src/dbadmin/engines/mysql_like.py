from __future__ import annotations

from contextlib import contextmanager

import pymysql

from dbadmin.models import Profile


@contextmanager
def connection_mysql(profile: Profile):
    conn = pymysql.connect(
        host=profile.host,
        port=profile.port,
        user=profile.user,
        password=profile.password,
        database=profile.database or None,
        charset="utf8mb4",
        cursorclass=pymysql.cursors.Cursor,
        connect_timeout=30,
        read_timeout=300,
        write_timeout=300,
    )
    try:
        yield conn
    finally:
        conn.close()
