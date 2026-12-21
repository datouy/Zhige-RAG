<div align="center">

# 知阁 · Zhige

**开箱即用的本地中文知识库 RAG 平台**

上传文档 → 自然语言提问 → 得到**带原文引用**的答案。

[GitHub](https://github.com/datouy/Zhige-RAG) · [Gitee](https://gitee.com/tokyi/Zhige-RAG) · [架构](#架构) · [快速开始](#快速开始) · [质量与可观测性](#质量与可观测性)

面向 **个人开发者** 与 **中小企业**。没有 GPU 也能跑。

`Python 3.10+` · `FastAPI` · `ChromaDB` · `BM25 + 向量 + RRF 混合检索` · `多模型后端`

</div>

<p align="center">
  <a href="docs/assets/zhige-demo-30s.mp4">
    <img src="docs/assets/zhige-demo-preview.gif" alt="知阁 30 秒演示：载入资料、带引用回答、点回原文与无依据拒答" width="100%">
  </a>
</p>

<p align="center">
  <strong>30 秒看完：</strong>载入示例资料 → 带引用回答 → 点回原始段落 → 资料不足时明确拒答
  ·
  <a href="docs/assets/zhige-demo-30s.mp4">观看完整 MP4</a>
</p>

> **轻量部署预设**：默认 `extractive + ONNX` 不需要生成式 LLM，也不依赖
> PyTorch、CUDA 或重排权重。文档、向量和检索结果留在本机；只有显式切换到
> `openai` 等远程后端时，选中的文本才会发送到对应服务。

---

## 为什么做知阁

搭一套能用的本地 RAG，通常卡在这三件事上：

1. **必须先搞定模型** —— 大部分开源方案默认要你预先下载 GB 级权重，没下完就跑不起来；
2. **没有 GPU 就废了** —— 本地小模型效果有限，而接云端 API 又要改一堆代码；
3. **文档进不来** —— 上传了 PDF，结果解析失败，或者检索出来答非所问。

知阁把这三件事作为**默认路径**解决：

- **默认无 LLM**：原文摘录 + 引用校验；需要生成式回答时再选本地权重 / Ollama / OpenAI 兼容 API；
- **Embedding 同样可走 Ollama 或 API** —— 这意味着**完全不装 torch（省 2~3 GB）、不需要显卡**也能跑完整链路；
- **检索用混合策略**（BM25 关键词 + 向量语义 + RRF 融合 + 可选重排），比单一向量检索稳得多；
- 上手前先跑 `scripts/doctor.py`，它会直接告诉你缺什么、模型通不通、该怎么修。

---

## 核心能力

| 能力 | 说明 |
|------|------|
| **混合检索** | BM25 关键词 + 稠密向量召回，RRF（K=60）倒数排名融合 |
| **重排序** | 可选 bge 交叉编码重排，或 **d1 决策重排**（`score` 原语，毫秒级）；带最低相关度过滤（抑制"带引用的编造"） |
| **d1 决策层** | 可选：用决策原语（`noul`/`choice`/`score`）增强**重排 / 意图路由 / Agent 工具调度 / 答案校验 / 检索充分性 / 差评分流 / 入库质检**七处；支持原生 d1-3B 或用现有本地模型模拟 |
| **扫描件 OCR** | 图片型 PDF（扫描件 / 拍照件 / 传真件）自动补 OCR，**混合型 PDF 逐页补齐** |
| **全网搜索与网页导入** | OpenSERP 聚合多搜索引擎；勾选候选后批量入库，也支持直接粘贴 URL；内置 SSRF 防护与浏览器渲染回退 |
| **增量数据源** | GitHub / S3 兼容存储 / 飞书 Wiki / Confluence，加密保存凭据、按游标增量同步，并支持 Webhook 触发 |
| **多知识库** | 按主题分库（人事制度 / 产品手册 / 客户合同），各自独立向量库，互不串数据 |
| **会话管理** | 会话列表 / 自动标题 / 历史回看 / 重命名 / 删除，问答持久化 |
| **知识图谱** | 可选 GraphRAG，支持 SQLite / Neo4j 双后端，含 Cypher 注入防护 |
| **引文可验证** | 答案标注来源片段，并校验引用覆盖率；PDF 引用展示页码、版面坐标和高亮页面预览 |
| **证据卡** | 每次回答展示可信状态、句子引用率、来源数、检索 / 首字 / 总耗时；拒答可直接补资料 |
| **检索调试台** | 管理后台逐层查看查询变体、向量 / BM25 双路名次、RRF 融合、相关度门槛、邻块扩展、重排、摘录证据门与冲突；只预演检索，默认不调用生成模型 |
| **团队协作** | 可选团队模式，内置 viewer / editor / admin 角色、知识库只读或可编辑共享、HttpOnly 会话；提供 SCIM 2.0 用户/组同步与组到知识库映射 |
| **质量闭环** | 差评分类与纠错、自动知识缺口、处理指派、审计和评估回归入口 |
| **决策闭环** | 事件自动检索并生成建议，动作提案与预检、多级审批、事件账本、SLA 升级、审批后 HTTP 执行、幂等回执、重试补偿和结果复盘 |
| **数字员工运营** | 岗位范围、班次、SLA、成本预算、AgentRun 输入/工具/耗时/token/成本台账，以及个人与组织运行指标 |
| **组织学习** | 业务结果自动生成复盘、评估样本、规则修订建议和知识缺口，形成“结果 → 规则/知识”回流 |
| **多 Agent 协作** | 最多 3 个岗位节点组成持久 DAG，可选独立经理 Agent 依赖汇总；支持并行节点、暂停恢复、租约恢复和 SSE 进度 |
| **MCP 治理** | 非管理员新增连接进入审批队列；可选容器沙箱、无网络、只读挂载和远程 Docker 主机执行 |
| **文档 ACL 模板** | 在知识库内复用文档可见分组与责任部门，入库时覆盖文档默认权限 |
| **安全备份** | 一键备份数据库、向量库、原文、评估集和知识图谱；环境与模型密钥不打包，恢复需二次确认并重启应用 |
| **多轮记忆** | 会话内短期记忆 + 跨会话长期记忆（支持显式"记住…"） |
| **Agent** | 内置 ReAct 多步推理与工具调用 |
| **多模型后端** | `local` / `ollama` / `openai`，LLM 与 Embedding 各自独立配置 |
| **双界面** | Web 前端（`ui/web`）+ Streamlit 控制台（`ui/`），共用同一套 REST API |
| **生产配套** | 限流、审计、Prometheus、健康/就绪探针、持久化工作流；集中式 pgvector/Neo4j/数据库任务状态可启用多副本与滚动升级 |

---

## 架构

```
                    ┌──────────────────────────────────────────┐
                    │  入口：Web 前端 (/)  ·  Streamlit (:8501)  │
                    │        REST API (:8000)  ·  WebSocket     │
                    └───────────────────┬──────────────────────┘
                                        │
                    ┌───────────────────▼──────────────────────┐
                    │  FastAPI（api/）                          │
                    │  限流 · 审计 · 身份（本地 / 可选团队）      │
                    └───────────────────┬──────────────────────┘
                                        │
        ┌───────────────────────────────▼───────────────────────────────┐
        │  RAG Pipeline（src/rag_pipeline.py）                          │
        │                                                               │
        │   查询 → 检索 ─┬─ 向量召回（ChromaDB）                        │
        │               └─ 关键词召回（BM25）                            │
        │                  ↓ RRF 融合 → 可选 Rerank                     │
        │               → 上下文组装（含图谱增强）→ 生成 → 引文校验      │
        └───────┬─────────────────────┬─────────────────────┬──────────┘
                │                     │                     │
        ┌───────▼────────┐   ┌────────▼────────┐   ┌────────▼─────────┐
        │ LLM 后端        │   │ Embedding 后端   │   │ 存储             │
        │ local/ollama/   │   │ local/ollama/    │   │ Chroma · SQLite  │
        │ openai          │   │ openai           │   │ Neo4j · Redis    │
        └─────────────────┘   └──────────────────┘   └──────────────────┘
                    ↑                     ↑
              src/llm_provider.py   src/embeddings_provider.py
              （零第三方依赖，标准库 HTTP + SSE）
```

---

## 快速开始

### 首次打开：先看它能做什么

首屏直接展示适用场景和可执行问题，不需要先阅读教程：

- 点击“看一次真实问答”，系统载入四篇制度、合同与产品资料并立即回答；
- 答案下方展示证据卡，来源可点回原始段落核对上下文；
- 选择“没有资料时明确拒答”示例，可直接确认系统不会编造答案；
- 点击“没帮助”填写正确结论或缺失资料，差评会进入管理员质量治理队列。

示例库可以重复打开，资料会进入正常文档台账，因此也能体验状态切换、重索引和删除。

### 0. 准备环境

```bash
# 二选一：GitHub 或 Gitee，代码内容保持同步
git clone https://github.com/datouy/Zhige-RAG.git
# git clone https://gitee.com/tokyi/Zhige-RAG.git
cd Zhige-RAG

python -m venv .venv
# Windows
.venv\Scripts\activate
# macOS / Linux
source .venv/bin/activate

# 一次装齐：服务 + 文档解析（PDF/Word/Excel/PPT/MD/TXT）+ 扫描件 OCR，不含 torch
pip install -r requirements.lock.txt
```

> 不确定缺什么就跑 python scripts/doctor.py，它会逐项告诉你。
> 本地生成式大模型、GPU 量化、重排、d1 决策等可选能力见文末「可选能力安装」。

### 1. 当前默认：无 LLM 本地模式

本项目当前的默认配置为 `llm.backend: extractive` + `embedding.backend: onnx`：

- 文档和向量全部留在本机；
- 中文 BM25 + 本地 BGE 向量 + RRF 混合检索；
- 回答直接从命中段落抽取原文，并给每一句加上来源编号；
- 不安装、不加载 Ollama、Qwen、PyTorch、Transformers 或 CUDA 模型运行时；
- 向量模型约 24 MB，在 CPU 上运行。

```bash
# 首次准备本地向量模型（约 24 MB）
python scripts/setup_onnx_embedding.py

# 验证无 LLM 链路
python scripts/doctor.py
```

> 文章总结、改写和自由生成不属于无 LLM 模式。它返回可核验的知识库原文；
> 对制度查询、产品手册、合同与报告摘录等场景更直接，也不会产生模型编造。

#### 可选路线 A —— 云端 API

在 `.env` 中填密钥：

```bash
OPENAI_API_KEY=sk-your-key-here
```

```yaml
# config/config.yaml
llm:
  backend: "openai"
  openai:
    model: "deepseek-chat"
    base_url: "https://api.deepseek.com/v1"
embedding:
  backend: "openai"          # 注意：Embedding 与 LLM 可分别设置
  openai:
    model: "text-embedding-3-small"
    base_url: "https://api.openai.com/v1"
```

其他常用的 OpenAI 兼容服务：

| 服务 | base_url | 对话模型示例 | 向量模型示例 |
|------|----------|--------------|--------------|
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` | — |
| 通义千问 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` | `text-embedding-v3` |
| 智谱清言 | `https://open.bigmodel.cn/api/paas/v4` | `glm-4-flash` | `embedding-3` |
| 硅基流动 | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` | `BAAI/bge-m3` |
| 本地 vLLM | `http://localhost:8000/v1` | 你部署的模型 | 你部署的模型 |

#### 可选路线 B —— 生成式本地模型

```bash
pip install "torch>=2.0,<2.5" "transformers>=4.40,<4.46" sentence-transformers   # 本地生成式大模型，约 2~3 GB
pip install bitsandbytes                                                         # 仅 NVIDIA GPU 4bit 量化
```

```yaml
# config/config.yaml
llm:
  backend: "local"
  local_files_only: false        # 首次设为 false 让它自动下载权重
embedding:
  backend: "local"
  local_files_only: false
```

> 需要文章级总结或改写时再启用。GTX 1650 4 GB 更适合 0.5B~1.5B 的量化模型，
> 7B 以上模型会明显变慢，且可能溢出到系统内存。

### 2. 环境自检

```bash
python scripts/doctor.py
```

逐项检查 Python 版本、依赖、模型是否真的可用（Ollama 通不通 / API Key 配没配 / 本地权重在不在）、
端口占用、代理影响，并对每个 ❌ 给出**可直接执行**的处理建议。

### 3. 启动

一条命令搞定（检查 → 缺依赖提示 → 起服务）：

```bash
python scripts/quickstart.py
```

或者分步来：

```bash
python scripts/start_all.py      # Windows 也可双击 start.bat
```

启动后：

| 入口 | 地址 |
|------|------|
| Web 前端 | http://localhost:8000 |
| Streamlit 控制台（可选） | http://localhost:8501 |
| API 文档（Swagger） | http://localhost:8000/docs |

日志：`logs/backend.log`、`logs/frontend.log`

### 4. 全网搜索与批量导入

知阁通过自托管的 [OpenSERP](https://github.com/karust/openserp)
（MIT License）聚合 Google、Bing、百度、DuckDuckGo、Yandex 和 Ecosia。
搜索结果会返回结构化候选，勾选后每篇网页作为独立后台任务抓取正文、分块并写入当前知识库。

Windows 本地模式会自动安装并启动固定版本 OpenSERP；也可以手动管理：

```powershell
pwsh -File scripts/openserp.ps1 install
pwsh -File scripts/openserp.ps1 start
pwsh -File scripts/openserp.ps1 status
pwsh -File scripts/openserp.ps1 stop
```

`start.bat` 和 `python scripts/start_all.py` 在 `WEB_SEARCH_ENABLED=true` 时会自动启动
OpenSERP。原生二进制与日志存放在 `.openserp/`，该目录不会进入 Git。

Docker Compose 会基于 OpenSERP `0.8.22` 官方发布包校验 SHA256 后构建本地轻量镜像，
并提供 `http://openserp:7000` 供 API 与 worker 使用：

```bash
docker compose up -d openserp
```

界面操作：点击左侧“导入网页” → 输入关键词并选择多引擎聚合或单个引擎 → 搜索 →
勾选结果 → “导入所选”。也可以在弹窗底部直接粘贴网址。单次最多提交 20 个网页。

相关 API：

| 方法 | 路径 | 作用 |
|------|------|------|
| GET | `/api/v1/web/search/status` | 检查 OpenSERP 与各引擎状态 |
| POST | `/api/v1/web/search` | 搜索公开网页并标记当前知识库已有来源 |
| POST | `/api/v1/ingest/urls` | 最多提交 20 个候选，分别创建后台入库任务 |
| GET | `/api/v1/ingest/jobs/{job_id}` | 查询单篇网页的抓取、分块与写入进度 |

网页入库优先使用内置 SSRF 防护抓取器；页面没有可用正文、内容过短或静态抓取失败时，
再使用 OpenSERP 的 HTTP / 浏览器渲染提取。重定向到内网或保留地址仍会被拒绝。

---

## 界面

默认仍是**本地模式，无需登录**。团队模式只通过环境变量显式开启，不会改变单机用法。

- **地址**：http://localhost:8000
- **能力**：多知识库切换 · 会话列表与历史回看 · 文件上传 · 全网搜索与批量网页导入 ·
  **界面上切换模型** · 流式问答 · 证据卡 · 引用溯源 · Agent 模板 · 管理后台
- 数据默认归属一个固定的「本地用户」，并给予不限额度 —— 这是你自己的机器。

### 我的智能组织

顶部模式菜单切换到“我的智能组织”后，可以在同一工作区完成数字员工查看、组织架构核对、
任务办理和人工审批：

- **我的员工**：按姓名、部门和在岗状态筛选；卡片展示近 30 天办理次数、在办事项、部门资料量和
  最近一次履职摘要。员工档案中的“最近办理记录”只展示当前用户可见的运行记录，不跨用户泄露任务文本。
- **组织架构**：展示决策层、高层领导、中层领导和基层员工四层，以及 7 个部门、岗位职责、
  汇报关系和人工审批边界。
- **任务办理**：展示公司任务的四层节点、当前进度、待确认事项、任务控制和关联证据；
  累计任务会明确区分已确认、待确认和已取消，待审批结果不会提前算作办理完成。
- **待我审批**：统一汇总公司任务产生的审批和决策工作台的独立事项。列表优先显示超期、当前用户
  可处理和较高风险的事项，并标明来源、当前审批步骤、等待你处理或等待他人处理。

审批详情会展示待决定的问题、业务背景、影响范围、关键依据、建议方案和审批链。批准、要求补充和
不批准仍由后端校验角色、职责分离、风险等级和指定审批人；合同、付款、生产发布、对外承诺和真实
业务系统写入不会因为一次页面点击而自动放行。页面时间按浏览器时区显示，本地桌面和移动端均适配。

### 可选团队模式

需要多人协作时，在 `.env` 中设置：

```bash
ZHIGE_AUTH_MODE=team
# 生产环境建议再设置一次性初始化令牌
# ZHIGE_BOOTSTRAP_TOKEN=change-me
```

重启后首次访问会进入管理员初始化页。系统会接管已有本地知识库，之后可创建
`viewer`、`editor`、`admin` 三类成员，并逐个知识库设置只读或可编辑共享。
密码使用 PBKDF2 哈希，数据库只保存会话令牌摘要；Cookie 为 HttpOnly，Bearer
令牌仍可用于 API 客户端。停用账号或修改密码会吊销该账号现有会话。

> 本地模式继续兼容不携带 Token 的 REST / WebSocket 请求，也不会注册旧版
> `/api/v1/auth/*` 接口；团队入口统一在 `/api/v1/team/*`。

### 在界面上换模型

左下角 **模型设置** → 选后端 → 填地址 → **测试连接** → 保存，**立即生效，不用重启**。

对话模型与向量模型可以分别设置：

| 后端 | 适用 | 需要什么 |
|------|------|----------|
| `extractive` | **当前默认**，稳定、可核验 | 无（直接返回知识库原文） |
| `onnx` | **当前默认向量后端**，CPU 推理 | 约 24 MB BGE 模型，无 torch |
| `local` | 完全离线、数据不出内网 | 装 torch / transformers、下载权重 |
| `ollama` | 需要生成式回答且接受 Ollama | 安装 Ollama + 拉取模型（可选） |
| `openai` | 用云端 API（DeepSeek / 通义 / 智谱 / vLLM…） | 一个 API Key |

界面的改动写在 `config/local_overrides.yaml`，**不会动 `config/config.yaml`**，
所以那份带注释的配置始终干净；删掉 overrides 文件即可恢复。

> 优先级：**环境变量 > 界面设置 > config.yaml**。
> 若某项已被环境变量指定，保存时界面会明确提醒你（避免"点了保存却没生效"的困惑）。

### 增量数据源

左下角 **模型设置 → 增量数据源** 可以配置 GitHub、S3/MinIO、飞书 Wiki 和
Confluence。连接器会保存上一次扫描状态，只重新解析和嵌入发生变化或新增的文档；
远程删除的资料也会同步删除对应分块。凭据整体使用 Fernet 加密保存，接口仅返回
脱敏后的 `***`。

常用配置示例：

```json
{"repo":"owner/repository","branch":"main","path":"docs","max_files":50}
```

```json
{"bucket":"knowledge","prefix":"policies/","endpoint_url":"https://minio.example.com","region":"us-east-1","max_files":100}
```

```json
{"app_id":"cli_xxx","app_secret":"...","space_id":"wikcn_xxx","max_documents":100}
```

```json
{"base_url":"https://example.atlassian.net/wiki","space":"DOCS","username":"me@example.com","api_token":"...","max_pages":100}
```

自动同步可交给任意调度器调用：

```bash
python scripts/sync_connectors.py --all
python scripts/sync_connectors.py --id <connector-id> --force
```

Kubernetes 提供 `k8s/connector-sync-cronjob.yaml`，默认每小时执行一次。

---

## d1 决策层（可选加速与增强）

参考 **Liquid AI d1 决策模型**：不做逐 token 生成，而是**单次前向**直接输出决策
（毫秒级、0 输出 token、无格式崩塌）。知阁把它的三种原语接到七个环节：

| 环节 | 原语 | 作用 |
|------|------|------|
| 检索重排 | `score` | 给每个候选分级打分，替代/补充 bge 交叉编码器 |
| 意图路由 | `choice` | 在正则规则之上做语义意图判定 |
| Agent 工具调度 | `choice` | 预选该调哪个工具，替代脆弱的 `Action:` 文本解析 |
| 答案校验 | `noul` + `score` | 语义接地判定 + 质量分级，补齐规则抓不到的"换说法编造" |
| 检索充分性 | `noul` | 片段明显答不了就直接拒答，**省下一次生成**、避免硬编 |
| 差评自动分流 | `choice` | 差评自动归因到处理组（对应"工单分流到业务组"） |
| 入库质检/合规 | `score` + `noul` | 语义质量分级 + 涉黄涉暴/违规判定 |

**默认全关**，开启后逐环节独立生效。两种后端：

- `backend: "llm"`（默认）—— 用你现有的 LLM（本地 Qwen / Ollama / 云端）模拟，
  **不装 torch、不下载新权重**；
- `backend: "d1"` —— 原生加载 `LiquidAI/d1-3B`（需按「可选能力安装」装 d1 依赖），
  真正的单次前向，最快最稳。

```yaml
decision:
  enabled: true
  backend: "llm"        # llm | d1 | auto | none
  query_route: { enabled: true }
  tool_select: { enabled: true }
  verify:      { enabled: true }
  retrieval_sufficiency: { enabled: true }   # 检索不足 → 跳过生成直接拒答
  feedback_route:        { enabled: true }   # 差评自动归因
reranker:
  enabled: true
  backend: "d1"         # bge | d1 | auto
data_quality:
  ingest_guard:
    enabled: true       # 入库语义质检 + 合规判定
    action: "flag"      # flag=只打标；drop=拦截低质/可疑块
```

> 详细设计、取舍与授权提醒见 `config/config.yaml` 的 `decision` 段。

> **开启前值得知道的一点**：`backend: llm` 是用生成式模型**模拟**决策，它本身仍是
> 一次自回归调用 —— 加一处决策就多一次生成的等待。所以默认全关是有意为之。
> 想真正拿到 d1 的毫秒级收益，要么用 `backend: d1`（需自备权重），要么只开那些
> **能省掉一次生成**的环节（`retrieval_sufficiency`、`query_route`）—— 这两处是
> 「多花一次短决策、少花一次长生成」，净赚。

## 决策闭环

问答反馈证明“回答是否有用”，决策案例进一步记录组织是否能把 AI 建议转成可追溯的
业务结果。Web 与 Streamlit 都提供决策工作台；业务事件可自动经过知识检索、建议生成、
多级审批、业务执行和结果复盘。每个案例包含决策类型、责任人、风险等级、金额、可见范围、
审批链快照、证据、候选方案、SLA、逐次事件、执行回执、结果指标和成本。

执行方式分为四类：`auto` 自动执行、`assisted` AI 辅助人工、`manual` 人工独立决策、
`blocked` 禁止自动执行。高风险和关键风险案例始终要求人工复核；关键风险案例只允许管理员复核。
系统默认执行职责分离，创建人不能审批自己创建的案例（管理员显式例外）；金额与风险阈值会
扩展审批链。审批支持批准、拒绝和要求补充，补充后可重新提交。

| 方法 | 路径 | 作用 |
|------|------|------|
| POST | `/api/v1/decision-cases` | 创建决策案例 |
| POST | `/api/v1/decision-cases/intake` | 从业务事件自动检索知识、生成证据/建议并创建案例 |
| GET | `/api/v1/decision-cases` | 按状态、风险、执行方式、可见范围和逾期状态查询 |
| GET | `/api/v1/decision-cases/summary` | 查看待复核、逾期、执行结果等指标 |
| GET | `/api/v1/decision-cases/metrics` | 建议采纳率、人工改写率、误批准率、返工率、时延和成功率 |
| GET | `/api/v1/decision-cases/{id}` | 查看证据、审批链、执行回执与事件账本 |
| PATCH | `/api/v1/decision-cases/{id}` | 修改证据、方案、SLA 或执行载荷并写入事件账本 |
| POST | `/api/v1/decision-cases/{id}/review` | 批准、拒绝或要求补充；支持多级审批与代理审批 |
| POST | `/api/v1/decision-cases/{id}/resubmit` | 补充材料后重新提交 |
| GET | `/api/v1/decision-cases/{id}/events` | 还原完整案例历史 |
| POST | `/api/v1/decision-cases/{id}/execute` | 通过配置的业务适配器执行，支持异步队列 |
| POST | `/api/v1/decision-cases/{id}/preflight` | 不写业务系统，校验审批、适配器、载荷、幂等和高风险补偿 |
| GET | `/api/v1/decision-cases/{id}/action-proposal` | 查看与审批绑定的结构化动作提案、参数、证据、幂等和补偿状态 |
| POST | `/api/v1/decision-cases/{id}/compensate` | 调用补偿动作 |
| POST | `/api/v1/decision-cases/{id}/outcome` | 记录执行结果与业务指标 |
| GET | `/api/v1/organization-learning` | 查看复盘、评估样本、规则建议和知识缺口 |
| GET | `/api/v1/workflow/tasks` | 查看持久化任务、重试与死信状态 |

### 持久化数字员工 DAG

单次同步协作继续保留在 `decision-cases/intake`；需要跨请求进度、暂停恢复或经理汇总时使用：

| 方法 | 路径 | 作用 |
|---|---|---|
| POST | `/api/v1/company-workflow/runs` | 公司四层工作流入口：生成四层 DAG 并关联决策案例 |
| POST | `/api/v1/collaboration-runs` | 创建最多 3 个岗位节点，可附加 1 个经理 Agent 节点 |
| GET | `/api/v1/collaboration-runs` | 查看协作清单、节点依赖和进度 |
| GET | `/api/v1/collaboration-runs/metrics/summary` | 协作成功率、活跃/暂停数、平均时长、案例执行和结果指标 |
| GET | `/api/v1/collaboration-runs/{id}` | 查看每个节点、AgentRun、证据、错误和案例关联 |
| POST | `/api/v1/collaboration-runs/{id}/{start|pause|resume|retry|cancel}` | 启停、恢复、重试和取消 |
| GET | `/api/v1/collaboration-runs/{id}/events/stream` | 订阅跨请求 SSE 进度 |

普通岗位节点的依赖为空，可并行认领；经理节点依赖全部岗位结果。每完成一个节点就
提交数据库检查点和 AgentRun 关联，进程重启后由工作流租约恢复。DAG 完成后生成同一个
正式决策案例，继续经过审批、预检、业务执行、回执和结果回流。

建议先用于合同例外、制度例外、订单异常和客户续约等场景，并用决策时延、人工接管率、
返工率和结果成功率衡量效果。

业务执行不把订单、CRM、采购或合同系统写死在案例代码里，而是通过 `decision.execution.adapters`
配置 HTTP 适配器。URL、令牌等环境变量化的连接配置不落数据库；每次请求会携带固定的
`Idempotency-Key`，并保存去敏后的状态码和业务回执。后台任务对传输失败指数退避重试，
适配器可配置补偿端点。

```yaml
decision:
  execution:
    default_adapter: order_system
    adapters:
      order_system:
        url: "${ORDER_API_URL:-}"
        compensation_url: "${ORDER_COMPENSATION_URL:-}"
        method: POST
        headers:
          Authorization: "Bearer ${ORDER_API_TOKEN:-}"
  sla:
    scan_interval_seconds: 60
    reminder_minutes: 60
    escalation_minutes: 60
    manual_after_level: 1
```

SLA 扫描会创建持久化提醒任务、记录升级事件、把逾期自动案例转为人工处理，并按配置抄送
管理员。通知通道使用 `ZHIGE_DECISION_NOTIFICATION_WEBHOOK`，可接飞书、企微、Slack 或内部消息网关。

## 数字员工与组织学习

保存 Agent 已扩展为数字员工岗位，包含岗位编码、部门、服务范围、班次、SLA、升级路径和
日/月 token、成本预算。每次运行写入 `AgentRun` 与成本台账，记录输入、输出、证据、工具调用序列、
耗时、token、模型、成本、失败原因和人工接管。相关接口：

公司层面的四层治理模型定义在
[`config/company_operating_model.json`](config/company_operating_model.json)，完整说明见
[`docs/COMPANY_OPERATING_MODEL.md`](docs/COMPANY_OPERATING_MODEL.md)。模型按决策层、高层、
中层和基层组织 7 个部门，并规定客户任务受理、定责、项目设计、任务派发、基层执行、中层验收、
打回返工、高层汇报、人工审批和复盘回流。执行校验：

可直接打开 [`docs/company-architecture.html`](docs/company-architecture.html) 查看组织图、
任务流转和标准交付契约。

```powershell
.\.venv\Scripts\python.exe scripts/validate_company_model.py
```

| 方法 | 路径 | 作用 |
|------|------|------|
| GET | `/api/v1/organization` | 汇总公司治理模型、7 个部门、38 个在岗岗位、部门知识库与公司任务指标 |
| POST | `/api/v1/company-workflow/runs` | 按四层公司 DAG 创建客户任务，自动定责、派发、执行并进入人工审批 |
| GET | `/api/v1/agent-runs` | 查询运行台账 |
| GET | `/api/v1/agent-runs/{id}` | 查看一次完整运行 |
| GET | `/api/v1/agent-runs/metrics/summary` | 运行成功率、P95、token、成本和接管率 |
| GET | `/api/v1/agents/{id}/metrics` | 单个数字员工运营指标 |
| POST | `/api/v1/agent/team/chat` | 统一团队入口：查询员工目录，或按岗位范围让员工自动认领并回答 |

`agent/team/chat` 默认用于普通团队问答：管理类问题直接返回员工名单；业务问题会结合岗位能力词、
岗位声明的正向样例、字符/词元能力向量、跨部门触发词和任务权限进行混合路由，最多选择 3 位
员工。路由置信度不足时只追问一个关键信息，不会随便启动员工。员工分别使用各自知识库回答后，
经理汇总层会保留证据、分歧和待审批项，并明确 `ready_for_human_review`、`needs_more_work` 或
`blocked` 完成状态。该入口不会自动创建正式决策案例，也不会执行外部写操作；需要正式审批、SLA
或执行回执时仍进入 `decision-cases/intake`。

预算耗尽或不在班次时，运行会被拒绝。决策完成后，后台任务会自动生成复盘、评估样本、
规则修订建议；资料不足或结果失败时同时创建知识缺口。

岗位可以通过声明式 JSON 幂等部署。每个文件定义岗位提示词、任务范围、知识库、
班次、SLA、预算、升级路径、内置工具和 MCP 工具白名单：

```powershell
.\.venv\Scripts\python.exe scripts/provision_digital_employee.py `
  config/digital_employees/algorithm_engineer.json `
  --repository-root F:\project\Dtou\agent\ChineseRAGKB
```

`--dry-run` 只发现工具并校验配置，不写入数据库。首个生产岗位模板是
`config/digital_employees/algorithm_engineer.json`，配套 Git、受限网页抓取 MCP 和
大厂岗位对标说明见 `config/digital_employees/README.md`。

最小数字员工团队还包括产品经理与财务风险官。默认先部署职责问答能力，不连接 MCP；
三个岗位分别绑定独立知识库，协作意见保留到同一个决策案例，最终责任仍由人工负责人承担：

```powershell
# 只校验，不写数据库
.\\.venv\\Scripts\\python.exe scripts/provision_digital_team.py --dry-run

# 部署产品经理、算法工程师、财务风险官
.\\.venv\\Scripts\\python.exe scripts/provision_digital_team.py

# 岗位 MCP 完成审批后，再显式启用
.\\.venv\\Scripts\\python.exe scripts/provision_digital_team.py --with-mcp
```

岗位契约、动作成熟度和 MCP 开放顺序见
`config/digital_employees/README.md`。员工默认仍只检索、分析并形成行动提案；
业务写入必须通过配置化 HTTP/MCP 适配器、审批后预检、幂等回执和补偿端点。
生产配置、预算调整、合同签署、付款、发布和对外承诺必须保留人工审批。

可运行隔离业务闭环验证：

```powershell
.\\.venv\\Scripts\\python.exe scripts/e2e_collaboration_business_loop.py
```

脚本使用独立 SQLite 和本地参考 HTTP 业务系统，实际执行“任务 DAG → 经理汇总 → 两级审批 →
预检 → HTTP 写请求 → 业务回执 → 结果指标 → 复盘/评估样本/规则建议”。参考回执证明平台
写链路可用，但客户系统仍必须用真实 URL、鉴权、业务参数和验收人完成上线验收。

完整的虚构企业演练使用北辰云科技客户成功部的低风险 FAQ 草稿更新场景，同时验证当前
配置的真实模型、OIDC/SCIM、审批回执、补偿和通知网关：

```powershell
.\\.venv\\Scripts\\python.exe scripts/simulate_enterprise_acceptance.py
```

演练结果写入 `data/eval/enterprise_acceptance_simulation_20261214.json` 和
`docs/ENTERPRISE_ACCEPTANCE_SIMULATION.md`。报告明确区分“隔离环境已通过”和“客户必须提供”
的证据，不代表客户生产系统已验收。

PostgreSQL 多 worker 演练要求 `DATABASE_URL` 指向测试库，且应先执行 Alembic 迁移：

```powershell
.\\.venv\\Scripts\\python.exe scripts/rehearse_postgres_workers.py --tasks 60 --workers 3
```

脚本并发启动独立 worker，以数据库结果核对每个任务只完成一次，并注入僵死租约验证恢复。
它验证共享任务状态和连接池，不把本地 Chroma/SQLite 图谱自动变成 pgvector/Neo4j 高可用部署。

岗位可声明 `response_policy`，为简单查询和复杂方案分别设置中文字符上限；API 会把
上限转换为本次请求的生成 token 预算并在返回前执行结构边界截断。AgentRun 的
`timings` 同时记录总耗时、每轮 LLM 耗时、工具耗时和未归类开销，便于持续做 P95 门禁。

部署后可执行生产基线审计；岗位、知识库、任务范围、验收契约、SLA、预算、班次、
升级路径、MCP 审批和运行指标任一项不合格都会返回非零退出码：

```powershell
.\.venv\Scripts\python.exe scripts/audit_digital_employee.py --role-code algorithm-engineer
```

`data/eval/decision_benchmark_v1.jsonl` 提供决策场景基准模板；
`scripts/evaluate_decisions.py` 输出业务决策与数字员工运营指标，可用于定期门禁：

```bash
python scripts/evaluate_decisions.py \
  --min-success-rate 0.85 \
  --min-adoption-rate 0.75
```

## 可选能力安装

默认 `requirements.lock.txt` 已覆盖开箱即用能力（服务、文档解析、扫描件 OCR）。以下能力默认不装，需要时再单独安装：

- 本地生成式大模型（llm.backend: local，完全离线）：pip install "torch>=2.0,<2.5" "transformers>=4.40,<4.46" sentence-transformers；NVIDIA 4bit 量化再加 pip install bitsandbytes。
- 重排模型（reranker.backend: bge）：pip install FlagEmbedding。
- d1 决策模型（decision.backend: d1）：pip install "torch>=2.0" "transformers>=5.14" accelerate safetensors（约 6 GB 权重，注意 Liquid AI 授权）。
- Streamlit 调试控制台：pip install "streamlit>=1.32,<1.40"。

## 关键配置

`config/config.yaml` 中改动最频繁的项：

| 配置项 | 作用 | 建议 |
|--------|------|------|
| `llm.backend` | 回答方式：`extractive` / `local` / `ollama` / `openai` | 当前为 `extractive` |
| `embedding.backend` | 向量模型来源：`onnx` / `local` / `ollama` / `openai` | 当前为 `onnx` |
| `retrieval.top_k` | 召回片段数 | 默认 4；资料多可调至 6~10 |
| `reranker.enabled` | 交叉编码重排 | 当前关闭，避免 3.2 GB 模型常驻 |
| `knowledge_graph.enabled` | 知识图谱增强 | 需要实体关系推理时开启 |
| `text_splitter.chunk_size` | 分块大小 | 中文 300~500 较合适 |
| `memory.enabled` | 多轮对话记忆 | 默认开启 |
| `ZHIGE_AUTH_MODE` | `local` / `team` | 默认 `local`，团队协作时改为 `team` |
| `ZHIGE_COOKIE_SECURE` | 团队 Cookie 是否仅走 HTTPS | HTTPS 部署设为 `1` |
| `ZHIGE_SCIM_TOKEN` | SCIM 2.0 Bearer token（至少 16 字符） | 企业目录同步时设置 |
| `ZHIGE_OIDC_AUTHORIZATION_ENDPOINT` | OIDC 授权端点 | 配置后显示组织 SSO 登录 |
| `ZHIGE_OIDC_TOKEN_ENDPOINT` | OIDC token 端点 | 与授权端点一起设置 |
| `ZHIGE_OIDC_USERINFO_ENDPOINT` | OIDC userinfo 端点 | 读取邮箱、部门与角色 claims |
| `ZHIGE_OIDC_CLIENT_ID` / `ZHIGE_OIDC_CLIENT_SECRET` | OIDC 客户端凭据 | 由身份平台分配 |
| `ZHIGE_OIDC_REDIRECT_URI` | SSO 回调地址 | 指向 `/api/v1/auth/oidc/callback` |
| `ZHIGE_DECISION_NOTIFICATION_WEBHOOK` | 决策 SLA/审批通知 webhook | 可接飞书、企微、Slack 或内部网关 |
| `ZHIGE_TIMEZONE` | 数字员工班次和日/月预算时区 | 默认 `Asia/Shanghai` |
| `MCP_SESSION_POOL_ENABLED` | 复用同一 MCP 工具的 stdio 会话 | 默认 `1`，降低冷启动延迟 |
| `MCP_SESSION_POOL_SIZE` | 每个 MCP 服务保留的空闲会话数 | 默认 `2` |
| `MCP_SANDBOX_MODE` | `auto` / `container` / `process` | 默认优先容器；团队模式拒绝 host process |
| `INGEST_JOB_BACKEND` | `json` / `database` | 多副本时使用 `database` |
| `ZHIGE_SESSION_DAYS` | 团队会话有效天数 | 默认 7 |
| `ZHIGE_BACKUP_MAX_MB` | 备份包大小上限 | 默认 2048 MB |
| `ZHIGE_RESTORE_MAX_MB` | 恢复包解压后大小上限 | 默认 4096 MB |
| `WEB_SEARCH_ENABLED` | `true` / `false` | 是否启用 OpenSERP 全网搜索 |
| `OPENSERP_BASE_URL` | OpenSERP 服务地址 | 本机默认 `http://127.0.0.1:7000` |
| `OPENSERP_TIMEOUT` | OpenSERP 请求超时秒数 | 默认 30 |

**用环境变量覆盖（容器化推荐，不必改配置文件）：**

```bash
LLM_BACKEND=extractive             # 无生成式 LLM
EMBEDDING_BACKEND=onnx             # 本地 CPU 向量
# 需要云端后端时再启用：
# OPENAI_BASE_URL=https://api.deepseek.com/v1
```

> 切换 Embedding 模型会改变向量维度。非 `local` 后端会自动为 collection 追加
> "后端+模型"指纹，避免与旧向量混库。

### 稳定性 / 性能相关环境变量

除上面的功能开关外，以下开关用于在高并发或资源受限时稳住服务。它们都有保守默认值，
本地单机一般无需修改；单节点容器化部署可结合 worker 数按需调整。

| 变量 | 默认 | 作用 |
|------|------|------|
| LLM_MAX_CONCURRENT | 5 | 同时进行生成式 LLM 调用的上限（背压，防并发击穿） |
| LLM_MAX_QUEUE | 64 | LLM 调用排队上限；超出即拒绝 |
| LLM_QUEUE_TIMEOUT | 120 | LLM 调用排队等待超时（秒） |
| RATE_LIMIT_STORAGE_URL | 空=内存 | 限流计数存储；同一节点多 worker 部署指向 redis://... |
| REDIS_URL | 空 | Redis 地址（RATE_LIMIT_STORAGE_URL 未设时作为回退） |
| CACHE_STORAGE_URL | 空=进程内 | 检索/答案共享缓存存储；多 worker 部署指向 redis://...（回退 REDIS_URL） |
| HEALTH_CACHE_TTL | 5 | 健康检查结果缓存秒数，避免探针穿透下游 |
| READY_TIMEOUT_SECONDS | 10 | 就绪探针（/api/ready）硬超时，防止依赖卡死 |
| INGEST_MAX_PENDING | 100 | 异步入库排队上限；超出拒绝新任务（背压） |
| RAG_CHROMA_CACHE_MAX | 32 | 进程内缓存的 Chroma 实例上限（LRU，防多知识库涨内存） |

健康探针分工：

- GET /api/health/live：轻量存活探针，只证明进程/事件循环存活，不碰 DB/Redis/Chroma/磁盘，适合 livenessProbe 或外部高频监控。
- GET /api/health：全量体检（DB / Chroma / LLM 配置 / 磁盘 / 内存 / Redis / 存储），带 TTL 缓存。
- GET /api/ready：就绪探针，只查 DB + Chroma，带 READY_TIMEOUT_SECONDS 硬超时。
- GET /api/v1/system/capabilities：机器可读的回答能力、数据边界、外部依赖、企业功能和部署拓扑。

---

## 质量与可观测性

### 健康与就绪检查

```bash
curl http://127.0.0.1:8000/api/health/live   # 进程存活
curl http://127.0.0.1:8000/api/health        # 完整依赖体检
curl http://127.0.0.1:8000/api/ready         # DB + Chroma 就绪
```

`/api/health` 会根据实际后端展示 LLM 模型与地址，API Key 只返回是否配置；
磁盘检查跟随工作区所在磁盘。存储层会单独报告孤儿 collection，清理前可先用
`dry_run=true` 预览。

### 检索调试台

打开左下角 **模型设置 → 管理后台 → 检索调试**，输入真实业务问题后可以逐层核对：

- 查询变体：原问、去填充词、复杂问题拆解各自召回了什么；
- 双路召回：每个候选的向量名次 / 分数与 BM25 名次 / 分数，以及 RRF 融合名次；
- 拦截原因：最低语义或关键词门槛、重排门槛、邻块扩展与检索充分性；
- 回答前证据门：摘录模式下直接复用真实回答的词面覆盖 / 语义补判判定，提前知道会不会拒答；
- 冲突提醒与来源定位：来源、页码、章节、片段原文，并可一键把问题带回问答框。

调试链路复用真实检索实现，遵守与问答相同的知识库角色、ACL、状态过滤和租户配额，返回前只保留诊断所需的最小元数据（不返回 ACL 分组、PDF 坐标等内部字段）。默认跳过可选的 HyDE 模型扩展，不生成答案；需要检查 HyDE 路径时可向 API 传 `include_hyde=true`。

```bash
curl -X POST http://127.0.0.1:8000/api/v1/retrieval/inspect \
  -H "Content-Type: application/json" \
  -d '{"query":"一线城市住宿标准是多少？","top_k":4}'
```

响应包含 `decision`（是否进入回答阶段及原因）、`answer_gate`（摘录证据门）、
`trace`（查询变体 / 分路召回 / RRF / 门槛 / 邻块 / 融合）与 `reranked`（最终证据）。
页面示例：`docs/assets/retrieval_lab_desktop_20261221.png`、
`docs/assets/retrieval_lab_blocked_20261221.png`、`docs/assets/retrieval_lab_mobile_20261221.png`。
完整的企业产品对标与优先级见 [`docs/ENTERPRISE_RAG_BENCHMARK.md`](docs/ENTERPRISE_RAG_BENCHMARK.md)。

### 检索与回答评估

当前 CI 运行 191 项 Python 回归测试，覆盖率下限为 39%，并另跑 8 个 Chromium
浏览器 E2E；任何一项失败都会阻断发布。

固定评估流程会先在隔离工作区创建专用评测库。来源文件缺失、集合选错或数据
与评估集漂移时直接失败，不再产生“0 指标但流水线通过”的结果：

```bash
# 创建固定语料库
python scripts/seed_eval_corpus.py

# 检索指标：Recall、HitRate、NDCG、MRR、证据覆盖率
python scripts/evaluate.py \
  --dataset data/eval/enterprise_readiness_v1.jsonl \
  --retrieval-only \
  --kb-name "可信问答示例（评测）" \
  --min-source-coverage 1 \
  --fail-on-source-mismatch \
  --no-archive

# 完整链路：同时调用当前回答后端并校验拒答与引用
python scripts/evaluate.py \
  --dataset data/eval/enterprise_readiness_v1.jsonl \
  --kb-name "可信问答示例（评测）" \
  --fail-on-source-mismatch \
  --no-archive
```

门禁会检查可回答样本数、hard 样本数、拒答样本数、检索覆盖率、可验证率和
应答题误拒率。CI 会用 42 条 `enterprise_readiness_v1` 做快速回归，再用独立的
16 条 `enterprise_holding_out_v1` 做留出集门禁。仓库还包含 150 条公开企业开发集和
50 条公开企业留出集；它们需要先导入对应 GitLab Handbook 语料后再运行。
`data/eval/manifest.json` 记录每个集合的来源、样本数和适用范围。

这些固定集合只能证明已知场景没有回归，不能代表客户全部私有语料。上线前必须用
客户自己的文档和真实问法重新标注，并至少保留一份未参与调参的留出集。

### 真实 HTTP 压测

```bash
python scripts/load_test.py --base-url http://localhost:8000 --requests 150
```

脚本输出状态码分布、P50/P95/P99、错误率与吞吐。搜索接口有 `60/minute`
限流；提高请求量时，`429` 会单独计入 `rate_limited_rate`，不计入服务故障率。

---

## Docker 部署

提供两个镜像：

| 镜像 | 依赖 | 体积 | 适用 |
|------|------|------|------|
| `Dockerfile.lite` | 不含 torch | ~1 GB | **默认推荐**：extractive + ONNX，也可切换 Ollama / 云端 API |
| `Dockerfile` | 含 torch | ~10 GB | 需要在容器内做本地推理 |

```bash
cp .env.example .env
# 必填一项：
#   POSTGRES_PASSWORD=<强口令>

docker compose up -d
```

compose 默认配置为 `LLM_BACKEND=extractive` + `EMBEDDING_BACKEND=onnx`，
不需要宿主机上的 Ollama，也不需要 GPU。

Compose 同时启动固定版本 OpenSERP。API 与入库 worker 通过容器网络访问
`http://openserp:7000`；宿主机只映射 `127.0.0.1:7000`，不会对公网直接暴露搜索服务。

数据库口令通过 `POSTGRES_PASSWORD` 注入：未设置时 compose 会直接报错退出，
而不是静默用弱口令启动。

Kubernetes 清单见 `k8s/`。

### 生产边界

当前正式支持的是**单节点生产**。Chroma 向量库、知识图谱和部分运行状态仍是
本地单写存储，因此 Kubernetes 使用 `Recreate` 更新策略并固定单副本；发布时会
有短暂中断，不支持多副本滚动升级或横向扩容。`/api/health` 会明确返回
`deployment.ha_supported=false`，避免监控系统误判为高可用部署。

代码保留了 pgvector 适配层，但集中式图谱、跨节点任务锁和 pgvector 端到端回归
尚未形成正式发布路径，不能仅切换一个配置项就宣称可多副本运行。

`/api/v1/system/capabilities` 会把当前拓扑、单写存储原因、恢复方式和各外部依赖
边界一并返回。若显式设置 `ZHIGE_DEPLOYMENT_MODE=ha`，而本地单写状态尚未迁移，
服务会拒绝启动，避免监控和发布流程误报高可用。

---

## 项目结构

```
Zhige-RAG/
├── api/                     FastAPI 服务
│   ├── main.py              应用装配（中间件 / 路由 / 生命周期）
│   ├── deps.py              单例与共享依赖（模型、向量库、Pipeline）
│   └── routes/              各业务路由（含 web.py 全网搜索）
├── src/                     领域层
│   ├── rag_pipeline.py      检索 → 重排 → 组装上下文 → 生成 → 校验
│   ├── decision_provider.py d1 决策原语（noul/choice/score）抽象与后端
│   ├── connectors/           GitHub / S3 / Feishu / Confluence 增量同步
│   ├── reranker.py          重排（bge 交叉编码 / d1 决策打分）
│   ├── feedback_router.py   差评自动分流（choice 原语 → 处理环节）
│   ├── employee_routing.py  数字员工混合能力路由与低置信度澄清
│   ├── team_synthesis.py    经理汇总、冲突保留与完成状态校验
│   ├── ingest_guard.py      入库质检 / 合规门禁（score + noul 原语）
│   ├── llm_provider.py      LLM 后端抽象（local / ollama / openai）
│   ├── embeddings_provider.py  Embedding 后端抽象
│   ├── http_client.py       标准库实现的零依赖 HTTP / SSE 客户端
│   ├── vector_store.py      Chroma + BM25 + RRF 混合检索
│   ├── document_loader.py   多格式解析（含扫描件 OCR 兜底）
│   ├── web_loader.py        网页抓取与正文提取（含 SSRF 防护）
│   ├── web_search.py        OpenSERP 搜索、状态与正文渲染提取
│   ├── kb_service.py        知识库与会话的业务逻辑
│   ├── kg/                  知识图谱（抽取 / 存储 / 检索 / GraphRAG）
│   ├── agent/               ReAct Agent 与工具注册表
│   └── memory.py            短期 / 长期记忆
├── scripts/                 离线工具（不被运行时导入）
│   ├── quickstart.py        一键启动
│   ├── doctor.py            环境自检 ← 出问题先跑这个
│   ├── openserp.ps1         Windows 安装 / 启动 / 停止 OpenSERP
│   ├── ingest.py            文档入库
│   ├── evaluate.py          效果评估
│   ├── seed_eval_corpus.py  固定评测语料
│   ├── sync_connectors.py   外部增量数据源同步
│   └── preload_llm.py       模型预下载
├── ui/                      界面
│   ├── web/                 Web 前端（由 FastAPI 挂载在 /）
│   └── app.py               Streamlit 控制台
├── config/config.yaml       主配置
├── data/                    知识库、向量库、上传文件
├── requirements.txt         直接依赖声明
├── requirements.lock.txt    锁定的运行依赖（含哈希）
├── requirements-dev.txt     CI 与开发工具依赖
└── tests/                   测试
```

---

## 常见问题

**Q：启动报错找不到模型，或卡在加载**
先跑 `python scripts/doctor.py`。绝大多数情况是 `local_files_only: true` 但权重没下载，
或本来就该用 `backend: ollama`。

**Q：Ollama 明明启动了，程序却连不上**
如果本机配置了 `HTTP_PROXY` / `HTTPS_PROXY`，请把本地地址加入 `NO_PROXY`。
知阁对 `localhost` / 内网地址已自动绕过代理，但企业网关仍可能拦截请求。
（这也是本项目的实测发现：错误提示若显示 HTTP 502 而非"连接被拒绝"，基本都是代理导致的。）

**Q：Docker 里连不上宿主机的 Ollama**
容器内的 `localhost` 指向容器自己。用 `http://host.docker.internal:11434/v1`
（compose 已配好 `extra_hosts`；Linux 手动 `docker run` 时需加
`--add-host=host.docker.internal:host-gateway`）。

**Q：没有 GPU，本地模型能跑吗**
能，但 1.5B 级模型效果有限。**推荐用 Ollama 跑 7B 模型** —— 消费级 CPU 即可响应，
效果显著优于小参数量本地推理。

**Q：上传 PDF 没反应**
上传 PDF / Word / Excel / PPT 的解析、扫描件 OCR 都已包含在锁定依赖里。
若 PDF 仍是扫描件提取不出文本，说明依赖没装全，pip install -r requirements.lock.txt
后重新入库（OCR 只在入库时补文本，不会回头处理已入库的旧文件）。

**Q：切换了 Embedding 模型后检索结果不对**
向量维度变了。非 `local` 后端会自动使用带指纹的 collection 名（如
`chinese_rag_kb__openai_text_embedding_3_small`），旧数据不会混入；
但需要**重新入库**文档才能被检索到。

---

## 已知限制

- **扫描件依赖 OCR**：图片型 PDF 的文本提取需要 OCR（已包含在锁定依赖中）。
- **公网搜索受上游影响**：搜索引擎可能触发限流、验证码或单引擎失败；多引擎聚合会返回
  可用结果并提示失败引擎，可稍后重试或切换指定引擎。
- **网页提取受页面形态影响**：登录页、付费墙、反爬页面或极重的交互式站点仍可能无法提取正文。
- **连接器支持推送与轮询兜底**：每个连接器会生成只显示一次的共享密钥；支持
  `X-Zhige-Webhook-Secret` 和 GitHub `X-Hub-Signature-256`。若上游原生签名格式
  不同，可由网关验签后转发。Webhook 丢失时仍由 CronJob 或手动同步兜底。
- **连接器凭据不随备份导出**：恢复工作区时需要保持同一个 `ZHIGE_SECRETS_KEY`
  或密钥文件，否则需重新填写外部数据源凭据。
- **默认仍是单节点**：ChromaDB、SQLite 图谱和入库文件状态适合单节点 / 中小规模。
  使用 pgvector、Neo4j、数据库入库任务与 Redis 后，运行时配置会允许 `multi-node-ha`；
  示例补丁见 `k8s/ha/`。集中式依赖不完整时服务会拒绝宣称高可用。
- **工作区恢复仍以重启为安全边界**：恢复包先校验并隔离暂存，下一次启动、数据库
  初始化前才应用；应用前会自动再生成当前数据备份。Docker/K8s/gunicorn 部署可
  在恢复请求中传 `auto_restart=true`，响应后自动重启；本地前台进程仍需手工拉起。
- **MCP 默认优先容器**：`MCP_SANDBOX_MODE=auto` 在 Docker 与镜像可用时使用无网络、
  只读根文件系统、capability 丢弃和资源上限；否则本地模式回落到 host process。
  团队模式默认拒绝 host process，除非显式设置 `MCP_ALLOW_HOST_PROCESS=1`。
  它仍不等同于经过租户级 VM 强隔离审计的云沙箱。
- **企业身份依赖上游配置**：SCIM 已支持用户、组和组到知识库角色映射；OIDC SSO
  通过授权码回调接入。仍需企业身份平台提供端点、客户端凭据和 claims。

## 规划

- 图片理解（VLM 生成图片描述，让图文混排的文档也能被检索到）
- 租户级 VM 级 MCP 隔离与企业自定义签名策略
- 恢复后的原地重载（当前使用暂存 + 受监管重启）

---

## 最近更新

- 2026-12-21：新增企业级「检索调试台」。后端打通查询变体、向量 / BM25 分路名次、
  RRF、门槛、邻块扩展、重排、检索充分性与摘录证据门的可解释诊断；修复列表型章节
  标题在诊断中的展示，并复用真实摘录回答门避免预览与实际回答漂移。Web 管理后台新增
  自适应桌面与移动端的检索调试页签，补齐 API / 快照脱敏 / HyDE 默认跳过 / 权限与配额
  测试。同步完成 RAGFlow、Dify、FastGPT、MaxKB、Glean、Azure AI Search 公开能力对标，
  形成 [`docs/ENTERPRISE_RAG_BENCHMARK.md`](docs/ENTERPRISE_RAG_BENCHMARK.md)。
- 2026-12-16：完善“我的智能组织”运营视图。统一公司任务与独立决策事项的待审批队列，
  修正已确认/待确认/已取消统计口径；员工卡片与档案增加按用户隔离的最近履职记录，
  清理运行摘要中的依赖编号、UUID 和 Markdown 标记；修正 UTC 时间到北京时间的显示，
  补齐独立决策详情、常用审批意见及 390px 移动端布局。
- 2026-12-13：完成智能组织基础闭环。新增事件驱动决策生成、多级审批与职责分离、
  案例事件账本、SLA 提醒升级、HTTP 业务执行/回执/重试/补偿、Web 与 Streamlit
  决策工作台、AgentRun、数字员工预算与组织学习；SCIM 支持组织组，新增 OIDC SSO、
  集中式入库任务状态与可选多副本部署补丁。CI 覆盖率门槛提高到 39%。
  后续补齐员工级 SLA/升级快照、决策与多 Agent 协作统一成本台账、岗位声明式部署、
  算法工程师大厂对标模板及只读 Git/受限网页抓取 MCP。
- 2026-11-29：评测语料固定并加入来源缺失硬门禁；依赖锁和覆盖率门禁上线；
  PDF 表格/版面坐标与原文预览；复杂问题规则拆解；接入 GitHub、S3、飞书和
  Confluence 增量数据源；核心路由与检索策略完成模块拆分。
- 2026-11-25：健康检查按真实后端展示；评估门禁加入无答案题与数据集审计；
  对比题保留第二来源，拒答结果隐藏来源；入库任务稳定排序；压测区分限流与故障。
- 2026-11-23：新增首次体验示例库、证据卡、质量治理、团队角色、MCP 审批、
  Agent 模板、文档生命周期与安全备份恢复。

## 开发

```bash
pip install -r requirements-dev.lock.txt
npm ci

ruff check src/ api/ scripts/ ui/                # 代码检查
python -m compileall -q src api scripts ui       # 语法闸门
python scripts/audit_eval_datasets.py             # 评测集结构与留出集审计
npm run test:e2e                                  # Chromium 浏览器 E2E
```

提交前请确保以上三条通过。CI 配置见 `.github/workflows/ci.yml`。

双远程同步：

```bash
git remote add origin https://gitee.com/tokyi/Zhige-RAG.git
git remote add github ssh://git@ssh.github.com:443/datouy/Zhige-RAG.git
git push origin main
git push github main
```

---

## 许可

详见 [LICENSE](LICENSE)。
