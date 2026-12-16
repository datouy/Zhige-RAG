"""API 路由包。

每个子模块暴露一个 ``router``（``fastapi.APIRouter``）实例；``api/main.py``
统一 ``include_router``。各端点用 ``Depends(get_current_user)`` 拿当前用户
身份（本地单用户，无需登录）。

模块清单
--------
- ``system``       : 健康 / 就绪 / 指标 / 配置
- ``chat``         : 检索 / 同步问答 / 入库 / WebSocket 流式问答
- ``documents``    : 文档台账 / 分块 / 原文预览 / 状态与重建索引
- ``connectors``   : GitHub / S3 / Feishu / Confluence 增量同步
- ``kg``           : 知识图谱 / GraphRAG（含 cypher 注入防护）
- ``agent``        : ReAct Agent 路由
- ``saved_agents`` : 保存 Agent（知识范围 / 说明 / 工具权限）
- ``decision_cases`` : 知识驱动的决策、人工复核与执行结果
- ``collaboration_runs`` : 可恢复的多数字员工任务 DAG 与进度流
- ``organization``      : 四层职能组织、岗位在岗情况与公司任务运行总览
- ``mcp``          : 本机 MCP stdio 服务配置与工具发现
- ``eval``         : 评估端点
- ``feedback``     : 反馈层（用户反馈 / 统计 / 差评导出评估集 / 长期记忆管理）
- ``kb``           : 知识库（多库管理）与会话（列表 / 重命名 / 历史消息）
- ``settings``     : 模型设置（界面上切换 local / ollama / openai，即时生效）
- ``team``         : 可选团队认证、成员角色、知识库共享与 MCP 审批
- ``onboarding``   : 首次体验与示例知识库
- ``admin``        : 质量治理、审计、评估和工作区备份恢复
- ``web``          : OpenSERP 全网关键词搜索与候选资源发现
"""
from .acl import router as acl_router
from .admin import router as admin_router
from .agent import router as agent_router
from .chat import router as chat_router
from .collaboration_runs import router as collaboration_runs_router
from .connectors import router as connectors_router
from .documents import router as documents_router
from .decision_cases import router as decision_cases_router
from .eval import router as eval_router
from .feedback import router as feedback_router
from .governance import router as governance_router
from .kb import router as kb_router
from .kg import router as kg_router
from .mcp import router as mcp_router
from .onboarding import router as onboarding_router
from .oidc import router as oidc_router
from .organization import router as organization_router
from .saved_agents import router as saved_agents_router
from .scim import router as scim_router
from .settings import router as settings_router
from .system import router as system_router
from .team import router as team_router
from .web import router as web_router

__all__ = [
    "acl_router",
    "admin_router",
    "agent_router",
    "chat_router",
    "collaboration_runs_router",
    "connectors_router",
    "decision_cases_router",
    "documents_router",
    "eval_router",
    "feedback_router",
    "governance_router",
    "kb_router",
    "kg_router",
    "mcp_router",
    "onboarding_router",
    "oidc_router",
    "organization_router",
    "saved_agents_router",
    "scim_router",
    "settings_router",
    "system_router",
    "team_router",
    "web_router",
]
