"""Apache Doris operations and multi-FE/BE healthcheck."""

from __future__ import annotations

import re
import time
from dataclasses import replace
from typing import Any, Literal

import click

from dbadmin.engines import factory as eng
from dbadmin.models import Profile

from dbadmin.operations.common import (
    format_health_report_markdown,
    render_table,
)


def _fe_endpoints(profile: Profile) -> list[tuple[str, int]]:
    default_p = profile.port
    out: list[tuple[str, int]] = []
    for n in profile.fe_nodes or []:
        if isinstance(n, dict):
            h = str(n.get("host") or n.get("ip") or "").strip()
            if not h:
                continue
            p = int(n.get("port", default_p))
            out.append((h, p))
        else:
            s = str(n).strip()
            if ":" in s:
                hp, pp = s.rsplit(":", 1)
                if pp.strip().isdigit():
                    out.append((hp.strip(), int(pp)))
                else:
                    out.append((s, default_p))
            else:
                out.append((s, default_p))
    if not out:
        out.append((profile.host, profile.port))
    seen: set[tuple[str, int]] = set()
    uniq: list[tuple[str, int]] = []
    for t in out:
        if t not in seen:
            seen.add(t)
            uniq.append(t)
    return uniq


def _at_fe(profile: Profile, host: str, port: int) -> Profile:
    return replace(profile, host=host, port=port)


def op_sql_doris(profile: Profile, sql: str) -> str:
    cols, rows = eng.run_sql(profile, sql)
    return render_table(cols, rows)


def _quote_mysql_ident(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def _run_sql_doris_with_default_db_retry(
    profile: Profile,
    sql: str,
) -> tuple[list[str], list[tuple[Any, ...]]]:
    try:
        return eng.run_sql(profile, sql)
    except Exception as ex:
        msg = str(ex).lower()
        db = (profile.database or "").strip()
        if "current database is not set" not in msg:
            raise
        if not db:
            raise click.ClickException(
                "Doris current database is not set. "
                "Please configure profile.database (dbadmin config edit) "
                "or use fully qualified table names like `db.table`."
            ) from ex

        # Some Doris deployments still report no-current-db on first parse/route.
        # Retry in one session with explicit USE <database>.
        with eng.get_connection(profile) as conn:
            cur = conn.cursor()
            cur.execute(f"USE {_quote_mysql_ident(db)}")
            cur.execute(sql)
            if cur.description:
                cols = [d[0] for d in cur.description]
                rows = [tuple(r) for r in cur.fetchall()]
                return cols, rows
            conn.commit()
            return [], []


_DORIS_QUERY_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{8,128}$")


def _validate_doris_query_id(query_id: str) -> str:
    q = query_id.strip()
    if not q or not _DORIS_QUERY_ID_RE.match(q):
        raise click.ClickException(
            "Invalid Doris query_id: expected 8–128 chars [a-zA-Z0-9_-] (from SHOW QUERIES)."
        )
    return q


def op_explain_doris(profile: Profile, sql: str) -> str:
    cols, rows = _run_sql_doris_with_default_db_retry(profile, f"EXPLAIN {sql}")
    return render_table(cols, rows)


def op_explain_doris_queryid(profile: Profile, query_id: str) -> str:
    """Query execution details via SHOW QUERY PROFILE (plan/operator tree in profile form)."""
    qid = _validate_doris_query_id(query_id)
    try:
        cols, rows = eng.run_sql(profile, f'SHOW QUERY PROFILE "/{qid}"')
        return render_table(cols, rows)
    except click.ClickException:
        raise
    except Exception as ex:
        raise click.ClickException(
            f"Doris SHOW QUERY PROFILE failed ({ex}). "
            "Ensure profiling is enabled if needed (enable_profile) and the query_id exists."
        ) from ex


def _filter_doris_queries_by_state(
    cols: list[str],
    rows: list[tuple[Any, ...]],
    state: Literal["running", "finished"],
) -> tuple[list[tuple[Any, ...]], bool]:
    idx = None
    for i, c in enumerate(cols):
        cn = str(c).strip().lower()
        if cn in ("state", "query_state", "querystate"):
            idx = i
            break
    if idx is None:
        return rows, False
    wanted = {"running"} if state == "running" else {"finished", "eof", "success"}
    out: list[tuple[Any, ...]] = []
    for r in rows:
        v = str(r[idx] if idx < len(r) else "").strip().lower()
        if v in wanted:
            out.append(r)
    return out, True


def op_doris_queries(
    profile: Profile,
    state: Literal["running", "finished"],
) -> str:
    attempts: list[tuple[str, bool]] = []
    if state == "running":
        attempts = [
            ("SHOW QUERIES WHERE State = 'Running'", False),
            ("SHOW PROC '/current_queries'", False),
        ]
    else:
        attempts = [
            ("SHOW QUERIES WHERE State = 'FINISHED'", False),
            ('SHOW QUERY PROFILE "/"', True),
        ]

    errs: list[str] = []
    for sql, apply_state_filter in attempts:
        try:
            cols, rows = eng.run_sql(profile, sql)
            used_filter = False
            if apply_state_filter:
                rows, used_filter = _filter_doris_queries_by_state(cols, rows, state)
            text = render_table(cols, rows)
            if sql != attempts[0][0]:
                note = f"# fallback sql: {sql}"
                if used_filter:
                    note += f" (state={state})"
                return f"{note}\n{text}"
            return text
        except Exception as ex:
            errs.append(f"{sql}: {ex}")
            continue
    raise click.ClickException(
        "Doris query list failed on this cluster version. Tried:\n- "
        + "\n- ".join(errs)
    )


def op_sessions_doris(profile: Profile) -> str:
    return op_sql_doris(
        profile,
        "SELECT ID, USER, HOST, DB, COMMAND, TIME, STATE, LEFT(INFO,80) AS INFO "
        "FROM information_schema.PROCESSLIST WHERE USER != 'system user' ORDER BY TIME DESC",
    )


def op_locks_doris(profile: Profile) -> str:
    # Doris does not guarantee MySQL/InnoDB lock views; try Doris-friendly diagnostics first.
    attempts = [
        (
            "SELECT ID, USER, HOST, DB, COMMAND, TIME, STATE, LEFT(INFO,120) AS INFO "
            "FROM information_schema.PROCESSLIST "
            "WHERE UPPER(COALESCE(STATE, '')) LIKE '%WAIT%' "
            "ORDER BY TIME DESC LIMIT 200"
        ),
        "SHOW PROC '/current_queries'",
        "SHOW PROC '/transactions'",
    ]
    errs: list[str] = []
    for sql in attempts:
        try:
            cols, rows = eng.run_sql(profile, sql)
            return render_table(cols, rows)
        except Exception as ex:
            errs.append(f"{sql}: {ex}")
            continue
    raise click.ClickException(
        "Doris lock diagnostics are not available on this cluster/version. Tried:\n- "
        + "\n- ".join(errs)
    )


def op_slowquery_doris(profile: Profile, top: int) -> str:
    del top
    try:
        return op_sql_doris(profile, "SHOW PROC '/current_queries'")
    except Exception:
        return (
            "Could not read Doris current queries. "
            "Enable audit / query profile in your cluster for slow-SQL analysis."
        )


def op_replication_doris(profile: Profile) -> str:
    return op_sql_doris(profile, "SHOW FRONTENDS")


def op_kill_doris(profile: Profile, target: str) -> str:
    eng.run_sql_script(profile, [f"KILL {int(target)}"])
    return f"Executed: KILL {int(target)}"


def doris_health_check_report(profile: Profile) -> str:
    """Check every FE (query port) and aggregate BACKENDS / FRONTENDS from the cluster."""
    endpoints = _fe_endpoints(profile)
    targets = ", ".join(f"{h}:{p}" for h, p in endpoints)
    target_line = f"{profile.alias} (FE nodes: {targets})"
    checks: list[dict[str, Any]] = []

    # 01 FE connectivity + version
    details_01: list[dict[str, Any]] = []
    versions: list[str] = []
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_fe(profile, h, p)
            _, rows = eng.run_sql(pp, "SELECT VERSION() AS v")
            v = str(rows[0][0]) if rows else ""
            versions.append(v)
            details_01.append({"endpoint": ep, "status": "OK", "version": v, "error": ""})
        except Exception as ex:
            details_01.append({"endpoint": ep, "status": "ERROR", "version": "", "error": str(ex)})
    err = [d for d in details_01 if d.get("status") == "ERROR"]
    ver_warn = len(set(versions)) > 1 if len(versions) >= 2 else False
    st = "ERROR" if err else ("WARNING" if ver_warn else "OK")
    msg = (
        f"{len(err)} FE endpoint(s) unreachable"
        if err
        else ("FE version string differs across endpoints" if ver_warn else "all FE endpoints reachable")
    )
    checks.append(
        {"id": "01", "name": "fe_connectivity", "status": st, "message": msg, "details": details_01}
    )

    # 02 SHOW FRONTENDS from each reachable FE
    details_02: list[dict[str, Any]] = []
    fe_warn = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_fe(profile, h, p)
            cols, rows = eng.run_sql(pp, "SHOW FRONTENDS")
            for r in rows:
                row = dict(zip(cols, r)) if cols else {}
                alive = str(row.get("Alive") or row.get("alive") or "").lower()
                if alive and alive not in ("true", "1", "yes"):
                    fe_warn = True
                row["queried_from"] = ep
                details_02.append(row)
        except Exception as ex:
            details_02.append({"queried_from": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "02",
            "name": "frontends",
            "status": "WARNING" if fe_warn else "OK",
            "message": "some FE not Alive in SHOW FRONTENDS" if fe_warn else "SHOW FRONTENDS OK",
            "details": details_02[:200],
        }
    )

    # 03 SHOW BACKENDS (from first successful FE; repeat from each FE to detect split-brain)
    details_03: list[dict[str, Any]] = []
    be_warn = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_fe(profile, h, p)
            cols, rows = eng.run_sql(pp, "SHOW BACKENDS")
            for r in rows:
                row = dict(zip(cols, r)) if cols else {}
                alive = str(row.get("Alive") or row.get("alive") or "").lower()
                if alive and alive not in ("true", "1", "yes"):
                    be_warn = True
                row["queried_from"] = ep
                details_03.append(row)
        except Exception as ex:
            details_03.append({"queried_from": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "03",
            "name": "backends",
            "status": "WARNING" if be_warn else "OK",
            "message": "some BE not Alive" if be_warn else "SHOW BACKENDS OK",
            "details": details_03[:300],
        }
    )

    # 04 disk / capacity (Backend)
    details_04: list[dict[str, Any]] = []
    disk_warn = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_fe(profile, h, p)
            cols, rows = eng.run_sql(pp, "SHOW BACKENDS")
            for r in rows:
                row = dict(zip(cols, r)) if cols else {}
                # common column names in Doris SHOW BACKENDS
                cap = row.get("DiskTotalCapacity") or row.get("disk_total_capacity") or row.get("TotalCapacity")
                used = row.get("DiskUsedCapacity") or row.get("disk_used_capacity") or row.get("DataUsedCapacity")
                try:
                    if cap and used and float(cap) > 0:
                        pct = round(100.0 * float(used) / float(cap), 2)
                        if pct > 85.0:
                            disk_warn = True
                        row["disk_used_pct"] = pct
                except (TypeError, ValueError):
                    pass
                row["queried_from"] = ep
                details_04.append(row)
        except Exception as ex:
            details_04.append({"queried_from": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "04",
            "name": "backend_disk",
            "status": "WARNING" if disk_warn else "OK",
            "message": "some BE disk usage >85%" if disk_warn else "BE disk usage OK",
            "details": details_04[:300],
        }
    )

    # 05 brokers (optional)
    details_05: list[dict[str, Any]] = []
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_fe(profile, h, p)
            cols, rows = eng.run_sql(pp, "SHOW BROKER")
            for r in rows:
                row = dict(zip(cols, r)) if cols else {}
                row["queried_from"] = ep
                details_05.append(row)
        except Exception:
            details_05.append({"queried_from": ep, "note": "SHOW BROKER not available or failed"})
    checks.append(
        {
            "id": "05",
            "name": "broker",
            "status": "OK",
            "message": "broker status (if configured)",
            "details": details_05[:100],
        }
    )

    # 06 small query latency
    details_06: list[dict[str, Any]] = []
    lat_warn = False
    for h, p in endpoints:
        ep = f"{h}:{p}"
        try:
            pp = _at_fe(profile, h, p)
            t0 = time.perf_counter()
            eng.run_sql(pp, "SELECT 1")
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            w = ms > 2000.0
            lat_warn = lat_warn or w
            details_06.append({"endpoint": ep, "select1_ms": ms, "status": "WARNING" if w else "OK"})
        except Exception as ex:
            details_06.append({"endpoint": ep, "status": "ERROR", "error": str(ex)})
    checks.append(
        {
            "id": "06",
            "name": "fe_latency",
            "status": "WARNING" if lat_warn else "OK",
            "message": "slow SELECT 1 on some FE" if lat_warn else "FE query latency OK",
            "details": details_06,
        }
    )

    # 07 BE nodes from config (ssh list) — informational if fe_nodes/be_nodes in profile
    be_cfg: list[dict[str, Any]] = []
    for n in profile.be_nodes or []:
        if isinstance(n, dict):
            be_cfg.append(
                {
                    "host": n.get("host"),
                    "port": n.get("port"),
                    "note": "configured BE (compare with SHOW BACKENDS)",
                }
            )
        else:
            be_cfg.append({"host": str(n), "note": "configured BE"})
    checks.append(
        {
            "id": "07",
            "name": "configured_be_nodes",
            "status": "OK",
            "message": "BE nodes from profile (informational)",
            "details": be_cfg,
        }
    )

    return format_health_report_markdown(
        "# Doris Health Check Report",
        target_line,
        checks,
        fixes=None,
        do_fix=False,
        fix_mode_label="off",
        note_lines=None,
    )
