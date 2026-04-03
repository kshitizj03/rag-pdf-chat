"""Document management endpoints."""

from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException
import structlog

from db import get_collection
from models.schemas import (
    DocumentResponse,
    DocumentListResponse,
    DeleteResponse,
    ErrorResponse,
)
from services import DocumentRetriever
from middleware.session import get_session_id

logger = structlog.get_logger()
router = APIRouter(prefix="/documents", tags=["documents"])


@router.get(
    "",
    response_model=DocumentListResponse,
)
async def list_documents(
    session_id: str = Depends(get_session_id),
):
    """
    List all documents uploaded in the current session.
    
    Returns document metadata including filename, page count, and upload time.
    """
    collection = get_collection()
    
    # Get all chunks for this session
    results = collection.get(
        where={"session_id": session_id},
        include=["metadatas"],
    )
    
    # Group by document ID
    documents_map: dict[str, dict] = {}
    
    for metadata in results.get("metadatas", []):
        doc_id = metadata.get("doc_id")
        if not doc_id:
            continue
            
        if doc_id not in documents_map:
            documents_map[doc_id] = {
                "id": doc_id,
                "filename": metadata.get("filename", "Unknown"),
                "num_pages": 0,
                "num_chunks": 0,
                "uploaded_at": datetime.now(),  # ChromaDB doesn't store timestamps
                "file_size_bytes": metadata.get("file_size_bytes", 0),
            }
        
        documents_map[doc_id]["num_chunks"] += 1
        page_num = metadata.get("page_number", 0)
        if page_num > documents_map[doc_id]["num_pages"]:
            documents_map[doc_id]["num_pages"] = page_num
    
    documents = [
        DocumentResponse(**doc_data)
        for doc_data in documents_map.values()
    ]
    
    # Sort by most recently added (we'll use doc_id as a proxy since UUIDs are time-ordered)
    documents.sort(key=lambda d: d.id, reverse=True)
    
    logger.info(
        "documents_listed",
        session_id=session_id,
        count=len(documents),
    )
    
    return DocumentListResponse(
        documents=documents,
        total_count=len(documents),
    )


@router.delete(
    "/{doc_id}",
    response_model=DeleteResponse,
    responses={
        404: {"model": ErrorResponse, "description": "Document not found"},
    },
)
async def delete_document(
    doc_id: str,
    session_id: str = Depends(get_session_id),
):
    """
    Delete a document and all its associated chunks.
    
    This permanently removes the document from the vector store.
    """
    retriever = DocumentRetriever()
    
    # Check if document exists
    chunks = retriever.get_document_chunks(session_id, doc_id)
    
    if not chunks:
        raise HTTPException(
            status_code=404,
            detail=f"Document with ID '{doc_id}' not found",
        )
    
    # Delete all chunks
    num_deleted = retriever.delete_document_chunks(session_id, doc_id)
    
    logger.info(
        "document_deleted",
        doc_id=doc_id,
        session_id=session_id,
        chunks_deleted=num_deleted,
    )
    
    return DeleteResponse(
        success=True,
        message=f"Document deleted successfully ({num_deleted} chunks removed)",
        doc_id=doc_id,
    )
