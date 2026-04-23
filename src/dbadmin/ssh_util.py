from __future__ import annotations

from pathlib import Path
from typing import Any

import paramiko

from dbadmin.models import Profile


def _nodes_for_doris(profile: Profile) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for n in profile.fe_nodes or []:
        if isinstance(n, dict):
            out.append(n)
    for n in profile.be_nodes or []:
        if isinstance(n, dict):
            out.append(n)
    return out


def list_doris_nodes(profile: Profile) -> list[str]:
    """Return deduplicated Doris node ids as host:port."""
    seen: set[str] = set()
    out: list[str] = []
    for n in _nodes_for_doris(profile):
        host = str(n.get("host") or n.get("ip") or "").strip()
        if not host:
            continue
        port = int(n.get("port", 22))
        key = f"{host}:{port}"
        if key not in seen:
            seen.add(key)
            out.append(key)
    return out


def _match_node(nodes: list[dict[str, Any]], node: str) -> dict[str, Any] | None:
    target = node.strip()
    target_host = target.split(":", 1)[0]
    for n in nodes:
        host = str(n.get("host") or n.get("ip") or "").strip()
        if not host:
            continue
        port = int(n.get("port", 22))
        if target == host or target == f"{host}:{port}" or target_host == host:
            return n
    return None


def _resolve_ssh_target(profile: Profile, node: str | None) -> dict[str, Any]:
    if profile.engine == "doris":
        nodes = _nodes_for_doris(profile)
        picked: dict[str, Any] | None = None
        if node:
            picked = _match_node(nodes, node)
            if not picked:
                raise ValueError(f"Doris node {node!r} not found in fe_nodes/be_nodes.")
        else:
            for n in nodes:
                if n.get("os_user") and (n.get("os_password") or n.get("ssh_key_path")):
                    picked = n
                    break
        if picked:
            return {
                "hostname": str(picked.get("host")),
                "port": int(picked.get("ssh_port", 22)),
                "username": str(picked.get("os_user") or ""),
                "password": picked.get("os_password"),
                "key_filename": picked.get("ssh_key_path"),
            }

    if not profile.ssh_host or not profile.ssh_user:
        if profile.engine == "doris":
            raise ValueError(
                "Doris SSH requires per-node os_user/os_password (or ssh_key_path) in fe_nodes/be_nodes, "
                "or fallback profile ssh_host/ssh_user."
            )
        raise ValueError("SSH is not configured for this profile (ssh_host / ssh_user).")

    return {
        "hostname": profile.ssh_host,
        "port": profile.ssh_port,
        "username": profile.ssh_user,
        "password": profile.ssh_password,
        "key_filename": profile.ssh_key_path,
    }


def run_ssh(profile: Profile, command: str, timeout: int = 120, node: str | None = None) -> str:
    target = _resolve_ssh_target(profile, node)
    if not target.get("hostname") or not target.get("username"):
        raise ValueError("Resolved SSH target is missing hostname or username.")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kw: dict = {
        "hostname": target["hostname"],
        "port": int(target.get("port", 22)),
        "username": target["username"],
        "timeout": timeout,
    }
    if target.get("key_filename"):
        key_path = Path(str(target["key_filename"])).expanduser()
        if not key_path.is_file():
            raise FileNotFoundError(f"SSH key not found: {key_path}")
        connect_kw["key_filename"] = str(key_path)
    elif target.get("password"):
        connect_kw["password"] = str(target["password"])
    else:
        raise ValueError("Configure ssh_key_path or ssh_password for SSH.")

    client.connect(**connect_kw)
    try:
        stdin, stdout, stderr = client.exec_command(command, timeout=timeout)
        out = stdout.read().decode("utf-8", errors="replace")
        err = stderr.read().decode("utf-8", errors="replace")
        exit_status = stdout.channel.recv_exit_status()
        if exit_status != 0 and not out.strip():
            raise RuntimeError(f"Remote command failed ({exit_status}): {err or out}")
        if err.strip():
            return out + ("\n--- stderr ---\n" + err)
        return out
    finally:
        client.close()


def stream_ssh(
    profile: Profile,
    command: str,
    *,
    timeout: int = 120,
    node: str | None = None,
) -> None:
    """Run remote command and stream stdout/stderr to local stdout."""
    import sys

    target = _resolve_ssh_target(profile, node)
    if not target.get("hostname") or not target.get("username"):
        raise ValueError("Resolved SSH target is missing hostname or username.")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    connect_kw: dict = {
        "hostname": target["hostname"],
        "port": int(target.get("port", 22)),
        "username": target["username"],
        "timeout": timeout,
    }
    if target.get("key_filename"):
        key_path = Path(str(target["key_filename"])).expanduser()
        if not key_path.is_file():
            raise FileNotFoundError(f"SSH key not found: {key_path}")
        connect_kw["key_filename"] = str(key_path)
    elif target.get("password"):
        connect_kw["password"] = str(target["password"])
    else:
        raise ValueError("Configure ssh_key_path or ssh_password for SSH.")

    client.connect(**connect_kw)
    try:
        _, stdout, stderr = client.exec_command(command, timeout=timeout)
        while True:
            line = stdout.readline()
            if line:
                sys.stdout.write(line)
                sys.stdout.flush()
                continue
            err = stderr.readline()
            if err:
                sys.stderr.write(err)
                sys.stderr.flush()
                continue
            if stdout.channel.exit_status_ready():
                break
    finally:
        client.close()
