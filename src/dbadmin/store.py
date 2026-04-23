from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any
import re

from dbadmin.models import Profile, canonicalize_stored_doc, legacy_flat_to_doc
from dbadmin import vault


def _slug_alias(s: str) -> str:
    t = re.sub(r"[^a-zA-Z0-9]+", "-", str(s).strip().lower()).strip("-")
    return t or "cluster"


def load_config() -> dict[str, Any]:
    """Return full encrypted document, always `{"databases": { ... }}`."""
    p = vault.cred_path()
    if not p.exists():
        return {"databases": {}}
    blob = p.read_bytes()
    data = vault.decrypt_json(blob)
    if not isinstance(data, dict):
        raise ValueError("Invalid credentials file format.")

    if "databases" in data and isinstance(data["databases"], dict):
        return data

    migrated: dict[str, Any] = {"databases": {}}
    for alias, row in data.items():
        if alias == "databases" or not isinstance(row, dict):
            continue
        if "type" in row and ("hosts" in row or "fe_nodes" in row):
            migrated["databases"][alias] = row
        elif "engine" in row:
            migrated["databases"][alias] = legacy_flat_to_doc(row)
        else:
            migrated["databases"][alias] = row

    save_config(migrated)
    return migrated


def save_config(cfg: dict[str, Any]) -> None:
    vault.ensure_data_dir()
    if "databases" not in cfg:
        cfg = {"databases": dict(cfg)}
    blob = vault.encrypt_json(cfg)
    path = vault.cred_path()
    path.write_bytes(blob)
    path.chmod(0o600)


def get_oracle_instant_client_dir(cfg: dict[str, Any] | None = None) -> str | None:
    """Global Oracle Instant Client directory shared by all Oracle profiles."""
    data = cfg if cfg is not None else load_config()
    settings = data.get("settings")
    if isinstance(settings, dict):
        oracle = settings.get("oracle")
        if isinstance(oracle, dict):
            v = oracle.get("instant_client_dir")
            if v:
                return str(v).strip() or None
    # Backward-compatible root keys
    for k in ("instant_client_dir", "oracle_instant_client_dir", "oracle_client_dir"):
        v = data.get(k)
        if v:
            return str(v).strip() or None
    return None


def set_oracle_instant_client_dir(path: str | None) -> None:
    cfg = load_config()
    settings = cfg.get("settings")
    if not isinstance(settings, dict):
        settings = {}
        cfg["settings"] = settings
    oracle = settings.get("oracle")
    if not isinstance(oracle, dict):
        oracle = {}
        settings["oracle"] = oracle
    if path and path.strip():
        oracle["instant_client_dir"] = path.strip()
    else:
        oracle.pop("instant_client_dir", None)
    # Remove legacy global aliases after normalized write.
    cfg.pop("instant_client_dir", None)
    cfg.pop("oracle_instant_client_dir", None)
    cfg.pop("oracle_client_dir", None)
    save_config(cfg)


def get_database_doc(alias: str) -> dict[str, Any]:
    cfg = load_config()
    dbs = cfg.get("databases") or {}
    if alias not in dbs:
        raise KeyError(f"Unknown database alias {alias!r}. Use: dbadmin config list")
    entry = dbs[alias]
    if not isinstance(entry, dict):
        raise ValueError(f"Invalid entry for {alias!r}")
    return dict(entry)


def _doris_node_aliases_for_cluster(alias: str, doc: dict[str, Any]) -> list[dict[str, Any]]:
    p = Profile.from_database_entry(alias, dict(doc))
    if p.json_type != "doris":
        return []
    full_slug = _slug_alias(alias)
    tail_slug = _slug_alias(alias.split()[-1] if alias.split() else alias)
    out: list[dict[str, Any]] = []
    fe_nodes = p.fe_nodes if isinstance(p.fe_nodes, list) else []
    be_nodes = p.be_nodes if isinstance(p.be_nodes, list) else []
    for idx, n in enumerate(fe_nodes, start=1):
        if not isinstance(n, dict):
            continue
        host = str(n.get("host") or n.get("ip") or "").strip()
        if not host:
            continue
        port = int(n.get("port", p.port))
        aliases = [
            f"{alias}-fe{idx:02d}",
            f"{full_slug}-fe{idx:02d}",
            f"{tail_slug}-fe{idx:02d}",
        ]
        out.append(
            {
                "alias": f"{tail_slug}-fe{idx:02d}",
                "aliases": sorted(set(a for a in aliases if a)),
                "cluster_alias": alias,
                "role": "fe",
                "index": idx - 1,
                "host": host,
                "port": port,
                "node_key": f"{host}:{port}",
            }
        )
    for idx, n in enumerate(be_nodes, start=1):
        if not isinstance(n, dict):
            continue
        host = str(n.get("host") or n.get("ip") or "").strip()
        if not host:
            continue
        port = int(n.get("port", p.port))
        aliases = [
            f"{alias}-be{idx:02d}",
            f"{full_slug}-be{idx:02d}",
            f"{tail_slug}-be{idx:02d}",
        ]
        out.append(
            {
                "alias": f"{tail_slug}-be{idx:02d}",
                "aliases": sorted(set(a for a in aliases if a)),
                "cluster_alias": alias,
                "role": "be",
                "index": idx - 1,
                "host": host,
                "port": port,
                "node_key": f"{host}:{port}",
            }
        )
    return out


def list_doris_node_aliases(cfg: dict[str, Any] | None = None) -> list[str]:
    data = cfg if cfg is not None else load_config()
    out: set[str] = set()
    for alias, doc in (data.get("databases") or {}).items():
        if not isinstance(doc, dict):
            continue
        for item in _doris_node_aliases_for_cluster(alias, doc):
            for a in item.get("aliases") or [item.get("alias")]:
                if a:
                    out.add(str(a))
    return sorted(out)


def resolve_doris_node_alias(alias: str, cfg: dict[str, Any] | None = None) -> dict[str, Any] | None:
    data = cfg if cfg is not None else load_config()
    for cluster_alias, doc in (data.get("databases") or {}).items():
        if not isinstance(doc, dict):
            continue
        for item in _doris_node_aliases_for_cluster(cluster_alias, doc):
            aliases = [str(x) for x in (item.get("aliases") or [item.get("alias")]) if x]
            if alias in aliases:
                item2 = dict(item)
                item2["matched_alias"] = alias
                item2["cluster_doc"] = dict(doc)
                return item2
    return None


def set_database_doc(alias: str, doc: dict[str, Any]) -> None:
    cfg = load_config()
    cfg.setdefault("databases", {})[alias] = doc
    save_config(cfg)


def delete_database(alias: str) -> bool:
    cfg = load_config()
    dbs = cfg.setdefault("databases", {})
    if alias not in dbs:
        return False
    del dbs[alias]
    save_config(cfg)
    return True


def list_database_names() -> list[str]:
    cfg = load_config()
    return sorted((cfg.get("databases") or {}).keys())


def get_profile(alias: str) -> Profile:
    cfg = load_config()
    dbs = cfg.get("databases") or {}
    real_alias = alias
    selected_node: str | None = None
    if alias not in dbs:
        node_ref = resolve_doris_node_alias(alias, cfg=cfg)
        if not node_ref:
            raise KeyError(f"Unknown database alias {alias!r}. Use: dbadmin config list")
        real_alias = str(node_ref["cluster_alias"])
        selected_node = str(node_ref["node_key"])
    entry = dbs[real_alias]
    if not isinstance(entry, dict):
        raise ValueError(f"Invalid entry for {real_alias!r}")
    p = Profile.from_database_entry(real_alias, dict(entry))
    if selected_node and p.json_type == "doris":
        host, ps = selected_node.rsplit(":", 1)
        p = replace(
            p,
            alias=alias,
            host=host,
            port=int(ps),
            hosts=[host],
            selected_os_node=selected_node,
            parent_alias=real_alias,
        )
    if p.json_type == "oracle":
        global_ic = get_oracle_instant_client_dir(cfg)
        if global_ic:
            p.oracle_instant_client_dir = global_ic
    return p


def load_profiles() -> dict[str, Profile]:
    """All profiles as Profile objects (for list / pick)."""
    cfg = load_config()
    global_ic = get_oracle_instant_client_dir(cfg)
    out: dict[str, Profile] = {}
    for alias, doc in (cfg.get("databases") or {}).items():
        if isinstance(doc, dict):
            p = Profile.from_database_entry(alias, doc)
            if p.json_type == "oracle" and global_ic:
                p.oracle_instant_client_dir = global_ic
            out[alias] = p
    return out


def upsert_profile_from_doc(alias: str, doc: dict[str, Any]) -> None:
    """Validate by parsing, then store doc with canonical `type` (oracle|mysql|db2|doris)."""
    doc2 = canonicalize_stored_doc(doc)
    Profile.from_database_entry(alias, doc2)
    set_database_doc(alias, doc2)


def edit_path() -> Path:
    return vault.default_data_dir() / "config.edit.json"
