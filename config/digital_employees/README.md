# 数字员工框架

这个目录把数字员工定义为可审计的岗位，而不是一段通用提示词。每个岗位先从知识库检索证据，再在自己的职责边界内给出结论；需要写入外部系统时，必须经过动作权限、人工审批、幂等和回滚检查。

## 分层

| 层 | 解决的问题 | 当前实现 |
|---|---|---|
| 岗位声明 | 员工叫什么、服务谁、负责什么、不能做什么 | 岗位 JSON、`SavedAgent` 配置 |
| 知识与权限 | 只能读哪个知识库、能用哪些工具 | 独立知识库、ACL、工具白名单、MCP 审批 |
| 职责运行时 | 如何检索、形成证据、给建议并记录成本 | `agent_chat`、`AgentRun`、`CostLedger` |
| 协作编排 | 多岗位如何召回、会签、发现分歧、指定人工负责人 | 混合能力路由、持久 DAG、可选经理 Agent、决策案例 intake 与数字员工委派 |
| 动作层 | 如何形成提案并通过受控接口操作真实系统 | 结构化动作提案、审批后预检、配置化 HTTP 适配器、幂等回执与补偿 |
| 治理与复盘 | 谁审批、何时升级、如何止损和复盘 | SLA、升级路径、案例审批、结果回流 |

## 岗位契约

一个岗位配置至少包含以下内容：

| 字段 | 作用 |
|---|---|
| `name` / `role_code` / `department` | 员工身份与所属部门 |
| `kb_name` | 该岗位独立使用的知识库 |
| `instructions` | 职责、分析步骤、输出结构和禁止事项 |
| `routing` | 能力描述、正向/反向样例、必收输入和跨部门触发词 |
| `scope.decision_types` | 可以接手的任务类型 |
| `scope.allowed_action_modes` | 只能建议、人工处理或禁止执行 |
| `scope.action_policy` | 需要人工审批的动作及未来 MCP 工具范围 |
| `sla` | 不同风险的响应时限 |
| `cost_budget` | token、成本、单次运行和并发预算 |
| `shift` | 班次是否强制以及工作时间 |
| `escalation` | 升级到部门负责人或管理员的路径 |
| `builtin_tools` | 岗位可使用的内置检索和计算工具 |
| `mcp_servers` | 后续接入的外部工具服务 |
| `acceptance_checks` | 回答必须包含的证据与禁止动作 |

## 当前正式公司

正式组织包含 1 个决策机构、7 个部门、9 个中层岗位、21 个基层岗位，共 38 个岗位。岗位配置由 [`company_operating_model.json`](../company_operating_model.json) 与 [`company_role_catalog.json`](../company_role_catalog.json) 生成，组织关系写入每个员工的 `scope_json.organization`。七部门知识库资料位于 [`digital_employee_knowledge`](../digital_employee_knowledge)。

完整部署规模、知识库内容和审计命令见 [`COMPANY_EMPLOYEE_ARCHITECTURE.md`](../../docs/COMPANY_EMPLOYEE_ARCHITECTURE.md)。

## 岗位对标原则

岗位模板参考大型互联网团队常见的职责分离方式，但不声称复制某一家公司的内部制度：

- 产品经理对标“问题定义、指标、范围、灰度、验收、复盘”的完整产品闭环；
- 算法工程师对标“强基线、可复现实验、离线/在线评测、延迟与成本、监控与回滚”的模型研发闭环；
- 财务风险官对标“预算、采购、合同、付款、验收、违约、补偿”的资金控制闭环。

真正的企业规则仍应放入各自知识库，并由人工负责人确认。模板只规定职责和证据门槛，不能代替公司正式制度。

## 动作成熟度

1. **只读问答，当前默认**：检索知识库、引用证据、形成方案，不写外部系统。
2. **行动提案，已具备**：员工生成结构化动作提案，包含参数、证据、风险、回滚和幂等键，但不由员工自行执行。
3. **审批后写操作，已具备 HTTP 通路**：审批通过后由平台预检并调用配置化 HTTP 适配器，记录脱敏请求摘要和回执；MCP 写工具仍需按客户系统逐项审批。
4. **低风险自动执行，最后考虑**：只用于可逆、金额受限、幂等、监控完整的内部动作；付款、合同、生产发布和对外承诺不进入自动执行范围。

动作提案至少应包含 `agent_id`、`case_id`、`action`、`parameters`、`evidence`、`risk_level`、`idempotency_key`、`rollback_plan` 和 `approval`。MCP 层还必须实施工具白名单、参数校验、超时、响应大小限制、审计、限流和熔断。

## 部署公司架构

先做不写库的全量校验，再部署 38 个岗位和七部门知识库：

```powershell
.\\.venv\\Scripts\\python.exe scripts/provision_company_architecture.py --dry-run --skip-knowledge
.\\.venv\\Scripts\\python.exe scripts/provision_company_architecture.py
```

默认只开放内置只读工具，不连接岗位声明的 MCP。算法岗位的只读 Git/抓取配置已保留，可在客户系统审批后通过 `--with-mcp` 显式启用。

每个岗位只绑定本部门知识库。产品目标、用户反馈和实验记录不要放进财务库；预算、合同、付款规则和补偿制度不要放进产品库。

## 验证闭环

1. `GET /api/v1/agents` 确认 38 个正式岗位存在，同部门岗位绑定同一部门知识库，不同部门相互隔离。
2. 分别调用 `POST /api/v1/agent/chat`，传入对应 `agent_id`，确认回答包含证据且只触及本岗位知识。
3. 调用 `POST /api/v1/agent/team/chat`，输入“我现在有哪些员工”，确认直接返回员工目录；再输入“开发算法并预计支出”，确认路由同时召回算法与财务，并由经理汇总层给出完成状态。输入“这个怎么优化”应只返回追问，不创建 `AgentRun`。
4. 调用 `POST /api/v1/decision-cases/intake`，通过 `collaboration_agent_ids` 发起正式统一指令，确认保留三个不同 `agent_id`、委派结果和人工负责人。
5. 查询 `GET /api/v1/agent-runs`，确认普通团队问答和正式协作都没有遗留 `running` 记录。
6. 运行 `scripts/audit_company_architecture.py --require-knowledge`，检查 38 个岗位、汇报线、组织元数据、知识库绑定和入库分块。需要单岗细查时再运行 `scripts/audit_digital_employee.py --role-code <role_code>`。

## 仍需补齐

- 未指定经理员工时仍使用确定性汇总器；持久 DAG 可配置独立经理 Agent 作为依赖全部岗位结果的最终节点，并保留其 AgentRun 与证据。
- 已支持最多三个岗位节点的持久化 DAG、可选独立经理 Agent、依赖编排、暂停恢复、租约恢复和 SSE 进度；继续协作仍不超过三个业务岗位。
- 默认 `extractive` 模式能证明 RAG 证据链，但不代表生成式大模型的综合能力。
- 平台已有审批后 HTTP 适配器、动作预检、幂等回执与补偿；尚未接入企业的真实订单、CRM、采购或发布系统并用真实业务结果验收。
- 大规模多租户 OIDC/SCIM、集中式消息队列、高可用存储和多副本容量基线仍需按企业环境压测。

## 岗位对标来源

算法工程师岗位的提示词参考了 2026-12-13 审阅的公开一手岗位说明：

- [Amazon Applied Scientist II, Buyer Abuse Prevention ML](https://www.amazon.jobs/en/jobs/10622548/applied-scientist-ii-buyer-abuse-prevention-machine-learning-buyer-abuse-prevention-machine-learning)：负责问题定义、模型研发、生产部署、GenAI/LLM 应用、可扩展实验和监控，以及业务指标解释。
- [Amazon Applied Scientist II, Advertising Trust](https://www.amazon.jobs/en/jobs/10611891/applied-scientist-ii-advertising-trust)：覆盖完整模型生命周期、评估方法、精确率与召回率及错误成本与延迟权衡、部署、漂移响应和重训练。
- [Amazon Senior Applied Scientist, Amazon Leo](https://www.amazon.jobs/en/jobs/10609627/sr-applied-scientist-amazon-leo-amazon-leo-networking-software)：覆盖异常与因果研究、严格的离线和在线评估、LLM 与 Agent 方法、生产可扩展性、漂移和可解释性。
- [NVIDIA Machine Learning Engineer, AI Safety](https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/US-CA-Santa-Clara/Machine-Learning-Engineer--AI-Safety_JR2021784-1)：覆盖内容安全的数据与评估、偏差和鲁棒性、负责任的 LLM 指标、MLOps 自动化、监控和规模化。

这些岗位的共同生产职责是：把模糊的业务问题转化为可度量任务；建立强基线；负责数据和模型质量；选择可辩护的离线和在线指标；跟踪延迟、成本与失败成本；通过 MLOps 监控和回滚上线；向产品和工程伙伴解释结果；保持证据和假设可追溯。

## MCP 与运行预算

- `mcp-server-git` 只开放只读的 `status`、`diff`、`log`、`show`、`branch` 和 `remote`；写入与合并工具不进入员工白名单。
- `mcp-server-fetch` 仅允许读取 Python、PyTorch、Hugging Face、GitHub、arXiv、scikit-learn、NumPy、Google 和 OpenAI 的公开文档站点。
- 本地开发通过 `uvx` 启动 MCP；生产环境应固定包版本并预装到镜像或独立 MCP worker。
- `input_cost_per_1k` 和 `output_cost_per_1k` 是用于预算控制和成本回流的可配置人民币估算值，上线前必须替换为企业实际模型合同价格；审计脚本会拒绝零费率。
- `response_policy` 按请求执行：简单请求使用更小的生成 token 预算，超过字符预算时在 Markdown 边界截断。审计运行分别记录 LLM、工具和总延迟到 `AgentRun.timings_json`，便于单独比较性能变化和检索延迟。
