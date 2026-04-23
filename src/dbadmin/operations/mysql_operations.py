"""MySQL / MySQL-cluster operations and multi-node healthcheck."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from dbadmin.engines import factory as eng
from dbadmin.models import Profile

from dbadmin.operations.common import (
    format_health_report_markdown,
    render_table,
)


def _mysql_endpoints(profile: Profile) -> list[tuple[str, int]]:
    hosts = profile.hosts if profile.hosts else [profile.host]
    port_default = profile.port
    out: list[tuple[str, int]] = []
    for h in hosts:
        s = str(h).strip()
        if ":" in s:
            host_part, pstr = s.rsplit(":", 1)
            pstr = pstr.strip()
            if pstr.isdigit() and 0 < int(pstr) < 65536:
                out.append((host_part.strip(), int(pstr)))
            else:
                out.append((s, port_default))
        else:
            out.append((s, port_default))
    seen: set[tuple[str, int]] = set()
    uniq: list[tuple[str, int]] = []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def _at_endpoint(profile: Profile, host: str, port: int) -> Profile:
    return replace(profile, host=host, port=port)


def op_sql_mysql(profile: Profile, sql: str) -> str:
    cols, rows = eng.run_sql(profile, sql)
    return render_table(cols, rows)


def op_explain_mysql(profile: Profile, sql: str) -> str:
    cols, rows = eng.run_sql(profile, f"EXPLAIN {sql}")
    return render_table(cols, rows)


def op_sessions_mysql(profile: Profile) -> str:
    return op_sql_mysql(
        profile,
        "SELECT ID, USER, HOST, DB, COMMAND, TIME, STATE, LEFT(INFO,80) AS INFO "
        "FROM information_schema.PROCESSLIST WHERE USER != 'system user' ORDER BY TIME DESC",
    )


def op_locks_mysql(profile: Profile) -> str:
    try:
        return op_sql_mysql(
            profile,
            "SELECT * FROM performance_schema.data_locks ORDER BY ENGINE_TRANSACTION_ID LIMIT 200",
        )
    except Exception:
        return op_sql_mysql(profile, "SHOW ENGINE INNODB STATUS")


def op_slowquery_mysql(profile: Profile, top: int) -> str:
    n = max(1, int(top))
    sql = (
        "SELECT DIGEST_TEXT, COUNT_STAR, SUM_TIMER_WAIT "
        "FROM performance_schema.events_statements_summary_by_digest "
        f"ORDER BY SUM_TIMER_WAIT DESC LIMIT {n}"
    )
    cols, rows = eng.run_sql(profile, sql)
    return render_table(cols, rows)


def op_replication_mysql(profile: Profile) -> str:
    try:
        return op_sql_mysql(profile, "SHOW REPLICA STATUS")
    except Exception:
        return op_sql_mysql(profile, "SHOW SLAVE STATUS")


def op_kill_mysql(profile: Profile, target: str) -> str:
    eng.run_sql_script(profile, [f"KILL {int(target)}"])
    return f"Executed: KILL {int(target)}"


def mysql_health_check_report(profile: Profile) -> str:
    """Multi-node: connectivity, version, connections, InnoDB hit, replication, long queries, read_only, tmp tables."""
    endpoints = _mysql_endpoints(profile)
    targets = ", ".join(f"{h}:{p}" for h, p in endpoints)
    target_line = f"{profile.alias} (nodes: {targets})"
    checks: list[dict[str, Any]] = []

    # 01 connectivity + version
    details_01: list[dict[str, Any]] = []
    versions: list[str] = []
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_endpoint(profile, h, p)
            _, rows = eng.run_sql(pp, "SELECT VERSION() AS v")
            v = str(rows[0][0]) if rows else ""
            versions.append(v)
            details_01.append({"node": ep, "status": "OK", "version": v, "error": ""})
        except Exception as ex:
            details_01.append({"node": ep, "status": "ERROR", "version": "", "error": str(ex)})
    err_nodes = [d for d in details_01 if d.get("status") == "ERROR"]
    ver_warn = len(set(versions)) > 1 if len(versions) >= 2 else False
    st1: str = "ERROR" if err_nodes else ("WARNING" if ver_warn else "OK")
    msg1 = (
        f"{len(err_nodes)} node(s) unreachable"
        if err_nodes
        else ("version mismatch across nodes" if ver_warn else "all nodes reachable, version consistent")
    )
    checks.append(
        {
            "id": "01",
            "name": "connectivity_version",
            "status": st1,
            "message": msg1,
            "details": details_01,
        }
    )

    # 02 connection pressure
    details_02: list[dict[str, Any]] = []
    warn_conn = False
    err_02 = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_endpoint(profile, h, p)
            _, tr = eng.run_sql(pp, "SHOW GLOBAL STATUS LIKE 'Threads_connected'")
            _, vr = eng.run_sql(pp, "SHOW VARIABLES LIKE 'max_connections'")
            tc = float(tr[0][1]) if tr and tr[0][1] is not None else 0.0
            mx = float(vr[0][1]) if vr and vr[0][1] is not None else 0.0
            pct = round(100.0 * tc / mx, 2) if mx > 0 else 0.0
            w = pct > 85.0
            warn_conn = warn_conn or w
            details_02.append(
                {
                    "node": ep,
                    "threads_connected": tc,
                    "max_connections": mx,
                    "used_pct": pct,
                    "status": "WARNING" if w else "OK",
                }
            )
        except Exception as ex:
            err_02 = True
            details_02.append({"node": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "02",
            "name": "connection_pressure",
            "status": "ERROR" if err_02 else ("WARNING" if warn_conn else "OK"),
            "message": "threads >85% of max_connections on some nodes"
            if warn_conn
            else ("error reading status on some nodes" if err_02 else "connection usage OK"),
            "details": details_02,
        }
    )

    # 03 InnoDB buffer pool hit
    details_03: list[dict[str, Any]] = []
    warn_bp = False
    err_03 = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_endpoint(profile, h, p)
            _, rows = eng.run_sql(
                pp,
                "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.global_status "
                "WHERE VARIABLE_NAME IN ('Innodb_buffer_pool_read_requests','Innodb_buffer_pool_reads')",
            )
            m = {str(a[0]).lower(): float(a[1] or 0) for a in rows}
            req = m.get("innodb_buffer_pool_read_requests", 0.0)
            reads = m.get("innodb_buffer_pool_reads", 0.0)
            hit = round((1.0 - reads / req) * 100.0, 2) if req > 0 else 100.0
            w = hit < 95.0 and req > 0
            warn_bp = warn_bp or w
            details_03.append({"node": ep, "buffer_pool_hit_pct": hit, "status": "WARNING" if w else "OK"})
        except Exception as ex:
            err_03 = True
            details_03.append({"node": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "03",
            "name": "innodb_buffer_pool_hit",
            "status": "ERROR" if err_03 else ("WARNING" if warn_bp else "OK"),
            "message": "buffer pool hit <95% on some nodes"
            if warn_bp
            else ("performance_schema read failed on some nodes" if err_03 else "InnoDB buffer pool hit rate OK"),
            "details": details_03,
        }
    )

    # 04 replication
    details_04: list[dict[str, Any]] = []
    rep_warn = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_endpoint(profile, h, p)
            cols, rows = eng.run_sql(pp, "SHOW REPLICA STATUS")
            if not rows:
                cols, rows = eng.run_sql(pp, "SHOW SLAVE STATUS")
            if not rows:
                details_04.append({"node": ep, "role": "not_a_replica", "status": "OK"})
                continue
            row = dict(zip(cols, rows[0]))
            io = str(row.get("Replica_IO_Running") or row.get("Slave_IO_Running") or "")
            sqlr = str(row.get("Replica_SQL_Running") or row.get("Slave_SQL_Running") or "")
            lag = row.get("Seconds_Behind_Source") or row.get("Seconds_Behind_Master")
            bad = io.upper() != "YES" or sqlr.upper() != "YES"
            rep_warn = rep_warn or bad
            details_04.append(
                {
                    "node": ep,
                    "io_running": io,
                    "sql_running": sqlr,
                    "seconds_behind": lag,
                    "status": "WARNING" if bad else "OK",
                }
            )
        except Exception as ex:
            details_04.append({"node": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "04",
            "name": "replication",
            "status": "WARNING" if rep_warn else "OK",
            "message": "replica IO/SQL not healthy on some nodes" if rep_warn else "replication OK or not configured",
            "details": details_04,
        }
    )

    # 05 long-running threads
    details_05: list[dict[str, Any]] = []
    lr_warn = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_endpoint(profile, h, p)
            _, rows = eng.run_sql(
                pp,
                "SELECT COUNT(*) AS c FROM information_schema.PROCESSLIST "
                "WHERE COMMAND <> 'Sleep' AND TIME > 300",
            )
            cnt = int(rows[0][0]) if rows else 0
            w = cnt > 0
            lr_warn = lr_warn or w
            details_05.append({"node": ep, "long_running_non_sleep_gt_300s": cnt, "status": "WARNING" if w else "OK"})
        except Exception as ex:
            details_05.append({"node": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "05",
            "name": "long_running_queries",
            "status": "WARNING" if lr_warn else "OK",
            "message": "long-running active queries detected" if lr_warn else "no long-running queries (>300s)",
            "details": details_05,
        }
    )

    # 06 read_only
    details_06: list[dict[str, Any]] = []
    ro_warn = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_endpoint(profile, h, p)
            _, rows = eng.run_sql(pp, "SHOW VARIABLES LIKE 'read_only'")
            ro = str(rows[0][1]).lower() if rows else "unknown"
            w = ro == "on"
            ro_warn = ro_warn or w
            details_06.append({"node": ep, "read_only": ro})
        except Exception as ex:
            details_06.append({"node": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "06",
            "name": "read_only_flag",
            "status": "WARNING" if ro_warn else "OK",
            "message": "some nodes have read_only=ON" if ro_warn else "read_only OK for expected role",
            "details": details_06,
        }
    )

    # 07 tmp disk ratio
    details_07: list[dict[str, Any]] = []
    tmp_warn = False
    err_07 = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_endpoint(profile, h, p)
            _, rows = eng.run_sql(
                pp,
                "SELECT VARIABLE_NAME, VARIABLE_VALUE FROM performance_schema.global_status "
                "WHERE VARIABLE_NAME IN ('Created_tmp_disk_tables','Created_tmp_tables')",
            )
            m = {str(a[0]).lower(): float(a[1] or 0) for a in rows}
            disk = m.get("created_tmp_disk_tables", 0.0)
            tot = m.get("created_tmp_tables", 0.0) + disk
            ratio = round(100.0 * disk / tot, 2) if tot > 0 else 0.0
            w = ratio > 25.0 and tot > 100
            tmp_warn = tmp_warn or w
            details_07.append({"node": ep, "tmp_disk_ratio_pct": ratio, "status": "WARNING" if w else "OK"})
        except Exception as ex:
            err_07 = True
            details_07.append({"node": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "07",
            "name": "temp_tables_disk",
            "status": "ERROR" if err_07 else ("WARNING" if tmp_warn else "OK"),
            "message": "high fraction of temp tables on disk" if tmp_warn else "temp table disk ratio OK",
            "details": details_07,
        }
    )

    return format_health_report_markdown(
        "# MySQL Health Check Report",
        target_line,
        checks,
        fixes=None,
        do_fix=False,
        fix_mode_label="off",
        note_lines=None,
    )
