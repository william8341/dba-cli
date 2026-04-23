from __future__ import annotations

import re
from typing import Any

import click

from dbadmin.engines import factory as eng
from dbadmin.models import Profile

from dbadmin.operations.common import (
    default_target_line,
    format_health_report_markdown,
    render_table,
)


_ORACLE_IDENT_RE = re.compile(r"^[A-Z0-9_$#]{1,128}$")


def _validate_oracle_explain_sql(sql: str) -> str:
    """Allow a single SELECT / WITH ... SELECT for EXPLAIN PLAN (reduces injection surface)."""
    s = sql.strip().rstrip(";").strip()
    if not s:
        raise click.ClickException("Explain SQL is empty.")
    if ";" in s:
        raise click.ClickException(
            "Oracle EXPLAIN only allows a single statement (no semicolons inside the SQL)."
        )
    if not re.match(r"^\s*(with|select)\b", s, re.IGNORECASE):
        raise click.ClickException(
            "Oracle EXPLAIN only supports SELECT or WITH ... SELECT statements."
        )
    return s


def _oracle_schema_name_safe(name: str) -> bool:
    n = name.strip().upper()
    return bool(_ORACLE_IDENT_RE.match(n))

_ORACLE_SQL_ID_RE = re.compile(r"^[a-zA-Z0-9]{1,13}$")


def _validate_oracle_sql_id(sql_id: str) -> str:
    """Oracle v$sql.sql_id is typically a 13-character hash; allow 1–13 alphanumerics."""
    s = sql_id.strip()
    if not s or not _ORACLE_SQL_ID_RE.match(s):
        raise click.ClickException(
            "Invalid Oracle sql_id: expected 1–13 alphanumeric characters (e.g. cursor hash from v$sql)."
        )
    return s


def op_explain_oracle_sqlid(profile: Profile, sql_id: str) -> str:
    """Execution plan from shared pool via DBMS_XPLAN.DISPLAY_CURSOR (child cursor 0)."""
    sid = _validate_oracle_sql_id(sql_id)
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT PLAN_TABLE_OUTPUT FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR(:1, :2, 'ALL'))",
            [sid, 0],
        )
        if not rows:
            raise click.ClickException(
                "No plan rows returned. The cursor may have aged out of the shared pool "
                "or sql_id/child does not match a cached cursor."
            )
        return render_table(cols, rows)
    except click.ClickException:
        raise
    except Exception as ex:
        raise click.ClickException(
            f"Oracle DISPLAY_CURSOR failed ({ex}). "
            "Ensure the sql_id is valid and the cursor is still in v$sql (shared pool)."
        ) from ex


def op_explain_oracle(profile: Profile, sql: str) -> str:
    sql_clean = _validate_oracle_explain_sql(sql)
    try:
        eng.run_sql_script(
            profile,
            [
                "BEGIN EXECUTE IMMEDIATE 'DELETE FROM PLAN_TABLE WHERE STATEMENT_ID = ''DBADMIN'''; "
                "EXCEPTION WHEN OTHERS THEN NULL; END;",
                f"EXPLAIN PLAN SET STATEMENT_ID = 'DBADMIN' FOR {sql_clean}",
            ],
        )
        # Try DBMS_XPLAN first, fallback to direct query if it fails
        try:
            cols, rows = eng.run_sql(
                profile,
                "SELECT PLAN_TABLE_OUTPUT FROM TABLE(DBMS_XPLAN.DISPLAY('PLAN_TABLE', 'DBADMIN'))",
            )
        except Exception:
            # Fallback: query PLAN_TABLE directly (for Oracle 11g or permission issues)
            cols, rows = eng.run_sql(
                profile,
                "SELECT id, parent_id, position, operation, options, object_name, cost "
                "FROM plan_table WHERE statement_id = 'DBADMIN' ORDER BY id",
            )
            if not cols:
                # Last resort: query without statement_id filter
                cols, rows = eng.run_sql(
                    profile,
                    "SELECT id, parent_id, position, operation, options, object_name, cost "
                    "FROM plan_table ORDER BY id DESC FETCH FIRST 20 ROWS ONLY",
                )
        return render_table(cols, rows)
    except Exception as ex:
        raise click.ClickException(
            f"Oracle EXPLAIN failed ({ex}). Ensure PLAN_TABLE exists (run @$ORACLE_HOME/rdbms/admin/utlxplan.sql)."
        ) from ex


def _oracle_health_check_report(
    profile: Profile,
    do_fix: bool = False,
    safe_mode: bool = False,
    *,
    yes: bool = False,
    note_both_fix_flags: bool = False,
) -> str:
    thresholds = {
        "tablespace_pct": 85.0,
        "undo_pct": 80.0,
        "archive_pct": 90.0,
        "processes_pct": 90.0,
        "invalid_object_count": 1,
    }
    checks: list[dict[str, Any]] = []
    fixes: list[dict[str, str]] = []

    # 01 tablespace
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT tablespace_name, used_percent "
            "FROM dba_tablespace_usage_metrics "
            "WHERE used_percent > :1 "
            "ORDER BY used_percent DESC",
            [thresholds["tablespace_pct"]],
        )
        details = [dict(zip(cols, r)) for r in rows]
        checks.append(
            {
                "id": "01",
                "name": "tablespace",
                "status": "WARNING" if rows else "OK",
                "message": (
                    f"{len(rows)} tablespace(s) above {thresholds['tablespace_pct']:.0f}%"
                    if rows
                    else "tablespace usage looks healthy"
                ),
                "details": details,
            }
        )
    except Exception as ex:
        checks.append({"id": "01", "name": "tablespace", "status": "ERROR", "message": str(ex), "details": []})

    # 02 blocking sessions
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT sid, serial#, username, blocking_session, seconds_in_wait "
            "FROM v$session WHERE blocking_session IS NOT NULL "
            "ORDER BY seconds_in_wait DESC",
        )
        details = [dict(zip(cols, r)) for r in rows]
        checks.append(
            {
                "id": "02",
                "name": "blocking_sessions",
                "status": "WARNING" if rows else "OK",
                "message": "blocking sessions found" if rows else "no blocking sessions",
                "details": details,
            }
        )
    except Exception as ex:
        checks.append({"id": "02", "name": "blocking_sessions", "status": "ERROR", "message": str(ex), "details": []})

    # 03 undo usage
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT tablespace_name, used_percent "
            "FROM dba_tablespace_usage_metrics "
            "WHERE tablespace_name = (SELECT value FROM v$parameter WHERE name = 'undo_tablespace')",
        )
        used = float(rows[0][1]) if rows and rows[0][1] is not None else 0.0
        checks.append(
            {
                "id": "03",
                "name": "undo",
                "status": "WARNING" if used > thresholds["undo_pct"] else "OK",
                "message": f"undo usage {used:.2f}% (threshold {thresholds['undo_pct']:.0f}%)",
                "details": [dict(zip(cols, r)) for r in rows],
            }
        )
    except Exception as ex:
        checks.append({"id": "03", "name": "undo", "status": "ERROR", "message": str(ex), "details": []})

    # 04 archive usage (FRA)
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT name, space_limit, space_used, "
            "ROUND(CASE WHEN space_limit > 0 THEN space_used * 100 / space_limit ELSE 0 END, 2) used_pct "
            "FROM v$recovery_file_dest",
        )
        used_pct = float(rows[0][3]) if rows and rows[0][3] is not None else 0.0
        checks.append(
            {
                "id": "04",
                "name": "archive",
                "status": "WARNING" if used_pct > thresholds["archive_pct"] else "OK",
                "message": f"archive/FRA usage {used_pct:.2f}% (threshold {thresholds['archive_pct']:.0f}%)",
                "details": [dict(zip(cols, r)) for r in rows],
            }
        )
    except Exception as ex:
        checks.append({"id": "04", "name": "archive", "status": "ERROR", "message": str(ex), "details": []})

    # 05 invalid objects
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT owner, object_type, object_name "
            "FROM dba_objects WHERE status <> 'VALID'",
        )
        cnt = len(rows)
        checks.append(
            {
                "id": "05",
                "name": "invalid_objects",
                "status": "WARNING" if cnt >= thresholds["invalid_object_count"] else "OK",
                "message": f"invalid object count: {cnt}",
                "details": [dict(zip(cols, r)) for r in rows[:100]],
            }
        )
    except Exception as ex:
        checks.append({"id": "05", "name": "invalid_objects", "status": "ERROR", "message": str(ex), "details": []})

    # 06 alert log ORA errors (best effort)
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT originating_timestamp, message_text "
            "FROM v$diag_alert_ext "
            "WHERE originating_timestamp >= SYSTIMESTAMP - NUMTODSINTERVAL(24, 'HOUR') "
            "AND message_text LIKE 'ORA-%' "
            "ORDER BY originating_timestamp DESC",
        )
        checks.append(
            {
                "id": "06",
                "name": "alertlog",
                "status": "WARNING" if rows else "OK",
                "message": f"ORA errors in last 24h: {len(rows)}",
                "details": [dict(zip(cols, r)) for r in rows[:100]],
            }
        )
    except Exception as ex:
        checks.append({"id": "06", "name": "alertlog", "status": "ERROR", "message": str(ex), "details": []})

    # 07 process limit
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT current_utilization, limit_value "
            "FROM v$resource_limit WHERE resource_name = 'processes'",
        )
        if not rows:
            checks.append(
                {
                    "id": "07",
                    "name": "process_limit",
                    "status": "ERROR",
                    "message": "no row for processes in v$resource_limit",
                    "details": [],
                }
            )
        else:
            cur = float(rows[0][0] or 0)
            lim_raw = str(rows[0][1] or "").strip()
            lu = lim_raw.upper()
            if lu in ("UNLIMITED", "NULL") or lim_raw == "-1" or not lim_raw:
                st = "OK"
                msg = f"processes limit is {lim_raw or 'empty'}; utilization % not evaluated"
            else:
                try:
                    lim = float(lim_raw)
                except ValueError:
                    lim = 0.0
                if lim <= 0:
                    st = "OK"
                    msg = f"processes limit not numeric ({lim_raw!r}); utilization % not evaluated"
                else:
                    pct = round((cur * 100 / lim), 2)
                    st = "WARNING" if pct > thresholds["processes_pct"] else "OK"
                    msg = f"process usage {pct:.2f}% (threshold {thresholds['processes_pct']:.0f}%)"
            checks.append(
                {
                    "id": "07",
                    "name": "process_limit",
                    "status": st,
                    "message": msg,
                    "details": [dict(zip(cols, r)) for r in rows],
                }
            )
    except Exception as ex:
        checks.append({"id": "07", "name": "process_limit", "status": "ERROR", "message": str(ex), "details": []})

    if do_fix:
        if not yes:
            click.confirm(
                "Apply automatic database fixes? This may ALTER DATAFILES (AUTOEXTEND), "
                "KILL BLOCKING SESSIONS (--fix, non-safe mode), change PROCESSES in SPFILE, "
                "or recompile invalid objects. Continue?",
                abort=True,
            )
        # 01 tablespace: enable autoextend for datafiles in affected tablespaces.
        c01 = next((c for c in checks if c["id"] == "01"), None)
        if c01 and c01["status"] == "WARNING" and c01["details"]:
            try:
                tsp_names = sorted({str(d.get("TABLESPACE_NAME") or d.get("tablespace_name") or "") for d in c01["details"]})
                tsp_names = [x for x in tsp_names if x]
                if tsp_names:
                    ph = ",".join(f":{i+1}" for i in range(len(tsp_names)))
                    sql = (
                        "SELECT file_name FROM dba_data_files "
                        f"WHERE tablespace_name IN ({ph})"
                    )
                    _, rows = eng.run_sql(profile, sql, tsp_names)
                    stmts = []
                    for r in rows:
                        fn = str(r[0]).replace("'", "''")
                        stmts.append(f"ALTER DATABASE DATAFILE '{fn}' AUTOEXTEND ON NEXT 256M MAXSIZE UNLIMITED")
                    if stmts:
                        eng.run_sql_script(profile, stmts)
                        fixes.append({"id": "01", "status": "SUCCESS", "message": f"Enabled AUTOEXTEND on {len(stmts)} datafile(s)"})
                    else:
                        fixes.append({"id": "01", "status": "SKIPPED", "message": "No datafiles found for warning tablespaces"})
            except Exception as ex:
                fixes.append({"id": "01", "status": "FAILED", "message": str(ex)})

        # 02 blocking sessions: kill blockers (skip SYS/SYSTEM).
        c02 = next((c for c in checks if c["id"] == "02"), None)
        if c02 and c02["status"] == "WARNING" and c02["details"]:
            if safe_mode:
                fixes.append({"id": "02", "status": "SKIPPED", "message": "Safe mode: skip killing blocking sessions"})
            else:
                try:
                    to_kill: dict[tuple[int, int], None] = {}
                    for d in c02["details"][:50]:
                        sid = d.get("BLOCKING_SESSION") or d.get("blocking_session")
                        if sid is None:
                            continue
                        cols, rows = eng.run_sql(
                            profile,
                            "SELECT sid, serial#, username FROM v$session WHERE sid = :1 AND ROWNUM = 1",
                            [int(sid)],
                        )
                        if not rows:
                            continue
                        item = dict(zip(cols, rows[0]))
                        user = str(item.get("USERNAME") or item.get("username") or "").upper()
                        if user in {"SYS", "SYSTEM"}:
                            continue
                        bsid = int(item.get("SID") or item.get("sid"))
                        ser = int(item.get("SERIAL#") or item.get("serial#"))
                        to_kill[(bsid, ser)] = None
                    stmts = [
                        f"ALTER SYSTEM KILL SESSION '{a},{b}' IMMEDIATE" for a, b in to_kill.keys()
                    ]
                    if stmts:
                        eng.run_sql_script(profile, stmts)
                        fixes.append(
                            {
                                "id": "02",
                                "status": "SUCCESS",
                                "message": f"Killed {len(stmts)} unique blocking session(s)",
                            }
                        )
                    else:
                        fixes.append({"id": "02", "status": "SKIPPED", "message": "No safe blocking sessions to kill"})
                except Exception as ex:
                    fixes.append({"id": "02", "status": "FAILED", "message": str(ex)})

        # 03 undo: enable autoextend for undo datafiles.
        c03 = next((c for c in checks if c["id"] == "03"), None)
        if c03 and c03["status"] == "WARNING":
            try:
                _, rows = eng.run_sql(
                    profile,
                    "SELECT d.file_name "
                    "FROM dba_data_files d "
                    "WHERE d.tablespace_name = (SELECT value FROM v$parameter WHERE name = 'undo_tablespace')",
                )
                stmts = []
                for r in rows:
                    fn = str(r[0]).replace("'", "''")
                    stmts.append(f"ALTER DATABASE DATAFILE '{fn}' AUTOEXTEND ON NEXT 256M MAXSIZE UNLIMITED")
                if stmts:
                    eng.run_sql_script(profile, stmts)
                    fixes.append({"id": "03", "status": "SUCCESS", "message": f"Enabled AUTOEXTEND on {len(stmts)} undo datafile(s)"})
                else:
                    fixes.append({"id": "03", "status": "SKIPPED", "message": "Undo datafiles not found"})
            except Exception as ex:
                fixes.append({"id": "03", "status": "FAILED", "message": str(ex)})

        # 04 archive: cannot safely purge via SQL in generic way.
        c04 = next((c for c in checks if c["id"] == "04"), None)
        if c04 and c04["status"] == "WARNING":
            fixes.append(
                {
                    "id": "04",
                    "status": "SKIPPED",
                    "message": "Archive purge requires RMAN/OS policy; run RMAN DELETE ARCHIVELOG as needed",
                }
            )

        # 05 invalid objects: recompile schemas with invalid objects.
        c05 = next((c for c in checks if c["id"] == "05"), None)
        if c05 and c05["status"] == "WARNING" and c05["details"]:
            try:
                owners = sorted(
                    {
                        str(d.get("OWNER") or d.get("owner") or "").upper()
                        for d in c05["details"]
                        if str(d.get("OWNER") or d.get("owner") or "").strip()
                    }
                )
                owners = [o for o in owners if o not in {"SYS", "SYSTEM"}]
                if owners:
                    recompiled: list[str] = []
                    bad_names: list[str] = []
                    errs: list[str] = []
                    for o in owners:
                        if not _oracle_schema_name_safe(o):
                            bad_names.append(o)
                            continue
                        try:
                            eng.execute_oracle_plsql(
                                profile,
                                "BEGIN UTL_RECOMP.RECOMP_SERIAL(:owner); END;",
                                {"owner": o},
                            )
                            recompiled.append(o)
                        except Exception as ex:
                            errs.append(f"{o}: {ex}")
                    if recompiled:
                        fixes.append(
                            {
                                "id": "05",
                                "status": "SUCCESS",
                                "message": f"Recompiled schemas: {', '.join(recompiled)}",
                            }
                        )
                    if bad_names:
                        fixes.append(
                            {
                                "id": "05",
                                "status": "SKIPPED",
                                "message": f"Skipped unsafe owner names: {', '.join(bad_names)}",
                            }
                        )
                    if errs:
                        fixes.append({"id": "05", "status": "FAILED", "message": "; ".join(errs)})
                    if not recompiled and not bad_names and not errs:
                        fixes.append({"id": "05", "status": "SKIPPED", "message": "No non-system schema to recompile"})
                else:
                    fixes.append({"id": "05", "status": "SKIPPED", "message": "No non-system schema to recompile"})
            except Exception as ex:
                fixes.append({"id": "05", "status": "FAILED", "message": str(ex)})

        # 07 processes: increase processes by 20% in spfile.
        c07 = next((c for c in checks if c["id"] == "07"), None)
        if c07 and c07["status"] == "WARNING" and c07["details"]:
            if safe_mode:
                fixes.append({"id": "07", "status": "SKIPPED", "message": "Safe mode: skip ALTER SYSTEM processes change"})
            else:
                try:
                    d = c07["details"][0]
                    cur = int(float(d.get("CURRENT_UTILIZATION") or d.get("current_utilization") or 0))
                    lim_raw = str(d.get("LIMIT_VALUE") or d.get("limit_value") or "").strip()
                    lu = lim_raw.upper()
                    if lu in ("UNLIMITED", "NULL") or lim_raw == "-1" or not lim_raw:
                        fixes.append(
                            {
                                "id": "07",
                                "status": "SKIPPED",
                                "message": f"Skip processes change (limit is {lim_raw or 'empty'})",
                            }
                        )
                    else:
                        try:
                            lim = float(lim_raw)
                        except ValueError:
                            lim = 0.0
                        if lim <= 0:
                            fixes.append(
                                {
                                    "id": "07",
                                    "status": "SKIPPED",
                                    "message": f"Skip processes change (limit not numeric: {lim_raw!r})",
                                }
                            )
                        else:
                            lim_i = int(lim)
                            target = max(lim_i + 20, int(cur * 1.2))
                            eng.run_sql_script(profile, [f"ALTER SYSTEM SET processes={target} SCOPE=SPFILE"])
                            fixes.append(
                                {
                                    "id": "07",
                                    "status": "SUCCESS",
                                    "message": f"Set processes={target} in spfile (instance restart required)",
                                }
                            )
                except Exception as ex:
                    fixes.append({"id": "07", "status": "FAILED", "message": str(ex)})

    fix_label = "safe" if (do_fix and safe_mode) else ("standard" if do_fix else "off")
    notes: list[str] = []
    if note_both_fix_flags:
        notes.append(
            "Note: both --fix and --fix-safe were given; high-risk steps use safe-mode rules."
        )
    return format_health_report_markdown(
        "# Oracle Health Check Report",
        default_target_line(profile),
        checks,
        fixes=fixes,
        do_fix=do_fix,
        fix_mode_label=fix_label,
        note_lines=notes or None,
    )



def op_awr_oracle(profile: Profile, begin: int | None, end: int | None) -> str:
    if profile.engine not in ("oracle", "oracle-adg"):
        raise click.ClickException("AWR is only supported for Oracle profiles.")
    if (begin is None) ^ (end is None):
        raise click.ClickException("AWR requires both --begin and --end snapshot ids (or neither to list snaps).")
    if begin is None or end is None:
        cols, rows = eng.run_sql(
            profile,
            "SELECT snap_id, instance_number, begin_interval_time, end_interval_time "
            "FROM ("
            "SELECT snap_id, instance_number, begin_interval_time, end_interval_time "
            "FROM dba_hist_snapshot ORDER BY snap_id DESC"
            ") WHERE ROWNUM <= 30",
        )
        return (
            "Provide --begin and --end snapshot IDs (from dba_hist_snapshot).\n\n"
            + render_table(cols, rows)
        )
    cols, rows = eng.run_sql(profile, "SELECT dbid FROM v$database")
    if not rows:
        raise click.ClickException("Could not read DBID.")
    dbid = rows[0][0]
    cols2, rows2 = eng.run_sql(
        profile,
        "SELECT DISTINCT instance_number FROM dba_hist_snapshot WHERE snap_id IN (:1, :2)",
        [begin, end],
    )
    if not rows2:
        raise click.ClickException("Could not resolve instance_number for given snapshots.")
    inst = rows2[0][0]
    sql = (
        "SELECT output FROM TABLE("
        "DBMS_WORKLOAD_REPOSITORY.AWR_REPORT_HTML(:1, :2, :3, :4))"
    )
    cols3, rows3 = eng.run_sql(profile, sql, [dbid, inst, begin, end])
    if not rows3:
        return "(empty AWR output — check Diagnostics Pack licensing and snapshot range)"
    return "\n".join(str(r[0]) for r in rows3 if r)


def op_switchover_oracle(profile: Profile, yes: bool) -> str:
    if not yes:
        click.confirm(
            "This will run a Data Guard switchover SQL on the connected database. Continue?",
            abort=True,
        )
    cols, rows = eng.run_sql(profile, "SELECT database_role FROM v$database")
    role = str(rows[0][0]) if rows else ""
    if "PRIMARY" in role.upper():
        stmt = "ALTER DATABASE COMMIT TO SWITCHOVER TO PHYSICAL STANDBY"
    elif "STANDBY" in role.upper() or "PHYSICAL" in role.upper():
        stmt = "ALTER DATABASE COMMIT TO SWITCHOVER TO PRIMARY"
    else:
        raise click.ClickException(f"Unexpected database_role: {role!r}")
    eng.run_sql_script(profile, [stmt])
    return f"Executed: {stmt}\nCheck v$database / dgmgrl for status."


def op_sessions_oracle(profile: Profile) -> str:
    sql = (
        "SELECT s.sid, s.serial#, s.username, s.status, s.sql_id, s.machine, s.program "
        "FROM gv$session s WHERE s.username IS NOT NULL ORDER BY s.sid"
    )
    cols, rows = eng.run_sql(profile, sql)
    return render_table(cols, rows)


def op_locks_oracle(profile: Profile) -> str:
    sql = (
        "SELECT s.sid, s.serial#, s.username, s.sql_id, l.type, l.lmode, l.request, o.object_name "
        "FROM gv$lock l "
        "LEFT JOIN gv$session s ON (l.inst_id = s.inst_id AND l.sid = s.sid) "
        "LEFT JOIN dba_objects o ON (l.id1 = o.object_id) "
        "WHERE l.type IN ('TM','TX') AND ROWNUM < 500"
    )
    cols, rows = eng.run_sql(profile, sql)
    return render_table(cols, rows)


def op_tablespace_oracle(profile: Profile) -> str:
    try:
        cols, rows = eng.run_sql(
            profile,
            "SELECT * FROM ("
            "SELECT * FROM dba_tablespace_usage_metrics ORDER BY tablespace_name"
            ") WHERE ROWNUM <= 400",
        )
        return render_table(cols, rows)
    except Exception:
        cols, rows = eng.run_sql(
            profile,
            "SELECT * FROM ("
            "SELECT tablespace_name, ROUND(SUM(bytes)/1024/1024,2) mb_total "
            "FROM dba_data_files GROUP BY tablespace_name ORDER BY 1"
            ") WHERE ROWNUM <= 400",
        )
        return render_table(cols, rows)


def op_replication_oracle(profile: Profile) -> str:
    parts = []
    try:
        cols, rows = eng.run_sql(profile, "SELECT * FROM v$dataguard_stats")
        parts.append(render_table(cols, rows))
    except Exception as ex:
        parts.append(f"v$dataguard_stats: {ex}")
    return "\n\n".join(parts) if parts else "No replication info."


def op_kill_oracle(profile: Profile, target: str) -> str:
    m = re.match(r"^\s*(\d+)\s*(?:,\s*(\d+))?\s*$", target)
    if not m:
        raise click.ClickException("Oracle --kill expects SID or SID,SERIAL#")
    sid = m.group(1)
    serial = m.group(2) or None
    if not serial:
        cols, rows = eng.run_sql(
            profile,
            "SELECT serial# FROM (SELECT serial# FROM v$session WHERE sid = :1) WHERE ROWNUM = 1",
            [int(sid)],
        )
        if not rows:
            raise click.ClickException(f"No session for sid={sid}")
        serial = str(rows[0][0])
    stmt = f"ALTER SYSTEM KILL SESSION '{sid},{serial}' IMMEDIATE"
    eng.run_sql_script(profile, [stmt])
    return f"Executed: {stmt}"
