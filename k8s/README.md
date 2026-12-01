# ChineseRAGKB Kubernetes Deployment Guide
# Version: 0.3.0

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

# Quick Start
# 1. Create namespace
kubectl create namespace chineseragkb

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
kubectl -n chineseragkb get pods
kubectl -n chineseragkb get services
kubectl -n chineseragkb get ingress

# 4. View logs
kubectl -n chineseragkb logs -l app=chineseragkb -f

# Local CPU deployment
# 默认 ConfigMap 使用 extractive + ONNX CPU，不申请 NVIDIA GPU。只有明确切换
# 到需要 GPU 的本地生成模型时，才单独增加 GPU resource 与节点调度配置。

# Scaling
# 当前 Chroma 与用户级知识图谱是本地单写文件库，必须保持 replicas=1。
# 不要手动扩容，也不要提高 hpa.yaml 的 maxReplicas。
# 如需多副本，先迁移到集中式向量库/图数据库，并为任务、限流和缓存提供
# 分布式存储，再同步修改 Deployment 与 HPA。

# Update Strategy
# Recreate update (brief downtime)
# deployment.yaml uses Recreate because the local Chroma/SQLite volume is a
# single-writer store. The command below replaces the only Pod and will cause
# a short interruption until readiness succeeds.
kubectl -n chineseragkb set image deployment/chineseragkb-api api=chineseragkb/api:0.4.0

# The current PDB uses minAvailable=1 with one replica. This protects the
# running Pod but intentionally blocks voluntary eviction. During planned node
# maintenance, schedule the outage first and adjust the PDB through an approved
# change record; do not delete it ad hoc.

# Rollback
kubectl -n chineseragkb rollout undo deployment/chineseragkb-api

# Debugging
# Port forward for local testing
kubectl -n chineseragkb port-forward svc/chineseragkb-api 8000:80

# Check pod resources
kubectl -n chineseragkb top pods

# Describe deployment
kubectl -n chineseragkb describe deployment chineseragkb-api

# Troubleshooting
# 1. Check events
kubectl -n chineseragkb get events --sort-by='.lastTimestamp'

# 2. Check pod logs
kubectl -n chineseragkb logs <pod-name> --previous

# 3. Check ConfigMap
kubectl -n chineseragkb get configmap chineseragkb-config -o yaml

# 4. Check Secrets
kubectl -n chineseragkb get secret chineseragkb-secrets -o jsonpath='{.data}' | keys

# Clean up
kubectl delete -f ingress.yaml
kubectl delete -f hpa.yaml
kubectl delete -f connector-sync-cronjob.yaml
kubectl delete -f service.yaml
kubectl delete -f deployment.yaml
kubectl delete -f pvc.yaml
kubectl delete -f secret.yaml
kubectl delete -f configmap.yaml
kubectl delete namespace chineseragkb
