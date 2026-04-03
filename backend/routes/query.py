"""Query endpoint with streaming response."""

import json
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sse_starlette.sse import EventSourceResponse
import structlog

from config import get_settings
from models.schemas import QueryRequest, SourceCitation
from services import DocumentRetriever, GeminiLLM
from middleware.session import get_session_id

logger = structlog.get_logger()
router = APIRouter(tags=["query"])


@router.post("/query")
async def query_documents(
    request: QueryRequest,
    session_id: str = Depends(get_session_id),
):
    """
    Query uploaded documents and get a streaming response.
    
    The query will:
    1. Embed the question using Gemini
    2. Retrieve top-K relevant chunks from ChromaDB
    3. Generate a streaming answer using Gemini LLM
    4. Return sources with the response
    
    Returns a Server-Sent Events (SSE) stream with:
    - `token` events: Individual tokens of the answer
    - `sources` event: Source citations after answer is complete
    - `done` event: Signal that the stream is complete
    """
    logger.info(
        "query_started",
        question_length=len(request.question),
        doc_id=request.doc_id,
        session_id=session_id,
        history_length=len(request.conversation_history.messages),
    )
    
    # Retrieve relevant chunks
    retriever = DocumentRetriever()
    chunks = retriever.retrieve(
        query=request.question,
        session_id=session_id,
        doc_id=request.doc_id,
    )
    
    if not chunks:
        logger.warning(
            "no_chunks_found",
            session_id=session_id,
            doc_id=request.doc_id,
        )
    
    # Build source citations
    sources = [
        SourceCitation(
            filename=chunk.filename,
            page=chunk.page_number,
            chunk_index=chunk.chunk_index,
            chunk_preview=chunk.text[:197] + "..." if len(chunk.text) > 200 else chunk.text,
            relevance_score=chunk.relevance_score,
        )
        for chunk in chunks
    ]
    
    # Create streaming response generator
    async def generate_events():
        llm = GeminiLLM()
        
        try:
            # Stream the answer tokens
            async for token in llm.generate_answer_stream(
                question=request.question,
                chunks=chunks,
                conversation_history=request.conversation_history.messages,
            ):
                yield {
                    "event": "token",
                    "data": json.dumps({"token": token}),
                }
            
            # Send sources after answer is complete
            yield {
                "event": "sources",
                "data": json.dumps({
                    "sources": [source.model_dump() for source in sources]
                }),
            }
            
            # Signal completion
            yield {
                "event": "done",
                "data": json.dumps({"status": "complete"}),
            }
            
            logger.info(
                "query_complete",
                session_id=session_id,
                num_sources=len(sources),
            )
            
        except Exception as e:
            logger.error(
                "query_failed",
                error=str(e),
                session_id=session_id,
            )
            yield {
                "event": "error",
                "data": json.dumps({"error": str(e)}),
            }
    
    return EventSourceResponse(generate_events())
