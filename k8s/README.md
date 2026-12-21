# Zhige Kubernetes Deployment Guide
# Version: 0.4.0

# Prerequisites
# - Kubernetes 1.24+
# - NGINX Ingress Controller
# - metrics-server
# - PostgreSQL 15+ (external or via operator)
# - Redis 7+ (optional)

# Deployment boundary
# This release is supported as a single-node deployment. The API uses a
# single-writer Chroma volume and local graph database; HPA is capped at one
# replica and updates use Recreate, so there is brief downtime. pgvector support
# exists in code but is not a supported HA release path yet.
#
# Ingestion jobs and worker heartbeats already live in PostgreSQL
# (INGEST_JOB_BACKEND=sql in the ConfigMap). The same facts are exposed by
# GET /api/v1/system/capabilities. Do not raise the API replica count or change
# ZHIGE_DEPLOYMENT_MODE to ha until Chroma, BM25 and graph state have all moved
# to shared stores and the full read/write path has passed failover tests.

# Quick Start
# 1. Create namespace
kubectl create namespace zhige

# 2. Apply configurations (in order)
kubectl apply -f configmap.yaml
kubectl apply -f secret.yaml
kubectl apply -f pvc.yaml
kubectl apply -f deployment.yaml
kubectl apply -f service.yaml
kubectl apply -f ingress.yaml
kubectl apply -f hpa.yaml
# Optional: hourly incremental connector sync
kubectl apply -f connector-sync-cronjob.yaml

# 3. Check deployment status
kubectl -n zhige get pods
kubectl -n zhige get services
kubectl -n zhige get ingress

# 4. View logs
kubectl -n zhige logs -l app=zhige -f

# Local CPU deployment
# 默认 ConfigMap 使用 extractive + ONNX CPU，不申请 NVIDIA GPU。只有明确切换
# 到需要 GPU 的本地生成模型时，才单独增加 GPU resource 与节点调度配置。

# Scaling
# 当前 Chroma 与用户级知识图谱是本地单写文件库，必须保持 replicas=1。
# 不要手动扩容，也不要提高 hpa.yaml 的 maxReplicas。
# 任务与心跳已使用 PostgreSQL，限流和缓存使用 Redis；如需多副本，仍须先迁移到
# 集中式向量库、共享 BM25 状态与图数据库，再同步修改 Deployment 与 HPA。

# Capability checks
# 发布后先确认接口返回 topology=single-node、ha_supported=false：
kubectl -n zhige port-forward svc/zhige-api 8000:80
curl http://127.0.0.1:8000/api/v1/system/capabilities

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
# Recreate update (brief downtime)
# deployment.yaml uses Recreate because the local Chroma/SQLite volume is a
# single-writer store. The command below replaces the only Pod and will cause
# a short interruption until readiness succeeds.
kubectl -n zhige set image deployment/zhige-api api=zhige/api:0.4.0

# Restore
# Restore is staged and applied before database initialization on the next
# process start. In Kubernetes, POST /api/v1/admin/restore with
# auto_restart=true lets the supervised deployment restart automatically.

# The current PDB uses minAvailable=1 with one replica. This protects the
# running Pod but intentionally blocks voluntary eviction. During planned node
# maintenance, schedule the outage first and adjust the PDB through an approved
# change record; do not delete it ad hoc.

# Rollback
kubectl -n zhige rollout undo deployment/zhige-api

# Debugging
# Port forward for local testing
kubectl -n zhige port-forward svc/zhige-api 8000:80

# Check pod resources
kubectl -n zhige top pods

# Describe deployment
kubectl -n zhige describe deployment zhige-api

# Troubleshooting
# 1. Check events
kubectl -n zhige get events --sort-by='.lastTimestamp'

# 2. Check pod logs
kubectl -n zhige logs <pod-name> --previous

# 3. Check ConfigMap
kubectl -n zhige get configmap zhige-config -o yaml

# 4. Check Secrets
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
