"""Db2 / Db2 HADR operations and healthcheck."""

from __future__ import annotations

from typing import Any

import click

from dbadmin.engines import factory as eng
from dbadmin.models import Profile
from dbadmin import ssh_util

from dbadmin.operations.common import (
    format_health_report_markdown,
    render_table,
)


def op_sql_db2(profile: Profile, sql: str) -> str:
    cols, rows = eng.run_sql(profile, sql)
    return render_table(cols, rows)


def op_explain_db2(profile: Profile, sql: str) -> str:
    cols, rows = eng.run_sql(profile, f"EXPLAIN PLAN FOR {sql}")
    return render_table(cols, rows) + "\n\n" + op_sql_db2(profile, "SELECT * FROM EXPLAIN_STATEMENT")


def op_sessions_db2(profile: Profile) -> str:
    return op_sql_db2(
        profile,
        "SELECT APPLICATION_HANDLE, SESSION_AUTH_ID, WORKLOAD_OCCURRENCE_STATE, ELAPSED_TIME_SEC "
        "FROM TABLE(MON_GET_CONNECTION(NULL,-1)) FETCH FIRST 200 ROWS ONLY",
    )


def op_locks_db2(profile: Profile) -> str:
    try:
        return op_sql_db2(
            profile,
            "SELECT * FROM SYSPROC.MON_LOCKWAITS FETCH FIRST 200 ROWS ONLY",
        )
    except Exception:
        return op_sql_db2(
            profile,
            "SELECT * FROM TABLE(MON_GET_LOCKS(NULL,-1)) FETCH FIRST 200 ROWS ONLY",
        )


def op_tablespace_db2(profile: Profile) -> str:
    return op_sql_db2(
        profile,
        "SELECT TBSP_NAME, TBSP_TOTAL_SIZE_KB, TBSP_USED_SIZE_KB FROM TABLE(MON_GET_TABLESPACE(NULL,-1))",
    )


def op_replication_db2(profile: Profile) -> str:
    try:
        return op_sql_db2(profile, "SELECT * FROM TABLE(MON_GET_HADR(NULL))")
    except Exception as ex:
        return (
            f"MON_GET_HADR failed ({ex}). "
            "For pure Db2 without HADR this is expected; use db2pd -hadr via --os if applicable."
        )


def op_kill_db2(profile: Profile, target: str) -> str:
    eng.run_sql_script(profile, [f"CALL SYSPROC.ADMIN_CMD('FORCE APPLICATION ({target})')"])
    return f"Issued FORCE APPLICATION ({target})"


def op_switchover_db2_hadr(profile: Profile, yes: bool) -> str:
    if not profile.ssh_host:
        raise click.ClickException("db2-hadr switchover needs SSH; configure ssh_* on the profile.")
    if not yes:
        click.confirm("This will run `db2 takeover hadr` via SSH. Continue?", abort=True)
    dbn = profile.db2_database or profile.database
    if not dbn:
        raise click.ClickException("DB2 database name required.")
    return ssh_util.run_ssh(profile, f"db2 takeover hadr on db {dbn}")


def db2_health_check_report(profile: Profile) -> str:
    """Db2 instance health: connections, memory, tablespace, log, HADR."""
    target_line = f"{profile.alias} ({profile.host}:{profile.port})"
    checks: list[dict[str, Any]] = []

    # 01 connectivity / database
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT CURRENT SERVER, CURRENT TIMESTAMP FROM SYSIBM.SYSDUMMY1",
        )
        checks.append(
            {
                "id": "01",
                "name": "connectivity",
                "status": "OK",
                "message": "connected to Db2",
                "details": [dict(zip(cols, r)) for r in rows],
            }
        )
    except Exception as ex:
        checks.append(
            {
                "id": "01",
                "name": "connectivity",
                "status": "ERROR",
                "message": str(ex),
                "details": [],
            }
        )

    # 02 active connections (count)
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT COUNT(*) AS active_connections FROM TABLE(MON_GET_CONNECTION(NULL,-1))",
        )
        details = [dict(zip(cols, r)) for r in rows]
        warn = False
        if rows and rows[0] and rows[0][0] is not None:
            try:
                warn = float(rows[0][0]) > 2000.0
            except (TypeError, ValueError):
                pass
        checks.append(
            {
                "id": "02",
                "name": "connections",
                "status": "WARNING" if warn else "OK",
                "message": "very high active connection count (>2000)" if warn else "connection count snapshot OK",
                "details": details,
            }
        )
    except Exception as ex:
        checks.append(
            {"id": "02", "name": "connections", "status": "ERROR", "message": str(ex), "details": []}
        )

    # 03 buffer pool
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT BP_NAME, DATA_PHYSICAL_READS, DATA_HIT_RATIO_PERCENT "
            "FROM TABLE(MON_GET_BUFFERPOOL(-2))",
        )
        details = [dict(zip(cols, r)) for r in rows]
        warn = False
        for d in details:
            for k, v in d.items():
                if "HIT_RATIO" in str(k).upper() and v is not None:
                    try:
                        if float(v) < 85.0:
                            warn = True
                    except (TypeError, ValueError):
                        pass
        checks.append(
            {
                "id": "03",
                "name": "buffer_pool",
                "status": "WARNING" if warn else "OK",
                "message": "low buffer pool hit ratio on some pool" if warn else "buffer pool metrics OK",
                "details": details[:50],
            }
        )
    except Exception as ex:
        checks.append(
            {"id": "03", "name": "buffer_pool", "status": "ERROR", "message": str(ex), "details": []}
        )

    # 04 tablespace high water
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT TBSP_NAME, TBSP_USED_SIZE_KB, TBSP_TOTAL_SIZE_KB "
            "FROM TABLE(MON_GET_TABLESPACE(NULL,-1))",
        )
        details = [dict(zip(cols, r)) for r in rows]
        warn = False
        for d in details:
            try:
                u = float(d.get("TBSP_USED_SIZE_KB") or d.get("tbsp_used_size_kb") or 0)
                t = float(d.get("TBSP_TOTAL_SIZE_KB") or d.get("tbsp_total_size_kb") or 0)
                if t > 0 and u / t > 0.85:
                    warn = True
            except (TypeError, ValueError):
                pass
        checks.append(
            {
                "id": "04",
                "name": "tablespace",
                "status": "WARNING" if warn else "OK",
                "message": "some tablespace >85% used" if warn else "tablespace usage OK",
                "details": details[:100],
            }
        )
    except Exception as ex:
        checks.append(
            {"id": "04", "name": "tablespace", "status": "ERROR", "message": str(ex), "details": []}
        )

    # 05 transaction log
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT LOG_UTILIZATION_PERCENT FROM TABLE(MON_GET_TRANSACTION_LOG(-1))",
        )
        details = [dict(zip(cols, r)) for r in rows]
        warn = False
        if rows and rows[0]:
            try:
                pct = float(rows[0][0] or 0)
                warn = pct > 80.0
            except (TypeError, ValueError):
                pass
        checks.append(
            {
                "id": "05",
                "name": "transaction_log",
                "status": "WARNING" if warn else "OK",
                "message": "log utilization high" if warn else "transaction log OK",
                "details": details,
            }
        )
    except Exception as ex:
        checks.append(
            {"id": "05", "name": "transaction_log", "status": "ERROR", "message": str(ex), "details": []}
        )

    # 06 HADR (if available)
    try:
        cols, rows = eng.run_sql(profile, "SELECT * FROM TABLE(MON_GET_HADR(NULL))")
        details = [dict(zip(cols, r)) for r in rows]
        checks.append(
            {
                "id": "06",
                "name": "hadr",
                "status": "OK",
                "message": "HADR status",
                "details": details[:50],
            }
        )
    except Exception as ex:
        checks.append(
            {
                "id": "06",
                "name": "hadr",
                "status": "OK",
                "message": f"HADR not available or not configured ({ex})",
                "details": [],
            }
        )

    # 07 lock waits snapshot
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT COUNT(*) AS lock_waits FROM TABLE(MON_GET_LOCKWAITS(NULL))",
        )
        details = [dict(zip(cols, r)) for r in rows]
        warn = False
        if rows and rows[0] and rows[0][0] is not None:
            try:
                warn = float(rows[0][0]) > 0
            except (TypeError, ValueError):
                pass
        checks.append(
            {
                "id": "07",
                "name": "lock_waits",
                "status": "WARNING" if warn else "OK",
                "message": "lock waits present" if warn else "no lock waits in snapshot",
                "details": details,
            }
        )
    except Exception as ex:
        checks.append(
            {"id": "07", "name": "lock_waits", "status": "ERROR", "message": str(ex), "details": []}
        )

    return format_health_report_markdown(
        "# Db2 Health Check Report",
        target_line,
        checks,
        fixes=None,
        do_fix=False,
        fix_mode_label="off",
        note_lines=None,
    )
