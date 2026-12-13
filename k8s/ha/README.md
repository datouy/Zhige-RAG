# 多副本运行前提

默认 `k8s/deployment.yaml` 使用单副本和 `Recreate`，这是 Chroma、SQLite 图谱和入库任务单写文件的保守部署。只有在下列集中式依赖都已就绪后，才应启用多副本：

- PostgreSQL + pgvector：设置 `VECTOR_STORE_BACKEND=pgvector` 和 `vector_store.pgvector_dsn`。
- Neo4j：设置 `KG_BACKEND=neo4j`，并配置 `knowledge_graph.neo4j`。
- PostgreSQL 入库任务：设置 `INGEST_JOB_BACKEND=database`。
- 独立入库 worker：设置 `INGEST_EXECUTION_MODE=worker`，并由 `scripts/ingest_worker.py --poll 2` 持续消费。
- Redis：共享缓存与限流建议同时启用 `REDIS_URL`。

示例：

```bash
kubectl apply -f k8s/deployment.yaml
kubectl patch deployment zhige-api -n zhige --patch-file k8s/ha/deployment-patch.yaml --type=strategic
kubectl patch hpa zhige-api -n zhige --patch-file k8s/ha/hpa-patch.yaml --type=merge
```

`/api/v1/system/capabilities` 只有在集中式向量库、图谱和任务状态同时生效时才会报告 `ha_supported=true`。当 `ZHIGE_DEPLOYMENT_MODE=multi-node-ha` 但任一依赖仍是本地单写后端时，服务会在启动阶段拒绝运行，以避免静默损坏索引。

独立入库 worker 不应与 API 共用同一 Pod；建议为它单独部署，只挂载必要的资料暂存卷，并通过数据库租赁领取任务。
