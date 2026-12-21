# 企业验收模拟操作报告

- 演练时间：2026-12-14T13:05:34.813165+00:00
- 机器证据：`data/eval/enterprise_acceptance_simulation_20261214.json`

## 结论

本轮以虚构企业北辰云科技和客户成功部完成了一次可审计的真人操作演练：真实 LLM 形成岗位意见，持久 DAG 经过暂停恢复，两级人工审批后向测试 CMS 发出真实 HTTP 写请求，收到业务回执，随后按演练计划恢复 v17；同时验证了 SCIM 建号/组授权、OIDC 登录、离职停用、通知网关和指标端点。

这不是客户生产系统验收，也不能替代业务负责人签字。真实 URL、真实凭据、真实业务负责人和生产结果数据到位后，仍需要在客户测试环境复跑同一脚本。

## 场景

- 租户：北辰云科技（虚构演练租户）
- 部门：客户成功部
- 业务系统：北辰云科技知识库测试 CMS
- 业务事件：cs-faq-v18-20261214-001
- 动作：更新 CS-FAQ-1042 测试草稿至 v18
- 风险：low / reversible / no customer entitlement change

## 验收矩阵

| 项目 | 模拟结果 | 证据 | 剩余真实条件 |
|---|---|---|---|
| 真实部门业务任务 | PASS（虚构客户成功部） | 3 岗位 + 经理 DAG、两级审批、测试 CMS 写入与回执 | 客户真实部门、真实事件和业务负责人签字 |
| 真实业务系统接入 | SANDBOX PASS | 真实 HTTP POST、幂等回执、补偿回滚 | 客户测试环境 URL、凭据、字段映射和只读探针 |
| 真实模型效果 | PASS（当前配置模型） | 6 条中文问题，引用 100%，P95 7885.81 ms | 客户真实语料、业务标注、拒答与成本门槛 |
| 动作安全闭环 | PASS | 预检、两级审批、幂等、503 重试、重复点击阻断、回滚和人工接管 | 客户系统超时、越权、断网和补偿演练 |
| DAG 完整编排 | PARTIAL | 并行岗位、经理依赖、检查点、暂停恢复和重试 | 人工等待节点、定时节点、跨天任务、动态重规划和子流程尚未产品化 |
| 分布式任务执行 | PASS（PostgreSQL 3 workers） | 60 个任务各执行一次，3 个 worker 参与，僵死租约可恢复 | 客户规模、故障注入和多副本长时间压测 |
| 中心化存储与高可用 | PARTIAL PASS | PostgreSQL 16.2、Alembic 015_collaboration_dag (head)、共享任务状态与连接池 | pgvector/Neo4j、多 API 副本、主备切换和容量压测 |
| 企业身份接入 | PASS（模拟 IdP） | OIDC + SCIM 用户/组/授权/离职停用/令牌吊销 | 客户真实 IdP 元数据、目录映射和代理审批 |
| 权限与合规 | PARTIAL PASS | 部门可见、越权阻断、敏感参数去敏、事件账本 | 客户字段级权限、DLP 网关、密钥托管和留存策略 |
| 组织学习真实化 | PASS（样本） | 3 类学习产物 | 规则建议人工发布、回滚和真实效果追踪 |
| 运营指标与告警 | PASS（模拟网关） | Prometheus 指标、规则文件、值班通知 webhook | 客户 Prometheus/Grafana、SLO 错误预算和自动升级值班 |
| 产品化体验 | BASELINE | Web 可创建 DAG 并查看节点；脚本保留人工操作轨迹 | 完整图形 DAG、节点日志诊断、批量运营和断点重跑解释 |
| 发布工程 | LOCAL REGRESSION PASS / NOT RELEASED | Python 158 passed，Playwright 7 passed，Ruff、JS 语法与 PostgreSQL 迁移通过 | 提交、远端 CI、镜像、预发布、回滚和发布说明 |

## 实跑摘要

- 协作 DAG：`5099abdc-9af2-44dd-bc90-365e495de1cd`，状态 `succeeded`，4 条成功 AgentRun。
- 决策案例：`8ff0bde9-ed61-423a-b9fa-f370fe06a07d`，两级审批完成，动作预检通过 8 项。
- 测试 CMS 回执：`{"ok": true, "business_id": "KB-DRAFT-CD77D0E9", "article_id": "CS-FAQ-1042", "revision": "v18", "status": "draft_updated", "duplicate": false}`。
- 回滚：`v18` → `v17`。
- 真实 LLM：`deepseek-v4.1-flash`，6 条中文业务问题，引用准确率 100%，P95 7885.81 ms。
- 身份：OIDC 登录、SCIM 组授权、会话吊销和离职停用均通过：`True`。
- 告警通知：`True`，Prometheus 指标端点 HTTP `200`。

## 操作留痕

1. 客服运营提交 300 件工单事件，限定只更新测试 CMS 内部 FAQ 草稿。
2. 三个岗位分别检索本岗位知识库，经理 Agent 汇总。
3. 第一岗位完成后任务暂停，人工检查检查点后恢复。
4. 客户成功经理、知识运营负责人依次审批。
5. 平台预检审批、适配器、载荷、幂等和补偿，再发真实 HTTP POST。
6. 操作员重复点击执行，平台阻止第二次业务调用。
7. 业务系统返回草稿回执，操作员验证状态后执行补偿并恢复 v17。
8. 记录结果、复盘、评估样本和规则建议。
9. SCIM 创建员工和组、OIDC 登录、令牌吊销、SCIM 离职停用。
10. 工作流通知发送到模拟值班网关，Prometheus/Grafana 配置存在。

## PostgreSQL 多 worker 演练

- 数据库：`PostgreSQL 16.2`，迁移：`015_collaboration_dag (head)`。
- 并发：`60` 个任务、`3` 个独立 worker、每个 worker 领取 `20` 个任务。
- 结果：完成 `60`，唯一处理 `60`，重复 `0`。
- 僵死租约：恢复 `1` 个，最终 `completed`。
- 边界：本轮证明 PostgreSQL 任务状态、CAS/SKIP LOCKED 和租约恢复；pgvector、Neo4j、数据库主备与 API 多副本仍未完成。

## 本地发布回归与真实浏览器操作

- Python：`158 passed`；Ruff、JavaScript 语法通过。
- 浏览器：Node `24.20.0`，Playwright `7 passed`。
- 操作员页面实跑：案例 `2893da80-267b-49c5-ae72-db36bcdd981c`，状态 `pending_review`，`3` 条岗位运行、`15` 条证据、页面错误 `0`。
- 页面证据：`docs/assets/digital_employee_collaboration_form_live_20261214.png`、`docs/assets/digital_employee_collaboration_live_20261214.png`。
- 尚未执行：提交推送、远端 CI、镜像构建、预发布部署和生产回滚。

## 仍需客户完成

- 提供客户测试环境 URL、最小权限测试账号和业务系统沙箱。
- 由客户业务负责人确认动作范围、审批人、失败补偿和验收指标。
- 在客户环境重新执行脚本，并保存业务负责人签字、截图和真实回执。
- 接入客户 IdP 元数据和生产目录；验证离职、调岗、代理审批和令牌轮换。
- 完成 pgvector/Neo4j、API 多副本、数据库主备和 Prometheus/Grafana 故障演练。
