# 知阁 · Zhige

> 开箱即用的本地中文知识库 RAG 平台。

**把制度、产品手册、合同、报告、表格和网页资料放进知识库，用自然语言提问，并回到原文核对答案。**

[GitHub](https://github.com/datouy/Zhige-RAG) · [Gitee](https://gitee.com/tokyi/Zhige-RAG) · [快速开始](#快速开始) · [功能说明](#功能说明) · [部署](#部署)

<p align="center">
  <a href="docs/assets/zhige-demo-30s.mp4">
    <img src="docs/assets/zhige-demo-preview.gif" alt="知阁演示：导入资料、提问、查看原文引用" width="100%">
  </a>
</p>

<p align="center">
  导入资料 → 直接提问 → 查看答案与原文引用 → 资料不足时明确拒答
</p>

---

## 知阁适合做什么

知阁把分散在工作目录、网盘和业务系统里的资料整理成可检索的知识库，适合下面几类场景：

- **个人资料库**：把论文、笔记、合同、产品说明集中起来，按问题查资料。
- **团队知识库**：沉淀 SOP、研发文档、客服资料和项目记录，减少重复询问。
- **企业文档问答**：在内部制度和业务资料中查找答案，并定位到原始段落或 PDF 页面。
- **资料整理与追溯**：管理文档版本、审核状态、责任人、权限和过期提醒。
- **网页资料归集**：搜索公开网页，选择有用内容批量导入当前知识库。
- **文档型 Agent**：为 Agent 配置知识库、提示词和可用工具，完成带资料依据的多步问答。

---

## 功能说明

### 1. 中文文档问答

上传文档后，可以直接用中文提问。

知阁会先检索相关资料，再组织答案，并在答案中标注来源编号。点击引用可以查看对应原文片段；对于 PDF，还可以显示页码、版面位置和页面预览。

支持的文档格式包括：

| 类型 | 格式 |
| --- | --- |
| 办公文档 | PDF、DOCX、PPTX、XLSX |
| 文本资料 | Markdown、TXT、CSV、HTML |
| 图片与扫描件 | JPG、JPEG、PNG、BMP、TIF、TIFF、WEBP |

扫描件会使用 OCR 提取文字；混合型 PDF 可以逐页补齐扫描内容。

### 2. 准确的资料检索

知阁默认使用中文混合检索：

- BM25 负责关键词召回；
- 向量检索负责语义召回；
- RRF 将两路结果融合；
- 可按需启用交叉编码器重排；
- 比较题和多条件问题会拆成多个子问题分别检索；
- 命中结果会向相邻片段扩展，保留上下文。

这样可以同时处理“原文里明确写了什么”和“意思相近但用词不同”的问题。

### 3. 答案带来源，也能明确拒答

每一条回答都可以查看：

- 使用了哪些原始资料；
- 每个来源的相似度与片段内容；
- PDF 来源的页码和页面预览；
- 本次回答的句子引用率、来源数量和耗时；
- 资料不足时的拒答结果。

找不到足够依据时，知阁会返回“知识库中未找到相关信息”，避免强行拼出答案。

### 4. 多知识库与会话管理

可以将不同主题的资料分开管理，例如：

- 人事制度；
- 产品手册；
- 客户合同；
- 项目交付资料；
- 学习笔记。

每个知识库拥有独立的文档和向量集合。会话支持自动标题、历史回看、重命名、删除和 Markdown 导出。

### 5. 网页搜索与批量导入

开启 OpenSERP 后，可以在知阁中：

- 聚合百度、Bing、DuckDuckGo、Google 等搜索结果；
- 预览网页标题、摘要和链接；
- 勾选多个网页批量写入知识库；
- 直接粘贴 URL 导入单篇资料；
- 在静态抓取失败时回退到浏览器渲染提取正文。

网页抓取会校验重定向后的目标地址，默认阻止访问内网地址。

### 6. 外部资料增量同步

知阁支持从以下数据源增量同步资料：

- GitHub；
- S3 兼容对象存储；
- WebDAV；
- 飞书 Wiki；
- Confluence。

连接器会保存同步游标，只处理新增或变更内容，并可通过 Webhook 或定时任务触发同步。

### 7. 文档治理与版本管理

知识库不只是“上传后就不能动”的文件列表。知阁提供：

- 文档状态管理；
- 自动版本记录；
- 分块差异对比；
- 审核、发布、拒绝与恢复；
- 文档责任部门和责任人；
- 过期日期与复核提醒；
- 文档 ACL 权限模板；
- Excel、CSV 结构化表格查询。

### 8. 团队协作与权限

默认使用本地单用户模式。启用团队模式后，可以管理：

- `viewer`、`editor`、`admin` 三类角色；
- 知识库成员与共享权限；
- 文档级 ACL；
- 团队登录会话；
- OIDC 与 SAML 2.0 单点登录；
- 操作审计；
- SCIM 2.0 用户与目录组同步，可按组映射角色、部门和知识库；
- MCP 服务审批与工具权限。

### 9. Agent 与工具调用

知阁内置知识库问答、资料列表、读取文档片段、数学计算、时间和文本统计等工具。

你可以创建自己的 Agent，为它选择：

- 目标知识库；
- 角色提示词；
- 可用工具；
- 对话与检索参数。

Agent 会按多步推理流程选择工具并组织回答，执行过程可以通过 WebSocket 实时显示。

### 10. 质量治理

每次回答后都可以提交反馈。

系统会记录差评原因、期望答案和缺失资料，并支持：

- 自动识别知识缺口；
- 将问题分配给处理人；
- 查看处理状态；
- 把反馈导出为回归评估数据；
- 运行检索与回答评估。

### 11. 模型自由选择

回答模型和向量模型可以分别配置。

| 回答方式 | 特点 |
| --- | --- |
| `extractive` | 默认模式，直接摘录命中的原文并附引用，不需要生成式 LLM |
| `ollama` | 连接本机或内网 Ollama |
| `openai` | 接入 DeepSeek、通义千问、智谱、硅基流动、vLLM 等 OpenAI 兼容服务 |
| `local` | 在本机加载 Hugging Face 模型 |

向量模型支持 `onnx`、`ollama`、`openai` 和 `local`。

默认组合为 `extractive + onnx`，不需要显卡、PyTorch 或 CUDA。切换回答模型时，本地资料仍然存放在自己的工作区中。

### 12. 可选增强能力

需要时再开启以下能力：

- 知识图谱与 GraphRAG；
- d1 决策原语；
- 在线或本地重排；
- 图片视觉理解；
- 长期记忆；
- 容器化 MCP 工具；
- Redis 共享缓存和限流；
- Prometheus 指标；
- Chroma、PostgreSQL pgvector、Qdrant 三种向量存储后端；
- 插件市场与外部连接器清单绑定审批；
- 工作区备份与恢复。

---

## 快速开始

### 环境要求

- Python 3.10 或更高版本；
- 建议预留 2 GB 以上磁盘空间；
- 默认模式需要 CPU，不需要独立显卡。

### 1. 获取代码

```bash
git clone https://github.com/datouy/Zhige-RAG.git
cd Zhige-RAG
```

Gitee 用户可以使用：

```bash
git clone https://gitee.com/tokyi/Zhige-RAG.git
cd Zhige-RAG
```

### 2. 安装依赖

```bash
python -m venv .venv
```

Windows：

```powershell
.venv\Scripts\activate
pip install -r requirements.lock.txt
```

macOS / Linux：

```bash
source .venv/bin/activate
pip install -r requirements.lock.txt
```

### 3. 准备本地向量模型

第一次运行时下载约 24 MB 的 CPU 向量模型：

```bash
python scripts/setup_onnx_embedding.py
```

### 4. 启动知阁

```bash
python scripts/quickstart.py
```

Windows 也可以双击 `start.bat`。

启动后打开：

| 入口 | 地址 |
| --- | --- |
| Web 界面 | http://localhost:8000 |
| REST API 文档 | http://localhost:8000/docs |
| 健康检查 | http://localhost:8000/api/health |
| Streamlit 控制台（可选） | http://localhost:8501 |

### 5. 开始使用

1. 新建知识库，或直接使用默认知识库。
2. 上传 PDF、Word、Excel、PPT、Markdown、TXT 或图片。
3. 等待文档解析和索引入库完成。
4. 在输入框中用自然语言提问。
5. 打开答案下方的来源，确认原文和页码。
6. 答案不满意时提交反馈，或补充缺失资料。

如果第一次打开时不知道上传什么，可以使用首页的演示资料，直接体验一次带引用的问答。

---

## 更换模型后端

### 使用 Ollama

先在 Ollama 中准备一个模型：

```bash
ollama pull qwen3:4b-instruct-2507-q4_K_M
```

然后修改 `config/config.yaml`：

```yaml
llm:
  backend: "ollama"
  ollama:
    model: "qwen3:4b-instruct-2507-q4_K_M"
    base_url: "http://localhost:11434/v1"
```

### 使用 OpenAI 兼容接口

```bash
OPENAI_API_KEY=你的密钥
```

```yaml
llm:
  backend: "openai"
  openai:
    model: "deepseek-chat"
    base_url: "https://api.deepseek.com/v1"

embedding:
  backend: "openai"
  openai:
    model: "text-embedding-3-small"
    base_url: "https://api.openai.com/v1"
```

切换向量模型后需要重新入库文档，因为不同模型的向量维度可能不同。

### 查看当前配置

```bash
python scripts/doctor.py
```

该命令会检查 Python、依赖、模型服务、API 配置、端口和代理设置，并给出处理建议。

---

## 部署

### Docker Compose

```bash
cp .env.example .env
```

在 `.env` 中设置数据库密码：

```dotenv
POSTGRES_PASSWORD=请替换为强密码
```

然后启动：

```bash
docker compose up -d
```

默认镜像使用 `extractive + onnx`，不需要宿主机安装 Ollama，也不需要 GPU。

项目提供两种镜像：

| 镜像 | 用途 |
| --- | --- |
| `Dockerfile.lite` | 默认推荐，不包含 PyTorch |
| `Dockerfile` | 需要在容器内加载本地生成式模型时使用 |

### Kubernetes

Kubernetes 清单位于 `k8s/`。

默认清单面向单节点部署，使用 ChromaDB、SQLite 图谱和单副本 `Recreate` 更新。代码已提供 pgvector、租户隔离 Neo4j、数据库入库任务状态，以及共享文件卷或 S3 兼容对象存储两种原始文件后端。当这些共享存储、Redis 和一种共享原始文件后端全部就绪后，可使用 `k8s/ha.yaml` 的多副本滚动升级拓扑；`ha.yaml` 示例仍采用 RWX 卷，使用 S3 时需按 `.env.example` 配置对象存储并移除对 RWX 原文卷的依赖。默认清单保持 fail-safe，不要在未满足前置条件时直接把它扩到多副本。

### 可选依赖

以下能力默认不安装：

```bash
# 本地生成式模型
pip install "torch>=2.0,<2.5" "transformers>=4.40,<4.46" sentence-transformers

# 本地重排
pip install FlagEmbedding

# Streamlit 控制台
pip install "streamlit>=1.32,<1.40"
```

可选能力的详细配置见 `config/config.yaml` 中的对应段落。

---

## 架构

```mermaid
flowchart LR
    UI[Web / Streamlit / API] --> API[FastAPI]
    API --> KB[知识库与会话]
    API --> RAG[RAG Pipeline]
    RAG --> BM25[BM25 关键词检索]
    RAG --> VEC[向量检索]
    BM25 --> RRF[RRF 融合]
    VEC --> RRF
    RRF --> RERANK[可选重排]
    RERANK --> CTX[上下文组装]
    CTX --> LLM[摘录 / Ollama / API / 本地模型]
    LLM --> VERIFY[引用与可验证性检查]
    VERIFY --> UI
```

主要目录：

```text
api/                    FastAPI 路由与鉴权
src/                    RAG、文档解析、检索、模型和 Agent
src/connectors/         GitHub、S3、飞书、Confluence 同步
src/kg/                 知识图谱与 GraphRAG
ui/web/                 Web 界面
ui/app.py               Streamlit 控制台
scripts/                启动、自检、入库、评估和运维脚本
config/config.yaml      主配置
data/                   文档、向量库、知识图谱和评估数据
tests/                  自动化测试
```

---

## 常用命令

| 命令 | 作用 |
| --- | --- |
| `python scripts/quickstart.py` | 检查环境并启动服务 |
| `python scripts/doctor.py` | 诊断启动与模型配置 |
| `python scripts/setup_onnx_embedding.py` | 下载本地向量模型 |
| `python scripts/ingest.py` | 命令行导入文档 |
| `python scripts/evaluate.py` | 运行检索与回答评估 |
| `python scripts/sync_connectors.py` | 同步外部数据源 |
| `python scripts/backup_scheduler.py` | 启动备份调度器 |
| `python scripts/soak_test.py --duration 2h` | 多副本认证长稳测试 |
| `python scripts/recovery_drill.py` | 隔离开关工作区备份恢复演练 |
| `python scripts/postgres_recovery_drill.py --env-file <env>` | PostgreSQL 备份恢复 RTO/RPO 演练 |
| `python scripts/ha_failover_drill.py --env-file <env>` | Redis Sentinel 故障切换演练 |
| `npm run test:e2e` | 运行浏览器端到端测试 |

环境变量、连接器、团队模式、备份恢复、监控和性能限制等配置说明，直接查看 `config/config.yaml`、`.env.example` 和 `k8s/README.md`。

---

## 已知限制

- 扫描件依赖 OCR，复杂排版可能需要更高的解析配置。
- 公网网页提取可能受到登录、付费墙、验证码或反爬机制影响。
- 多数搜索引擎接口会限流，失败时应更换引擎或稍后重试。
- 默认部署仍是单节点；多副本需要外部 PostgreSQL/pgvector、Neo4j、Redis，以及共享原文卷或 S3 兼容对象存储，并应使用独立的 `k8s/ha.yaml`。
- `docker-compose.ha.yml` 提供双 API 副本集成验证；真实 Kubernetes 故障切换仍需在目标集群执行。
- OIDC/SAML 与企业 SCIM 已有协议与回归测试，但上线前仍需和目标 IdP、目录服务做租户级互操作验收。
- Qdrant 已提供真实服务冒烟脚本；Qdrant Cloud、鉴权集群与跨地域一致性需按实际部署验证。
- 原始上传文件支持本地、RWX 共享文件和 S3 兼容对象存储；真实 S3/MinIO 权限、生命周期和跨区一致性仍需在目标环境验证。
- 工作区恢复会在服务重启前完成校验，本地前台进程需要手动重新启动。
- 外部连接器凭据不进入普通数据备份，恢复工作区后可能需要重新填写。
- 模型回答和 OCR 的质量取决于所选模型、原始文档清晰度和知识库资料覆盖范围。

---

## 开发

```bash
pip install -r requirements-dev.lock.txt
npm ci

ruff check src/ api/ scripts/ ui/
python -m compileall -q src api scripts ui
python scripts/audit_eval_datasets.py
npm run test:e2e
```

双远程仓库：

```bash
git remote -v
git push gitee main
git push origin main
```

---

## 许可证

本项目使用 [LICENSE](LICENSE) 中的许可证。
