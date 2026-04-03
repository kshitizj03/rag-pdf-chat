"""Pydantic schemas for API request/response models."""

from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, Field


class Message(BaseModel):
    """A single message in conversation history."""
    role: Literal["user", "assistant"]
    content: str


class ConversationHistory(BaseModel):
    """Conversation history for contextual queries."""
    messages: list[Message] = Field(default_factory=list, max_length=10)


class SourceCitation(BaseModel):
    """Source citation for an answer."""
    filename: str
    page: int
    chunk_index: int
    chunk_preview: str = Field(..., max_length=200)
    relevance_score: float = Field(..., ge=0, le=1)


class UploadResponse(BaseModel):
    """Response after successful document upload."""
    doc_id: str
    filename: str
    num_chunks: int
    num_pages: int
    message: str = "Document uploaded successfully"


class DocumentResponse(BaseModel):
    """Single document metadata."""
    id: str
    filename: str
    num_pages: int
    num_chunks: int
    uploaded_at: datetime
    file_size_bytes: int


class DocumentListResponse(BaseModel):
    """List of all documents for a session."""
    documents: list[DocumentResponse]
    total_count: int


class QueryRequest(BaseModel):
    """Request body for querying documents."""
    question: str = Field(..., min_length=1, max_length=2000)
    doc_id: Optional[str] = Field(None, description="Optional: filter to specific document")
    conversation_history: ConversationHistory = Field(default_factory=ConversationHistory)


class QueryResponse(BaseModel):
    """Full response after query completion (used for non-streaming)."""
    answer: str
    sources: list[SourceCitation]
    tokens_used: int


class ErrorResponse(BaseModel):
    """Standard error response."""
    error: str
    detail: Optional[str] = None
    code: str


class DeleteResponse(BaseModel):
    """Response after document deletion."""
    success: bool
    message: str
    doc_id: str
