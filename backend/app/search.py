"""Find the passages that may answer a question, by meaning and by words."""

from dataclasses import dataclass
from uuid import UUID

from pgvector import Vector
from psycopg import AsyncConnection


@dataclass(frozen=True)
class Hit:
    document_id: UUID
    filename: str
    page: int
    header: str
    text: str
    vector_rank: int | None  # None: not among the best of that search
    keyword_rank: int | None
    position: int  # among the passages of its page, from 0


# the best 30 of each search, merged by reciprocal rank fusion
_SEARCH = """
WITH q AS (
  -- Postgres joins the words of a question with AND, which matches almost nothing
  SELECT (SELECT string_agg(quote_literal(lexeme), ' | ')::tsquery
          FROM unnest(to_tsvector('english', %(question)s))) AS words
), v AS (
  SELECT id, row_number() OVER (ORDER BY embedding <=> %(vector)s, id) AS rank
  FROM passages WHERE document_id = ANY(%(documents)s) ORDER BY rank LIMIT 30
), k AS (
  SELECT id, row_number() OVER (ORDER BY ts_rank(search, words) DESC, id) AS rank
  FROM passages, q WHERE document_id = ANY(%(documents)s) AND search @@ words ORDER BY rank LIMIT 30
)
SELECT p.document_id, d.filename, p.page, p.header, p.text, v.rank, k.rank, p.position
FROM passages p JOIN documents d ON d.id = p.document_id
LEFT JOIN v ON v.id = p.id LEFT JOIN k ON k.id = p.id
WHERE v.id IS NOT NULL OR k.id IS NOT NULL
ORDER BY coalesce(1.0 / (60 + v.rank), 0) + coalesce(1.0 / (60 + k.rank), 0) DESC, p.id
LIMIT %(limit)s
"""


async def search(
    conn: AsyncConnection,
    document_ids: list[UUID],
    question: str,
    vector: list[float],
    limit: int = 10,
) -> list[Hit]:
    """The best passages of these documents. Pass ids from `visitors.visible_documents` only."""
    cursor = await conn.execute(
        _SEARCH,
        {
            "documents": document_ids,
            "question": question,
            "vector": Vector(vector),
            "limit": limit,
        },
    )
    return [Hit(*row) for row in await cursor.fetchall()]
