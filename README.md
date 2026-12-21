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
| **知识图谱** | 可选 GraphRAG，支持共享 PostgreSQL / 本地 SQLite / Neo4j，含 Cypher 注入防护 |
| **引文可验证** | 答案标注来源片段，并校验引用覆盖率；PDF 引用展示页码、版面坐标和高亮页面预览 |
| **证据卡** | 每次回答展示可信状态、句子引用率、来源数、检索 / 首字 / 总耗时；拒答可直接补资料 |
| **团队协作** | 可选团队模式，内置 viewer / editor / admin 角色、知识库只读或可编辑共享、HttpOnly 会话；提供 SCIM 2.0 用户同步 |
| **质量闭环** | 差评分类与纠错、自动知识缺口、处理指派、审计和评估回归入口 |
| **MCP 治理** | 非管理员新增连接进入审批队列；可选容器沙箱、无网络、只读挂载和远程 Docker 主机执行 |
| **文档 ACL 模板** | 在知识库内复用文档可见分组与责任部门，入库时覆盖文档默认权限 |
| **安全备份** | 一键备份数据库、向量库、原文、评估集和知识图谱；环境与模型密钥不打包，恢复需二次确认并重启应用 |
| **多轮记忆** | 会话内短期记忆 + 跨会话长期记忆（支持显式"记住…"） |
| **Agent** | 内置 ReAct 多步推理与工具调用 |
| **多模型后端** | `local` / `ollama` / `openai`，LLM 与 Embedding 各自独立配置 |
| **双界面** | Web 前端（`ui/web`）+ Streamlit 控制台（`ui/`），共用同一套 REST API |
| **共享存储高可用部署** | 限流、审计日志、Prometheus 指标、健康/就绪探针；Compose/K8s 默认 pgvector + PostgreSQL 图谱/原文/FTS/任务 + 共享 Redis，k8s 多副本滚动发布 |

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
        │   查询 → 检索 ─┬─ 向量召回（ChromaDB / pgvector）              │
        │               └─ 关键词召回（BM25 / PostgreSQL FTS）           │
        │                  ↓ RRF 融合 → 可选 Rerank                     │
        │               → 上下文组装（含图谱增强）→ 生成 → 引文校验      │
        └───────┬─────────────────────┬─────────────────────┬──────────┘
                │                     │                     │
        ┌───────▼────────┐   ┌────────▼────────┐   ┌────────▼─────────┐
        │ LLM 后端        │   │ Embedding 后端   │   │ 存储             │
        │ local/ollama/   │   │ local/ollama/    │   │ PostgreSQL ·     │
        │ openai          │   │ openai           │   │ Chroma · Redis   │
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

# 推荐：核心服务 + 文档解析 + 扫描件 OCR，不含 torch（适合中文办公文档）
pip install -r requirements-ocr.lock.txt
# 只需要文本型 PDF / Office 文件时可换用更轻的核心锁：
# pip install -r requirements.lock.txt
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
>
> 为防止误绑 `0.0.0.0` 后把本机管理员能力暴露给局域网，`local` 模式现在只接受
> 回环连接；代理链中出现非回环 `X-Forwarded-For` / `Forwarded` 地址也会被拒绝。
> 浏览器跨站写请求和 WebSocket 握手同样会被拦截。确实处于物理隔离内网的场景可显式
> 设置 `ZHIGE_ALLOW_LOCAL_AUTH_REMOTE=1`；办公网和公网仍应使用 `team` 模式与 HTTPS。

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

单进程本地模式可以按上面方式在线切换模型。多进程/多副本部署（Compose、K8s
和示例环境默认）会设置 `ZHIGE_MODEL_SETTINGS_READONLY=1`，保存与恢复操作返回
409，避免不同副本各自持有不同模型配置；应修改环境变量或 ConfigMap 后统一滚动
发布。确实只跑一个进程、又需要界面热切换时，可显式设回 `0`。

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

## 可选能力安装

依赖按部署需要拆成四个带哈希的锁定配置，避免只做文本检索时也安装 OCR、数据库驱动和连接器：

| 文件 | 内容 | 典型场景 |
|------|------|----------|
| `requirements.lock.txt` | Web 服务、文本解析、ONNX Embedding、Chroma | 轻量本地文本知识库 |
| `requirements-server.lock.txt` | 核心层 + PostgreSQL、Redis、Neo4j、S3、httpx | Compose / K8s 服务端 |
| `requirements-ocr.lock.txt` | 核心层 + PyMuPDF、RapidOCR、OpenCV | 本地安装扫描件 OCR |
| `requirements-dev.lock.txt` | 服务端层 + OCR + 测试工具 | CI 与开发 |

完整的生成式本地模型、重排与其他可选能力仍按需安装：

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
| `INGEST_JOB_BACKEND` | `json` / `sql` | 生产设为 `sql`，把任务和心跳存入关系数据库 |
| `INGEST_EXECUTION_MODE` | `thread` / `worker` | 生产用 `worker` 隔离解析、OCR 与向量写入 |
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
本地单机一般无需修改；多副本部署需同时配置共享 Redis 与 PostgreSQL/pgvector 存储组合。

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
| RAG_CHROMA_CACHE_MAX | 32 | 进程内缓存的向量库句柄上限（LRU，防多知识库涨内存） |

健康探针分工：

- GET /api/health/live：轻量存活探针，只证明进程/事件循环存活，不碰 DB/Redis/向量库/磁盘，适合 livenessProbe 或外部高频监控。
- GET /api/health：全量体检（DB / 向量库（Chroma 或 pgvector）/ LLM 配置 / 磁盘 / 内存 / Redis / 存储），带 TTL 缓存。
- GET /api/ready：就绪探针，只查 DB + 向量库（含 pgvector 真实查询探测），带 READY_TIMEOUT_SECONDS 硬超时。
- GET /api/v1/system/capabilities：机器可读的回答能力、数据边界、外部依赖、企业功能和部署拓扑。

---

## 质量与可观测性

### 健康与就绪检查

```bash
curl http://127.0.0.1:8000/api/health/live   # 进程存活
curl http://127.0.0.1:8000/api/health        # 完整依赖体检
curl http://127.0.0.1:8000/api/ready         # DB + 向量库就绪
```

`/api/health` 会根据实际后端展示 LLM 模型与地址，API Key 只返回是否配置；
磁盘检查跟随工作区所在磁盘。存储层会单独报告孤儿 collection，清理前可先用
`dry_run=true` 预览。

### 检索与回答评估

当前 CI 运行 116 项 Python 回归测试，覆盖率下限为 37%，并另跑 3 个 Chromium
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
32 条 `enterprise_holding_out_v1` 做留出集门禁。仓库还包含 150 条公开企业开发集和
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
| `Dockerfile.lite` | 核心 + 服务端层；默认不含 OCR | ~1 GB | **默认推荐**：文本型文档；构建时设 `--build-arg INSTALL_OCR=1` 启用扫描件 |
| `Dockerfile` | 核心 + 服务端层 + OCR | 较大（含 OpenCV） | 需要开箱即用扫描件处理 |

```bash
cp .env.example .env
# 必填一项：
#   POSTGRES_PASSWORD=<强口令>

docker compose up -d
```

compose 默认配置为 `LLM_BACKEND=extractive` + `EMBEDDING_BACKEND=onnx`，
不需要宿主机上的 Ollama，也不需要 GPU。
两个镜像都不安装 torch；需要完全离线的生成式模型时，按「可选能力安装」另行安装运行库。
API 与入库 worker 默认共用 PostgreSQL 中的 SQL 任务队列，worker 探针读取数据库心跳。

Compose 是可重复的单机编排示例：它把应用的全部可变状态集中到 PostgreSQL 与
Redis，因而可以运行多个 API worker，并为迁移到多副本部署提供同一套配置；
其中自带的单个 PostgreSQL、Redis 容器本身并不提供数据库故障切换。生产环境仍需
部署高可用 PostgreSQL/pgvector、Redis，以及相应备份与恢复方案。

Compose 同时启动固定版本 OpenSERP。API 与入库 worker 通过容器网络访问
`http://openserp:7000`；宿主机只映射 `127.0.0.1:7000`，不会对公网直接暴露搜索服务。

数据库口令通过 `POSTGRES_PASSWORD` 注入：未设置时 compose 会直接报错退出，
而不是静默用弱口令启动。

Kubernetes 清单见 `k8s/`。

### 生产边界

生产默认推荐**共享存储高可用拓扑**：主库使用 PostgreSQL + pgvector（向量与
FTS 词法索引同在 `rag_chunks`），原文存入 `stored_document_blobs`，知识图谱存入
`kg_entities` / `kg_relations`，入库任务与 worker 心跳存入 `ingest_jobs`，
答案缓存、限流与租户配额统一使用共享 Redis。

这套组合下，API 上传、异步 Worker、连接器同步、首次体验与 CLI 入库产生的向量、
FTS 词法索引、台账、版本、资产、知识库统计与原文激活在**同一个 PostgreSQL 事务**
中提交，任一步失败整体回滚；删除知识库、文档、版本发布/恢复与连接器增量同步也走
同一事务，不再依赖本地文件锁或跨文件补偿。运行中的入库任务由 worker 心跳续约，
进程异常退出后其他副本会在 `INGEST_WORKER_LEASE_SECONDS`（默认 180 秒）过期时中断
遗留任务；正常 SIGTERM 滚动退出会完成当前任务或标记未完成任务并立即清理心跳。
多个 API 副本的内容治理后台循环通过 PostgreSQL 事务级 advisory lock 互斥，
同一周期只有一个副本执行。

Docker Compose 与 `k8s/` 清单默认使用上述共享存储拓扑：Kubernetes Deployment 为 3 副本、
`RollingUpdate`（`maxUnavailable: 0` / `maxSurge: 1`）、HPA 2–6 副本，API 与 worker
都不挂载持久卷。`/api/v1/system/capabilities` 会按实际配置返回
`topology=shared-state-ha`、`ha_supported=true`、`transaction_mode=postgres_acid`；
显式设置 `ZHIGE_DEPLOYMENT_MODE=ha` 但仍有本地单写存储或 Redis 未全部共享时，
API 与入库 worker 会拒绝启动，避免监控和发布流程误报高可用。
这里的 `ha_supported` 表示应用副本已无本地单写状态，可以在健康的外部依赖之上滚动
和水平扩容，不表示部署方提供的 PostgreSQL/pgvector 与 Redis 已完成主从切换验证。
共享拓扑下 `/api/ready` 还会要求限流 Redis 保持连接、租户配额不使用本地回退；
任一共享依赖降级时 Pod 会被摘除，避免各副本独立计数。

上线前需由部署方提供高可用 PostgreSQL 15+（预先安装 `vector` 扩展并具备备份/
PITR），执行 `alembic upgrade head` 完成迁移，再滚动发布应用。备份任务通过
`pg_dump` 导出整库；恢复会重写共享表，必须安排维护窗口并停止全部 API/worker
副本，不能把滚动重启当作在线恢复。

#### 从本地单节点切换到共享 PostgreSQL

已有 SQLite + Chroma + 本地 BM25 + `data/raw` + `kg_*.db` 的部署，不能只改环境变量
就切到多副本：旧向量、原文和图谱不会自动出现在新库。使用
`scripts/migrate_to_shared_postgres.py` 在一个维护窗口内完成数据搬迁：

```powershell
# 1. 停止全部 API 与入库 worker，确认没有正在上传、同步或重建图谱的任务。
# 2. 在空的 PostgreSQL 目标库执行 alembic upgrade head。
$env:DATABASE_URL = "postgresql+psycopg://<用户>:<口令>@<主机>:5432/<数据库>"
python scripts/migrate_to_shared_postgres.py `
  --sqlite data/users.db `
  --database-url $env:DATABASE_URL `
  --snapshot-dir data/migrations/shared-cutover `
  --chroma-dir data/chroma_db `
  --raw-dir data/raw `
  --kg-dir data `
  --jobs-file data/ingest_jobs.json `
  --strict
```

脚本先对业务 SQLite、SQL 图谱和 JSON 任务状态制作带 SHA-256 的快照，并把
Chroma 持久化目录复制到快照目录；复制前后会比对目录内容并持续检查源文件状态，
发现服务仍在写入就中止。全部目标写入在**同一个 PostgreSQL 事务**中完成：

- 业务关系表复制到 PostgreSQL，SQL 与 JSON 中已完成的任务历史进入 `ingest_jobs`；
  仍在 `queued/running` 的任务会直接拒绝迁移，临时 worker 心跳不会复制；
- 每个 Chroma collection 的 chunk id、文本、metadata、embedding 进入 `rag_chunks`，
  同时生成 PostgreSQL FTS 字段；原 BM25 缓存不搬迁，词法索引由分块文本重建；
- `document_records` 能找到的本地原文按原始字节写入 `stored_document_blobs`，
  状态设为 `active` 并绑定 `document_id`，提交前会再次校验文件哈希；
- `kg_<tenant>.db` 的实体和关系进入同一数据库的 `kg_entities` / `kg_relations`，
  旧 `kg.db` 归属可通过 `--kg-default-tenant` 指定。

目标业务表默认必须全空；`--allow-nonempty` 只用于合并主键和活动原文位置均不冲突的
数据。`--strict` 会把本地原文缺失、默认知识库缺失或已声明分块但 collection 缺失
视为错误；不加时这些项目会写入迁移清单。成功输出的 `status` 应为 `migrated`，
`manifest` 指向包含快照哈希、各表行数、向量维度、跳过项和回滚说明的 JSON。

迁移成功后，把共享拓扑所需的 `DATABASE_URL`、`VECTOR_STORE_BACKEND=pgvector`、
`KG_BACKEND=postgres`、`RAW_STORAGE_BACKEND=postgres`、
`INGEST_JOB_BACKEND=sql`、`INGEST_EXECUTION_MODE=worker` 与共享 `REDIS_URL` 配好，
先启动一个 API/worker 验证 `/api/ready`、`/api/v1/system/capabilities` 和实际检索，
再按 `k8s/README.md` 扩到 3 副本。源文件在迁移期间不会被修改；只要还没向共享库写入
新数据，仍可用旧配置回退。共享库开始接收新写入后，回退需要从迁移前数据库备份或
PITR 恢复，并停止全部副本，不能把旧单机目录重新接上充当双向同步。

快照包含业务数据库、原文/Chroma 副本和任务状态，敏感级别与原数据相同；应放在
受控目录并按备份策略加密、保留和清理。

本地开发与兼容模式仍可使用 Chroma、本地 BM25 文件、SQLite 图谱和 `data/raw`
目录，此时保持原有补偿事务语义。`/api/v1/system/capabilities` 会返回
`ha_supported=false` 及具体单写原因；该模式适合单机/开发，不应作为多副本生产拓扑。
若图谱选择外部 Neo4j，Neo4j 与主数据库不在同一个 ACID 事务中，需要另行保证一致性。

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
│   ├── ingest_jobs_sql.py   关系数据库任务队列、原子领取与 worker 心跳
│   ├── middleware/          身份、安全网络边界、日志与指标中间件
│   ├── decision_provider.py d1 决策原语（noul/choice/score）抽象与后端
│   ├── connectors/           GitHub / S3 / Feishu / Confluence 增量同步
│   ├── reranker.py          重排（bge 交叉编码 / d1 决策打分）
│   ├── feedback_router.py   差评自动分流（choice 原语 → 处理环节）
│   ├── ingest_guard.py      入库质检 / 合规门禁（score + noul 原语）
│   ├── llm_provider.py      LLM 后端抽象（local / ollama / openai）
│   ├── embeddings_provider.py  Embedding 后端抽象
│   ├── http_client.py       标准库实现的零依赖 HTTP / SSE 客户端
│   ├── vector_store.py      Chroma + BM25 + RRF 混合检索（本地兼容）
│   ├── vector_store_pgvector.py  pgvector + PostgreSQL FTS 统一事务存储
│   ├── raw_storage.py       原文 blob 生命周期（pending/active/superseded）
│   ├── ingest_transaction.py 统一事务与兼容回调适配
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
├── data/                    本地兼容模式的知识库、向量库、上传文件
├── requirements.txt         直接依赖声明
├── requirements.lock.txt   核心运行层（文本解析、ONNX、Chroma）
├── requirements-server.lock.txt  服务端层（PostgreSQL/Redis/Neo4j/S3）
├── requirements-ocr.lock.txt     核心层 + 扫描件 OCR
├── requirements-dev.lock.txt     CI 与开发全量工具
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
文本型 PDF / Word / Excel / PPT 的解析包含在核心锁中。扫描件需要 OCR：
`pip install -r requirements-ocr.lock.txt`，或构建 lite 镜像时设置 `INSTALL_OCR=1`。
安装后重新入库（OCR 只在入库时补文本，不会回头处理已入库的旧文件）。

**Q：切换了 Embedding 模型后检索结果不对**
向量维度变了。非 `local` 后端会自动使用带指纹的 collection 名（如
`chinese_rag_kb__openai_text_embedding_3_small`），旧数据不会混入；
但需要**重新入库**文档才能被检索到。

---

## 已知限制

- **扫描件依赖 OCR**：图片型 PDF 需要 `requirements-ocr.lock.txt`，lite 镜像默认未装。
- **公网搜索受上游影响**：搜索引擎可能触发限流、验证码或单引擎失败；多引擎聚合会返回
  可用结果并提示失败引擎，可稍后重试或切换指定引擎。
- **网页提取受页面形态影响**：登录页、付费墙、反爬页面或极重的交互式站点仍可能无法提取正文。
- **连接器支持推送与轮询兜底**：每个连接器会生成只显示一次的共享密钥；支持
  `X-Zhige-Webhook-Secret` 和 GitHub `X-Hub-Signature-256`。若上游原生签名格式
  不同，可由网关验签后转发。Webhook 丢失时仍由 CronJob 或手动同步兜底。
- **连接器凭据不随备份导出**：恢复工作区时需要保持同一个 `ZHIGE_SECRETS_KEY`
  或密钥文件，否则需重新填写外部数据源凭据。
- **生产多副本与本地兼容是两条存储路径**：多副本生产使用 PostgreSQL +
  pgvector、PostgreSQL 生成列 FTS、PostgreSQL 图谱表、PostgreSQL 原文 blob 与
  SQL 任务队列；单机/开发兼容模式仍使用本地 Chroma、BM25 文件、SQLite 图谱和
  `data/raw`，其写入仍是补偿事务。若启用外部 Neo4j 图谱，它不参与主库事务。
- **工作区恢复仍以重启为安全边界**：恢复包先校验并隔离暂存，下一次启动、数据库
  初始化前才应用；应用前会自动再生成当前数据备份。Docker/K8s/gunicorn 部署可
  在恢复请求中传 `auto_restart=true`，响应后自动重启；本地前台进程仍需手工拉起。
  多副本共享部署恢复 PostgreSQL 会重写共享表，需先停止全部 API/worker 副本并在
  维护窗口执行，恢复完成后再统一拉起。
- **MCP 隔离取决于部署配置**：默认 `process` 模式仍运行在本机；设置
  `MCP_SANDBOX_MODE=container` 后使用无网络、只读根文件系统、capability 丢弃和资源
  上限。配置 `MCP_SANDBOX_DOCKER_HOST` 可转到另一台 Docker 主机。它不等同于经过
  租户级 VM 强隔离审计的云沙箱。
- **SCIM 当前只同步用户**：支持用户创建、更新、停用与角色/部门字段；组到知识库
  的自动映射和单点登录仍需企业身份平台另行配置。

## 规划

- 图片理解（VLM 生成图片描述，让图文混排的文档也能被检索到）
- SCIM 组织组与知识库 ACL 的自动映射
- 恢复后的原地重载（当前使用暂存 + 受监管重启）

---

## 最近更新

- 2026-12-21：本地免登录模式增加回环与同源网络边界；入库任务和 worker 心跳新增
  关系数据库后端并接入 Compose/K8s；修复向量回滚和 BM25 缓存一致性缺陷；依赖拆为
  核心、服务端、OCR、开发四层；中文留出集扩充到 32 条并提高覆盖率门禁。
- 2026-12-01：发布 0.4.0。新增文档 ACL 模板、SCIM 用户同步、连接器 Webhook、
  可选 MCP 容器沙箱与远程 Docker 主机；CI 覆盖率门槛提高到 36%，新增 Playwright
  浏览器 E2E 和 16 条留出集门禁；内部标识、镜像和 Kubernetes 资源统一为 `Zhige`。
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
