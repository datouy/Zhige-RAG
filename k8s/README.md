# Zhige Kubernetes Deployment Guide
# Version: 0.4.0

# Prerequisites
# - Kubernetes 1.24+
# - NGINX Ingress Controller
# - metrics-server
# - PostgreSQL 15+ (external or via operator)
# - Redis 7+ (optional)

# Deployment boundaries
# The default manifests remain the supported single-node deployment: local
# Chroma + SQLite graph + one API replica + Recreate updates. This is deliberate.
#
# ha.yaml is an optional shared-storage example for operators who provide all of:
# - PostgreSQL with pgvector and the application database
# - Neo4j and the credentials used by every API/worker replica
# - Redis for shared rate limits, cache invalidation and locks
# - database-backed ingest jobs and worker leases
# - either a ReadWriteMany raw-source file volume or an S3-compatible bucket
#
# The example manifest uses an RWX volume. To use object storage instead, set
# RAW_STORAGE_MODE=s3 and supply RAW_STORAGE_S3_* through the environment or a
# Secret. The API and ingestion worker must use the same bucket and prefix.
# Workload identity is preferred; avoid putting long-lived access keys in a
# ConfigMap. The S3 path is unit-tested with a fake client but still requires
# acceptance testing against the target MinIO/S3 implementation.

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
# 默认 deployment.yaml 与 hpa.yaml 必须保持 replicas=1。
# 多副本请使用独立的 ha.yaml，不要直接修改默认清单：
kubectl apply -f ha.yaml
# ha.yaml 创建 Service zhige-api-ha；确认 Ingress/负载均衡后端改到该 Service，
# 同时把 NEO4J_URI 和 storageClassName 替换为集群内实际值。

# Capability checks
# 默认清单应返回 topology=single-node、ha_supported=false：
kubectl -n zhige port-forward svc/zhige-api 8000:80
curl http://127.0.0.1:8000/api/v1/system/capabilities

# HA 清单必须返回 topology=shared-storage、ha_supported=true。若不是，
# Runtime profile 会在 ZHIGE_DEPLOYMENT_MODE=ha 时拒绝启动，而不是静默降级：
kubectl -n zhige port-forward svc/zhige-api-ha 18000:80
curl http://127.0.0.1:18000/api/v1/system/capabilities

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
