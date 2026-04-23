from __future__ import annotations

import sys

import click

from dbadmin import config_cmds
from dbadmin import operations
from dbadmin import store


@click.group(
    invoke_without_command=True,
    context_settings={"help_option_names": ["-h", "--help"]},
)
@click.option("--db", "db_alias", help="Profile alias (see: dbadmin config list).")
@click.option(
    "--use-db",
    "use_db",
    default=None,
    help="Temporarily use this database for current command (MySQL/Doris).",
)
@click.option("--sql", "sql_query", default=None, help="Run SQL and print a text table.")
@click.option("--os", "os_cmd", default=None, help="Run shell command on configured SSH host.")
@click.option(
    "--os-healthcheck",
    "--os-healcheck",
    "os_healthcheck",
    is_flag=True,
    help="Run OS healthcheck on database servers (CPU/memory/zombies/system logs).",
)
@click.option(
    "--os-node",
    default=None,
    help="Optional SSH node for --os / --os-healthcheck (useful for Doris: host or host:port).",
)
@click.option(
    "--thick",
    is_flag=True,
    help="Oracle: use thick mode (Instant Client). Overrides profile oracle_connection_mode.",
)
@click.option(
    "--os-all",
    is_flag=True,
    help="Run --os command on all Doris FE/BE nodes.",
)
@click.option("--healthcheck", is_flag=True, help="Run engine-specific health queries.")
@click.option("--fix", is_flag=True, help="With --healthcheck (Oracle): apply built-in auto-fixes.")
@click.option(
    "--fix-safe",
    is_flag=True,
    help="With --healthcheck (Oracle): safe auto-fix mode (skip high-risk fixes).",
)
@click.option(
    "--explain",
    "explain_sql",
    default=None,
    help="Show execution plan for SQL text (Doris/MySQL: EXPLAIN; Oracle: EXPLAIN PLAN).",
)
@click.option(
    "--oracle-sql-id",
    "oracle_sql_id",
    default=None,
    help="Oracle: show plan from shared pool for sql_id (DBMS_XPLAN.DISPLAY_CURSOR, child 0).",
)
@click.option(
    "--doris-explain-queryid",
    default=None,
    help='Doris: show query profile for query_id (SHOW QUERY PROFILE "/id").',
)
@click.option(
    "--doris-queries",
    "doris_queries",
    type=click.Choice(["running", "finished"], case_sensitive=False),
    default=None,
    help="Doris: SHOW QUERIES WHERE State is Running or FINISHED.",
)
@click.option(
    "--alertlog",
    is_flag=True,
    help=(
        "Tail recent error logs by configured path "
        "(Oracle alert_log_path, MySQL mysql_log_path, Doris doris_fe_log_path/doris_be_log_path)."
    ),
)
@click.option("--lines", default=2000, show_default=True, type=int, help="Tail lines for --alertlog.")
@click.option("--follow", is_flag=True, help="Stream logs continuously for --alertlog.")
@click.option("--awr", is_flag=True, help="Generate AWR HTML (Oracle; needs --begin/--end snap ids).")
@click.option("--begin", "awr_begin", default=None, type=int, help="AWR begin snapshot id.")
@click.option("--end", "awr_end", default=None, type=int, help="AWR end snapshot id.")
@click.option("--switchover", is_flag=True, help="ADG or Db2 HADR switchover/takeover.")
@click.option(
    "--yes",
    is_flag=True,
    help="Skip interactive confirmation for --switchover and for --healthcheck --fix/--fix-safe.",
)
@click.option("--sessions", is_flag=True, help="List active sessions.")
@click.option("--locks", is_flag=True, help="Lock / wait information.")
@click.option("--slowquery", is_flag=True, help="Slow SQL summary (MySQL/Doris).")
@click.option("--top", default=10, show_default=True, type=int, help="Top N for --slowquery.")
@click.option("--tablespace", is_flag=True, help="Tablespace usage (Oracle/DB2).")
@click.option("--replication", is_flag=True, help="Replication / HA status.")
@click.option("--kill", "kill_target", default=None, help="Kill session (Oracle sid[,serial]; MySQL id).")
@click.pass_context
def cli(
    ctx: click.Context,
    db_alias: str | None,
    use_db: str | None,
    sql_query: str | None,
    os_cmd: str | None,
    os_healthcheck: bool,
    os_node: str | None,
    os_all: bool,
    thick: bool,
    healthcheck: bool,
    fix: bool,
    fix_safe: bool,
    explain_sql: str | None,
    oracle_sql_id: str | None,
    doris_explain_queryid: str | None,
    doris_queries: str | None,
    alertlog: bool,
    lines: int,
    follow: bool,
    awr: bool,
    awr_begin: int | None,
    awr_end: int | None,
    switchover: bool,
    yes: bool,
    sessions: bool,
    locks: bool,
    slowquery: bool,
    top: int,
    tablespace: bool,
    replication: bool,
    kill_target: str | None,
) -> None:
    """dbadmin — encrypted DB profiles and DBA helpers."""
    if ctx.invoked_subcommand is not None:
        return
    if not db_alias:
        click.echo(ctx.get_help())
        sys.exit(0)
    profile = store.get_profile(db_alias)
    if thick:
        profile.force_thick_cli = True
    try:
        out = operations.dispatch(
            profile,
            use_db=use_db,
            sql=sql_query,
            os_cmd=os_cmd,
            os_healthcheck=os_healthcheck,
            os_node=os_node,
            os_all=os_all,
            healthcheck=healthcheck,
            fix=fix,
            fix_safe=fix_safe,
            explain=explain_sql,
            oracle_sql_id=oracle_sql_id,
            doris_explain_queryid=doris_explain_queryid,
            doris_queries=doris_queries,
            alertlog=alertlog,
            lines=lines,
            follow=follow,
            awr=awr,
            begin=awr_begin,
            end=awr_end,
            switchover=switchover,
            yes=yes,
            sessions=sessions,
            locks=locks,
            slowquery=slowquery,
            top=top,
            tablespace=tablespace,
            replication=replication,
            kill=kill_target,
        )
    except click.ClickException:
        raise
    except Exception as ex:
        raise click.ClickException(str(ex)) from ex
    click.echo(out)


@cli.group("config")
def config_group() -> None:
    """Manage encrypted connection profiles."""


@config_group.command("add")
def config_add() -> None:
    """Interactively add a database profile."""
    config_cmds.cmd_add()


@config_group.command("list")
def config_list() -> None:
    """List profile aliases."""
    config_cmds.cmd_list()


@config_group.command("edit")
@click.argument("alias", required=False)
def config_edit(alias: str | None) -> None:
    """Edit a profile JSON in $EDITOR."""
    config_cmds.cmd_edit(alias)


@config_group.command("delete")
@click.argument("alias", required=False)
def config_delete(alias: str | None) -> None:
    """Delete a profile."""
    config_cmds.cmd_delete(alias)


@config_group.command("oracle-client")
@click.option("--path", "path_value", default=None, help="Global Oracle Instant Client directory.")
@click.option("--clear", is_flag=True, help="Clear global Oracle Instant Client directory.")
def config_oracle_client(path_value: str | None, clear: bool) -> None:
    """Set one global Oracle Instant Client path."""
    config_cmds.cmd_oracle_client_set(path_value, clear)


def main() -> None:
    try:
        cli()
    except click.ClickException as e:
        e.show()
        sys.exit(1)


if __name__ == "__main__":
    main()
