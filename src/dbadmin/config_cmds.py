from __future__ import annotations

import json
import os
import subprocess
import sys
from typing import Any

import click

from dbadmin.models import Profile, canonicalize_stored_doc
from dbadmin import store


def _default_port(db_type: str) -> int:
    return {
        "oracle": 1521,
        "mysql": 3306,
        "db2": 50000,
        "doris": 9030,
    }.get(db_type.lower(), 3306)


def _parse_host_list(s: str) -> list[str]:
    t = s.replace("\uff0c", ",").replace("；", ";").replace(";", ",")
    return [x.strip() for x in t.split(",") if x.strip()]


def _parse_fe_nodes(s: str) -> list[str]:
    """Comma-separated host or host:port entries."""
    t = s.replace("\uff0c", ",").replace("；", ";").replace(";", ",")
    return [x.strip() for x in t.split(",") if x.strip()]


def _require_nodes(label: str, values: list[str]) -> list[str]:
    if not values:
        raise click.ClickException(f"{label} is required for Doris cluster.")
    return values


def _split_host_port(node: str, default_port: int) -> tuple[str, int]:
    """Split host and port; only treat last `:digits` as port (IPv4-safe)."""
    s = node.strip()
    if not s:
        raise click.ClickException("Node entry cannot be empty.")
    if ":" in s:
        host_part, port_part = s.rsplit(":", 1)
        port_part = port_part.strip()
        if port_part.isdigit():
            p = int(port_part)
            if 0 < p < 65536:
                return host_part.strip(), p
    return s, default_port


def _read_line_with_default(hint: str, default: str) -> str:
    """Read one full line from stdin (avoids rare terminal/Click quirks on long IPv4 lists)."""
    suffix = f" [{default}]" if default else ""
    click.echo(f"{hint}{suffix}: ", nl=False)
    line = sys.stdin.readline()
    if not line:
        return default
    line = line.rstrip("\r\n").strip()
    return line if line else default


def _prompt_secret_with_keep(
    label: str,
    existing: str | None,
    *,
    confirmation_prompt: bool = False,
) -> str:
    """Prompt secret with an explicit keep-current flow for interactive edit."""
    old = existing or ""
    if old:
        need_change = click.confirm(f"{label} (need change y/n)?", default=False)
        if not need_change:
            return old
    return click.prompt(
        label,
        hide_input=True,
        confirmation_prompt=confirmation_prompt,
        show_default=False,
    )


def _node_map(nodes: list[Any] | None, default_port: int) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for n in nodes or []:
        if isinstance(n, dict):
            host = str(n.get("host") or n.get("ip") or "").strip()
            if not host:
                continue
            port = int(n.get("port", default_port))
            out[f"{host}:{port}"] = dict(n)
        else:
            host, port = _split_host_port(str(n), default_port)
            out[f"{host}:{port}"] = {"host": host, "port": port}
    return out


def _prompt_doris_nodes_with_os(
    role: str,
    nodes_input: list[str],
    existing_nodes: list[Any] | None,
    default_port: int,
) -> list[dict[str, Any]]:
    existing = _node_map(existing_nodes, default_port)
    out: list[dict[str, Any]] = []
    for idx, raw in enumerate(nodes_input, start=1):
        host, port = _split_host_port(raw, default_port)
        key = f"{host}:{port}"
        ex = existing.get(key, {})
        click.echo(f"{role} node #{idx}: {host}:{port}")
        os_user = click.prompt(
            f"  {role} os_user",
            default=str(ex.get("os_user", "")),
            show_default=bool(ex.get("os_user")),
        ).strip()
        if not os_user:
            raise click.ClickException(f"{role} node {host}:{port} requires os_user.")
        auth_default = "key" if ex.get("ssh_key_path") else "password"
        auth = click.prompt(
            f"  {role} ssh auth",
            type=click.Choice(["password", "key"]),
            default=auth_default,
        )
        node: dict[str, Any] = {
            "host": host,
            "port": port,
            "os_user": os_user,
        }
        log_key = "fe_log_path" if role.upper() == "FE" else "be_log_path"
        role_log = click.prompt(
            f"  {role} {log_key} (optional)",
            default=str(ex.get(log_key) or ""),
            show_default=bool(ex.get(log_key)),
        ).strip()
        if role_log:
            node[log_key] = role_log
        node["ssh_port"] = click.prompt(
            f"  {role} ssh_port",
            default=int(ex.get("ssh_port", 22)),
            type=int,
        )
        if auth == "key":
            key_path = click.prompt(
                f"  {role} ssh_key_path",
                default=str(ex.get("ssh_key_path", "")),
                show_default=bool(ex.get("ssh_key_path")),
            ).strip()
            if not key_path:
                raise click.ClickException(f"{role} node {host}:{port} requires ssh_key_path for key auth.")
            node["ssh_key_path"] = key_path
        else:
            node["os_password"] = _prompt_secret_with_keep(
                f"  {role} os_password",
                str(ex.get("os_password", "")),
                confirmation_prompt=True,
            )
        out.append(node)
    return out


def _ssh_hint(doc: dict[str, Any], db_type: str) -> str:
    if doc.get("hosts"):
        return str(doc["hosts"][0])
    if db_type == "doris" and doc.get("fe_nodes"):
        fe0 = str(doc["fe_nodes"][0])
        return fe0.split(":", 1)[0].strip() if fe0 else ""
    return ""


def _prompt_database_doc(
    existing_alias: str | None = None,
    existing_doc: dict[str, Any] | None = None,
    *,
    lock_alias: bool = False,
) -> tuple[str, dict[str, Any]]:
    if lock_alias and existing_alias:
        alias = existing_alias
        click.echo(f"Editing alias: {alias}")
    else:
        alias = click.prompt(
            "Alias (key under databases)",
            default=existing_alias or "",
            show_default=bool(existing_alias),
        ).strip()
    if not alias:
        raise click.ClickException("Alias is required.")

    ex = existing_doc or {}
    default_type = str(ex.get("type", "mysql"))
    db_type = click.prompt(
        "type",
        type=click.Choice(["oracle", "mysql", "db2", "doris"]),
        default=default_type,
        show_default=True,
    )

    if db_type == "doris":
        fe_default = "127.0.0.1:9030"
        if isinstance(ex.get("fe_nodes"), list) and ex["fe_nodes"]:
            fe_default = ",".join(
                (
                    f"{n.get('host') or n.get('ip')}:{n.get('port', _default_port('doris'))}"
                    if isinstance(n, dict)
                    else str(n)
                )
                for n in ex["fe_nodes"]
            )
        fe_in = _read_line_with_default(
            "fe_nodes (comma-separated host or host:port, one or more)",
            fe_default,
        )
        fe_nodes = _require_nodes("fe_nodes", _parse_fe_nodes(fe_in))
        doc: dict[str, Any] = {
            "type": "doris",
            "port": click.prompt(
                "port (query port)",
                default=int(ex.get("port", _default_port("doris"))),
                type=int,
            ),
        }
        doc["fe_nodes"] = _prompt_doris_nodes_with_os(
            "FE",
            fe_nodes,
            ex.get("fe_nodes") if isinstance(ex.get("fe_nodes"), list) else None,
            default_port=int(doc["port"]),
        )
        be_existing = ""
        if isinstance(ex.get("be_nodes"), list) and ex["be_nodes"]:
            be_existing = ",".join(
                (
                    f"{n.get('host') or n.get('ip')}:{n.get('port', _default_port('doris'))}"
                    if isinstance(n, dict)
                    else str(n)
                )
                for n in ex["be_nodes"]
            )
        be_in = _read_line_with_default(
            "be_nodes (comma-separated, one or more)",
            be_existing,
        )
        be_nodes = _require_nodes("be_nodes", _parse_fe_nodes(be_in))
        doc["be_nodes"] = _prompt_doris_nodes_with_os(
            "BE",
            be_nodes,
            ex.get("be_nodes") if isinstance(ex.get("be_nodes"), list) else None,
            default_port=int(doc["port"]),
        )
    else:
        hosts_default = "127.0.0.1"
        if isinstance(ex.get("hosts"), list) and ex["hosts"]:
            hosts_default = ",".join(str(x) for x in ex["hosts"])
        hosts_in = click.prompt(
            "hosts (comma-separated)",
            default=hosts_default,
            show_default=True,
        )
        hosts = _parse_host_list(hosts_in)
        if not hosts:
            raise click.ClickException("At least one host is required.")
        doc = {
            "type": db_type,
            "hosts": hosts,
            "port": click.prompt(
                "port",
                default=int(ex.get("port", _default_port(db_type))),
                type=int,
            ),
        }

    doc["db_user"] = click.prompt(
        "db_user",
        default=str(ex.get("db_user", "")),
        show_default=bool(ex.get("db_user")),
    )
    doc["db_password"] = _prompt_secret_with_keep(
        "db_password",
        str(ex.get("db_password", "")),
        confirmation_prompt=True,
    )

    if db_type == "oracle":
        mode_default = "sid" if ex.get("sid") and not ex.get("service") else "service_name"
        mode = click.prompt(
            "Oracle connect",
            type=click.Choice(["service_name", "sid"]),
            default=mode_default,
        )
        if mode == "service_name":
            doc["service"] = click.prompt(
                "service (SERVICE_NAME)",
                default=str(ex.get("service", "")),
                show_default=bool(ex.get("service")),
            )
        else:
            doc["sid"] = click.prompt(
                "sid",
                default=str(ex.get("sid", "")),
                show_default=bool(ex.get("sid")),
            )
        al = click.prompt(
            "alert_log_path (optional)",
            default=str(ex.get("alert_log_path", "")),
            show_default=bool(ex.get("alert_log_path")),
        )
        if al.strip():
            doc["alert_log_path"] = al.strip()
        oh = click.prompt(
            "oracle_home (optional)",
            default=str(ex.get("oracle_home", "")),
            show_default=bool(ex.get("oracle_home")),
        )
        if oh.strip():
            doc["oracle_home"] = oh.strip()
        ocm = click.prompt(
            "oracle_connection_mode (auto: thin for 12c+, thick below 12c or if thin connect fails)",
            type=click.Choice(["auto", "thin", "thick"]),
            default=str(ex.get("oracle_connection_mode") or ex.get("oracle_mode") or "auto"),
            show_default=True,
        )
        doc["oracle_connection_mode"] = ocm

    if db_type == "db2":
        db2_default = str(ex.get("db2_database") or ex.get("database") or "")
        doc["db2_database"] = click.prompt(
            "db2 database name",
            default=db2_default,
            show_default=bool(db2_default),
        )
        doc["database"] = doc["db2_database"]
        al = click.prompt(
            "alert_log_path (optional, for --alertlog)",
            default=str(ex.get("alert_log_path", "")),
            show_default=bool(ex.get("alert_log_path")),
        )
        if al.strip():
            doc["alert_log_path"] = al.strip()

    if db_type == "mysql":
        sch = click.prompt(
            "database (schema, optional)",
            default=str(ex.get("database", "")),
            show_default=bool(ex.get("database")),
        )
        if sch.strip():
            doc["database"] = sch.strip()
        ml = click.prompt(
            "mysql_log_path (optional, e.g. /var/log/mysqld.log)",
            default=str(ex.get("mysql_log_path") or ex.get("mysqld_log_path") or ""),
            show_default=bool(ex.get("mysql_log_path") or ex.get("mysqld_log_path")),
        )
        if ml.strip():
            doc["mysql_log_path"] = ml.strip()

    if db_type == "doris":
        fe_log = click.prompt(
            "doris_fe_log_path (optional, e.g. /fe/log/fe.log)",
            default=str(ex.get("doris_fe_log_path") or ex.get("fe_log_path") or ""),
            show_default=bool(ex.get("doris_fe_log_path") or ex.get("fe_log_path")),
        )
        if fe_log.strip():
            doc["doris_fe_log_path"] = fe_log.strip()
        be_log = click.prompt(
            "doris_be_log_path (optional, e.g. /be/log/be.log)",
            default=str(ex.get("doris_be_log_path") or ex.get("be_log_path") or ""),
            show_default=bool(ex.get("doris_be_log_path") or ex.get("be_log_path")),
        )
        if be_log.strip():
            doc["doris_be_log_path"] = be_log.strip()

    if db_type != "doris":
        hp = click.prompt(
            "ha-peer (peer alias, optional)",
            default=str(ex.get("ha-peer") or ex.get("ha_peer") or ""),
            show_default=bool(ex.get("ha-peer") or ex.get("ha_peer")),
        )
        if hp.strip():
            doc["ha-peer"] = hp.strip()

    use_ssh_default = bool(ex.get("os_user") or ex.get("ssh_user") or ex.get("ssh_host"))
    use_ssh = False if db_type == "doris" else click.confirm("Configure OS access (os_user / ssh)?", default=use_ssh_default)
    if use_ssh:
        hint = str(ex.get("ssh_host") or _ssh_hint(doc, db_type))
        sh = click.prompt(
            "ssh_host (empty = first DB / FE host)",
            default=hint,
            show_default=bool(hint),
        ).strip()
        xh = sh or hint
        if not xh:
            raise click.ClickException("ssh_host is required (or provide DB hosts / fe_nodes).")
        doc["ssh_host"] = xh
        doc["ssh_port"] = click.prompt("ssh_port", default=int(ex.get("ssh_port", 22)), type=int)
        doc["os_user"] = click.prompt(
            "os_user",
            default=str(ex.get("os_user") or ex.get("ssh_user") or ""),
            show_default=bool(ex.get("os_user") or ex.get("ssh_user")),
        )
        auth_default = "key" if ex.get("ssh_key_path") else "password"
        auth = click.prompt("SSH auth", type=click.Choice(["password", "key"]), default=auth_default)
        if auth == "key":
            doc["ssh_key_path"] = click.prompt(
                "ssh_key_path",
                default=str(ex.get("ssh_key_path", "")),
                show_default=bool(ex.get("ssh_key_path")),
            )
        else:
            doc["os_password"] = _prompt_secret_with_keep(
                "os_password",
                str(ex.get("os_password", "")),
                confirmation_prompt=False,
            )

    return alias, doc


def cmd_add() -> None:
    alias, doc = _prompt_database_doc()
    store.upsert_profile_from_doc(alias, doc)
    click.echo(f"Saved databases[{alias!r}].")


def cmd_list() -> None:
    cfg = store.load_config()
    profiles = store.load_profiles()
    global_ic = store.get_oracle_instant_client_dir()
    click.echo(f"oracle.instant_client_dir: {global_ic or '(not set)'}")
    if not profiles:
        click.echo("No databases. Run: dbadmin config add")
        return
    width = max(len(a) for a in profiles)
    click.echo(f"{'ALIAS'.ljust(width)}  TYPE     HOSTS / HA")
    for name in sorted(profiles.keys()):
        p = profiles[name]
        if p.json_type != "doris":
            hp = p.ha_peer or "-"
            h0 = (p.hosts[0] if p.hosts else p.host) + f":{p.port}"
            jt = p.json_type
            ha_mark = "*" if p.ha_peer else " "
            click.echo(f"{name.ljust(width)}  {(jt + ha_mark).ljust(8)}  {h0}  ha-peer={hp}")
            continue
        click.echo(f"{name.ljust(width)}  {'doris'.ljust(8)}  cluster")
        doc = (cfg.get("databases") or {}).get(name) or {}
        refs = store._doris_node_aliases_for_cluster(name, doc) if isinstance(doc, dict) else []
        fe_refs = [r for r in refs if r["role"] == "fe"]
        be_refs = [r for r in refs if r["role"] == "be"]
        click.echo("  ├─ FE")
        for i, r in enumerate(fe_refs):
            branch = "  │  └─" if i == len(fe_refs) - 1 else "  │  ├─"
            aliases = ", ".join(r.get("aliases") or [r["alias"]])
            click.echo(f"{branch} {r['alias']}  ({r['host']}:{r['port']})")
            click.echo(f"  │     aliases: {aliases}")
        click.echo("  └─ BE")
        for i, r in enumerate(be_refs):
            branch = "     └─" if i == len(be_refs) - 1 else "     ├─"
            aliases = ", ".join(r.get("aliases") or [r["alias"]])
            click.echo(f"{branch} {r['alias']}  ({r['host']}:{r['port']})")
            click.echo(f"       aliases: {aliases}")


def cmd_oracle_client_set(path: str | None, clear: bool) -> None:
    if clear:
        store.set_oracle_instant_client_dir(None)
        click.echo("Cleared global oracle.instant_client_dir.")
        return
    value = path
    if value is None:
        value = click.prompt(
            "oracle.instant_client_dir (global; used by all Oracle thick connections)",
            default=store.get_oracle_instant_client_dir() or "",
            show_default=bool(store.get_oracle_instant_client_dir()),
        ).strip()
    if not value:
        raise click.ClickException("Path is empty. Use --clear to remove it.")
    store.set_oracle_instant_client_dir(value)
    click.echo(f"Set global oracle.instant_client_dir = {value}")


def cmd_edit(alias: str | None) -> None:
    if not alias:
        alias = interactive_pick_alias("edit")
    node_ref = store.resolve_doris_node_alias(alias)
    if node_ref:
        _cmd_edit_doris_node(node_ref)
        return
    doc = store.get_database_doc(alias)
    editor = os.environ.get("EDITOR") or os.environ.get("VISUAL")
    if not editor:
        click.echo("EDITOR/VISUAL not set; switching to interactive edit.")
        _, data = _prompt_database_doc(existing_alias=alias, existing_doc=doc, lock_alias=True)
        data2 = canonicalize_stored_doc(data)
        Profile.from_database_entry(alias, data2)
        store.set_database_doc(alias, data2)
        click.echo(f"Updated databases[{alias!r}] (interactive).")
        return

    path = store.edit_path()
    path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
    path.chmod(0o600)

    subprocess.run([*editor.split(), str(path)], check=False)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        raise click.ClickException(f"Invalid JSON after edit: {e}") from e
    if not isinstance(data, dict):
        raise click.ClickException("Root must be a JSON object.")
    data2 = canonicalize_stored_doc(data)
    Profile.from_database_entry(alias, data2)
    store.set_database_doc(alias, data2)
    click.echo(f"Updated databases[{alias!r}].")
    path.unlink(missing_ok=True)


def _cmd_edit_doris_node(node_ref: dict[str, Any]) -> None:
    cluster_alias = str(node_ref["cluster_alias"])
    role = str(node_ref["role"]).upper()
    idx = int(node_ref["index"])
    node_alias = str(node_ref.get("matched_alias") or node_ref["alias"])
    cfg = store.load_config()
    doc = dict((cfg.get("databases") or {}).get(cluster_alias) or {})
    key = "fe_nodes" if role == "FE" else "be_nodes"
    nodes = list(doc.get(key) or [])
    if idx < 0 or idx >= len(nodes) or not isinstance(nodes[idx], dict):
        raise click.ClickException(f"Node alias {node_alias!r} is invalid.")
    ex = dict(nodes[idx])
    click.echo(f"Editing Doris node alias: {node_alias} ({cluster_alias})")
    host = click.prompt(
        f"{role} host",
        default=str(ex.get("host") or ex.get("ip") or ""),
        show_default=True,
    ).strip()
    if not host:
        raise click.ClickException("host is required.")
    port = click.prompt(f"{role} port", default=int(ex.get("port", doc.get("port", 9030))), type=int)
    os_user = click.prompt(
        f"{role} os_user",
        default=str(ex.get("os_user", "")),
        show_default=bool(ex.get("os_user")),
    ).strip()
    if not os_user:
        raise click.ClickException("os_user is required.")
    ssh_port = click.prompt(f"{role} ssh_port", default=int(ex.get("ssh_port", 22)), type=int)
    auth_default = "key" if ex.get("ssh_key_path") else "password"
    auth = click.prompt(f"{role} ssh auth", type=click.Choice(["password", "key"]), default=auth_default)
    node: dict[str, Any] = {
        "host": host,
        "port": int(port),
        "os_user": os_user,
        "ssh_port": int(ssh_port),
    }
    log_key = "fe_log_path" if role == "FE" else "be_log_path"
    role_log = click.prompt(
        f"{role} {log_key} (optional)",
        default=str(ex.get(log_key, "")),
        show_default=bool(ex.get(log_key)),
    ).strip()
    if role_log:
        node[log_key] = role_log
    if auth == "key":
        key_path = click.prompt(
            f"{role} ssh_key_path",
            default=str(ex.get("ssh_key_path", "")),
            show_default=bool(ex.get("ssh_key_path")),
        ).strip()
        if not key_path:
            raise click.ClickException("ssh_key_path is required for key auth.")
        node["ssh_key_path"] = key_path
    else:
        node["os_password"] = _prompt_secret_with_keep(
            f"{role} os_password",
            str(ex.get("os_password", "")),
            confirmation_prompt=True,
        )
    nodes[idx] = node
    doc[key] = nodes
    store.upsert_profile_from_doc(cluster_alias, doc)
    click.echo(f"Updated {node_alias!r} in {cluster_alias!r}.")


def cmd_delete(alias: str | None) -> None:
    if not alias:
        alias = interactive_pick_alias("delete")
    if not click.confirm(f"Delete databases[{alias!r}]?", default=False):
        return
    if not store.delete_database(alias):
        raise click.ClickException(f"Unknown alias {alias!r}")
    click.echo("Deleted.")


def interactive_pick_alias(action: str) -> str:
    names = store.list_database_names()
    if action == "edit":
        names.extend(store.list_doris_node_aliases())
        names = sorted(set(names))
    if not names:
        raise click.ClickException("No databases. Run: dbadmin config add")
    click.echo("Aliases:")
    for a in names:
        click.echo(f"  - {a}")
    return click.prompt(f"Alias to {action}", type=str).strip()
