# dbadmin

Encrypted multi-database DBA CLI for Oracle, MySQL, DB2, and Doris.

## Features

- Encrypted profile storage (credentials encrypted locally)
- Multiple engines:
  - Oracle / Oracle ADG
  - MySQL / MySQL cluster
  - DB2 / DB2 HADR
  - Apache Doris
- Common DBA actions:
  - run SQL (`--sql`)
  - explain plan (`--explain`)
  - health check (`--healthcheck`)
  - sessions / locks / slow query
  - alert log tail (`--alertlog`, `--follow`)
  - replication status
  - OS command + OS health check over SSH
- Doris cluster awareness:
  - FE/BE node tree in `config list`
  - node aliases (for per-node log/OS checks)
  - FE/BE per-node log path support
- Oracle extras:
  - thin/thick mode support
  - global Instant Client path
  - `sql_id` plan lookup (`--oracle-sql-id`)

## Requirements

- Python 3.10+
- For Oracle thick mode: Oracle Instant Client
- Optional for DB2 support: `ibm_db`

## Install

```bash
cd /path/to/dba-cli
python3 -m venv .venv
source .venv/bin/activate
pip install -U pip
pip install -e .
```

Enable DB2 extra:

```bash
pip install -e ".[db2]"
```

Check:

```bash
dbadmin --help
```

## Configuration

Interactive config commands:

```bash
dbadmin config add
dbadmin config list
dbadmin config edit <alias>
dbadmin config delete <alias>
```

Set one global Oracle Instant Client path:

```bash
dbadmin config oracle-client --path "/path/to/instantclient"
```

Clear it:

```bash
dbadmin config oracle-client --clear
```

## Quick Start

Run SQL:

```bash
dbadmin --db orcl --sql "SELECT 1 FROM dual"
dbadmin --db mydoris --sql "SHOW DATABASES"
```

Explain:

```bash
dbadmin --db orcl --explain "SELECT * FROM user_tables"
dbadmin --db mydoris --explain "SELECT COUNT(*) FROM db1.t1"
```

Health checks:

```bash
dbadmin --db orcl --healthcheck
dbadmin --db mydoris --healthcheck
```

OS checks:

```bash
dbadmin --db orcl --os "hostname"
dbadmin --db orcl --os-healthcheck
```

## Oracle Usage

### Thick mode

- Force thick from CLI:

```bash
dbadmin --db orcl --thick --sql "SELECT * FROM v$version"
```

- Auto mode can switch to thick for old Oracle versions (<12c), based on profile behavior.

### SQL_ID explain plan

```bash
dbadmin --db orcl --oracle-sql-id 1a2b3c4d5e6f7
```

This uses `DBMS_XPLAN.DISPLAY_CURSOR(sql_id, 0, 'ALL')`.

### Oracle healthcheck fix modes

```bash
dbadmin --db orcl --healthcheck --fix
dbadmin --db orcl --healthcheck --fix-safe
```

## Doris Usage

### List databases and choose database

```bash
dbadmin --db "doris cluster" --sql "SHOW DATABASES"
dbadmin --db "doris cluster" --sql "SELECT DATABASE()"
```

Temporarily set DB for one command:

```bash
dbadmin --db "doris cluster" --use-db information_schema --sql "SHOW TABLES"
dbadmin --db "doris cluster" --use-db information_schema --explain "SELECT COUNT(*) FROM COLUMNS"
```

### Explain by query id

```bash
dbadmin --db "doris cluster" --doris-explain-queryid <query_id>
```

### List running/finished query ids

```bash
dbadmin --db "doris cluster" --doris-queries running
dbadmin --db "doris cluster" --doris-queries finished
```

For older Doris versions, command includes fallback logic automatically.

### Doris node aliases

Use aliases shown in `dbadmin config list` (example: `cluster-fe02`) for node-level operations:

```bash
dbadmin --db cluster-fe02 --alertlog --lines 200
dbadmin --db cluster-fe02 --os-healthcheck
```

## Alert Log

Snapshot tail:

```bash
dbadmin --db orcl --alertlog --lines 2000
```

Follow mode:

```bash
dbadmin --db orcl --alertlog --follow
```

For Doris BE, latest rotated `be.INFO.log.*` file is auto-resolved.

## Common Operations

```bash
dbadmin --db <alias> --sessions
dbadmin --db <alias> --locks
dbadmin --db <alias> --slowquery --top 20
dbadmin --db <alias> --replication
dbadmin --db <alias> --tablespace
```

## Safety Notes

- `--kill` and `--switchover` are operationally sensitive.
- `--healthcheck --fix` may execute corrective SQL; use `--fix-safe` when you want lower-risk actions.
- Keep credentials out of git; this project ignores common local secret files in `.gitignore`.

## Troubleshooting

### Oracle `DPI-1047`

If Oracle commands fail with `DPI-1047`:

1. Ensure Instant Client architecture matches your Python runtime (x86_64 vs arm64).
2. Ensure the configured directory contains `libclntsh` library files.
3. Set global client path with:
   - `dbadmin config oracle-client --path "/path/to/instantclient"`

### Doris `Current database is not set`

- Use `--use-db <db>` for one command, or
- set profile `database` in `dbadmin config edit`, or
- use fully qualified table names (`db.table`).

## Project Structure

- `src/dbadmin/cli.py`: click CLI entrypoint
- `src/dbadmin/config_cmds.py`: profile config commands
- `src/dbadmin/store.py`: encrypted config load/save and Doris alias resolution
- `src/dbadmin/operations/`: engine-specific operation modules
- `src/dbadmin/engines/`: connection factories/adapters
- `tests/`: unit tests

