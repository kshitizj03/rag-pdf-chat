"""Find the passages that may answer a question, by meaning and by words."""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class Hit:
    document_id: UUID
    filename: str
    page: int
    header: str
    text: str
    vector_rank: int | None  # None: not among the best of that search
    keyword_rank: int | None
