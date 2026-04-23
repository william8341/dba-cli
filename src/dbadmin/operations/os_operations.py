"""OS-level healthcheck operations via SSH."""

from __future__ import annotations

from typing import Any

import click

from dbadmin.models import Profile
from dbadmin import ssh_util
from dbadmin.operations.common import format_health_report_markdown


def _parse_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for ln in text.splitlines():
        if "=" not in ln:
            continue
        k, v = ln.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def _to_float(v: str | None) -> float | None:
    if not v or v.upper() == "NA":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _to_int(v: str | None) -> int | None:
    if not v or v.upper() == "NA":
        return None
    try:
        return int(float(v))
    except ValueError:
        return None


def _collect_os_snapshot(profile: Profile, node: str | None = None) -> dict[str, str]:
    # Linux-first, with basic fallback behavior.
    cmd = (
        "HOST=$(hostname 2>/dev/null || uname -n); "
        "CPU=$(LC_ALL=C top -bn1 2>/dev/null | awk '/Cpu\\(s\\)|%Cpu/{for(i=1;i<=NF;i++){if($i ~ /id/){idle=$(i-1)}}} END{gsub(/[^0-9.]/,\"\",idle); if(idle==\"\") print \"NA\"; else printf \"%.2f\",100-idle}'); "
        "if [ \"$CPU\" = \"NA\" ]; then CPU=$(vmstat 1 2 2>/dev/null | tail -1 | awk '{if (NF>=15) printf \"%.2f\",100-$15; else print \"NA\"}'); fi; "
        "MEM=$(free -m 2>/dev/null | awk '/Mem:/{if($2>0) printf \"%.2f\",$3*100/$2; else print \"NA\"}'); "
        "if [ -z \"$MEM\" ]; then MEM=NA; fi; "
        "ZMB=$(ps -eo stat= 2>/dev/null | awk '/^Z/{c++} END{print c+0}'); "
        "LOG=NA; "
        "for p in /var/log/messages /var/log/syslog /var/log/system.log; do if [ -r \"$p\" ]; then LOG=\"$p\"; break; fi; done; "
        "if [ \"$LOG\" != \"NA\" ]; then "
        "ERR=$(tail -n 2000 \"$LOG\" 2>/dev/null | grep -Eic 'error|fail|failed|fatal|panic|critical|segfault|oom|killed process'); "
        "else "
        "ERR=$(journalctl -n 2000 --no-pager 2>/dev/null | grep -Eic 'error|fail|failed|fatal|panic|critical|segfault|oom|killed process'); "
        "fi; "
        "echo host=$HOST; "
        "echo cpu_used_pct=${CPU:-NA}; "
        "echo mem_used_pct=${MEM:-NA}; "
        "echo zombie_count=${ZMB:-0}; "
        "echo syslog_path=${LOG:-NA}; "
        "echo syslog_error_count_2000=${ERR:-0}"
    )
    out = ssh_util.run_ssh(profile, cmd, node=node)
    return _parse_kv(out)


def os_healthcheck(profile: Profile, *, os_node: str | None = None) -> str:
    nodes: list[str | None]
    if profile.engine == "doris":
        all_nodes = ssh_util.list_doris_nodes(profile)
        if not all_nodes:
            raise click.ClickException("No Doris nodes found for --os-healthcheck.")
        if os_node:
            nodes = [os_node]
        else:
            nodes = all_nodes
    else:
        nodes = [os_node]

    checks: list[dict[str, Any]] = []
    details_cpu: list[dict[str, Any]] = []
    details_mem: list[dict[str, Any]] = []
    details_zmb: list[dict[str, Any]] = []
    details_log: list[dict[str, Any]] = []

    cpu_bad = False
    mem_bad = False
    zmb_bad = False
    log_bad = False
    any_err = False

    for node in nodes:
        endpoint = node or (profile.ssh_host or profile.host)
        try:
            d = _collect_os_snapshot(profile, node=node)
            cpu = _to_float(d.get("cpu_used_pct"))
            mem = _to_float(d.get("mem_used_pct"))
            zmb = _to_int(d.get("zombie_count"))
            err = _to_int(d.get("syslog_error_count_2000"))
            syslog = d.get("syslog_path") or "NA"

            cpu_warn = cpu is not None and cpu > 90.0
            mem_warn = mem is not None and mem > 90.0
            zmb_warn = zmb is not None and zmb > 0
            log_warn = err is not None and err > 0
            cpu_bad = cpu_bad or cpu_warn
            mem_bad = mem_bad or mem_warn
            zmb_bad = zmb_bad or zmb_warn
            log_bad = log_bad or log_warn

            details_cpu.append({"node": endpoint, "cpu_used_pct": cpu if cpu is not None else "NA"})
            details_mem.append({"node": endpoint, "mem_used_pct": mem if mem is not None else "NA"})
            details_zmb.append({"node": endpoint, "zombie_count": zmb if zmb is not None else "NA"})
            details_log.append(
                {
                    "node": endpoint,
                    "syslog_path": syslog,
                    "error_count_2000": err if err is not None else "NA",
                }
            )
        except Exception as ex:
            any_err = True
            details_cpu.append({"node": endpoint, "error": str(ex)})
            details_mem.append({"node": endpoint, "error": str(ex)})
            details_zmb.append({"node": endpoint, "error": str(ex)})
            details_log.append({"node": endpoint, "error": str(ex)})

    checks.append(
        {
            "id": "01",
            "name": "cpu",
            "status": "ERROR" if any_err else ("WARNING" if cpu_bad else "OK"),
            "message": "cpu usage >90% on some nodes" if cpu_bad else "cpu usage OK",
            "details": details_cpu,
        }
    )
    checks.append(
        {
            "id": "02",
            "name": "memory",
            "status": "ERROR" if any_err else ("WARNING" if mem_bad else "OK"),
            "message": "memory usage >90% on some nodes" if mem_bad else "memory usage OK",
            "details": details_mem,
        }
    )
    checks.append(
        {
            "id": "03",
            "name": "zombie_processes",
            "status": "ERROR" if any_err else ("WARNING" if zmb_bad else "OK"),
            "message": "zombie processes exist" if zmb_bad else "no zombie process",
            "details": details_zmb,
        }
    )
    checks.append(
        {
            "id": "04",
            "name": "system_log_errors",
            "status": "ERROR" if any_err else ("WARNING" if log_bad else "OK"),
            "message": "errors found in recent 2000 system log lines" if log_bad else "no error keywords in recent system logs",
            "details": details_log,
        }
    )

    node_text = ", ".join(str(n) for n in nodes if n) or (profile.ssh_host or profile.host)
    target = f"{profile.alias} (os nodes: {node_text})"
    return format_health_report_markdown(
        "# OS Health Check Report",
        target,
        checks,
        fixes=None,
        do_fix=False,
        fix_mode_label="off",
        note_lines=None,
    )
