"""DB operations facade: routes to engine-specific modules."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import re
import shlex
import subprocess
from typing import Any

import click

from dbadmin.engines import factory as eng
from dbadmin.models import Profile
from dbadmin import ssh_util

from dbadmin.operations.common import render_table

# Re-export for tests / Oracle helpers
from dbadmin.operations.oracle_operations import (
    _oracle_health_check_report,
    _oracle_schema_name_safe,
    _validate_oracle_explain_sql,
    _validate_oracle_sql_id,
)

_ERR_PAT = re.compile(r"(error|exception|fatal|panic|ora-|failed|critical)", re.IGNORECASE)


def _tail_errors_local(path: str, n: int) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        raise click.ClickException(f"Log file not found: {p}")
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    tail = lines[-n:] if n > 0 else lines
    filt = [ln for ln in tail if _ERR_PAT.search(ln)]
    return "\n".join(filt) if filt else "(no error lines found in recent log tail)"


def _tail_errors_ssh(profile: Profile, path: str, n: int, *, node: str | None = None) -> str:
    qpath = shlex.quote(path)
    # Keep to POSIX shell features commonly available on Linux hosts.
    cmd = (
        f"tail -n {max(1, int(n))} {qpath} 2>/dev/null | "
        "awk 'BEGIN{IGNORECASE=1} /error|exception|fatal|panic|ora-|failed|critical/'"
    )
    out = ssh_util.run_ssh(profile, cmd, node=node).strip()
    return out or "(no error lines found in recent log tail)"


def _resolve_latest_doris_be_log_ssh(profile: Profile, configured_path: str, *, node: str | None = None) -> str:
    """Resolve latest rotated be.INFO.log.* path on remote Doris BE node."""
    qpath = shlex.quote(configured_path)
    cmd = (
        f"P={qpath}; "
        "if [ -d \"$P\" ]; then D=\"$P\"; else D=$(dirname \"$P\"); fi; "
        "L=$(ls -1t \"$D\"/be.INFO.log.* 2>/dev/null | head -1); "
        "if [ -n \"$L\" ]; then echo \"$L\"; else echo \"$P\"; fi"
    )
    out = ssh_util.run_ssh(profile, cmd, node=node).strip()
    return out or configured_path


def op_sql(profile: Profile, sql: str) -> str:
    cols, rows = eng.run_sql(profile, sql)
    return render_table(cols, rows)


def op_oracle_plan_sqlid(profile: Profile, sql_id: str) -> str:
    e = profile.engine
    if e not in ("oracle", "oracle-adg"):
        raise click.ClickException("--oracle-sql-id is only valid for Oracle profiles.")
    from dbadmin.operations.oracle_operations import op_explain_oracle_sqlid

    return op_explain_oracle_sqlid(profile, sql_id)


def op_doris_plan_queryid(profile: Profile, query_id: str) -> str:
    if profile.engine != "doris":
        raise click.ClickException("--doris-explain-queryid is only valid for Doris profiles.")
    from dbadmin.operations.doris_operations import op_explain_doris_queryid

    return op_explain_doris_queryid(profile, query_id)


def op_doris_queries_list(profile: Profile, state: str) -> str:
    if profile.engine != "doris":
        raise click.ClickException("--doris-queries is only valid for Doris profiles.")
    from dbadmin.operations.doris_operations import op_doris_queries

    s = state.lower()
    if s == "running":
        return op_doris_queries(profile, "running")
    if s == "finished":
        return op_doris_queries(profile, "finished")
    raise click.ClickException("--doris-queries must be 'running' or 'finished'.")


def op_explain(profile: Profile, sql: str) -> str:
    e = profile.engine
    if e in ("mysql", "mysql-cluster"):
        from dbadmin.operations.mysql_operations import op_explain_mysql

        return op_explain_mysql(profile, sql)
    if e == "doris":
        from dbadmin.operations.doris_operations import op_explain_doris

        return op_explain_doris(profile, sql)
    if e in ("oracle", "oracle-adg"):
        from dbadmin.operations.oracle_operations import op_explain_oracle

        return op_explain_oracle(profile, sql)
    if e in ("db2", "db2-hadr"):
        from dbadmin.operations.db2_operations import op_explain_db2

        return op_explain_db2(profile, sql)
    raise click.ClickException(f"Explain not implemented for engine {e}")


def op_healthcheck(profile: Profile, fix: bool = False, fix_safe: bool = False, yes: bool = False) -> str:
    do_fix = fix or fix_safe
    e = profile.engine
    if e in ("oracle", "oracle-adg"):
        return _oracle_health_check_report(
            profile,
            do_fix=do_fix,
            safe_mode=fix_safe,
            yes=yes,
            note_both_fix_flags=bool(fix and fix_safe),
        )
    if do_fix:
        raise click.ClickException("--fix/--fix-safe is currently supported only for Oracle --healthcheck.")
    if e in ("mysql", "mysql-cluster"):
        from dbadmin.operations.mysql_operations import mysql_health_check_report

        return mysql_health_check_report(profile)
    if e == "doris":
        from dbadmin.operations.doris_operations import doris_health_check_report

        return doris_health_check_report(profile)
    if e in ("db2", "db2-hadr"):
        from dbadmin.operations.db2_operations import db2_health_check_report

        return db2_health_check_report(profile)
    raise click.ClickException(f"Healthcheck not implemented for engine {e}")


def _follow_local(path: str, n: int) -> None:
    qpath = shlex.quote(path)
    cmd = (
        f"tail -n {max(1, int(n))} -F {qpath} 2>/dev/null | "
        "awk 'BEGIN{IGNORECASE=1} /error|exception|fatal|panic|ora-|failed|critical/'"
    )
    try:
        subprocess.run(cmd, shell=True, check=False)
    except KeyboardInterrupt:
        pass


def _follow_ssh(profile: Profile, path: str, n: int, *, node: str | None = None) -> None:
    qpath = shlex.quote(path)
    cmd = (
        f"tail -n {max(1, int(n))} -F {qpath} 2>/dev/null | "
        "awk 'BEGIN{IGNORECASE=1} /error|exception|fatal|panic|ora-|failed|critical/'"
    )
    try:
        ssh_util.stream_ssh(profile, cmd, node=node, timeout=24 * 3600)
    except KeyboardInterrupt:
        pass


def op_alertlog(profile: Profile, lines: int, *, follow: bool = False, os_node: str | None = None) -> str:
    n = max(1, int(lines or 2000))
    e = profile.engine

    if e in ("oracle", "oracle-adg"):
        path = profile.alert_log_path
        if not path:
            raise click.ClickException("Oracle alert_log_path is not set in config.")
        if follow:
            if profile.ssh_host and profile.ssh_user:
                _follow_ssh(profile, path, n)
            else:
                _follow_local(path, n)
            return "(stream ended)"
        if profile.ssh_host and profile.ssh_user:
            return _tail_errors_ssh(profile, path, n)
        return _tail_errors_local(path, n)

    if e in ("mysql", "mysql-cluster"):
        path = profile.mysql_log_path or profile.alert_log_path
        if not path:
            raise click.ClickException("MySQL mysql_log_path is not set in config.")
        if follow:
            if profile.ssh_host and profile.ssh_user:
                _follow_ssh(profile, path, n)
            else:
                _follow_local(path, n)
            return "(stream ended)"
        if profile.ssh_host and profile.ssh_user:
            return _tail_errors_ssh(profile, path, n)
        return _tail_errors_local(path, n)

    if e == "doris":
        fe_nodes = profile.fe_nodes if isinstance(profile.fe_nodes, list) else []
        be_nodes = profile.be_nodes if isinstance(profile.be_nodes, list) else []
        if not fe_nodes and not be_nodes:
            raise click.ClickException("No Doris nodes found in fe_nodes/be_nodes.")

        def _node_key(nd: dict[str, Any]) -> str:
            h = str(nd.get("host") or nd.get("ip") or "").strip()
            p = int(nd.get("port", profile.port))
            return f"{h}:{p}"

        typed: list[tuple[str, str, str]] = []  # (node_key, role, log_path)
        for nd in fe_nodes:
            if not isinstance(nd, dict):
                continue
            lk = _node_key(nd)
            lp = str(nd.get("fe_log_path") or profile.doris_fe_log_path or "").strip()
            if lp:
                typed.append((lk, "fe", lp))
        for nd in be_nodes:
            if not isinstance(nd, dict):
                continue
            lk = _node_key(nd)
            lp = str(nd.get("be_log_path") or profile.doris_be_log_path or "").strip()
            if lp:
                typed.append((lk, "be", lp))
        if not typed:
            raise click.ClickException(
                "Doris log paths are not set. Configure per-node fe_log_path/be_log_path "
                "or cluster doris_fe_log_path/doris_be_log_path."
            )
        if os_node:
            typed = [x for x in typed if x[0] == os_node or x[0].split(":", 1)[0] == str(os_node).split(":", 1)[0]]
            if not typed:
                raise click.ClickException(f"Doris node {os_node!r} has no matching log config.")
        if follow:
            # Follow one stream at a time: first match.
            node_key, role, path = typed[0]
            use_path = path
            if role == "be":
                use_path = _resolve_latest_doris_be_log_ssh(profile, path, node=node_key)
            _follow_ssh(profile, use_path, n, node=node_key)
            return "(stream ended)"
        parts: list[str] = []
        for node_key, role, path in typed:
            try:
                use_path = path
                if role == "be":
                    use_path = _resolve_latest_doris_be_log_ssh(profile, path, node=node_key)
                out = _tail_errors_ssh(profile, use_path, n, node=node_key)
                parts.append(f"## {node_key} {role}.log ({use_path})\n{out}")
            except Exception as ex:
                parts.append(f"## {node_key} {role}.log ({path})\nERROR: {ex}")
        return "\n\n".join(parts)

    if e in ("db2", "db2-hadr"):
        path = profile.alert_log_path
        if not path:
            raise click.ClickException("DB2 alert_log_path is not set in config.")
        if follow:
            if profile.ssh_host and profile.ssh_user:
                _follow_ssh(profile, path, n)
            else:
                _follow_local(path, n)
            return "(stream ended)"
        if profile.ssh_host and profile.ssh_user:
            return _tail_errors_ssh(profile, path, n)
        return _tail_errors_local(path, n)

    raise click.ClickException(f"--alertlog not implemented for engine {e}")


def op_awr(profile: Profile, begin: int | None, end: int | None) -> str:
    from dbadmin.operations.oracle_operations import op_awr_oracle

    return op_awr_oracle(profile, begin, end)


def op_switchover(profile: Profile, yes: bool) -> str:
    e = profile.engine
    if e in ("oracle", "oracle-adg"):
        from dbadmin.operations.oracle_operations import op_switchover_oracle

        return op_switchover_oracle(profile, yes)
    if e == "db2-hadr":
        from dbadmin.operations.db2_operations import op_switchover_db2_hadr

        return op_switchover_db2_hadr(profile, yes)
    raise click.ClickException(f"--switchover not supported for engine {e}")


def op_sessions(profile: Profile) -> str:
    e = profile.engine
    if e in ("oracle", "oracle-adg"):
        from dbadmin.operations.oracle_operations import op_sessions_oracle

        return op_sessions_oracle(profile)
    if e in ("mysql", "mysql-cluster"):
        from dbadmin.operations.mysql_operations import op_sessions_mysql

        return op_sessions_mysql(profile)
    if e == "doris":
        from dbadmin.operations.doris_operations import op_sessions_doris

        return op_sessions_doris(profile)
    if e in ("db2", "db2-hadr"):
        from dbadmin.operations.db2_operations import op_sessions_db2

        return op_sessions_db2(profile)
    raise click.ClickException(f"--sessions not implemented for engine {e}")


def op_locks(profile: Profile) -> str:
    e = profile.engine
    if e in ("oracle", "oracle-adg"):
        from dbadmin.operations.oracle_operations import op_locks_oracle

        return op_locks_oracle(profile)
    if e in ("mysql", "mysql-cluster"):
        from dbadmin.operations.mysql_operations import op_locks_mysql

        return op_locks_mysql(profile)
    if e == "doris":
        from dbadmin.operations.doris_operations import op_locks_doris

        return op_locks_doris(profile)
    if e in ("db2", "db2-hadr"):
        from dbadmin.operations.db2_operations import op_locks_db2

        return op_locks_db2(profile)
    raise click.ClickException(f"--locks not implemented for engine {e}")


def op_slowquery(profile: Profile, top: int) -> str:
    e = profile.engine
    if e in ("mysql", "mysql-cluster"):
        from dbadmin.operations.mysql_operations import op_slowquery_mysql

        return op_slowquery_mysql(profile, top)
    if e == "doris":
        from dbadmin.operations.doris_operations import op_slowquery_doris

        return op_slowquery_doris(profile, top)
    raise click.ClickException("--slowquery is only meaningful for mysql/mysql-cluster/doris")


def op_tablespace(profile: Profile) -> str:
    e = profile.engine
    if e in ("oracle", "oracle-adg"):
        from dbadmin.operations.oracle_operations import op_tablespace_oracle

        return op_tablespace_oracle(profile)
    if e in ("db2", "db2-hadr"):
        from dbadmin.operations.db2_operations import op_tablespace_db2

        return op_tablespace_db2(profile)
    raise click.ClickException("--tablespace is for Oracle/DB2 profiles")


def op_replication(profile: Profile) -> str:
    e = profile.engine
    if e in ("oracle", "oracle-adg"):
        from dbadmin.operations.oracle_operations import op_replication_oracle

        return op_replication_oracle(profile)
    if e in ("mysql", "mysql-cluster"):
        from dbadmin.operations.mysql_operations import op_replication_mysql

        return op_replication_mysql(profile)
    if e == "doris":
        from dbadmin.operations.doris_operations import op_replication_doris

        return op_replication_doris(profile)
    if e in ("db2", "db2-hadr"):
        from dbadmin.operations.db2_operations import op_replication_db2

        return op_replication_db2(profile)
    raise click.ClickException(f"--replication not implemented for engine {e}")


def op_kill(profile: Profile, target: str) -> str:
    e = profile.engine
    if e in ("oracle", "oracle-adg"):
        from dbadmin.operations.oracle_operations import op_kill_oracle

        return op_kill_oracle(profile, target)
    if e in ("mysql", "mysql-cluster"):
        from dbadmin.operations.mysql_operations import op_kill_mysql

        return op_kill_mysql(profile, target)
    if e == "doris":
        from dbadmin.operations.doris_operations import op_kill_doris

        return op_kill_doris(profile, target)
    if e in ("db2", "db2-hadr"):
        from dbadmin.operations.db2_operations import op_kill_db2

        return op_kill_db2(profile, target)
    raise click.ClickException(f"--kill not implemented for engine {e}")


def op_os(profile: Profile, cmd: str, os_node: str | None = None) -> str:
    return ssh_util.run_ssh(profile, cmd, node=os_node)


def op_os_all(profile: Profile, cmd: str) -> str:
    if profile.engine != "doris":
        raise click.ClickException("--os-all currently supports Doris profiles only.")
    nodes = ssh_util.list_doris_nodes(profile)
    if not nodes:
        raise click.ClickException("No Doris nodes found in fe_nodes/be_nodes.")

    parts: list[str] = []
    for node in nodes:
        try:
            out = ssh_util.run_ssh(profile, cmd, node=node)
            parts.append(f"## {node}\n{out.strip() or '(empty output)'}")
        except Exception as ex:
            parts.append(f"## {node}\nERROR: {ex}")
    return "\n\n".join(parts)


def op_os_healthcheck(profile: Profile, *, os_node: str | None = None) -> str:
    from dbadmin.operations.os_operations import os_healthcheck

    return os_healthcheck(profile, os_node=os_node)


def dispatch(
    profile: Profile,
    *,
    use_db: str | None,
    sql: str | None,
    os_cmd: str | None,
    os_healthcheck: bool,
    os_node: str | None,
    os_all: bool,
    healthcheck: bool,
    fix: bool,
    fix_safe: bool,
    explain: str | None,
    oracle_sql_id: str | None,
    doris_explain_queryid: str | None,
    doris_queries: str | None,
    alertlog: bool,
    lines: int,
    follow: bool,
    awr: bool,
    begin: int | None,
    end: int | None,
    switchover: bool,
    yes: bool,
    sessions: bool,
    locks: bool,
    slowquery: bool,
    top: int,
    tablespace: bool,
    replication: bool,
    kill: str | None,
) -> str:
    if use_db is not None:
        db_name = use_db.strip()
        if not db_name:
            raise click.ClickException("--use-db cannot be empty.")
        if profile.engine not in ("mysql", "mysql-cluster", "doris"):
            raise click.ClickException("--use-db is supported only for MySQL/Doris profiles.")
        profile = replace(profile, database=db_name)

    effective_os_node = os_node or getattr(profile, "selected_os_node", None)
    if os_all and os_cmd is None and not os_healthcheck:
        raise click.ClickException('--os-all must be used with --os "<command>" or --os-healthcheck.')
    if os_all and effective_os_node:
        raise click.ClickException("Use either --os-node or --os-all, not both.")
    if (fix or fix_safe) and not healthcheck:
        raise click.ClickException("--fix/--fix-safe can only be used with --healthcheck.")
    if follow and not alertlog:
        raise click.ClickException("--follow can only be used with --alertlog.")

    flags = [
        sql is not None,
        os_cmd is not None,
        os_healthcheck,
        healthcheck,
        explain is not None,
        oracle_sql_id is not None,
        doris_explain_queryid is not None,
        doris_queries is not None,
        alertlog,
        awr,
        switchover,
        sessions,
        locks,
        slowquery,
        tablespace,
        replication,
        kill is not None,
    ]
    if sum(1 for x in flags if x) != 1:
        raise click.ClickException(
            "Specify exactly one action: --sql, --os, --healthcheck, --explain, --oracle-sql-id, "
            "--doris-explain-queryid, --doris-queries, "
            "--os-healthcheck, --alertlog, --awr, --switchover, --sessions, --locks, --slowquery, "
            "--tablespace, --replication, or --kill."
        )

    if sql is not None:
        return op_sql(profile, sql)
    if os_cmd is not None:
        if os_all:
            return op_os_all(profile, os_cmd)
        return op_os(profile, os_cmd, os_node=effective_os_node)
    if os_healthcheck:
        return op_os_healthcheck(profile, os_node=effective_os_node)
    if healthcheck:
        return op_healthcheck(profile, fix=fix, fix_safe=fix_safe, yes=yes)
    if oracle_sql_id is not None:
        return op_oracle_plan_sqlid(profile, oracle_sql_id)
    if doris_explain_queryid is not None:
        return op_doris_plan_queryid(profile, doris_explain_queryid)
    if doris_queries is not None:
        return op_doris_queries_list(profile, doris_queries)
    if explain is not None:
        return op_explain(profile, explain)
    if alertlog:
        return op_alertlog(profile, lines, follow=follow, os_node=effective_os_node)
    if awr:
        return op_awr(profile, begin, end)
    if switchover:
        return op_switchover(profile, yes)
    if sessions:
        return op_sessions(profile)
    if locks:
        return op_locks(profile)
    if slowquery:
        return op_slowquery(profile, top)
    if tablespace:
        return op_tablespace(profile)
    if replication:
        return op_replication(profile)
    if kill is not None:
        return op_kill(profile, kill)
    raise click.ClickException("No action specified.")


__all__ = [
    "dispatch",
    "op_sql",
    "op_explain",
    "op_healthcheck",
    "_validate_oracle_explain_sql",
    "_validate_oracle_sql_id",
    "_oracle_schema_name_safe",
]
