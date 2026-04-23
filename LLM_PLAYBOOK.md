# dbadmin LLM Playbook

面向 LLM/Agent 的可执行剧本。  
配合 `LLM_USAGE_GUIDE.md` 使用：本文件偏“按场景执行”，Guide 偏“规则与参数”。

---

## Playbook 0: 开场标准动作

1. 列出配置与节点树  
   `dbadmin config list`
2. 识别目标别名（集群级 or 节点级）
3. 明确本轮只执行一个动作（CLI 约束）

---

## Playbook 1: 数据库日常巡检（安全）

目标：快速判断数据库与主机是否健康，不做改动。

1. 数据库健康检查  
   `dbadmin --db <alias> --healthcheck`
2. 主机健康检查  
   `dbadmin --db <alias> --os-healthcheck`
3. 错误日志快照（最近 2000 行过滤后）  
   `dbadmin --db <alias> --alertlog --lines 2000`

输出建议（给用户）：
- 数据库侧状态（OK/WARNING/ERROR）
- OS 侧 CPU/内存/僵尸进程/系统日志错误计数
- 最近错误日志的关键模式（ORA/ERROR/FATAL）

---

## Playbook 2: Doris 集群巡检（全节点）

目标：按 Doris 集群内 FE/BE 分别检查。

1. 确认节点别名  
   `dbadmin config list`
2. 集群数据库健康检查  
   `dbadmin --db <doris-cluster-alias> --healthcheck`
3. 全节点 OS 健康检查  
   `dbadmin --db <doris-cluster-alias> --os-healthcheck`
4. 全节点日志检查（角色分流：FE->fe.log，BE->be.log）  
   `dbadmin --db <doris-cluster-alias> --alertlog`

注意：
- Doris 日志路径支持节点级：`fe_log_path` / `be_log_path`
- 缺失路径时先 `config edit` 修配置

---

## Playbook 3: Doris 单节点排障

目标：只针对单个 FE/BE 节点。

1. 从树状输出里选节点别名（例如 `cluster-fe02`）
2. 节点 OS 健康检查  
   `dbadmin --db <node-alias> --os-healthcheck`
3. 节点错误日志快照  
   `dbadmin --db <node-alias> --alertlog`
4. 节点实时日志跟踪  
   `dbadmin --db <node-alias> --alertlog --follow`

可选：执行诊断命令  
`dbadmin --db <node-alias> --os "uptime; free -m; df -h"`

---

## Playbook 4: Oracle 健康检查与修复（谨慎）

目标：Oracle 问题发现后，按风险分层执行修复。

1. 先检查（不修复）  
   `dbadmin --db <oracle-alias> --healthcheck`
2. 安全修复（推荐第一步）  
   `dbadmin --db <oracle-alias> --healthcheck --fix-safe`
3. 标准修复（需要用户确认）  
   `dbadmin --db <oracle-alias> --healthcheck --fix`
4. 非交互批处理（已获用户明确授权时）  
   `dbadmin --db <oracle-alias> --healthcheck --fix --yes`
5. 修复后复检  
   `dbadmin --db <oracle-alias> --healthcheck`

高风险操作提醒：
- `--fix` 可能涉及 kill session、参数调整
- 执行前向用户复述风险并确认

---

## Playbook 5: 日志优先排障

目标：先看日志，后跑重检查。

1. 取快照  
   `dbadmin --db <alias> --alertlog --lines 2000`
2. 如果错误持续出现，开流  
   `dbadmin --db <alias> --alertlog --follow`
3. 对照数据库健康检查  
   `dbadmin --db <alias> --healthcheck`
4. 对照主机健康检查  
   `dbadmin --db <alias> --os-healthcheck`

建议输出：
- 错误首次出现时间（若能识别）
- 高频错误关键词
- 与 OS 指标是否同时间恶化

---

## Playbook 6: SQL/会话/锁定位

目标：快速看会话、锁、慢查询、执行计划。

1. 会话  
   `dbadmin --db <alias> --sessions`
2. 锁  
   `dbadmin --db <alias> --locks`
3. 慢查询（MySQL/Doris）  
   `dbadmin --db <alias> --slowquery --top 20`
4. 执行计划  
   `dbadmin --db <alias> --explain "<SQL>"`

仅在用户明确要求时执行 kill：
- `dbadmin --db <alias> --kill <sid[,serial]|id>`

---

## Playbook 7: 配置变更（含节点级）

目标：安全修改配置并保留敏感字段。

1. 编辑集群/库  
   `dbadmin config edit <alias>`
2. 编辑 Doris 单节点  
   `dbadmin config edit <node-alias>`
3. 密码字段处理  
   遇到 `need change y/n`，若无需改动选 `n` 保持原值

---

## Playbook 8: AWR / 复制 / 切换

1. Oracle AWR（先列快照）  
   `dbadmin --db <oracle-alias> --awr`
2. Oracle AWR（指定快照）  
   `dbadmin --db <oracle-alias> --awr --begin <id> --end <id>`
3. 复制状态  
   `dbadmin --db <alias> --replication`
4. 切换（高风险）  
   `dbadmin --db <alias> --switchover`

高风险操作必须先确认用户意图。

---

## Playbook 9: 失败处理模板

### A) Unknown alias
1. `dbadmin config list`
2. 改用列表中的标准别名或节点别名

### B) 日志路径未配置
1. `dbadmin config edit <alias|node-alias>`
2. 补 `alert_log_path` / `mysql_log_path` / `fe_log_path` / `be_log_path`

### C) SSH 失败
1. 检查 `os_user` + `os_password` 或 `ssh_key_path`
2. Doris 节点优先检查节点级 SSH 字段

### D) 参数互斥
- `--follow` 只能配 `--alertlog`
- `--fix/--fix-safe` 只能配 `--healthcheck`
- 每次仅一个动作

---

## LLM 输出建议模板

每次剧本执行后建议输出：

1. 执行了哪些命令（1-4 条）
2. 关键结果（OK/WARNING/ERROR）
3. 风险项（若有）
4. 下一步建议（最多 2 条）

示例：
- 已完成：healthcheck + os-healthcheck + alertlog  
- 结果：数据库 WARNING，OS WARNING（内存 92%）  
- 风险：日志出现连续 `OOM`  
- 建议：先扩内存/降并发，再复跑 `--healthcheck`
