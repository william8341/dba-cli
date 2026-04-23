# dbadmin LLM 使用说明

本文档面向 LLM/自动化代理，目标是让代理稳定、可重复地调用 `dbadmin` 完成运维任务。

## 1) 基本规则

- 每次执行前先确认可用别名：`dbadmin config list`
- 每次只执行一个动作（CLI 本身要求单动作）
- 所有动作必须带 `--db <alias>`
- 优先使用集群别名；需要节点级操作时使用 Doris 节点别名（见下文）

## 2) 快速命令模板

- 执行 SQL  
  `dbadmin --db <alias> --sql "<SQL>"`

- 健康检查（数据库侧）  
  `dbadmin --db <alias> --healthcheck`

- Oracle 自动修复  
  `dbadmin --db <alias> --healthcheck --fix`  
  安全模式：`dbadmin --db <alias> --healthcheck --fix-safe`  
  非交互：追加 `--yes`

- OS 健康检查（主机侧）  
  `dbadmin --db <alias> --os-healthcheck`  
  兼容拼写：`--os-healcheck`

- 远程执行 OS 命令  
  `dbadmin --db <alias> --os "<command>"`

- 错误日志检查（快照，默认最近 2000 行）  
  `dbadmin --db <alias> --alertlog`  
  指定行数：`--lines 2000`

- 错误日志流式跟随  
  `dbadmin --db <alias> --alertlog --follow`

## 3) Doris 别名模型（重点）

`dbadmin config list` 会显示 Doris 树状节点，并为每个 FE/BE 生成节点别名。

同一个节点可能有多种可识别别名（任选其一）：

- 原始：`<cluster alias>-fe01`
- slug：`<cluster-slug>-fe01`
- 短别名：`<cluster-last-token>-fe01`

例如集群别名是 `doris cluster`，`fe02` 可用：

- `doris cluster-fe02`
- `doris-cluster-fe02`
- `cluster-fe02`

## 4) Doris 节点级操作规则

- 用节点别名作为 `--db` 时，`--os` / `--os-healthcheck` / `--alertlog` 默认只作用该节点
- 也可显式指定：`--os-node <host[:port]>`
- `--os-all` 只能配合 `--os "<command>"` 或 `--os-healthcheck`

## 5) 日志检查规则

`--alertlog` 已支持多引擎：

- Oracle：`alert_log_path`
- MySQL：`mysql_log_path`（可回退 `alert_log_path`）
- Doris：优先节点级路径，再回退集群级路径  
  - FE 节点：`fe_log_path` -> `doris_fe_log_path`
  - BE 节点：`be_log_path` -> `doris_be_log_path`
- Db2：`alert_log_path`

错误关键词过滤（大小写不敏感）：

- `error|exception|fatal|panic|ora-|failed|critical`

## 6) `config edit` 节点级编辑

- 编辑集群：`dbadmin config edit <cluster-alias>`
- 编辑 Doris 单节点：`dbadmin config edit <node-alias>`

示例：

- `dbadmin config edit cluster-fe02`

## 7) 密码编辑策略（交互）

`dbadmin config edit` 中，密码字段支持“是否修改”：

- 提示：`<password field> (need change y/n)?`
- 选择 `n`：保留原密码不变
- Doris FE/BE 节点 `os_password` 同样支持该行为

## 8) LLM 推荐执行流程

1. `dbadmin config list` 读取别名与节点树  
2. 选择目标（集群或节点别名）  
3. 执行动作（仅一个）  
4. 若失败，先判断是否：
   - 别名不匹配（重查 `config list`）
   - 缺少日志路径（补 `config edit`）
   - SSH 未配置或权限不足（补 `os_user/os_password/ssh_key_path`）

## 9) 常见错误与恢复

- `Unknown database alias ...`  
  先跑 `dbadmin config list`，改用显示的别名

- `--follow can only be used with --alertlog`  
  需要与 `--alertlog` 同时传

- Doris `--alertlog` 无输出  
  检查节点/集群日志路径是否配置正确（`fe_log_path` / `be_log_path`）

- `--fix/--fix-safe can only be used with --healthcheck`  
  修复模式仅支持 Oracle 健康检查

---

建议：LLM 在执行高风险动作（如 `--kill`、`--switchover`、`--healthcheck --fix`）前，先给用户一句确认提示。
