"""Graph storage abstraction + Neo4j/SQLite implementations."""

from __future__ import annotations

import json
import sqlite3
import threading
from abc import ABC, abstractmethod
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.kg.schema import Entity, Relation


class KGStore(ABC):
    """Abstract graph store."""

    @abstractmethod
    def upsert_entities(self, entities: List[Entity]) -> int:
        """Upsert entities, return number of records affected."""

    @abstractmethod
    def upsert_relations(self, relations: List[Relation]) -> int:
        """Upsert relations, return number of records affected."""

    @abstractmethod
    def get_entity(self, name: str) -> Optional[Entity]:
        """Get entity by exact name."""

    @abstractmethod
    def find_entities_by_name(self, name: str, fuzzy: bool = True, limit: int = 10) -> List[Entity]:
        """Find entities by name substring or exact match."""

    @abstractmethod
    def get_relations(self, entity_name: str, direction: str = "both") -> List[Relation]:
        """Get relations for an entity."""

    def list_entities(
        self, *, entity_type: Optional[str] = None, limit: int = 50
    ) -> List[Entity]:
        """List entities for API pagination/filtering."""
        raise NotImplementedError

    def list_relations(
        self,
        *,
        source: Optional[str] = None,
        target: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
    ) -> List[Relation]:
        """List relations with optional endpoint/type filters."""
        raise NotImplementedError

    @abstractmethod
    def query_cypher(self, cypher: str, params: Optional[Dict] = None) -> List[Dict]:
        """Execute cypher-style query if supported."""

    @abstractmethod
    def count(self) -> Dict[str, int]:
        """Return entity/relation counts."""

    @abstractmethod
    def clear(self) -> None:
        """Clear all data."""


class SQLiteGraphStore(KGStore):
    """SQLite graph store fallback."""

    def __init__(self, db_path: str) -> None:
        self.db_path = str(Path(db_path))
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        # FastAPI 的同步端点跑在线程池里，多个线程会并发访问同一个 store。
        # sqlite3 连接默认不允许跨线程，check_same_thread=False 只是绕过检查；
        # 必须配一把可重入锁串行化所有访问（query_cypher 内部会调用
        # get_entity，因此用 RLock 而不是 Lock）。
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        with self._lock:
            self._configure_conn()
            self._init_db()

    def _configure_conn(self) -> None:
        """提升并发下的可用性：WAL 降低读写互斥，busy_timeout 避免立即抛
        database is locked。:memory: 库不支持 journal_mode，忽略失败。"""
        try:
            self._conn.execute("PRAGMA journal_mode=WAL")
        except sqlite3.DatabaseError:
            pass
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.commit()

    def _init_db(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS entities (
                name TEXT PRIMARY KEY,
                type TEXT,
                description TEXT,
                aliases TEXT,
                attributes TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS relations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT,
                target TEXT,
                type TEXT,
                description TEXT,
                weight REAL DEFAULT 1.0,
                attributes TEXT,
                source_doc TEXT,
                confidence REAL DEFAULT 1.0,
                chunk_id TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(source, target, type),
                FOREIGN KEY (source) REFERENCES entities(name),
                FOREIGN KEY (target) REFERENCES entities(name)
            );
            CREATE INDEX IF NOT EXISTS idx_relations_source ON relations(source);
            CREATE INDEX IF NOT EXISTS idx_relations_target ON relations(target);
            """
        )
        self._conn.commit()

    def upsert_entities(self, entities: List[Entity]) -> int:
        if not entities:
            return 0
        with self._lock:
            try:
                seen: Dict[str, Entity] = {}
                for e in entities:
                    if e.name in seen:
                        old = seen[e.name]
                        merged_aliases = list({a for a in old.aliases + e.aliases})
                        seen[e.name] = Entity(
                            name=old.name,
                            type=old.type or e.type,
                            description=old.description or e.description,
                            aliases=merged_aliases,
                            attributes={**(old.attributes or {}), **(e.attributes or {})},
                        )
                    else:
                        seen[e.name] = e
                cur = self._conn.cursor()
                now = datetime.now().isoformat()
                count = 0
                for e in seen.values():
                    cur.execute(
                        """
                        INSERT INTO entities (name, type, description, aliases, attributes, created_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        ON CONFLICT(name) DO UPDATE SET
                            type=COALESCE(NULLIF(excluded.type, ''), entities.type),
                            description=COALESCE(NULLIF(excluded.description, ''), entities.description),
                            aliases=excluded.aliases,
                            attributes=excluded.attributes
                        """,
                        (
                            e.name,
                            e.type,
                            e.description,
                            json.dumps(e.aliases, ensure_ascii=False),
                            json.dumps(e.attributes, ensure_ascii=False),
                            now,
                        ),
                    )
                    count += 1
                self._conn.commit()
                return count
            except Exception:
                self._conn.rollback()
                raise

    def upsert_relations(self, relations: List[Relation]) -> int:
        if not relations:
            return 0
        with self._lock:
            try:
                cur = self._conn.cursor()
                now = datetime.now().isoformat()
                # FK 约束开启后，引用不存在实体的关系会直接抛
                # FOREIGN KEY constraint failed（LLM 抽取的结果里
                # relations 引用 entities 之外的实体名并不罕见）。
                # 用 INSERT OR IGNORE 补建缺失的端点实体：已存在的实体
                # 保持原数据不受影响，缺失的以占位实体补齐。
                for r in relations:
                    for endpoint in (r.source, r.target):
                        if endpoint:
                            cur.execute(
                                """
                                INSERT OR IGNORE INTO entities (name, type, description, aliases, attributes, created_at)
                                VALUES (?, 'Other', '', '[]', '{}', ?)
                                """,
                                (endpoint, now),
                            )
                count = 0
                for r in relations:
                    if not r.source or not r.target:
                        continue
                    cur.execute(
                        """
                        INSERT INTO relations
                            (source, target, type, description, weight, attributes, source_doc, confidence, chunk_id, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        ON CONFLICT(source, target, type) DO UPDATE SET
                            description=excluded.description,
                            weight=excluded.weight,
                            attributes=excluded.attributes,
                            source_doc=excluded.source_doc,
                            confidence=excluded.confidence,
                            chunk_id=excluded.chunk_id
                        """,
                        (
                            r.source,
                            r.target,
                            r.type,
                            r.description,
                            float(r.weight),
                            json.dumps(r.attributes, ensure_ascii=False),
                            r.attributes.get("source_doc", ""),
                            float(r.attributes.get("confidence", r.weight)),
                            r.attributes.get("chunk_id"),
                            now,
                        ),
                    )
                    count += 1
                self._conn.commit()
                return count
            except Exception:
                self._conn.rollback()
                raise

    def get_entity(self, name: str) -> Optional[Entity]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("SELECT name, type, description, aliases, attributes FROM entities WHERE name = ?", (name,))
            row = cur.fetchone()
            if not row:
                return None
            return Entity(
                name=row[0],
                type=row[1] or "Other",
                description=row[2] or "",
                aliases=json.loads(row[3] or "[]"),
                attributes=json.loads(row[4] or "{}"),
            )

    def find_entities_by_name(self, name: str, fuzzy: bool = True, limit: int = 10) -> List[Entity]:
        with self._lock:
            cur = self._conn.cursor()
            q = f"%{name}%"
            rows = []
            if fuzzy:
                cur.execute(
                    "SELECT name, type, description, aliases, attributes FROM entities WHERE name LIKE ? OR description LIKE ? ORDER BY LENGTH(name) ASC LIMIT ?",
                    (q, q, limit),
                )
                rows = cur.fetchall()
            if not rows:
                cur.execute(
                    "SELECT name, type, description, aliases, attributes FROM entities WHERE name = ? LIMIT ?",
                    (name, limit),
                )
                rows = cur.fetchall()
            return [
                Entity(
                    name=r[0],
                    type=r[1] or "Other",
                    description=r[2] or "",
                    aliases=json.loads(r[3] or "[]"),
                    attributes=json.loads(r[4] or "{}"),
                )
                for r in rows
            ]

    def list_entities(
        self, *, entity_type: Optional[str] = None, limit: int = 50
    ) -> List[Entity]:
        with self._lock:
            cur = self._conn.cursor()
            if entity_type:
                cur.execute(
                    "SELECT name, type, description, aliases, attributes "
                    "FROM entities WHERE type = ? ORDER BY name ASC LIMIT ?",
                    (entity_type, max(1, int(limit))),
                )
            else:
                cur.execute(
                    "SELECT name, type, description, aliases, attributes "
                    "FROM entities ORDER BY name ASC LIMIT ?",
                    (max(1, int(limit)),),
                )
            return [
                Entity(
                    name=row[0],
                    type=row[1] or "Other",
                    description=row[2] or "",
                    aliases=json.loads(row[3] or "[]"),
                    attributes=json.loads(row[4] or "{}"),
                )
                for row in cur.fetchall()
            ]

    def get_relations(self, entity_name: str, direction: str = "both") -> List[Relation]:
        with self._lock:
            cur = self._conn.cursor()
            rows = []
            if direction in ("both", "out"):
                cur.execute(
                    "SELECT source, target, type, description, weight, attributes, source_doc, confidence, chunk_id FROM relations WHERE source = ?",
                    (entity_name,),
                )
                rows.extend(cur.fetchall())
            if direction in ("both", "in"):
                cur.execute(
                    "SELECT source, target, type, description, weight, attributes, source_doc, confidence, chunk_id FROM relations WHERE target = ?",
                    (entity_name,),
                )
                rows.extend(cur.fetchall())
            out = []
            for r in rows:
                attrs = json.loads(r[5] or "{}")
                attrs.update({"source_doc": r[6] or "", "confidence": float(r[7] or 1.0), "chunk_id": r[8]})
                out.append(
                    Relation(
                        source=r[0],
                        target=r[1],
                        type=r[2] or "",
                        description=r[3] or "",
                        weight=float(r[4] or 1.0),
                        attributes=attrs,
                    )
                )
            return out

    def list_relations(
        self,
        *,
        source: Optional[str] = None,
        target: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
    ) -> List[Relation]:
        clauses = ["1=1"]
        params: List[Any] = []
        if source:
            clauses.append("source = ?")
            params.append(source)
        if target:
            clauses.append("target = ?")
            params.append(target)
        if relation_type:
            clauses.append("type = ?")
            params.append(relation_type)
        params.append(max(1, int(limit)))
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                "SELECT source, target, type, description, weight, attributes, "
                "source_doc, confidence, chunk_id FROM relations WHERE "
                + " AND ".join(clauses)
                + " ORDER BY source, target, type LIMIT ?",
                params,
            )
            out: List[Relation] = []
            for row in cur.fetchall():
                attrs = json.loads(row[5] or "{}")
                attrs.update(
                    {
                        "source_doc": row[6] or "",
                        "confidence": float(row[7] or 1.0),
                        "chunk_id": row[8],
                    }
                )
                out.append(
                    Relation(
                        source=row[0],
                        target=row[1],
                        type=row[2] or "",
                        description=row[3] or "",
                        weight=float(row[4] or 1.0),
                        attributes=attrs,
                    )
                )
            return out

    def query_cypher(self, cypher: str, params: Optional[Dict] = None) -> List[Dict]:
        """Minimal Cypher-like subset."""
        with self._lock:
            return self._query_cypher_locked(cypher, params)

    def _query_cypher_locked(self, cypher: str, params: Optional[Dict] = None) -> List[Dict]:
        text = (cypher or "").strip()
        params = params or {}
        if not (text.upper().startswith("MATCH") and "RETURN" in text.upper()):
            return []
        try:
            return_part = text.split("RETURN", 1)[1]
            ret_cols = [c.strip() for c in return_part.split(",")]
            match_part = text.split("RETURN", 1)[0]
            rel_type = None
            source_label = None
            target_label = None
            where_name = None
            where_type = None
            if "-[" in match_part:
                _left, right = match_part.split("-[", 1)
                right_main = right.split("]->", 1)[0]
                rel_part = right_main.strip("[] ")
                if ":" in rel_part:
                    rel_type = rel_part.split(":", 1)[1].strip()
            left = match_part
            if "(" in left:
                left_main = left[left.rfind("(") + 1 : left.rfind(")")]
                if ":" in left_main:
                    source_label = left_main.split(":", 1)[1].strip()
            if ")->(" in match_part:
                right_node = match_part.split(")->(", 1)[1].split(")", 1)[0]
                if ":" in right_node:
                    target_label = right_node.split(":", 1)[1].strip()
            if "WHERE" in text.upper():
                where_clause = text.split("WHERE", 1)[1].split("RETURN", 1)[0]
                if "name" in where_clause and "=" in where_clause:
                    where_name = where_clause.split("=", 1)[1].strip().strip("'\"").strip()
                if "type" in where_clause and "=" in where_clause:
                    where_type = where_clause.split("=", 1)[1].strip().strip("'\"").strip()
            cur = self._conn.cursor()
            if rel_type:
                cur.execute(
                    "SELECT source, target, type, description, weight, attributes, source_doc, confidence, chunk_id FROM relations WHERE type = ?",
                    (rel_type,),
                )
            else:
                cur.execute(
                    "SELECT source, target, type, description, weight, attributes, source_doc, confidence, chunk_id FROM relations"
                )
            target_rows = []
            for row in cur.fetchall():
                if where_name and (row[0] != where_name and row[1] != where_name):
                    continue
                if target_label:
                    cur.execute("SELECT type FROM entities WHERE name = ?", (row[1],))
                    tr = cur.fetchone()
                    if not tr or (tr[0] or "") != target_label:
                        continue
                if source_label:
                    cur.execute("SELECT type FROM entities WHERE name = ?", (row[0],))
                    sr = cur.fetchone()
                    if not sr or (sr[0] or "") != source_label:
                        continue
                if where_type:
                    cur.execute("SELECT type FROM entities WHERE name = ?", (row[0],))
                    sr = cur.fetchone()
                    if not sr or (sr[0] or "") != where_type:
                        continue
                target_rows.append(row)
            results: List[Dict[str, Any]] = []
            for r in target_rows:
                item: Dict[str, Any] = {}
                for col in ret_cols:
                    key = col.lower()
                    if key in ("a", "source"):
                        ent = self.get_entity(r[0])
                        item["a"] = ent.__dict__ if ent else None
                    elif key in ("b", "target"):
                        ent2 = self.get_entity(r[1])
                        item["b"] = ent2.__dict__ if ent2 else None
                    elif key in ("r", "rel"):
                        item["r"] = {
                            "source": r[0],
                            "target": r[1],
                            "type": r[2],
                            "description": r[3],
                            "weight": float(r[4] or 1.0),
                        }
                    else:
                        item[key] = None
                results.append(item)
            return results
        except Exception:
            return []

    def count(self) -> Dict[str, int]:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("SELECT COUNT(*) FROM entities")
            entities = cur.fetchone()[0] or 0
            cur.execute("SELECT COUNT(*) FROM relations")
            relations = cur.fetchone()[0] or 0
            return {"entities": int(entities), "relations": int(relations)}

    def clear(self) -> None:
        with self._lock:
            try:
                cur = self._conn.cursor()
                cur.execute("DELETE FROM relations")
                cur.execute("DELETE FROM entities")
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


class Neo4jStore(KGStore):
    """Optional Neo4j backend."""

    def __init__(self, uri: str, user: str, password: str, database: str = "neo4j") -> None:
        try:
            from neo4j import GraphDatabase  # type: ignore
        except ImportError as exc:
            raise ImportError("neo4j driver is not installed. Install neo4j package.") from exc
        self.uri = uri
        self.user = user
        self.password = password
        self.database = database or "neo4j"
        self.driver = GraphDatabase.driver(uri, auth=(user, password))

    def _session(self):
        return self.driver.session(database=self.database)

    def upsert_entities(self, entities: List[Entity]) -> int:
        if not entities:
            return 0
        with self._session() as session:
            tx = session.begin_transaction()
            count = 0
            for e in entities:
                tx.run(
                    "MERGE (n:Entity {name: $name}) SET n.type = $type, n.description = $description, n.aliases = $aliases, n.attributes = $attributes, n.created_at = datetime()",
                    {"name": e.name, "type": e.type, "description": e.description, "aliases": [a for a in e.aliases], "attributes": dict(e.attributes)},
                )
                count += 1
            tx.commit()
            return count

    def upsert_relations(self, relations: List[Relation]) -> int:
        if not relations:
            return 0
        with self._session() as session:
            tx = session.begin_transaction()
            count = 0
            for r in relations:
                tx.run(
                    "MATCH (a:Entity {name: $source}) MATCH (b:Entity {name: $target}) MERGE (a)-[rel:RELATION {type: $type}]->(b) SET rel.description = $description, rel.weight = $weight, rel.attributes = $attributes, rel.source_doc = $source_doc, rel.confidence = $confidence, rel.created_at = datetime()",
                    {"source": r.source, "target": r.target, "type": r.type, "description": r.description, "weight": float(r.weight), "attributes": dict(r.attributes), "source_doc": r.attributes.get("source_doc", ""), "confidence": float(r.attributes.get("confidence", r.weight))},
                )
                count += 1
            tx.commit()
            return count

    def get_entity(self, name: str) -> Optional[Entity]:
        with self._session() as session:
            record = session.run(
                "MATCH (n:Entity {name: $name}) RETURN n.name AS name, n.type AS type, n.description AS description, n.aliases AS aliases, n.attributes AS attributes",
                {"name": name},
            ).single()
            if not record:
                return None
            return Entity(
                name=record["name"],
                type=record["type"] or "Other",
                description=record["description"] or "",
                aliases=[a for a in (record["aliases"] or [])],
                attributes=dict(record["attributes"] or {}),
            )

    def find_entities_by_name(self, name: str, fuzzy: bool = True, limit: int = 10) -> List[Entity]:
        with self._session() as session:
            if fuzzy:
                records = session.run(
                    "MATCH (n:Entity) WHERE toLower(n.name) CONTAINS toLower($name) RETURN n.name AS name, n.type AS type, n.description AS description, n.aliases AS aliases, n.attributes AS attributes LIMIT $limit",
                    {"name": name, "limit": limit},
                ).data()
            else:
                records = session.run(
                    "MATCH (n:Entity {name: $name}) RETURN n.name AS name, n.type AS type, n.description AS description, n.aliases AS aliases, n.attributes AS attributes LIMIT $limit",
                    {"name": name, "limit": limit},
                ).data()
            return [
                Entity(
                    name=r["name"],
                    type=r["type"] or "Other",
                    description=r["description"] or "",
                    aliases=[a for a in (r["aliases"] or [])],
                    attributes=dict(r["attributes"] or {}),
                )
                for r in records
            ]

    def get_relations(self, entity_name: str, direction: str = "both") -> List[Relation]:
        with self._session() as session:
            out_records: List[dict] = []
            in_records: List[dict] = []
            if direction in ("both", "out"):
                out_records = session.run(
                    "MATCH (a:Entity {name: $name})-[r:RELATION]->(b:Entity) RETURN a.name AS source, b.name AS target, r.type AS type, r.description AS description, r.weight AS weight, r.attributes AS attributes, r.source_doc AS source_doc, r.confidence AS confidence",
                    {"name": entity_name},
                ).data()
            if direction in ("both", "in"):
                in_records = session.run(
                    "MATCH (a:Entity {name: $name})<-[r:RELATION]-(b:Entity) RETURN b.name AS source, a.name AS target, r.type AS type, r.description AS description, r.weight AS weight, r.attributes AS attributes, r.source_doc AS source_doc, r.confidence AS confidence",
                    {"name": entity_name},
                ).data()

            def _to_rel(rec):
                return Relation(
                    source=rec["source"],
                    target=rec["target"],
                    type=rec["type"] or "",
                    description=rec["description"] or "",
                    weight=float(rec["weight"] or 1.0),
                    attributes={**(rec["attributes"] or {}), "source_doc": rec.get("source_doc") or "", "confidence": float(rec.get("confidence") or 1.0)},
                )

            return [_to_rel(rec) for rec in out_records] + [_to_rel(rec) for rec in in_records]

    def list_entities(
        self, *, entity_type: Optional[str] = None, limit: int = 50
    ) -> List[Entity]:
        with self._session() as session:
            records = session.run(
                "MATCH (n:Entity) WHERE $entity_type IS NULL OR n.type = $entity_type "
                "RETURN n.name AS name, n.type AS type, n.description AS description, "
                "n.aliases AS aliases, n.attributes AS attributes "
                "ORDER BY n.name LIMIT $limit",
                {
                    "entity_type": entity_type,
                    "limit": max(1, int(limit)),
                },
            ).data()
            return [
                Entity(
                    name=row["name"],
                    type=row["type"] or "Other",
                    description=row["description"] or "",
                    aliases=[item for item in (row["aliases"] or [])],
                    attributes=dict(row["attributes"] or {}),
                )
                for row in records
            ]

    def list_relations(
        self,
        *,
        source: Optional[str] = None,
        target: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
    ) -> List[Relation]:
        with self._session() as session:
            records = session.run(
                "MATCH (a:Entity)-[r:RELATION]->(b:Entity) "
                "WHERE ($source IS NULL OR a.name = $source) "
                "AND ($target IS NULL OR b.name = $target) "
                "AND ($relation_type IS NULL OR r.type = $relation_type) "
                "RETURN a.name AS source, b.name AS target, r.type AS type, "
                "r.description AS description, r.weight AS weight, "
                "r.attributes AS attributes, r.source_doc AS source_doc, "
                "r.confidence AS confidence "
                "ORDER BY a.name, b.name, r.type LIMIT $limit",
                {
                    "source": source,
                    "target": target,
                    "relation_type": relation_type,
                    "limit": max(1, int(limit)),
                },
            ).data()
            return [
                Relation(
                    source=row["source"],
                    target=row["target"],
                    type=row["type"] or "",
                    description=row["description"] or "",
                    weight=float(row["weight"] or 1.0),
                    attributes={
                        **(row.get("attributes") or {}),
                        "source_doc": row.get("source_doc") or "",
                        "confidence": float(row.get("confidence") or 1.0),
                    },
                )
                for row in records
            ]

    def query_cypher(self, cypher: str, params: Optional[Dict] = None) -> List[Dict]:
        with self._session() as session:
            try:
                result = session.run(cypher, dict(params or {}))
                return [dict(r) for r in result.data()]
            except Exception:
                return []

    def count(self) -> Dict[str, int]:
        with self._session() as session:
            entities = session.run("MATCH (n:Entity) RETURN count(n) AS c").single()["c"]
            relations = session.run("MATCH ()-[r:RELATION]->() RETURN count(r) AS c").single()["c"]
            return {"entities": int(entities), "relations": int(relations)}

    def clear(self) -> None:
        with self._session() as session:
            session.run("MATCH (n:Entity) DETACH DELETE n")


class PostgresGraphStore(KGStore):
    """Tenant-scoped graph store in the main relational database.

    Entities and relations live in ``kg_entities`` / ``kg_relations`` so every
    API or worker replica sees the same graph and no local file is required.
    Write methods accept an optional SQLAlchemy ``session`` so a caller can
    commit graph changes atomically with the rest of an ingestion transaction.
    """

    backend_name = "postgres"

    def __init__(
        self,
        tenant_id: str = "default",
        *,
        session_factory: Any = None,
        engine: Any = None,
        allow_sqlite_compat: bool = False,
    ) -> None:
        from sqlalchemy.orm import sessionmaker

        if session_factory is None:
            if engine is None:
                from src.db.database import SessionLocal, engine as default_engine

                session_factory = SessionLocal
                engine = default_engine
            else:
                session_factory = sessionmaker(
                    bind=engine, autocommit=False, autoflush=False
                )
        if engine is None:
            engine = getattr(session_factory, "kw", {}).get("bind")
        self.engine = engine
        self._session_factory = session_factory
        self.tenant_id = str(tenant_id or "default")
        dialect = str(getattr(getattr(engine, "dialect", None), "name", "") or "").lower()
        if dialect != "postgresql" and not allow_sqlite_compat:
            raise RuntimeError(
                "PostgreSQL 图谱后端必须连接 PostgreSQL；SQLite 兼容模式仅供测试显式启用"
            )
        self.dialect_name = dialect
        self.transaction_mode = "postgres_acid" if dialect == "postgresql" else "sql_acid"
        self.acid_capable = True
        self.shared_storage = dialect == "postgresql"
        # Importing the models also guarantees metadata registration in tests
        # that build an isolated engine before importing the API package.
        from src.db.models import KGEntityRecord, KGRelationRecord  # noqa: F401

    @contextmanager
    def _session(self, session: Any = None):
        if session is not None:
            yield session
            session.flush()
            return
        db = self._session_factory()
        try:
            with db.begin():
                yield db
        finally:
            db.close()

    @property
    def session_factory(self) -> Any:
        """Expose the shared Session factory for multi-step ACID writes."""
        return self._session_factory

    def _lock_tenant(self, db: Any) -> None:
        """Serialize read-modify-write graph updates for one tenant.

        Concurrent ingest workers can extract the same entity at the same
        time; without this lock both transactions see no row and race on the
        composite primary key. PostgreSQL advisory locks are transaction
        scoped, so they release automatically on commit or rollback.
        """
        if self.dialect_name != "postgresql":
            return
        from sqlalchemy import text

        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"kg:{self.tenant_id}"},
        )

    def _entity_from_row(self, row: Any) -> Entity:
        return Entity(
            name=row.name,
            type=row.entity_type or "Other",
            description=row.description or "",
            aliases=json.loads(row.aliases_json or "[]"),
            attributes=json.loads(row.attributes_json or "{}"),
        )

    def _relation_from_row(self, row: Any) -> Relation:
        try:
            attributes = json.loads(row.attributes_json or "{}")
        except (TypeError, ValueError):
            attributes = {}
        attributes.update(
            {
                "source_doc": row.source_doc or "",
                "confidence": float(row.confidence or 1.0),
                "chunk_id": row.chunk_id,
            }
        )
        return Relation(
            source=row.source_name,
            target=row.target_name,
            type=row.relation_type or "",
            description=row.description or "",
            weight=float(row.weight or 1.0),
            attributes=attributes,
        )

    def upsert_entities(self, entities: List[Entity], *, session: Any = None) -> int:
        if not entities:
            return 0
        from src.db.models import KGEntityRecord

        with self._session(session) as db:
            self._lock_tenant(db)
            seen: Dict[str, Entity] = {}
            for entity in entities:
                if not entity.name:
                    continue
                old = seen.get(entity.name)
                if old is None:
                    seen[entity.name] = entity
                    continue
                seen[entity.name] = Entity(
                    name=old.name,
                    type=old.type or entity.type,
                    description=old.description or entity.description,
                    aliases=list(dict.fromkeys([*old.aliases, *entity.aliases])),
                    attributes={**(old.attributes or {}), **(entity.attributes or {})},
                )
            for entity in seen.values():
                row = (
                    db.query(KGEntityRecord)
                    .filter(
                        KGEntityRecord.tenant_id == self.tenant_id,
                        KGEntityRecord.name == entity.name,
                    )
                    .first()
                )
                if row is None:
                    db.add(
                        KGEntityRecord(
                            tenant_id=self.tenant_id,
                            name=entity.name,
                            entity_type=entity.type or "Other",
                            description=entity.description or "",
                            aliases_json=json.dumps(entity.aliases or [], ensure_ascii=False),
                            attributes_json=json.dumps(
                                entity.attributes or {}, ensure_ascii=False, default=str
                            ),
                        )
                    )
                else:
                    row.entity_type = entity.type or row.entity_type or "Other"
                    row.description = entity.description or row.description or ""
                    row.aliases_json = json.dumps(entity.aliases or [], ensure_ascii=False)
                    row.attributes_json = json.dumps(
                        entity.attributes or {}, ensure_ascii=False, default=str
                    )
            db.flush()
            return len(seen)

    def upsert_relations(self, relations: List[Relation], *, session: Any = None) -> int:
        if not relations:
            return 0
        from src.db.models import KGEntityRecord, KGRelationRecord

        with self._session(session) as db:
            self._lock_tenant(db)
            existing_names = {
                row[0]
                for row in db.query(KGEntityRecord.name)
                .filter(KGEntityRecord.tenant_id == self.tenant_id)
                .all()
            }
            for relation in relations:
                for endpoint in (relation.source, relation.target):
                    if endpoint and endpoint not in existing_names:
                        db.add(
                            KGEntityRecord(
                                tenant_id=self.tenant_id,
                                name=endpoint,
                                entity_type="Other",
                                description="",
                                aliases_json="[]",
                                attributes_json="{}",
                            )
                        )
                        existing_names.add(endpoint)
            db.flush()
            count = 0
            for relation in relations:
                if not relation.source or not relation.target:
                    continue
                attrs = dict(relation.attributes or {})
                row = (
                    db.query(KGRelationRecord)
                    .filter(
                        KGRelationRecord.tenant_id == self.tenant_id,
                        KGRelationRecord.source_name == relation.source,
                        KGRelationRecord.target_name == relation.target,
                        KGRelationRecord.relation_type == relation.type,
                    )
                    .first()
                )
                values = {
                    "description": relation.description or "",
                    "weight": float(relation.weight),
                    "attributes_json": json.dumps(
                        {
                            k: v
                            for k, v in attrs.items()
                            if k not in {"source_doc", "confidence", "chunk_id"}
                        },
                        ensure_ascii=False,
                        default=str,
                    ),
                    "source_doc": str(attrs.get("source_doc") or ""),
                    "confidence": float(attrs.get("confidence", relation.weight)),
                    "chunk_id": attrs.get("chunk_id"),
                }
                if row is None:
                    db.add(
                        KGRelationRecord(
                            tenant_id=self.tenant_id,
                            source_name=relation.source,
                            target_name=relation.target,
                            relation_type=relation.type,
                            **values,
                        )
                    )
                else:
                    for key, value in values.items():
                        setattr(row, key, value)
                count += 1
            db.flush()
            return count

    def get_entity(self, name: str, *, session: Any = None) -> Optional[Entity]:
        from src.db.models import KGEntityRecord

        with self._session(session) as db:
            row = (
                db.query(KGEntityRecord)
                .filter(
                    KGEntityRecord.tenant_id == self.tenant_id,
                    KGEntityRecord.name == name,
                )
                .first()
            )
            return self._entity_from_row(row) if row is not None else None

    def find_entities_by_name(
        self, name: str, fuzzy: bool = True, limit: int = 10, *, session: Any = None
    ) -> List[Entity]:
        from sqlalchemy import func, or_

        from src.db.models import KGEntityRecord

        with self._session(session) as db:
            query = db.query(KGEntityRecord).filter(
                KGEntityRecord.tenant_id == self.tenant_id
            )
            rows: List[Any] = []
            if fuzzy:
                pattern = f"%{name}%"
                rows = (
                    query.filter(
                        or_(
                            KGEntityRecord.name.ilike(pattern),
                            KGEntityRecord.description.ilike(pattern),
                        )
                    )
                    .order_by(func.length(KGEntityRecord.name).asc())
                    .limit(max(1, int(limit)))
                    .all()
                )
            if not rows:
                rows = query.filter(KGEntityRecord.name == name).limit(max(1, int(limit))).all()
            return [self._entity_from_row(row) for row in rows]

    def get_relations(
        self, entity_name: str, direction: str = "both", *, session: Any = None
    ) -> List[Relation]:
        from src.db.models import KGRelationRecord

        with self._session(session) as db:
            query = db.query(KGRelationRecord).filter(
                KGRelationRecord.tenant_id == self.tenant_id
            )
            rows: List[Any] = []
            if direction in ("both", "out"):
                rows.extend(
                    query.filter(KGRelationRecord.source_name == entity_name).all()
                )
            if direction in ("both", "in"):
                rows.extend(
                    query.filter(KGRelationRecord.target_name == entity_name).all()
                )
            return [self._relation_from_row(row) for row in rows]

    def list_entities(
        self,
        *,
        entity_type: Optional[str] = None,
        limit: int = 50,
        session: Any = None,
    ) -> List[Entity]:
        from src.db.models import KGEntityRecord

        with self._session(session) as db:
            query = db.query(KGEntityRecord).filter(
                KGEntityRecord.tenant_id == self.tenant_id
            )
            if entity_type:
                query = query.filter(KGEntityRecord.entity_type == entity_type)
            rows = (
                query.order_by(KGEntityRecord.name.asc())
                .limit(max(1, int(limit)))
                .all()
            )
            return [self._entity_from_row(row) for row in rows]

    def list_relations(
        self,
        *,
        source: Optional[str] = None,
        target: Optional[str] = None,
        relation_type: Optional[str] = None,
        limit: int = 100,
        session: Any = None,
    ) -> List[Relation]:
        from src.db.models import KGRelationRecord

        with self._session(session) as db:
            query = db.query(KGRelationRecord).filter(
                KGRelationRecord.tenant_id == self.tenant_id
            )
            if source:
                query = query.filter(KGRelationRecord.source_name == source)
            if target:
                query = query.filter(KGRelationRecord.target_name == target)
            if relation_type:
                query = query.filter(KGRelationRecord.relation_type == relation_type)
            rows = (
                query.order_by(
                    KGRelationRecord.source_name.asc(),
                    KGRelationRecord.target_name.asc(),
                    KGRelationRecord.relation_type.asc(),
                )
                .limit(max(1, int(limit)))
                .all()
            )
            return [self._relation_from_row(row) for row in rows]

    def query_cypher(
        self, cypher: str, params: Optional[Dict] = None, *, session: Any = None
    ) -> List[Dict]:
        """Minimal Cypher-like subset compatible with the SQLite fallback."""
        from src.db.models import KGRelationRecord

        text_value = (cypher or "").strip()
        if not (text_value.upper().startswith("MATCH") and "RETURN" in text_value.upper()):
            return []
        try:
            return_part = text_value.split("RETURN", 1)[1]
            ret_cols = [col.strip() for col in return_part.split(",")]
            match_part = text_value.split("RETURN", 1)[0]
            rel_type = None
            target_label = None
            where_name = None
            if "-[" in match_part:
                _left, right = match_part.split("-[", 1)
                rel_part = right.split("]->", 1)[0].strip("[] ")
                if ":" in rel_part:
                    rel_type = rel_part.split(":", 1)[1].strip()
            if ")->(" in match_part:
                right_node = match_part.split(")->(", 1)[1].split(")", 1)[0]
                if ":" in right_node:
                    target_label = right_node.split(":", 1)[1].strip()
            if "WHERE" in text_value.upper():
                where_clause = text_value.split("WHERE", 1)[1].split("RETURN", 1)[0]
                if "name" in where_clause and "=" in where_clause:
                    where_name = where_clause.split("=", 1)[1].strip().strip("'\"")
            with self._session(session) as db:
                query = db.query(KGRelationRecord).filter(
                    KGRelationRecord.tenant_id == self.tenant_id
                )
                if rel_type:
                    query = query.filter(KGRelationRecord.relation_type == rel_type)
                rows = query.all()
                results: List[Dict[str, Any]] = []
                for row in rows:
                    if where_name and where_name not in (row.source_name, row.target_name):
                        continue
                    if target_label:
                        target_entity = self.get_entity(row.target_name)
                        if target_entity is None or target_entity.type != target_label:
                            continue
                    item: Dict[str, Any] = {}
                    for col in ret_cols:
                        key = col.lower()
                        if key in ("a", "source"):
                            entity = self.get_entity(row.source_name)
                            item["a"] = entity.__dict__ if entity else None
                        elif key in ("b", "target"):
                            entity = self.get_entity(row.target_name)
                            item["b"] = entity.__dict__ if entity else None
                        elif key in ("r", "rel"):
                            item["r"] = {
                                "source": row.source_name,
                                "target": row.target_name,
                                "type": row.relation_type,
                                "description": row.description,
                                "weight": float(row.weight or 1.0),
                            }
                        else:
                            item[key] = None
                    results.append(item)
                return results
        except Exception:
            return []

    def count(self, *, session: Any = None) -> Dict[str, int]:
        from src.db.models import KGEntityRecord, KGRelationRecord

        with self._session(session) as db:
            entities = (
                db.query(KGEntityRecord)
                .filter(KGEntityRecord.tenant_id == self.tenant_id)
                .count()
            )
            relations = (
                db.query(KGRelationRecord)
                .filter(KGRelationRecord.tenant_id == self.tenant_id)
                .count()
            )
            return {"entities": int(entities), "relations": int(relations)}

    def clear(self, *, session: Any = None) -> None:
        from src.db.models import KGEntityRecord, KGRelationRecord

        with self._session(session) as db:
            self._lock_tenant(db)
            db.query(KGRelationRecord).filter(
                KGRelationRecord.tenant_id == self.tenant_id
            ).delete(synchronize_session=False)
            db.query(KGEntityRecord).filter(
                KGEntityRecord.tenant_id == self.tenant_id
            ).delete(synchronize_session=False)

    def close(self) -> None:
        return None


def persist_graph(
    store: Any,
    entities: List[Entity],
    relations: List[Relation],
) -> Tuple[int, int]:
    """Persist extracted entities and relations as one graph write.

    PostgreSQL graph stores advertise a shared ``session_factory``. Using one
    transaction for both calls prevents an API request or ingestion job from
    committing entities when relation persistence fails halfway through. The
    local SQLite and external Neo4j adapters keep their historical behavior
    until they can participate in the same relational transaction.
    """
    entity_rows = list(entities or [])
    relation_rows = list(relations or [])
    if not entity_rows and not relation_rows:
        return 0, 0

    factory = (
        getattr(store, "session_factory", None)
        if getattr(store, "acid_capable", False)
        else None
    )
    if callable(factory):
        db = factory()
        try:
            with db.begin():
                entity_count = (
                    store.upsert_entities(entity_rows, session=db)
                    if entity_rows
                    else 0
                )
                relation_count = (
                    store.upsert_relations(relation_rows, session=db)
                    if relation_rows
                    else 0
                )
            return int(entity_count), int(relation_count)
        finally:
            db.close()

    entity_count = store.upsert_entities(entity_rows) if entity_rows else 0
    relation_count = store.upsert_relations(relation_rows) if relation_rows else 0
    return int(entity_count), int(relation_count)


def create_kg_store(
    config: Dict,
    *,
    session_factory: Any = None,
    engine: Any = None,
    allow_sqlite_compat: bool = False,
) -> KGStore:
    """Create a KGStore from config. Backend failures never silently downgrade."""
    backend = str(config.get("backend") or "sqlite").strip().lower()
    if backend in {"postgres", "postgresql", "database", "sql"}:
        tenant_id = str(
            config.get("tenant_id") or config.get("user_id") or "default"
        )
        return PostgresGraphStore(
            tenant_id=tenant_id,
            session_factory=session_factory,
            engine=engine,
            allow_sqlite_compat=allow_sqlite_compat,
        )
    if backend == "neo4j":
        try:
            neo4j_cfg = config.get("neo4j", {})
            return Neo4jStore(
                uri=str(neo4j_cfg.get("uri", "bolt://localhost:7687")),
                user=str(neo4j_cfg.get("user", "neo4j")),
                password=str(neo4j_cfg.get("password", "")),
                database=str(neo4j_cfg.get("database", "neo4j")),
            )
        except Exception as exc:
            if config.get("fallback_on_error") is not True:
                raise RuntimeError(
                    f"Neo4j 图谱后端初始化失败（已禁止静默回退 SQLite）: {exc}"
                ) from exc
            from src.utils import get_logger

            get_logger("kg.store").warning(
                "Neo4j 不可用，按 fallback_on_error=true 回退到 SQLite: %s", exc
            )
    sqlite_path = config.get("sqlite_path", "data/kg.db")
    return SQLiteGraphStore(db_path=sqlite_path)
