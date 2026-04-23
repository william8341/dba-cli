from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

EngineType = Literal[
    "oracle",
    "oracle-adg",
    "mysql",
    "mysql-cluster",
    "db2",
    "db2-hadr",
    "doris",
]

# Stored under encrypted file as:
# { "databases": { "<alias>": { "type": "oracle"|"mysql"|"db2"|"doris", ... } } }

# Only these four values are allowed for `type` in JSON (HA is expressed via `ha-peer`).
JSON_TYPES: frozenset[str] = frozenset({"oracle", "mysql", "db2", "doris"})
_TYPE_ALIASES: dict[str, str] = {
    "oracle-adg": "oracle",
    "mysql-cluster": "mysql",
    "db2-hadr": "db2",
}


def normalize_json_type(raw: str) -> str:
    """Return one of oracle|mysql|db2|doris; raises ValueError if invalid."""
    t = (raw or "mysql").strip().lower()
    t = _TYPE_ALIASES.get(t, t)
    if t not in JSON_TYPES:
        raise ValueError(
            "type must be oracle, mysql, db2, or doris"
            + (f" (got {raw!r})" if raw else "")
        )
    return t


def _legacy_engine_to_json_type(eng: str) -> str:
    """Map internal engine name to the four JSON type values."""
    return {
        "oracle": "oracle",
        "oracle-adg": "oracle",
        "mysql": "mysql",
        "mysql-cluster": "mysql",
        "db2": "db2",
        "db2-hadr": "db2",
        "doris": "doris",
    }.get(eng, "mysql")


def canonicalize_stored_doc(doc: dict[str, Any]) -> dict[str, Any]:
    """Normalize `type` to oracle|mysql|db2|doris; drop legacy `engine` key."""
    o = dict(doc)
    if "type" in o or "engine" in o:
        raw = o.get("type") or o.get("engine") or "mysql"
        o["type"] = normalize_json_type(str(raw).strip())
        o.pop("engine", None)
    if o.get("type") == "doris":
        o.pop("ha-peer", None)
        o.pop("ha_peer", None)
        doris_port = int(o.get("port", 9030))
        if isinstance(o.get("fe_nodes"), list):
            o["fe_nodes"] = normalize_doris_nodes(o["fe_nodes"], doris_port)
        if isinstance(o.get("be_nodes"), list):
            o["be_nodes"] = normalize_doris_nodes(o["be_nodes"], doris_port)
    return o


def _ha_peer(doc: dict[str, Any]) -> str | None:
    v = doc.get("ha-peer")
    if v is None:
        v = doc.get("ha_peer")
    if v is None:
        return None
    return str(v).strip() or None


def resolve_engine(stored_type: str, doc: dict[str, Any]) -> EngineType:
    """Map JSON type (oracle|mysql|db2|doris) + ha-peer to internal engine enum."""
    t = normalize_json_type(stored_type)
    hp = _ha_peer(doc)
    if t == "oracle":
        return "oracle-adg" if hp else "oracle"
    if t == "mysql":
        return "mysql-cluster" if hp else "mysql"
    if t == "db2":
        return "db2-hadr" if hp else "db2"
    if t == "doris":
        return "doris"
    raise ValueError(f"Unsupported database type {stored_type!r}")


def _parse_fe_node(
    fe: Any, default_port: int
) -> tuple[str, int]:
    if isinstance(fe, dict):
        h = fe.get("host") or fe.get("ip")
        if not h:
            raise ValueError("fe_nodes entry dict requires host")
        p = int(fe.get("port", default_port))
        return str(h).strip(), p
    s = str(fe).strip()
    if ":" in s:
        host, ps = s.rsplit(":", 1)
        ps = ps.strip()
        if ps.isdigit():
            p = int(ps)
            if 0 < p < 65536:
                return host.strip(), p
    return s, default_port


def _normalize_doris_node(node: Any, default_port: int) -> dict[str, Any]:
    if isinstance(node, dict):
        h = node.get("host") or node.get("ip")
        if not h:
            raise ValueError("doris node dict requires host")
        out = dict(node)
        out["host"] = str(h).strip()
        out["port"] = int(node.get("port", default_port))
        out.pop("ip", None)
        return out
    h, p = _parse_fe_node(node, default_port)
    return {"host": h, "port": p}


def normalize_doris_nodes(nodes: list[Any] | None, default_port: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for n in nodes or []:
        out.append(_normalize_doris_node(n, default_port))
    return out


@dataclass
class Profile:
    """Runtime connection view derived from a stored database entry."""

    alias: str
    engine: EngineType
    host: str
    port: int
    hosts: list[str]
    database: str
    user: str
    password: str
    ssh_host: str | None = None
    ssh_port: int = 22
    ssh_user: str | None = None
    ssh_password: str | None = None
    ssh_key_path: str | None = None
    oracle_sid: str | None = None
    oracle_service: str | None = None
    alert_log_path: str | None = None
    mysql_log_path: str | None = None
    doris_fe_log_path: str | None = None
    doris_be_log_path: str | None = None
    db2_database: str | None = None
    ha_peer: str | None = None
    oracle_home: str | None = None
    #: Oracle Instant Client directory (for thick mode); stored as instant_client_dir in JSON.
    oracle_instant_client_dir: str | None = None
    #: auto | thin | thick — auto uses thin for 12c+ and switches to thick below 12c (or on thin connect failure).
    oracle_connection_mode: str = "auto"
    #: Set by CLI --thick only; not persisted.
    force_thick_cli: bool = False
    #: Runtime only: when --db is a Doris node alias, this is host:port.
    selected_os_node: str | None = None
    #: Runtime only: parent cluster alias for Doris node aliases.
    parent_alias: str | None = None
    fe_nodes: list[Any] | None = None
    be_nodes: list[Any] | None = None
    extras: dict[str, Any] = field(default_factory=dict)

    def to_stored_doc(self) -> dict[str, Any]:
        """Serialize to one entry inside `databases` (user JSON shape)."""
        if self.json_type == "doris" and self.fe_nodes:
            doc = {
                "type": "doris",
                "fe_nodes": list(self.fe_nodes),
                "port": self.port,
                "db_user": self.user,
                "db_password": self.password,
            }
            if self.be_nodes:
                doc["be_nodes"] = list(self.be_nodes)
        else:
            doc = {
                "type": self.json_type,
                "hosts": list(self.hosts) if self.hosts else [self.host],
                "port": self.port,
                "db_user": self.user,
                "db_password": self.password,
            }
        if self.ha_peer and self.json_type != "doris":
            doc["ha-peer"] = self.ha_peer
        if self.oracle_service:
            doc["service"] = self.oracle_service
        if self.oracle_sid:
            doc["sid"] = self.oracle_sid
        if self.database:
            doc["database"] = self.database
        if self.db2_database:
            doc["db2_database"] = self.db2_database
        if self.alert_log_path:
            doc["alert_log_path"] = self.alert_log_path
        if self.mysql_log_path:
            doc["mysql_log_path"] = self.mysql_log_path
        if self.doris_fe_log_path:
            doc["doris_fe_log_path"] = self.doris_fe_log_path
        if self.doris_be_log_path:
            doc["doris_be_log_path"] = self.doris_be_log_path
        if self.ssh_host:
            doc["ssh_host"] = self.ssh_host
        doc["ssh_port"] = self.ssh_port
        if self.ssh_user:
            doc["os_user"] = self.ssh_user
        if self.ssh_password:
            doc["os_password"] = self.ssh_password
        if self.ssh_key_path:
            doc["ssh_key_path"] = self.ssh_key_path
        if self.oracle_home:
            doc["oracle_home"] = self.oracle_home
        if self.json_type == "oracle":
            if self.oracle_connection_mode != "auto":
                doc["oracle_connection_mode"] = self.oracle_connection_mode
        if self.fe_nodes is not None:
            doc["fe_nodes"] = self.fe_nodes
        if self.be_nodes is not None:
            doc["be_nodes"] = self.be_nodes
        for k, v in self.extras.items():
            if k not in doc:
                doc[k] = v
        return doc

    @property
    def json_type(self) -> str:
        """The four allowed JSON `type` values: oracle, mysql, db2, doris."""
        if self.engine in ("oracle", "oracle-adg"):
            return "oracle"
        if self.engine in ("mysql", "mysql-cluster"):
            return "mysql"
        if self.engine in ("db2", "db2-hadr"):
            return "db2"
        return "doris"

    @classmethod
    def from_database_entry(cls, alias: str, doc: dict[str, Any]) -> Profile:
        d = dict(doc)
        legacy_eng = d.pop("_legacy_engine", None)
        if legacy_eng in (
            "oracle",
            "oracle-adg",
            "mysql",
            "mysql-cluster",
            "db2",
            "db2-hadr",
            "doris",
        ):
            engine = legacy_eng  # type: ignore[assignment]
            t_raw = _legacy_engine_to_json_type(legacy_eng)
        else:
            t_raw = normalize_json_type((d.get("type") or d.get("engine") or "mysql").strip())
            engine = resolve_engine(t_raw, d)

        ha = None if t_raw == "doris" else _ha_peer(d)

        hosts_in = d.get("hosts")
        if hosts_in is None and d.get("host"):
            hosts_in = [d["host"]]
        if isinstance(hosts_in, str):
            hosts_in = [hosts_in]
        hosts_list: list[str] = [str(h).strip() for h in (hosts_in or []) if str(h).strip()]

        default_p = _default_port_for_type(t_raw)
        host: str
        port: int

        if t_raw == "doris" and d.get("fe_nodes"):
            host, port = _parse_fe_node(d["fe_nodes"][0], int(d.get("port", default_p)))
            if not hosts_list:
                hosts_list = [host]
        else:
            if not hosts_list:
                hosts_list = ["127.0.0.1"]
            host = hosts_list[0]
            port = int(d.get("port", default_p))

        user = str(d.get("db_user") or d.get("user") or "")
        password = str(d.get("db_password") or d.get("password") or "")

        oracle_service = d.get("service") or d.get("oracle_service")
        oracle_sid = d.get("sid") or d.get("oracle_sid")
        if engine in ("oracle", "oracle-adg") and not oracle_service and not oracle_sid:
            oracle_service = (d.get("database") or "").strip() or None

        database = str(d.get("database") or "")
        db2_database = d.get("db2_database")
        if db2_database is not None:
            db2_database = str(db2_database).strip() or None

        alert_log_path = d.get("alert_log_path")
        if alert_log_path:
            alert_log_path = str(alert_log_path).strip() or None
        mysql_log_path = d.get("mysql_log_path") or d.get("mysqld_log_path")
        if mysql_log_path:
            mysql_log_path = str(mysql_log_path).strip() or None
        doris_fe_log_path = d.get("doris_fe_log_path") or d.get("fe_log_path")
        if doris_fe_log_path:
            doris_fe_log_path = str(doris_fe_log_path).strip() or None
        doris_be_log_path = d.get("doris_be_log_path") or d.get("be_log_path")
        if doris_be_log_path:
            doris_be_log_path = str(doris_be_log_path).strip() or None

        ssh_host = d.get("ssh_host")
        if ssh_host:
            ssh_host = str(ssh_host).strip() or None
        ssh_port = int(d.get("ssh_port", 22))
        ssh_user = d.get("os_user") or d.get("ssh_user")
        if ssh_user is not None:
            ssh_user = str(ssh_user).strip() or None
        ssh_password = d.get("os_password") or d.get("ssh_password")
        if ssh_password is not None:
            ssh_password = str(ssh_password)
        ssh_key_path = d.get("ssh_key_path")
        if ssh_key_path:
            ssh_key_path = str(ssh_key_path).strip() or None

        if not ssh_host and ssh_user:
            ssh_host = host

        oracle_home = d.get("oracle_home")
        if oracle_home:
            oracle_home = str(oracle_home).strip() or None

        oid = d.get("instant_client_dir") or d.get("oracle_instant_client_dir") or d.get("oracle_client_dir")
        oracle_instant_client_dir = str(oid).strip() if oid else None
        ocm_raw = (d.get("oracle_connection_mode") or d.get("oracle_mode") or "auto").strip().lower()
        oracle_connection_mode = ocm_raw if ocm_raw in ("auto", "thin", "thick") else "auto"

        fe_nodes = normalize_doris_nodes(d.get("fe_nodes"), default_p) if t_raw == "doris" else d.get("fe_nodes")
        be_nodes = normalize_doris_nodes(d.get("be_nodes"), default_p) if t_raw == "doris" else d.get("be_nodes")

        handled = {
            "type",
            "engine",
            "hosts",
            "host",
            "port",
            "db_user",
            "user",
            "db_password",
            "password",
            "service",
            "oracle_service",
            "sid",
            "oracle_sid",
            "database",
            "db2_database",
            "alert_log_path",
            "mysql_log_path",
            "mysqld_log_path",
            "doris_fe_log_path",
            "fe_log_path",
            "doris_be_log_path",
            "be_log_path",
            "ssh_host",
            "ssh_port",
            "os_user",
            "ssh_user",
            "os_password",
            "ssh_password",
            "ssh_key_path",
            "oracle_home",
            "instant_client_dir",
            "oracle_instant_client_dir",
            "oracle_client_dir",
            "oracle_connection_mode",
            "oracle_mode",
            "fe_nodes",
            "be_nodes",
            "ha-peer",
            "ha_peer",
            "extras",
        }
        extras: dict[str, Any] = dict(d.get("extras") or {})
        for k, v in d.items():
            if k not in handled:
                extras[k] = v

        return cls(
            alias=alias,
            engine=engine,
            host=host,
            port=port,
            hosts=hosts_list,
            database=database,
            user=user,
            password=password,
            ssh_host=ssh_host,
            ssh_port=ssh_port,
            ssh_user=ssh_user,
            ssh_password=ssh_password,
            ssh_key_path=ssh_key_path,
            oracle_sid=(str(oracle_sid).strip() if oracle_sid else None),
            oracle_service=(str(oracle_service).strip() if oracle_service else None),
            alert_log_path=alert_log_path,
            mysql_log_path=mysql_log_path,
            doris_fe_log_path=doris_fe_log_path,
            doris_be_log_path=doris_be_log_path,
            db2_database=db2_database,
            ha_peer=ha,
            oracle_home=oracle_home,
            oracle_instant_client_dir=oracle_instant_client_dir,
            oracle_connection_mode=oracle_connection_mode,
            fe_nodes=fe_nodes if isinstance(fe_nodes, list) else None,
            be_nodes=be_nodes if isinstance(be_nodes, list) else None,
            extras=extras,
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Profile:
        """Legacy flat profile dict (pre-`databases` wrapper)."""
        alias = data["alias"]
        if "type" in data or "hosts" in data:
            return cls.from_database_entry(alias, data)
        doc = legacy_flat_to_doc(data)
        doc["_legacy_engine"] = data["engine"]
        return cls.from_database_entry(alias, doc)


def _default_port_for_type(t: str) -> int:
    k = normalize_json_type((t or "mysql").strip().lower())
    if k == "oracle":
        return 1521
    if k == "mysql":
        return 3306
    if k == "db2":
        return 50000
    if k == "doris":
        return 9030
    return 3306


def legacy_flat_to_doc(row: dict[str, Any]) -> dict[str, Any]:
    """Convert old Profile.to_dict() shape into new `databases` entry."""
    eng = row.get("engine", "mysql")
    doc: dict[str, Any] = {
        "type": _legacy_engine_to_json_type(eng),
        "hosts": [row.get("host", "127.0.0.1")],
        "port": int(row.get("port", 3306)),
        "db_user": row.get("user", ""),
        "db_password": row.get("password", ""),
    }
    if eng in ("oracle-adg", "mysql-cluster", "db2-hadr"):
        hp = (row.get("extras") or {}).get("ha_peer")
        if hp:
            doc["ha-peer"] = hp
    if row.get("oracle_service"):
        doc["service"] = row["oracle_service"]
    elif eng.startswith("oracle") and row.get("database"):
        doc["service"] = row["database"]
    if row.get("oracle_sid"):
        doc["sid"] = row["oracle_sid"]
    if row.get("database") and not doc.get("service"):
        doc["database"] = row["database"]
    if row.get("db2_database"):
        doc["db2_database"] = row["db2_database"]
    if row.get("alert_log_path"):
        doc["alert_log_path"] = row["alert_log_path"]
    if row.get("ssh_host"):
        doc["ssh_host"] = row["ssh_host"]
    doc["ssh_port"] = int(row.get("ssh_port", 22))
    if row.get("ssh_user"):
        doc["os_user"] = row["ssh_user"]
    if row.get("ssh_password"):
        doc["os_password"] = row["ssh_password"]
    if row.get("ssh_key_path"):
        doc["ssh_key_path"] = row["ssh_key_path"]
    if row.get("extras"):
        doc["extras"] = dict(row["extras"])
    return doc


def validate_engine(engine: str) -> EngineType:
    """Internal runtime engine (includes *-adg / *-cluster / *-hadr variants)."""
    allowed = (
        "oracle",
        "oracle-adg",
        "mysql",
        "mysql-cluster",
        "db2",
        "db2-hadr",
        "doris",
    )
    if engine not in allowed:
        raise ValueError(f"Unknown engine {engine!r}. Expected one of {allowed}.")
    return engine  # type: ignore[return-value]
