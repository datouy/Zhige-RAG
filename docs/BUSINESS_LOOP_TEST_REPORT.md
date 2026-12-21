# 数字员工业务闭环实跑报告

- 测试日期：2026-12-14
- 机器可校验结果：`data/eval/business_loop_live_20261214.json`

## 结论

本轮使用隔离 SQLite 数据库和本地参考 HTTP 业务系统，实际跑通：

1. 创建 3 个岗位节点和 1 个经理 Agent 节点的持久化任务 DAG。
2. 3 个岗位节点独立成功，经理节点等待依赖 `[0, 1, 2]` 后成功。
3. DAG 生成正式决策案例，并保留 4 条成功 `AgentRun`、证据和成本台账。
4. 高风险案例执行两级人工审批，最终状态为 `approved`。
5. 动作提案在审批前保持 `awaiting_approval`，包含适配器、脱敏参数、幂等键、回滚计划和补偿状态。
6. 动作预检通过 8 项检查，确认审批、适配器、URL、HTTP 方法、载荷、幂等和高风险补偿。
7. 平台真实发出 HTTP `POST /changes/release`，业务系统返回 HTTP `200` 和业务回执 `KB-RELEASE-20261214`。
8. 记录执行结果指标后，生成 `retrospective`、`eval_sample`、`rule_revision` 三类组织学习产物。

## 本次运行标识

| 对象 | 值 |
|---|---|
| 协作 DAG | `eac2785b-8f37-425e-bfc3-5b946cb97576` |
| 决策案例 | `522ef4e6-247b-435f-b150-23838f4066db` |
| DAG 状态 | `succeeded` / `100%` |
| AgentRun | `4` 条，全部 `succeeded` |
| 首级审批后 | `pending_review` |
| 全部审批后 | `approved` |
| 动作提案 | `awaiting_approval` |
| 预检 | `ok=true`，8 项通过 |
| 业务执行 | `succeeded`，第 `1` 次尝试 |
| 幂等键 | `enterprise-kb-release-20261214` |
| 业务回执 | HTTP `200`，`KB-RELEASE-20261214` |
| 结果指标 | 错误率 `0.002`，P95 `380ms`，返工 `0` |
| 组织学习 | `retrospective`、`eval_sample`、`rule_revision` |

## DAG 证据

| 节点 | 类型 | 依赖 | 状态 | AgentRun | 证据数 |
|---|---|---|---|---|---:|
| `0b0e3601-34dc-48a7-9eeb-4536306a73c0` | worker | 无 | succeeded | `02bc38f1-d4ad-4f1f-9e55-23ace649cf17` | 1 |
| `3970ea28-a06d-4b7a-81af-170fda89eea6` | worker | 无 | succeeded | `3ad05553-77ed-4e2c-b57b-dd86c4720e66` | 1 |
| `7082a664-490b-4fe1-a6fa-944f142ca0fc` | worker | 无 | succeeded | `67228dc2-aef0-4d32-8ded-d1db93e1bff2` | 1 |
| `cb53d251-aeb6-4a70-8133-8e07bc851da2` | manager | `[0, 1, 2]` | succeeded | `545d8f92-7a6c-43dd-a9ad-b910cd47988b` | 1 |

## 复现

最终验证结果：

- Python 全量回归：`157 passed`
- Playwright 浏览器回归：`7 passed`
- Ruff：`All checks passed!`
- JavaScript 语法：`node --check ui/web/js/app.js` 通过
- Alembic 空库迁移：升级到 `015_collaboration_dag (head)`
- Git whitespace：`git diff --check` 通过

```powershell
.\\.venv\\Scripts\\python.exe scripts/e2e_collaboration_business_loop.py
.\\.venv\\Scripts\\python.exe -m pytest -q
```

浏览器回归需要 Node.js 20+。本机使用 Node `24.20.0` 后执行：

```powershell
npm run test:e2e
```

## 边界

本报告证明平台的审批后 HTTP 动作、回执、结果和组织学习链路可执行，
不是客户生产系统验收。接入真实订单、CRM、采购、发布或其他企业系统时，
仍需要配置客户 URL 与密钥，并由业务负责人验证参数、权限、金额上限、
失败补偿、审计留存和实际业务结果。
