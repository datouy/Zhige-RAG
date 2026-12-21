# Zhige Kubernetes Deployment Guide
# Version: 0.4.0

# Prerequisites
# - Kubernetes 1.24+
# - NGINX Ingress Controller
# - metrics-server (HPA 依赖)
# - 部署方提供的 PostgreSQL 15+ 高可用主库，已安装 pgvector 扩展（vector 0.5+）
# - Redis 7+ 高可用（答案缓存、限流、租户配额共用）
# - 可选：RWX 异地备份卷或对象存储 CSI（zhige-backup-offsite）

# Deployment boundary
# 本清单默认采用共享存储高可用拓扑：向量(pgvector)、词法索引(PostgreSQL FTS)、
# 原文 blob、知识图谱、台账、入库任务与 worker 心跳全部位于同一个 PostgreSQL；
# 缓存/限流/配额位于共享 Redis。API 与 worker 不需要 PVC，支持 RollingUpdate 与
# HPA 水平扩容。部署后 GET /api/v1/system/capabilities 应返回：
#   topology=shared-state-ha  ha_supported=true  transaction_mode=postgres_acid
#
# 若改写配置改用本地 Chroma/SQLite/BM25/文件任务，ZHIGE_DEPLOYMENT_MODE=ha 会让
# API 和入库 worker 拒绝启动（fail closed），此时只能退回单副本 Recreate 模式。

# Pre-deploy checklist (must)
# 1. 在目标 PostgreSQL 上创建扩展并执行迁移（使用与服务相同的 DATABASE_URL）：
#      CREATE EXTENSION IF NOT EXISTS vector;
#      alembic upgrade head
#    需要至少数据库迁移版本 011_shared_rag_storage。pgvector 扩展可由 DBA 预装；
#    应用账号还需拥有目标 schema 的建表/索引权限（或由迁移/管理员预先创建 HNSW 索引）。
# 1b. 若从旧本地单节点升级，先停止全部 API/worker，再运行共享存储迁移：
#      python scripts/migrate_to_shared_postgres.py --sqlite data/users.db \
#        --database-url "$DATABASE_URL" --snapshot-dir data/migrations/shared-cutover \
#        --chroma-dir data/chroma_db --raw-dir data/raw --kg-dir data \
#        --jobs-file data/ingest_jobs.json --strict
#    脚本在一个 PostgreSQL 事务中迁移关系表、终态任务、Chroma 向量/FTS、原文和图谱；
#    未完成任务、非空目标或迁移期间仍在变化的源文件会使迁移失败并整体回滚。
#    成功标准是输出 status=migrated，并核对 manifest 中的计数、哈希和跳过项。
# 2. 编辑 secret.yaml：DATABASE_URL 指向上述 PostgreSQL 主库，REDIS_URL 指向共享
#    Redis，并替换 ZHIGE_BOOTSTRAP_TOKEN / ZHIGE_BACKUP_KEY / ZHIGE_SECRETS_KEY。
#    统一事务要求 DATABASE_URL、pgvector 向量、原文、图谱与任务表是同一个库。
#    若数据库或 Redis 位于其他 namespace、VPC/托管服务或主机网络，必须同步修改
#    pvc.yaml 中的 NetworkPolicy：默认只放行同 namespace 中 app=postgresql/redis
#    的 5432/6379，不会自动放行外部托管端点。
# 3. 模型配置统一由 ConfigMap/环境变量管理。ConfigMap 设置了
#    ZHIGE_MODEL_SETTINGS_READONLY=1，界面上的运行时切换模型会返回 409，
#    避免多副本各写各自临时盘造成配置漂移；修改 ConfigMap 后滚动发布即可。
# 4. 若启用备份 CronJob，先单独创建 zhige-backup-offsite（RWX 或对象存储 CSI）。
#    zhige-data PVC 只服务旧版本地兼容文件，不是 API Pod 的共享状态卷。

# Quick Start
# 1. Create namespace
kubectl create namespace zhige

# 2. Apply configurations (in order)
kubectl apply -f configmap.yaml
kubectl apply -f secret.yaml
kubectl apply -f pvc.yaml            # 可选：仅兼容 CronJob 的本地文件/模型缓存
kubectl apply -f deployment.yaml
kubectl apply -f service.yaml
kubectl apply -f ingress.yaml
kubectl apply -f hpa.yaml
# Optional: hourly incremental connector sync
kubectl apply -f connector-sync-cronjob.yaml

# 3. Wait for rollout and check deployment status
kubectl -n zhige rollout status deployment/zhige-api --timeout=10m
kubectl -n zhige get pods -o wide
kubectl -n zhige get services
kubectl -n zhige get ingress

# 4. View logs
kubectl -n zhige logs -l app=zhige,component=api -f

# Local CPU deployment
# 默认 ConfigMap 使用 extractive + ONNX CPU，不申请 NVIDIA GPU。只有明确切换
# 到需要 GPU 的本地生成模型时，才单独增加 GPU resource 与节点调度配置。

# Scaling
# Deployment 默认 replicas=3，HPA minReplicas=2 / maxReplicas=6。API 与每个 Pod
# 内的 ingest-worker sidecar 都可水平扩容：任务租约通过 PostgreSQL 原子领取，
# 原文与检索状态都在共享库，没有本地单写文件。扩容前请确认 PostgreSQL 连接数
# 余量（含 worker sidecar 与连接池），必要时使用 PgBouncer 或调整连接池上限。
# worker 每 10 秒写一次心跳；运行中的任务超过 INGEST_WORKER_LEASE_SECONDS（默认
# 180 秒）失去所属 worker 心跳后会被标记 interrupted 并释放 pending 原文。Pod
# 收到 SIGTERM 时会停止续约、完成或中断当前任务、清理心跳后退出。
# 这里的水平扩容能力不代替 PostgreSQL/pgvector 与 Redis 自身的高可用；清单要求
# 部署方提供可故障切换的主库与 Redis，并单独演练备份恢复。

# Capability checks
# 发布后确认接口返回 shared-state-ha / ha_supported=true / postgres_acid：
kubectl -n zhige port-forward svc/zhige-api 8000:80
curl http://127.0.0.1:8000/api/v1/system/capabilities
curl http://127.0.0.1:8000/api/ready

# Enterprise integrations
# - SCIM 2.0: set ZHIGE_SCIM_TOKEN in zhige-secrets, then use /scim/v2/Users.
# - ACL templates: create through /api/v1/acl/templates and pass acl_template_id
#   during file ingestion.
# - Connector webhooks: the connector API returns the URL and one-time secret;
#   polling remains enabled as the recovery path.
# - MCP container isolation: install a trusted MCP image, set
#   MCP_SANDBOX_MODE=container and MCP_SANDBOX_IMAGE. Set
#   MCP_SANDBOX_DOCKER_HOST when the sandbox must run on another Docker host.

# Update Strategy
# Zero-downtime rolling update (maxUnavailable=0, maxSurge=1)
kubectl -n zhige set image deployment/zhige-api api=zhige/api:0.4.0
kubectl -n zhige rollout status deployment/zhige-api --timeout=10m

# Rollback
kubectl -n zhige rollout undo deployment/zhige-api

# Backup and Restore
# - 生产 HA 的备份主体是 PostgreSQL（pg_dump，包含原文/向量/FTS/图谱/任务/台账），
#   backup-cronjob 还会尝试加密并复制到 zhige-backup-offsite，请确保该卷已创建。
# - 恢复会重写共享表，必须在维护窗口内先停止全部 API 与 worker 副本（如
#   kubectl -n zhige scale deployment/zhige-api --replicas=0），再使用数据库原生
#   pg_restore/时间点恢复，完成后恢复 scale 到 3 并验证 /api/ready。不要用滚动
#   重启执行在线恢复。运行时 capabilities 的 restore_mode 为 maintenance_window_required。
# - 若使用外部 PostgreSQL 高可用/PITR，优先使用云厂商或 DBA 的数据库备份方案。

# Availability notes
# - hpa.yaml 内的 PDB 使用 minAvailable=1，Deployment 至少 2 副本；
#   滚动升级 maxUnavailable=0 会先启动新 Pod 再终止旧 Pod。
# - hpa.yaml 末尾的可选 VPA 默认注释说明：VPA 与 HPA 同时基于 CPU/内存扩缩会冲突，
#   启用 VPA 前请改用自定义指标或把 updateMode 设为 Off/Initial。

# Debugging
kubectl -n zhige port-forward svc/zhige-api 8000:80
kubectl -n zhige top pods
kubectl -n zhige describe deployment zhige-api
kubectl -n zhige get events --sort-by='.lastTimestamp'
kubectl -n zhige logs <pod-name> --previous
kubectl -n zhige get configmap zhige-config -o yaml
kubectl -n zhige get secret zhige-secrets -o jsonpath='{.data}' | keys

# Clean up
kubectl delete -f ingress.yaml
kubectl delete -f hpa.yaml
kubectl delete -f connector-sync-cronjob.yaml
kubectl delete -f service.yaml
kubectl delete -f deployment.yaml
kubectl delete -f pvc.yaml
kubectl delete -f secret.yaml
kubectl delete -f configmap.yaml
kubectl delete namespace zhige
