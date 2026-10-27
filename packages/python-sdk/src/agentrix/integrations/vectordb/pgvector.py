"""Read-only PostgreSQL/pgvector adapter with validated SQL identifiers."""

import importlib
import json
import re
from typing import Any, Literal, cast

from agentrix.rag.embeddings import EmbeddingProvider

from .base import (
    ManagedVectorRetriever,
    ScoreSemantics,
    VectorHit,
    VectorIndexProfile,
    VectorStoreConfigurationError,
)

type PgVectorMetric = Literal["cosine", "euclidean", "dot_product"]
_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")
_OPERATORS: dict[PgVectorMetric, str] = {
    "cosine": "<=>",
    "euclidean": "<->",
    "dot_product": "<#>",
}


class PgVectorRetriever(ManagedVectorRetriever):
    """Query an existing table; this adapter never creates or mutates rows."""

    def __init__(
        self,
        dsn: str,
        *,
        embedding_provider: EmbeddingProvider,
        table_name: str = "public.agentrix_rag_documents",
        metric: PgVectorMetric = "cosine",
        connect_timeout: float = 5.0,
        query_timeout_ms: int = 10_000,
        index_profile: VectorIndexProfile | None = None,
    ) -> None:
        if not isinstance(dsn, str) or not dsn.strip():
            raise VectorStoreConfigurationError("pgvector DSN is required")
        if (
            type(connect_timeout) not in (int, float)
            or not 0.1 <= connect_timeout <= 60
        ):
            raise VectorStoreConfigurationError(
                "pgvector connect timeout is out of bounds"
            )
        if metric not in _OPERATORS:
            raise VectorStoreConfigurationError(
                "pgvector metric must be cosine, euclidean, or dot_product"
            )
        if type(query_timeout_ms) is not int or not 100 <= query_timeout_ms <= 60_000:
            raise VectorStoreConfigurationError(
                "pgvector query timeout must be between 100 and 60000 ms"
            )
        self._dsn = dsn
        self._table = _qualified_table(table_name)
        self.metric: PgVectorMetric = metric
        self._connect_timeout = float(connect_timeout)
        self._query_timeout_ms = query_timeout_ms
        super().__init__(
            embedding_provider=embedding_provider,
            metric_identity=f"pgvector:{metric}",
            index_profile=index_profile,
            index_id=table_name,
        )

    def _query(
        self,
        *,
        vector: tuple[float, ...],
        top_k: int,
        metadata_filter: dict[str, str | int | float | bool],
    ) -> tuple[VectorHit, ...]:
        try:
            psycopg = cast(Any, importlib.import_module("psycopg"))
            Vector = cast(Any, importlib.import_module("pgvector")).Vector
            register_vector = cast(
                Any, importlib.import_module("pgvector.psycopg")
            ).register_vector
        except ImportError:
            from .base import OptionalVectorDependencyError

            raise OptionalVectorDependencyError(
                "pgvector support requires `pip install 'agentrix[pgvector]'`."
            ) from None

        operator = _OPERATORS[self.metric]
        filter_json = json.dumps(
            metadata_filter, separators=(",", ":"), allow_nan=False
        )
        sql = (
            "SELECT document_id::text, content, metadata, version, "
            f"embedding {operator} %s::vector AS distance "
            f"FROM {self._table} "
            "WHERE metadata @> %s::jsonb "
            f"ORDER BY embedding {operator} %s::vector ASC LIMIT %s"
        )
        try:
            with psycopg.connect(
                self._dsn, connect_timeout=self._connect_timeout
            ) as connection:
                extension = connection.execute(
                    "SELECT EXISTS (SELECT 1 FROM pg_extension "
                    "WHERE extname = 'vector')"
                ).fetchone()
                if extension is None or extension[0] is not True:
                    raise VectorStoreConfigurationError(
                        "PostgreSQL does not have the pgvector extension installed"
                    )
                connection.execute(
                    "SELECT set_config('statement_timeout', %s, true)",
                    (str(self._query_timeout_ms),),
                )
                register_vector(connection)
                rows = connection.execute(
                    sql,
                    (Vector(list(vector)), filter_json, Vector(list(vector)), top_k),
                ).fetchall()
        except VectorStoreConfigurationError:
            raise
        except Exception:
            raise RuntimeError("pgvector query failed") from None
        hits: list[VectorHit] = []
        for document_id, content, metadata, version, distance in rows:
            raw = float(distance)
            if self.metric == "cosine":
                score = 1.0 - raw
                semantics: ScoreSemantics = "cosine_similarity"
                higher_is_better = True
            elif self.metric == "dot_product":
                score = -raw
                semantics = "dot_product"
                higher_is_better = True
            else:
                score = None
                semantics = "euclidean_distance"
                higher_is_better = False
            hits.append(
                VectorHit(
                    document_id=str(document_id),
                    content=content,
                    metadata=metadata,
                    raw_score=raw,
                    score=score,
                    score_semantics=semantics,
                    score_higher_is_better=higher_is_better,
                    version=version,
                )
            )
        return tuple(hits)


def _qualified_table(value: str) -> str:
    parts = value.split(".")
    if len(parts) not in (1, 2) or any(
        not _IDENTIFIER.fullmatch(part) for part in parts
    ):
        raise VectorStoreConfigurationError(
            "pgvector table must be a simple table or schema.table identifier"
        )
    return ".".join(f'"{part}"' for part in parts)
