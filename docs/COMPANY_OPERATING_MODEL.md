# 职能组织数字员工公司运行模型

本文说明知阁“部门岗位数字员工”的组织结构、责任链、任务流转、验收规则和交付契约。声明式模型位于 [`config/company_operating_model.json`](../config/company_operating_model.json)，静态架构页由 [`scripts/render_company_architecture.py`](../scripts/render_company_architecture.py) 生成到 [`docs/company-architecture.html`](company-architecture.html)。

## 1. 公司原则

- 公司名称：知阁部门岗位数字员工公司。
- 客户是甲方；系统用“客户提出目标、决策层定责、高层设计、中层验收、基层执行”的方式交付。
- 付款、合同、生产发布、对外承诺和真实业务系统写入必须保留人工最终审批。
- `POST /api/v1/company-workflow/runs` 会落库完整 DAG，任务完成时生成待人工审批的 `DecisionCase`，不会直接执行外部业务写操作。

## 2. 四层治理结构

| 层级 | 编码 | 授权 | 禁止事项 |
|---|---|---|---|
| 决策层（rank 4） | `decision` | 受理客户任务，识别真实意图和约束，选择责任部门、工作方式、优先级、预算边界和升级路径。 | 不代替部门完成专业分析；不跳过证据直接批准；不绕过人工审批执行写操作。 |
| 高层领导（rank 3） | `executive` | 把决策指令转化为项目章程，定义核心方案、交付物、验收指标、资源计划和关键风险。 | 不越级修改基层原始产出且不留痕；不隐瞒中层验收问题；不替代人工批准高风险动作。 |
| 中层领导（rank 2） | `middle` | 拆解岗位任务，明确输入和交付标准，组织基层执行，逐项验收并把返工要求写回任务。 | 不在未核对证据时验收通过；不自行放宽高层验收标准；不把未达标结果直接上报为已完成。 |
| 基层员工（rank 1） | `worker` | 在所属部门知识库、工作说明和工具白名单内完成具体内容，引用证据并报告缺料、风险和转人工事项。 | 不越权读取其他部门资料；不编造事实或指标；不未经审批写入业务系统。 |

### 经营管理委员会

`management-committee` 是每个公司任务的决策层根节点，归属战略与项目管理部。它负责复述客户原始任务，区分显性要求、隐含意图和未确认假设；选择最多三个首批责任部门；规定交付时限、预算上限、风险等级、人工审批门槛和升级路径；并决定是否需要拆分批次。

必备输出：客户意图摘要、责任部门与主责部门、工作方式、关键结果与验收口径、约束与升级路径。

## 3. 七个职能部门

| 部门编码 | 部门 | 使命 |
|---|---|---|
| `strategy_pmo` | 战略与项目管理部 | 把客户目标转为可执行项目，管理范围、节奏、依赖、资源和跨部门协同。 |
| `product_customer` | 产品与客户成功部 | 定义客户问题、产品体验、成功指标，并建设可用、准确、可升级的客户服务内容。 |
| `technology_data` | 技术与数据部 | 负责模型、数据、系统集成、性能、安全接入和上线后的技术回滚能力。 |
| `delivery_operations` | 交付与运营部 | 把方案落到日常流程、服务台、监控和应急响应，并保证一线能够稳定使用。 |
| `finance_procurement` | 财务与采购部 | 控制预算、采购、合同、付款、成本、退出和补偿边界。 |
| `legal_security` | 法务合规与安全部 | 审查合同、隐私、数据、安全和对外承诺风险，并定义必须转人工的事项。 |
| `knowledge_quality` | 知识与质量部 | 管理权威资料、知识缺口、质量评估、测试样本和复盘回流。 |

模型共定义 38 个岗位。每个部门具有“高层领导 → 中层领导 → 基层岗位”汇报线，并绑定独立的部门知识库。岗位说明和授权边界来自 `config/company_role_catalog.json` 与 `config/digital_employees/`，部署后的在岗状态、员工绑定和知识库统计通过 `GET /api/v1/organization` 实时读取。

## 4. 工作包与并行规则

模型在 `work_package_policy` 中声明以下约束：

- 一个任务首批最多涉及 3 个并行部门。
- 一个部门工作包最多并行 3 个相关基层岗位。
- 每个工作包只指定 1 个主责中层经理；中层验收责任不能分散。
- 默认最多返工 2 轮。
- 一个工作包由多名基层员工执行时，每人拥有独立 `W1` 节点，并且都依赖同一个 `P1` 任务包；`M1` 依赖该工作包内全部 `W1`。
- `M1` 明确打回时，系统为参与该工作包的所有基层员工并行创建 `W2` 返工节点；新的 `M1` 依赖全部 `W2`，最终汇报 `E3` 的依赖同步替换为新验收节点。
- 超过部门或岗位上限时，由决策层拆成有依赖关系的批次，不能把超过上限的节点静默塞入同一工作包。
- 通用岗位评分只用于排序；非强制部门必须达到路由阈值才会进入责任部门集合，避免所有部门都被泛化评分拉入。

## 5. 任务流转

| 阶段 | 名称 | 责任层 | 进入下一阶段的门禁 |
|---|---|---|---|
| `D1` | 客户任务受理 | 决策层 | 原始诉求、目标、期限和已知约束已记录。 |
| `D2` | 意图与风险分析 | 决策层 | 显性要求、隐含意图、假设、风险和人工审批边界已分开说明。 |
| `D3` | 责任部门与工作方式决策 | 决策层 | 主责部门、协同部门、目标指标、预算、SLA、批次和升级路径已确认。 |
| `E1` | 高层部门分析 | 高层领导 | 各高层基于本部门资料给出目标、证据、约束、风险和核心设计意见。 |
| `E2` | 项目核心方案设计 | 高层领导 | 甲方意图、范围、里程碑、交付物、指标体系、资源、风险和审批矩阵完整。 |
| `P1` | 任务拆解与派发 | 中层领导 | 每个岗位都有负责人、资料范围、工具、输出模板、禁止事项、截止时间和验收清单。 |
| `W1` | 基层岗位执行 | 基层员工 | 产出包含关键事实引用、未验证项、缺料说明和人工升级事项。 |
| `M1` | 中层逐项验收 | 中层领导 | 逐项检查完整性、证据、口径、权限、格式和可执行性，并给出通过或打回结论。 |
| `W2` | 基层返工 | 基层员工 | 逐条回应中层意见并保留修改前后差异。 |
| `E3` | 高层最终汇报 | 高层领导 | 已完成事项、风险、分歧、未验证项、成本和待人工审批事项均如实说明。 |
| `H1` | 人工审批 | 决策层 | 高风险、付款、合同、对外承诺和写操作按审批矩阵取得人工批准。 |
| `A1` | 受控执行 | 基层员工 | 预检、幂等、超时、回执、失败重试和补偿计划均具备。 |
| `L1` | 复盘与规则回流 | 高层领导 | 形成案例、评估样本、知识缺口和规则建议。 |

`D1` 在缺少目标、范围或期限时会退回补充；`D3` 在设计责任部门不满足并发上限时会退回拆分；`M1` 可通过 `W2 → M1` 返工回路迭代；达到返工上限仍未通过时保留问题并升级人工裁决。

## 6. 标准交付契约

| 契约 | 主要字段 |
|---|---|
| 客户任务 `customer_request` | `task_id`、`customer`、`request`、`business_goal`、`deadline`、`constraints`、`attachments` |
| 决策指令 `decision_directive` | `intent`、显性/隐含要求、假设、主责部门、工作包、KPI、预算、风险等级、SLA、审批边界、升级路径 |
| 项目章程 `project_charter` | 客户意图、范围、非目标、交付物、里程碑、指标、资源、依赖、风险、验收标准 |
| 岗位任务包 `department_brief` | 工作包 ID、主责高层、中层经理、基层岗位、任务、知识范围、工具、必需输出、证据规则、禁止事项、期限、验收清单 |
| 工作产出 `work_product` | 任务 ID、员工、结果、证据、假设、缺料、风险、人工交接事项 |
| 质量验收单 `quality_review` | 任务 ID、验收人、结论、检查项、打回项、修正要求、期限、返工轮次 |
| 高管简报 `executive_brief` | 完成情况、结果、证据摘要、部门意见、成本、SLA、已解决分歧、残余风险、审批请求、下一步建议 |

## 7. 持久化、接口与验收

### 数据库准备

本项目根目录存在 `alembic/` 迁移目录，包导入会遮蔽同名模块，因此使用虚拟环境中的可执行文件而不是 `python -m alembic`：

```powershell
..venv\Scripts\alembic.exe upgrade head
..venv\Scripts\alembic.exe current
```

### 部署组织与部门知识库

```powershell
..venv\Scripts\python.exe scripts\validate_company_model.py
..venv\Scripts\python.exe scripts\audit_company_architecture.py --require-knowledge
..venv\Scripts\python.exe scripts\provision_company_architecture.py --skip-mcp
```

`provision_company_architecture.py` 幂等部署 38 个岗位数字员工，并为 7 个部门建立独立知识库。`audit_company_architecture.py --require-knowledge` 只有在岗位、部门责任链和知识库都齐备时才返回 `ready`。

### 运行接口

| 方法 | 路径 | 用途 |
|---|---|---|
| `GET` | `/api/v1/organization` | 读取四层治理、7 部门、岗位在岗状态、知识库、公司任务和运行指标。 |
| `POST` | `/api/v1/company-workflow/runs` | 受理甲方任务，生成四层持久化 DAG 并自动推进。 |
| `GET` | `/api/v1/collaboration-runs/{run_id}` | 查看任务进度、节点依赖、阶段、产出、证据和关联案例。 |
| `POST` | `/api/v1/collaboration-runs/{run_id}/{action}` | 支持 `start`、`pause`、`resume`、`retry`、`cancel`。 |
| `GET` | `/api/v1/decision-cases/{case_id}` | 查看最终高管简报、人工审批链和决策事件账本。 |
| `POST` | `/api/v1/decision-cases/{case_id}/review` | 由具备编辑权限的人员批准、要求补充或拒绝。 |

示例请求：

```json
{
  "title": "RAG 检索系统上线评估",
  "question": "算法工程师检查检索召回与评测，后端工程师检查接口延迟和回滚，安全部门检查隐私和数据出境合规。",
  "risk_level": "high",
  "requires_approval": true,
  "auto_start": true
}
```

### 验证命令

```powershell
..venv\Scripts\python.exe -m pytest tests/test_company_workflow.py -q
..venv\Scripts\python.exe scripts\validate_company_model.py
..venv\Scripts\python.exe scripts\audit_company_architecture.py --require-knowledge
..venv\Scripts\python.exe scripts\render_company_architecture.py --check
```

## 8. 真实执行与安全边界

- 工作流节点通过数字员工运行账本调用模型并检索各自部门知识库；若模型调用失败，系统会保留知识库检索证据并明确标记“未返回可通过安全校验的生成式结论”，不会编造判断。
- 任务完成会生成 `pending_review` 决策案例；批准、要求补充或拒绝后，状态和事件记录可追溯。
- 外部业务系统写入适配器不是默认启用项；没有配置适配器和人工审批时，`A1` 受控执行不会发生真实写操作。
- 暂停和取消在模型调用期间同样生效：后台工作器在完成当前在途节点后会重新读取持久状态，停止推进后续节点；取消会把未完成节点标记为已取消。

## 9. “我的智能组织”运营视图

`GET /api/v1/organization` 为“我的智能组织”提供统一读取模型，前端入口为 `/?mode=company`：

- **员工视图**：把模型岗位、在岗状态、部门知识库、运行统计和最近履职合并展示。
  最近履职摘要会去除依赖任务编号、员工 UUID、工作流标签和 Markdown 标记，并严格按当前用户过滤运行记录。
- **任务口径**：公司任务成功输出但仍在待审批或待补充时计入“待确认”，批准后才计入“已确认”；
  取消任务单列，不混入成功率分母。
- **统一审批队列**：`approval_queue` 同时收录公司任务关联案例和决策工作台的独立案例，
  返回来源、风险、SLA 超期、当前审批步骤、步骤总数，以及当前用户是否可处理。
  `summary.pending_approvals` 是当前用户可处理数量，`summary.pending_approval_items` 是当前用户可见的全部待审批数量。
- **权限与职责分离**：页面的 `can_review` 只用于展示和禁用操作；真正提交时，
  `/api/v1/decision-cases/{case_id}/review` 仍会重新校验角色、当前步骤、指定审批人、
  创建人隔离、关键风险管理员条件和最终状态。
- **可读与可追溯**：审批详情保留问题、背景、影响、证据、建议方案、判断依据和逐级审批记录；
  页面不展示其他用户的任务摘要，也不会自动执行外部业务写入。

可运行两组页面验证：`node scripts/verify_organization_live.mjs` 核对当前服务、真实审批队列和
桌面/移动端页面；`node scripts/verify_organization_approval_flow.mjs` 在独立的临时数据库中
完成两步审批并清理临时数据，不会批准或拒绝现有案例。
