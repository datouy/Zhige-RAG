"""数据库模型。

默认仍以固定本地用户运行；设置 ``ZHIGE_AUTH_MODE=team`` 后启用可选的
团队账号、角色与知识库共享。两种模式共用同一套数据归属字段，因此从本地
单用户切换到团队模式不会搬库或复制知识。

治理相关表：
- DocumentRecord       ：文档台账与索引生命周期
- FeedbackRecord       ：问答质量反馈
- KnowledgeGap         ：拒答/缺资料形成的待补知识清单
- KnowledgeBaseMember  ：知识库共享成员
- AuthSession          ：不透明会话令牌（只保存哈希）
- Audit/UsageLog       ：操作与用量审计
- MCPServer            ：本机 MCP 工具连接及审批状态
- SourceConnector      ：外部知识源增量游标与加密配置
- DecisionCase         ：知识驱动的业务决策、复核、执行结果与组织记忆
- CollaborationRun    ：可恢复的多数字员工任务 DAG、经理依赖与案例关联
"""
from __future__ import annotations
import uuid
from datetime import datetime, timezone
from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import declarative_base

Base = declarative_base()


def utcnow() -> datetime:
    """Naive UTC timestamp without the deprecated ``datetime.utcnow`` API."""
    return datetime.now(timezone.utc).replace(tzinfo=None)

# ======================== 数据模型 ========================

class User(Base):
    """用户模型。

    默认模式只有固定的本地管理员；团队模式才使用口令与会话认证。
    """
    __tablename__ = "users"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    username = Column(String(50), unique=True, nullable=False, index=True)
    email = Column(String(255), unique=True, nullable=False, index=True)
    # 所属部门/分组：与文档 metadata.acl（逗号分隔）配合实现数据层权限过滤；
    # 空串 = 仅可见 acl="*" 的全员文档
    department = Column(String(100), default="", nullable=False)
    is_active = Column(Boolean, default=True)
    is_admin = Column(Boolean, default=False)
    # team 模式下为 admin/editor/viewer；本地模式固定按 admin 处理。
    role = Column(String(20), default="viewer", nullable=False)
    password_hash = Column(String(255), nullable=True)
    # 登录失败锁定：连续失败达到阈值后锁定账号一段时间，防止口令爆破。
    failed_login_attempts = Column(Integer, default=0, nullable=False)
    locked_until = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class UsageLog(Base):
    """API 用量日志。"""
    __tablename__ = "usage_logs"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    endpoint = Column(String(100), nullable=False)
    method = Column(String(10), nullable=False)
    status_code = Column(Integer, nullable=True)
    tokens_used = Column(Integer, default=0)
    latency_ms = Column(Integer, default=0)
    chunks_accessed = Column(Integer, default=0)
    resource = Column(String(512), nullable=True)
    details_json = Column(Text, nullable=True)
    error_message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)


# ======================== 数据层：文档登记表 ========================

class DocumentRecord(Base):
    """数据层文档登记表：入库文档的权威台账。

    每条记录对应向量库中的一个 ``source``，是"来源明确"的可审计依据：
    - status     : active / draft / expired（与向量库 metadata.doc_status 一致，
                   检索侧按 status 过滤，draft/expired 不参与召回）
    - acl        : 逗号分隔的可见范围（``*`` 表示全员）；为空即"权限不清"，
                   在 ``data_quality.require_explicit_acl`` 开启时会被准入门拒绝
    - content_hash: 清洗后全文 SHA256，用于文档级去重与变更检测
    """
    __tablename__ = "document_records"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    # 归属的知识库；老数据留空 = 默认库（迁移时回填）
    kb_id = Column(String(36), nullable=True, index=True)
    source = Column(String(512), nullable=False)  # 与向量库 metadata.source 一致
    title = Column(String(512), nullable=True)
    doc_status = Column(String(20), default="active", nullable=False)  # active/draft/expired
    acl = Column(String(512), default="*", nullable=False)
    department = Column(String(100), nullable=True)
    content_hash = Column(String(64), nullable=True, index=True)
    chunk_count = Column(Integer, default=0)
    file_ext = Column(String(16), nullable=True)
    updated_at_source = Column(DateTime, nullable=True)  # 源文件的最后修改时间
    # indexed / reindexing / failed；与业务状态 doc_status 分离，故障重试
    # 不应把一篇 active 文档伪装成 draft。
    index_status = Column(String(20), default="indexed", nullable=False)
    last_indexed_at = Column(DateTime, nullable=True)
    last_index_error = Column(Text, nullable=True)
    # 内容治理：责任人、复核节奏与有效期。负责人可以是团队用户 id，也可以
    # 是外部责任人姓名（例如供应商/业务部门联系人）。
    responsible_user_id = Column(String(36), nullable=True, index=True)
    responsible_name = Column(String(128), nullable=True)
    review_interval_days = Column(Integer, default=90, nullable=False)
    effective_at = Column(DateTime, nullable=True)
    valid_until = Column(DateTime, nullable=True, index=True)
    last_reviewed_at = Column(DateTime, nullable=True)
    # 指向最后一次已发布版本的快照；恢复旧版本时也会更新到这里。
    current_version_id = Column(String(36), nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint(
            "user_id", "kb_id", "source", name="uq_docrecord_user_kb_source"
        ),
    )


class ACLTemplate(Base):
    """Reusable document-level access policy scoped to one knowledge base."""

    __tablename__ = "acl_templates"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    acl = Column(String(512), nullable=False)
    department = Column(String(100), nullable=True)
    description = Column(String(500), default="", nullable=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "kb_id", "name", name="uq_acl_template_name"),
    )


class DocumentVersion(Base):
    """可审计的文档版本快照（按知识库和文档隔离）。

    相比旧的 ``data/versions`` 目录，本表把版本归属到用户/知识库，能在
    API、Web 和团队权限下安全访问。版本分块以 JSON 快照保存，恢复时无需
    依赖原始文件仍存在。
    """
    __tablename__ = "document_versions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    document_id = Column(String(36), nullable=False, index=True)
    source = Column(String(512), nullable=False, index=True)
    version_no = Column(Integer, nullable=False)
    doc_hash = Column(String(64), nullable=False, index=True)
    status = Column(String(24), default="published", nullable=False, index=True)
    change_note = Column(Text, nullable=True)
    created_by = Column(String(36), nullable=True)
    reviewer_id = Column(String(36), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    parent_version_id = Column(String(36), nullable=True, index=True)
    summary_json = Column(Text, default="{}", nullable=False)
    chunks_json = Column(Text, nullable=False)
    # 表格行与图片区域等“分块外”资产快照；恢复时一并回滚。
    sidecar_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime, default=utcnow, index=True)
    published_at = Column(DateTime, nullable=True, index=True)

    __table_args__ = (
        UniqueConstraint(
            "user_id", "kb_id", "document_id", "version_no",
            name="uq_doc_version_number",
        ),
        Index("ix_doc_version_doc_created", "document_id", "created_at"),
    )


class DocumentTable(Base):
    """结构化表格快照，用于列筛选、聚合与自然语言转 SQL。"""
    __tablename__ = "document_tables"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    document_id = Column(String(36), nullable=False, index=True)
    source = Column(String(512), nullable=False, index=True)
    table_id = Column(String(64), nullable=False, index=True)
    sheet_name = Column(String(255), nullable=True)
    table_index = Column(Integer, default=0, nullable=False)
    headers_json = Column(Text, default="[]", nullable=False)
    rows_json = Column(Text, default="[]", nullable=False)
    bbox_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint(
            "document_id", "table_id",
            name="uq_document_table_location",
        ),
    )


class DocumentAsset(Base):
    """图片/图表资产及其可选视觉描述。

    原图不复制到数据库，只保存页码、区域与描述；预览时仍从受权限保护的
    原始文件读取，避免新增一处可被绕过的文件下载入口。
    """
    __tablename__ = "document_assets"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    document_id = Column(String(36), nullable=False, index=True)
    source = Column(String(512), nullable=False, index=True)
    asset_key = Column(String(96), nullable=False, index=True)
    asset_type = Column(String(24), default="image", nullable=False)
    page = Column(Integer, default=1, nullable=False)
    asset_index = Column(Integer, default=0, nullable=False)
    bbox_json = Column(Text, nullable=True)
    caption = Column(Text, nullable=True)
    metadata_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint(
            "document_id", "asset_key",
            name="uq_document_asset_location",
        ),
    )


class GovernanceReminder(Base):
    """内容时效/索引治理提醒；同一文档同一类型只保留一条活动提醒。"""
    __tablename__ = "governance_reminders"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    document_id = Column(String(36), nullable=False, index=True)
    kind = Column(String(32), nullable=False, index=True)
    assigned_to = Column(String(36), nullable=True, index=True)
    status = Column(String(20), default="open", nullable=False, index=True)
    due_at = Column(DateTime, nullable=True, index=True)
    message = Column(Text, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    acknowledged_at = Column(DateTime, nullable=True)

    __table_args__ = (
        UniqueConstraint("document_id", "kind", name="uq_document_governance_reminder"),
    )


# ======================== 反馈层 ========================

class FeedbackRecord(Base):
    """反馈层：用户对一次问答的评价。

    rating 取值 helpful / not_helpful；差评 + correction 文本是
    bad-case 闭环的源头——可一键导出为评估集（scripts/evaluate）驱动迭代。
    """
    __tablename__ = "feedback_records"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    query = Column(Text, nullable=False)
    answer = Column(Text, nullable=True)
    sources_json = Column(Text, nullable=True)  # 引用来源 JSON 数组
    rating = Column(String(20), nullable=False, index=True)  # helpful / not_helpful
    correction = Column(Text, nullable=True)  # 用户给出的纠正/期望答案
    question_type = Column(String(50), nullable=True)  # 可选分类标签
    resolved = Column(Boolean, default=False, index=True)  # 差评是否已处理
    citation_issue = Column(Boolean, default=False, nullable=False)
    missing_source = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow, index=True)


# ======================== 长期记忆 ========================

class LongTermMemory(Base):
    """长期记忆：跨会话持久的用户级键值事实。

    与即时记忆（本轮会话窗口）和检索记忆（向量召回）严格区分；
    由用户显式指令（"记住……"）或反馈层沉淀写入，检索时不进向量库，
    以结构化方式注入 system 上下文。
    """
    __tablename__ = "long_term_memories"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False)
    mem_key = Column(String(200), nullable=False)
    mem_value = Column(Text, nullable=False)
    source = Column(String(50), default="user")  # user / feedback / system
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "mem_key", name="uq_ltm_user_key"),
        Index("ix_ltm_user", "user_id"),
    )


# ======================== 知识库（用户可见的一等实体）========================

class KnowledgeBase(Base):
    """知识库。

    此前用户直接面对底层的 Chroma collection，产品语义不清：一个用户实质
    只有一个"库"，无法按主题（如"人事制度""产品手册"）分开管理，也没法
    单独分享或删除。本表把"知识库"提升为用户可见的一等实体。

    collection 隔离策略（``src/kb_service.py::collection_name_for``）：

    - **默认库**沿用历史命名 ``{user}_{base}`` —— 保证升级不破坏已有向量数据；
    - 新建库使用 ``{user}_{kb短id}_{base}``，与默认库互不干扰。
    """
    __tablename__ = "knowledge_bases"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    name = Column(String(100), nullable=False)
    description = Column(String(500), default="", nullable=False)
    collection_name = Column(String(255), nullable=False)
    doc_count = Column(Integer, default=0, nullable=False)
    chunk_count = Column(Integer, default=0, nullable=False)
    # 每个用户的第一个库标记为默认库：未显式指定 kb_id 的写入/检索都落到这里
    is_default = Column(Boolean, default=False, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_kb_user_name"),
    )


# ======================== 会话与消息 ========================

class ChatSession(Base):
    """对话会话（持久化）。

    此前只有进程内的 ``SESSION_MEMORY``：重启即失、没有会话列表、也无法
    重命名或删除。本表把会话变成可管理的实体。
    """
    __tablename__ = "chat_sessions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=True, index=True)  # 关联的知识库
    title = Column(String(200), default="新会话", nullable=False)
    message_count = Column(Integer, default=0, nullable=False)
    last_message_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class ChatMessage(Base):
    """会话消息。

    保留完整的问答对（含引用来源），用于：会话列表的最后一句话预览、
    重新打开会话时回看历史、以及把某轮对话一键反馈为 bad-case。
    """
    __tablename__ = "chat_messages"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id = Column(String(36), nullable=False, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    role = Column(String(20), nullable=False)  # user / assistant
    content = Column(Text, nullable=False)
    sources_json = Column(Text, nullable=True)
    verification_json = Column(Text, nullable=True)
    timings_json = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)

    __table_args__ = (
        Index("ix_msg_session_created", "session_id", "created_at"),
    )


# ======================== 增量数据源 ========================

class SourceConnector(Base):
    """Persisted incremental connector for GitHub, S3, Feishu or Confluence."""

    __tablename__ = "source_connectors"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    kind = Column(String(30), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    config_ciphertext = Column(Text, nullable=False)
    state_json = Column(Text, default="{}", nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    sync_status = Column(String(20), default="idle", nullable=False, index=True)
    last_synced_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    webhook_secret_ciphertext = Column(Text, nullable=True)
    webhook_last_received_at = Column(DateTime, nullable=True)
    webhook_received_count = Column(Integer, default=0, nullable=False)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_source_connector_user_name"),
    )


# ======================== 可复用 Agent ========================

class SavedAgent(Base):
    """保存一个知识原型：检索范围、行为说明与工具权限。

    不复制知识库或建立新的检索存储，只保存引用和一组允许工具名。
    """

    __tablename__ = "saved_agents"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    instructions = Column(Text, default="", nullable=False)
    allowed_tools_json = Column(Text, nullable=True)
    max_steps = Column(Integer, default=5, nullable=False)
    # 数字员工岗位配置。业务范围、SLA、预算与升级路径均保存为可版本化 JSON，
    # 密钥不进入这里。
    role_code = Column(String(80), nullable=True, index=True)
    department = Column(String(100), nullable=True, index=True)
    scope_json = Column(Text, default="{}", nullable=False)
    sla_json = Column(Text, default="{}", nullable=False)
    cost_budget_json = Column(Text, default="{}", nullable=False)
    shift_json = Column(Text, default="{}", nullable=False)
    escalation_json = Column(Text, default="[]", nullable=False)
    status = Column(String(20), default="active", nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_saved_agent_user_name"),
    )


# ======================== MCP stdio 连接 ========================

class MCPServer(Base):
    """本机 MCP stdio 服务配置。

    只保存启动命令和参数，不保存进程环境、令牌或工具输出。命令始终以参数
    数组启动，不经过 shell；引用的命令由运行时白名单再次校验。
    """

    __tablename__ = "mcp_servers"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    name = Column(String(80), nullable=False)
    command = Column(String(512), nullable=False)
    args_json = Column(Text, default="[]", nullable=False)
    enabled = Column(Boolean, default=True, nullable=False)
    # pending / approved / rejected；加载给 Agent 时只读取 approved+enabled
    approval_status = Column(String(20), default="pending", nullable=False, index=True)
    approved_by = Column(String(36), nullable=True)
    approved_at = Column(DateTime, nullable=True)
    tool_count = Column(Integer, default=0, nullable=False)
    last_error = Column(Text, nullable=True)
    last_checked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("user_id", "name", name="uq_mcp_server_user_name"),
    )


# ======================== 团队会话与共享 ========================

class AuthSession(Base):
    """团队登录会话。数据库中只保存令牌哈希，原文令牌仅下发一次。"""

    __tablename__ = "auth_sessions"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True, index=True)
    user_agent = Column(String(255), nullable=True)
    expires_at = Column(DateTime, nullable=False, index=True)
    revoked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow)
    last_seen_at = Column(DateTime, default=utcnow)


class KnowledgeBaseMember(Base):
    """知识库共享成员；owner 关系仍保留在 KnowledgeBase.user_id。"""

    __tablename__ = "knowledge_base_members"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    kb_id = Column(String(36), nullable=False, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    role = Column(String(20), default="viewer", nullable=False)  # viewer/editor
    source_group_id = Column(String(36), nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow)

    __table_args__ = (
        UniqueConstraint("kb_id", "user_id", name="uq_kb_member_user"),
    )


class KnowledgeGap(Base):
    """未解决知识缺口：由拒答、缺资料反馈或管理员手工登记形成。"""

    __tablename__ = "knowledge_gaps"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=True, index=True)
    session_id = Column(String(36), nullable=True, index=True)
    feedback_id = Column(String(36), nullable=True, index=True)
    query = Column(Text, nullable=False)
    answer = Column(Text, nullable=True)
    reason = Column(String(50), default="refused", nullable=False)
    detail = Column(Text, nullable=True)
    status = Column(String(20), default="open", nullable=False, index=True)
    resolution = Column(Text, nullable=True)
    assigned_to = Column(String(36), nullable=True)
    created_at = Column(DateTime, default=utcnow, index=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_gap_status_updated", "status", "updated_at"),
    )


# ======================== 决策闭环 ========================

class DecisionCase(Base):
    """一条需要证据、责任、复核和执行结果的知识决策案例。

    与 FeedbackRecord 评价“回答是否正确”不同，本表记录组织结构实际吸收 AI
    的过程：谁负责、依据什么、风险多大、何时到期、做了什么、结果如何。
    """

    __tablename__ = "decision_cases"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    created_by = Column(String(36), nullable=False, index=True)
    assigned_to = Column(String(36), nullable=True, index=True)
    kb_id = Column(String(36), nullable=True, index=True)
    agent_id = Column(String(36), nullable=True, index=True)
    title = Column(String(200), nullable=False)
    decision_type = Column(String(80), nullable=False, index=True)
    question = Column(Text, nullable=False)
    event_summary = Column(Text, default="", nullable=False)
    risk_level = Column(String(20), default="medium", nullable=False, index=True)
    action_mode = Column(String(20), default="assisted", nullable=False, index=True)
    status = Column(String(24), default="pending_review", nullable=False, index=True)
    impact = Column(Text, nullable=True)
    evidence_json = Column(Text, default="[]", nullable=False)
    options_json = Column(Text, default="[]", nullable=False)
    recommendation = Column(Text, nullable=True)
    decision_basis = Column(Text, nullable=True)
    requires_approval = Column(Boolean, default=True, nullable=False)
    sla_due_at = Column(DateTime, nullable=True, index=True)
    # 可见范围：private / knowledge_base / department / organization。
    visibility = Column(String(24), default="private", nullable=False, index=True)
    department = Column(String(100), nullable=True, index=True)
    amount = Column(Float, nullable=True)
    currency = Column(String(8), default="CNY", nullable=False)
    cost_budget_amount = Column(Float, nullable=True)
    cost_amount = Column(Float, default=0.0, nullable=False)
    token_usage_json = Column(Text, default="{}", nullable=False)
    source_event_id = Column(String(128), nullable=True, unique=True, index=True)
    source_channel = Column(String(40), default="manual", nullable=False, index=True)
    auto_generated = Column(Boolean, default=False, nullable=False)
    # 审批链是创建时的快照。后续修改规则不能改变已经开始的审批。
    approval_chain_json = Column(Text, default="[]", nullable=False)
    approval_snapshot_json = Column(Text, default="{}", nullable=False)
    # 员工 SLA 与升级路径同样在受理时冻结，避免员工配置变更影响在途案例。
    sla_snapshot_json = Column(Text, default="{}", nullable=False)
    escalation_snapshot_json = Column(Text, default="[]", nullable=False)
    current_approval_step = Column(Integer, default=0, nullable=False)
    reviewed_by = Column(String(36), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    review_note = Column(Text, nullable=True)
    # 执行层：密钥不进入本表，只保存适配器名、业务载荷与去敏回执。
    execution_adapter = Column(String(80), nullable=True, index=True)
    execution_payload_json = Column(Text, default="{}", nullable=False)
    execution_idempotency_key = Column(String(128), nullable=True, unique=True, index=True)
    execution_status = Column(String(24), nullable=True, index=True)
    execution_attempts = Column(Integer, default=0, nullable=False)
    execution_receipt_json = Column(Text, default="{}", nullable=False)
    execution_last_error = Column(Text, nullable=True)
    execution_next_retry_at = Column(DateTime, nullable=True, index=True)
    compensation_receipt_json = Column(Text, default="{}", nullable=False)
    compensated_at = Column(DateTime, nullable=True)
    sla_last_notified_at = Column(DateTime, nullable=True)
    sla_escalation_level = Column(Integer, default=0, nullable=False)
    executed_at = Column(DateTime, nullable=True)
    outcome_status = Column(String(24), nullable=True, index=True)
    outcome_summary = Column(Text, nullable=True)
    outcome_metrics_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime, default=utcnow, index=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    version = Column(Integer, default=1, nullable=False)

    __table_args__ = (
        Index("ix_decision_case_status_due", "status", "sla_due_at"),
        Index("ix_decision_case_owner_created", "created_by", "created_at"),
        Index("ix_decision_case_visibility_due", "visibility", "sla_due_at"),
    )


class DecisionEvent(Base):
    """不可变的决策案例事件账本，用于还原每次状态与内容变化。"""

    __tablename__ = "decision_events"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    case_id = Column(String(36), nullable=False, index=True)
    sequence = Column(Integer, nullable=False)
    event_type = Column(String(80), nullable=False, index=True)
    actor_id = Column(String(36), nullable=True, index=True)
    actor_type = Column(String(20), default="user", nullable=False)
    summary = Column(String(500), nullable=False)
    payload_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("case_id", "sequence", name="uq_decision_event_case_sequence"),
        Index("ix_decision_event_case_created", "case_id", "created_at"),
    )


class DecisionApproval(Base):
    """审批链的逐步决策记录。"""

    __tablename__ = "decision_approvals"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    case_id = Column(String(36), nullable=False, index=True)
    step_index = Column(Integer, nullable=False)
    required_role = Column(String(20), default="editor", nullable=False)
    assigned_to = Column(String(36), nullable=True, index=True)
    status = Column(String(24), default="pending", nullable=False, index=True)
    reviewer_id = Column(String(36), nullable=True, index=True)
    acting_for = Column(String(36), nullable=True)
    note = Column(Text, nullable=True)
    decided_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("case_id", "step_index", name="uq_decision_approval_case_step"),
    )


class DecisionShare(Base):
    """用户或部门的显式案例共享授权。"""

    __tablename__ = "decision_shares"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    case_id = Column(String(36), nullable=False, index=True)
    subject_type = Column(String(20), nullable=False, index=True)  # user / department
    subject_id = Column(String(100), nullable=False, index=True)
    access = Column(String(20), default="viewer", nullable=False)  # viewer / editor
    created_by = Column(String(36), nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "case_id", "subject_type", "subject_id", "access",
            name="uq_decision_share_subject_access",
        ),
    )


class WorkflowTask(Base):
    """数据库持久化任务队列；支持去重、租约、重试与死信。"""

    __tablename__ = "workflow_tasks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    task_type = Column(String(80), nullable=False, index=True)
    dedupe_key = Column(String(180), nullable=True, unique=True, index=True)
    payload_json = Column(Text, default="{}", nullable=False)
    status = Column(String(24), default="pending", nullable=False, index=True)
    priority = Column(Integer, default=100, nullable=False, index=True)
    attempts = Column(Integer, default=0, nullable=False)
    max_attempts = Column(Integer, default=3, nullable=False)
    available_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    locked_by = Column(String(100), nullable=True, index=True)
    locked_at = Column(DateTime, nullable=True)
    last_error = Column(Text, nullable=True)
    result_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        Index("ix_workflow_task_due", "status", "available_at", "priority"),
    )


class AgentRun(Base):
    """One auditable digital-employee execution."""

    __tablename__ = "agent_runs"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    agent_id = Column(String(36), nullable=True, index=True)
    user_id = Column(String(36), nullable=False, index=True)
    case_id = Column(String(36), nullable=True, index=True)
    kb_id = Column(String(36), nullable=True, index=True)
    session_id = Column(String(36), nullable=True, index=True)
    trigger_type = Column(String(40), default="chat", nullable=False, index=True)
    trigger_ref = Column(String(128), nullable=True, index=True)
    status = Column(String(24), default="running", nullable=False, index=True)
    input_text = Column(Text, nullable=False)
    output_text = Column(Text, nullable=True)
    evidence_json = Column(Text, default="[]", nullable=False)
    tool_calls_json = Column(Text, default="[]", nullable=False)
    timings_json = Column(Text, default="{}", nullable=False)
    token_usage_json = Column(Text, default="{}", nullable=False)
    model_name = Column(String(160), nullable=True)
    cost_amount = Column(Float, default=0.0, nullable=False)
    currency = Column(String(8), default="CNY", nullable=False)
    error_code = Column(String(80), nullable=True)
    error_summary = Column(Text, nullable=True)
    human_takeover = Column(Boolean, default=False, nullable=False)
    metadata_json = Column(Text, default="{}", nullable=False)
    started_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    finished_at = Column(DateTime, nullable=True, index=True)

    __table_args__ = (
        Index("ix_agent_run_agent_started", "agent_id", "started_at"),
        Index("ix_agent_run_case_started", "case_id", "started_at"),
        Index("ix_agent_run_status_started", "status", "started_at"),
    )


class CostLedger(Base):
    """Per-run token and cost accounting for budgets and chargeback."""

    __tablename__ = "cost_ledger"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id = Column(String(36), nullable=True, index=True)
    case_id = Column(String(36), nullable=True, index=True)
    agent_id = Column(String(36), nullable=True, index=True)
    user_id = Column(String(36), nullable=True, index=True)
    department = Column(String(100), nullable=True, index=True)
    kind = Column(String(40), default="agent_run", nullable=False, index=True)
    input_tokens = Column(Integer, default=0, nullable=False)
    output_tokens = Column(Integer, default=0, nullable=False)
    total_tokens = Column(Integer, default=0, nullable=False)
    cost_amount = Column(Float, default=0.0, nullable=False)
    currency = Column(String(8), default="CNY", nullable=False)
    details_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)

    __table_args__ = (
        Index("ix_cost_ledger_scope_created", "user_id", "department", "created_at"),
    )


class AgentDelegation(Base):
    """A durable sub-task delegated from one digital employee to another."""

    __tablename__ = "agent_delegations"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id = Column(String(36), nullable=True, index=True)
    parent_run_id = Column(String(36), nullable=True, index=True)
    case_id = Column(String(36), nullable=True, index=True)
    from_agent_id = Column(String(36), nullable=True, index=True)
    to_agent_id = Column(String(36), nullable=True, index=True)
    department = Column(String(100), nullable=True, index=True)
    task = Column(Text, nullable=False)
    status = Column(String(24), default="pending", nullable=False, index=True)
    output_text = Column(Text, nullable=True)
    error_summary = Column(Text, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    completed_at = Column(DateTime, nullable=True)


class CollaborationRun(Base):
    """Durable, resumable multi-employee work plan.

    A collaboration run owns a small task DAG and survives process restarts.
    The final synthesized recommendation is linked to one formal decision case
    so that approval, execution and learning keep a single business identity.
    """

    __tablename__ = "collaboration_runs"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    user_id = Column(String(36), nullable=False, index=True)
    assigned_to = Column(String(36), nullable=True, index=True)
    case_id = Column(String(36), nullable=True, unique=True, index=True)
    manager_agent_id = Column(String(36), nullable=True, index=True)
    title = Column(String(200), nullable=False)
    question = Column(Text, nullable=False)
    event_summary = Column(Text, default="", nullable=False)
    decision_type = Column(String(80), nullable=False, index=True)
    risk_level = Column(String(20), default="medium", nullable=False, index=True)
    action_mode = Column(String(20), default="assisted", nullable=False)
    source_channel = Column(String(40), default="workflow_dag", nullable=False)
    source_event_id = Column(String(128), nullable=True, index=True)
    status = Column(String(24), default="pending", nullable=False, index=True)
    stage = Column(String(80), default="queued", nullable=False)
    progress = Column(Float, default=0.0, nullable=False)
    employee_ids_json = Column(Text, default="[]", nullable=False)
    input_json = Column(Text, default="{}", nullable=False)
    output_json = Column(Text, default="{}", nullable=False)
    conflicts_json = Column(Text, default="[]", nullable=False)
    error_code = Column(String(80), nullable=True)
    error_summary = Column(Text, nullable=True)
    lease_owner = Column(String(160), nullable=True, index=True)
    lease_expires_at = Column(DateTime, nullable=True, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)

    __table_args__ = (
        Index("ix_collaboration_run_status_updated", "status", "updated_at"),
        Index("ix_collaboration_run_owner_created", "user_id", "created_at"),
    )


class CollaborationTask(Base):
    """One durable node in a collaboration DAG."""

    __tablename__ = "collaboration_tasks"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    run_id = Column(String(36), nullable=False, index=True)
    position = Column(Integer, nullable=False)
    agent_id = Column(String(36), nullable=False, index=True)
    task = Column(Text, nullable=False)
    dependencies_json = Column(Text, default="[]", nullable=False)
    status = Column(String(24), default="pending", nullable=False, index=True)
    attempts = Column(Integer, default=0, nullable=False)
    max_attempts = Column(Integer, default=2, nullable=False)
    delegation_id = Column(String(36), nullable=True, index=True)
    agent_run_id = Column(String(36), nullable=True, index=True)
    output_text = Column(Text, nullable=True)
    evidence_json = Column(Text, default="[]", nullable=False)
    error_summary = Column(Text, nullable=True)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("run_id", "position", name="uq_collaboration_task_run_position"),
        Index("ix_collaboration_task_run_status", "run_id", "status"),
    )


class OrganizationLearning(Base):
    """Outcome-derived retrospective, sample, rule and knowledge-gap artifact."""

    __tablename__ = "organization_learning"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    case_id = Column(String(36), nullable=False, index=True)
    kind = Column(String(40), nullable=False, index=True)
    title = Column(String(240), nullable=False)
    content = Column(Text, nullable=False)
    status = Column(String(24), default="proposed", nullable=False, index=True)
    payload_json = Column(Text, default="{}", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False, index=True)

    __table_args__ = (
        UniqueConstraint("case_id", "kind", name="uq_org_learning_case_kind"),
    )


class OrganizationGroup(Base):
    """SCIM-managed organization group and its members."""

    __tablename__ = "organization_groups"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    external_id = Column(String(160), nullable=True, unique=True, index=True)
    display_name = Column(String(160), nullable=False, index=True)
    members_json = Column(Text, default="[]", nullable=False)
    active = Column(Boolean, default=True, nullable=False, index=True)
    created_at = Column(DateTime, default=utcnow, nullable=False)
    updated_at = Column(DateTime, default=utcnow, onupdate=utcnow)


class GroupKnowledgeAccess(Base):
    """Mapping from a SCIM organization group to a knowledge base role."""

    __tablename__ = "group_knowledge_access"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    group_id = Column(String(36), nullable=False, index=True)
    kb_id = Column(String(36), nullable=False, index=True)
    access = Column(String(20), default="viewer", nullable=False)
    created_at = Column(DateTime, default=utcnow, nullable=False)

    __table_args__ = (
        UniqueConstraint("group_id", "kb_id", name="uq_group_knowledge_access"),
    )


class IngestJobState(Base):
    """Centralized ingestion job state for multi-replica deployments."""

    __tablename__ = "ingest_job_state"

    job_id = Column(String(36), primary_key=True)
    kind = Column(String(40), nullable=False, index=True)
    label = Column(String(240), nullable=False)
    meta_json = Column(Text, default="{}", nullable=False)
    owner = Column(String(160), nullable=True, index=True)
    status = Column(String(24), default="queued", nullable=False, index=True)
    progress = Column(Float, default=0.0, nullable=False)
    stage = Column(String(80), default="queued", nullable=False)
    result_json = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(Float, nullable=False, index=True)
    updated_at = Column(Float, nullable=False, index=True)

    __table_args__ = (
        Index("ix_ingest_job_status_created", "status", "created_at"),
    )


class WorkerLease(Base):
    """Cross-replica heartbeat for background workers."""

    __tablename__ = "worker_leases"

    worker_id = Column(String(160), primary_key=True)
    kind = Column(String(40), nullable=False, index=True)
    heartbeat_at = Column(Float, nullable=False, index=True)
