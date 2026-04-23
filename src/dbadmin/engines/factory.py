from __future__ import annotations

from collections.abc import Sequence
from contextlib import contextmanager
from typing import Any

from dbadmin.models import Profile


@contextmanager
def get_connection(profile: Profile):
    eng = profile.engine
    if eng in ("mysql", "mysql-cluster"):
        from dbadmin.engines import mysql_like

        with mysql_like.connection_mysql(profile) as conn:
            yield conn
    elif eng == "doris":
        from dbadmin.engines import mysql_like

        with mysql_like.connection_mysql(profile) as conn:
            yield conn
    elif eng in ("oracle", "oracle-adg"):
        from dbadmin.engines import oracle_eng

        with oracle_eng.connection_oracle(profile) as conn:
            yield conn
    elif eng in ("db2", "db2-hadr"):
        from dbadmin.engines import db2_eng

        with db2_eng.connection_db2(profile) as conn:
            yield conn
    else:
        raise ValueError(f"Unsupported engine: {eng}")


def run_sql(
    profile: Profile,
    sql: str,
    params: Sequence[Any] | None = None,
    arraysize: int = 200,
) -> tuple[list[str], list[tuple[Any, ...]]]:
    with get_connection(profile) as conn:
        cur = conn.cursor()
        if params:
            cur.execute(sql, params)
        else:
            cur.execute(sql)
        if cur.description:
            cols = [d[0] for d in cur.description]
            rows = cur.fetchmany(arraysize)
            all_rows: list[tuple[Any, ...]] = []
            for row in rows:
                all_rows.append(tuple(_normalize_cell(c) for c in row))
            while True:
                chunk = cur.fetchmany(arraysize)
                if not chunk:
                    break
                for row in chunk:
                    all_rows.append(tuple(_normalize_cell(c) for c in row))
            return cols, all_rows
        conn.commit()
        return [], []


def _normalize_cell(val: Any) -> Any:
    if val is None:
        return None
    t = type(val).__name__
    if t == "LOB" or t.endswith("LOB"):
        try:
            return val.read()
        except Exception:
            return str(val)
    return val


def run_sql_script(profile: Profile, statements: list[str]) -> None:
    with get_connection(profile) as conn:
        cur = conn.cursor()
        for stmt in statements:
            cur.execute(stmt)
        conn.commit()


def execute_oracle_plsql(profile: Profile, plsql: str, binds: dict[str, Any]) -> None:
    """Run one anonymous PL/SQL block with named binds (Oracle only)."""
    if profile.engine not in ("oracle", "oracle-adg"):
        raise ValueError("execute_oracle_plsql is for Oracle profiles only")
    with get_connection(profile) as conn:
        cur = conn.cursor()
        cur.execute(plsql, binds)
        conn.commit()
