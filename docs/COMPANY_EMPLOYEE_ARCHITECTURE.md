# 公司员工架构部署说明

截至 2026-12-14，正式公司架构已经落到数据库和独立知识库中。机器可读组织模型见 [`config/company_operating_model.json`](../config/company_operating_model.json)，岗位职责目录见 [`config/company_role_catalog.json`](../config/company_role_catalog.json)。

## 在岗规模

| 层级 | 岗位数 |
|---|---:|
| 决策层 | 1 |
| 高层领导 | 7 |
| 中层领导 | 9 |
| 基层员工 | 21 |
| **合计** | **38** |

七个部门均已建立独立知识库，并为全部岗位绑定本部门知识范围：

| 部门 | 岗位数 | 种子资料 | 已入库分块 |
|---|---:|---:|---:|
| 战略与项目管理部 | 5 | 3 | 38 |
| 产品与客户成功部 | 7 | 3 | 47 |
| 技术与数据部 | 7 | 3 | 47 |
| 交付与运营部 | 5 | 3 | 33 |
| 财务与采购部 | 4 | 3 | 29 |
| 法务合规与安全部 | 5 | 3 | 35 |
| 知识与质量部 | 5 | 3 | 35 |

每个知识库包含部门章程、岗位手册以及交付与证据规则。38 个岗位配置位于 [`config/digital_employees`](../config/digital_employees)，21 份部门资料位于 [`config/digital_employee_knowledge`](../config/digital_employee_knowledge)。

## 运行关系

- 每个正式岗位都写入 `SavedAgent.role_code`、`SavedAgent.department` 和 `scope_json.organization`。
- `scope_json.organization` 保存公司、层级、部门、汇报对象、权限与禁止事项。
- 同部门岗位共享该部门知识库，不同部门使用不同 Chroma collection。
- 默认只开放只读检索、计算和文本统计工具；算法工程师可额外使用只读 Git 与受信站点抓取配置，但本次部署默认不启用 MCP。
- 合同、预算、采购、付款、生产发布、对外承诺和真实系统写入保留人工审批。
- 返工默认最多两轮；仍未通过时必须报告残余风险并升级。

## 唯一性问题

数据库原有 3 个不在公司模型中的示例 Agent 已标记为 `retired`，历史数据和绑定关系均保留。团队目录只展示 38 个正式 `active` 岗位，避免把旧示例计算成正式员工。

## 重复部署与审计

以下命令可重复执行。生成和 Provision 都是幂等的，会更新同名员工而不创建重复岗位。

```powershell
# 根据公司模型和岗位目录重新生成 38 份岗位配置与 21 份部门资料
.\\.venv\\Scripts\\python.exe scripts/build_company_employee_architecture.py

# 仅预览数据库与知识库写入计划
.\\.venv\\Scripts\\python.exe scripts/provision_company_architecture.py --dry-run --skip-knowledge

# 部署 38 个岗位、7 个部门知识库并完成种子资料入库
.\\.venv\\Scripts\\python.exe scripts/provision_company_architecture.py

# 严格审计岗位、层级、汇报线、KB 绑定和知识入库状态
.\\.venv\\Scripts\\python.exe scripts/audit_company_architecture.py --require-knowledge
```

正式 JSON 审计结果为 [`data/company_architecture_audit.json`](../data/company_architecture_audit.json)：`status=ready`、`persisted_roles=38`、`errors=[]`。七部门检索均已返回本部门知识库证据，团队目录接口返回 38 位在岗数字员工。
