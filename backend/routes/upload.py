"""Document upload endpoint."""

import uuid
from fastapi import APIRouter, UploadFile, File, HTTPException, Depends, Request
from fastapi.responses import JSONResponse
import structlog

from config import get_settings
from db import get_collection
from models.schemas import UploadResponse, ErrorResponse
from services import PDFChunker, GeminiEmbedder
from middleware.session import get_session_id

logger = structlog.get_logger()
router = APIRouter(tags=["upload"])


def validate_pdf(file: UploadFile) -> None:
    """Validate uploaded file is a PDF."""
    settings = get_settings()
    
    # Check file extension
    if file.filename:
        ext = "." + file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else ""
        if ext not in settings.allowed_extensions:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid file type. Allowed: {settings.allowed_extensions}",
            )
    
    # Check content type
    if file.content_type and file.content_type != "application/pdf":
        raise HTTPException(
            status_code=400,
            detail="File must be a PDF document",
        )


async def validate_file_size(file: UploadFile) -> bytes:
    """Read and validate file size."""
    settings = get_settings()
    max_size = settings.max_file_size_mb * 1024 * 1024
    
    contents = await file.read()
    
    if len(contents) > max_size:
        raise HTTPException(
            status_code=400,
            detail=f"File too large. Maximum size: {settings.max_file_size_mb}MB",
        )
    
    # Verify PDF magic bytes
    if not contents.startswith(b'%PDF'):
        raise HTTPException(
            status_code=400,
            detail="Invalid PDF file format",
        )
    
    return contents


@router.post(
    "/upload",
    response_model=UploadResponse,
    responses={
        400: {"model": ErrorResponse, "description": "Invalid file"},
        500: {"model": ErrorResponse, "description": "Processing error"},
    },
)
async def upload_document(
    request: Request,
    file: UploadFile = File(...),
    session_id: str = Depends(get_session_id),
):
    """
    Upload a PDF document for processing.
    
    The document will be:
    1. Validated (PDF format, size limits)
    2. Chunked into overlapping text segments
    3. Embedded using Gemini embeddings
    4. Stored in ChromaDB for retrieval
    """
    logger.info(
        "upload_started",
        filename=file.filename,
        session_id=session_id,
        content_type=file.content_type,
    )
    
    # Validate file
    validate_pdf(file)
    contents = await validate_file_size(file)
    
    # Reset file position for processing
    from io import BytesIO
    file_stream = BytesIO(contents)
    
    try:
        # Generate document ID
        doc_id = str(uuid.uuid4())
        
        # Chunk the PDF
        chunker = PDFChunker()
        chunks, num_pages = chunker.process_pdf(file_stream)
        
        if not chunks:
            raise HTTPException(
                status_code=400,
                detail="Could not extract any text from the PDF",
            )
        
        # Generate embeddings
        embedder = GeminiEmbedder()
        chunk_texts = [chunk.text for chunk in chunks]
        embeddings = embedder.embed_batch(chunk_texts)
        
        # Store in ChromaDB
        collection = get_collection()
        
        # Prepare data for ChromaDB
        ids = [f"{doc_id}_{chunk.chunk_index}" for chunk in chunks]
        metadatas = [
            {
                "doc_id": doc_id,
                "session_id": session_id,
                "filename": file.filename or "unknown.pdf",
                "page_number": chunk.page_number,
                "chunk_index": chunk.chunk_index,
                "token_count": chunk.token_count,
                "file_size_bytes": len(contents),
            }
            for chunk in chunks
        ]
        
        collection.add(
            ids=ids,
            embeddings=embeddings,
            documents=chunk_texts,
            metadatas=metadatas,
        )
        
        logger.info(
            "upload_complete",
            doc_id=doc_id,
            num_chunks=len(chunks),
            num_pages=num_pages,
            session_id=session_id,
        )
        
        return UploadResponse(
            doc_id=doc_id,
            filename=file.filename or "unknown.pdf",
            num_chunks=len(chunks),
            num_pages=num_pages,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        logger.error(
            "upload_failed",
            error=str(e),
            filename=file.filename,
            session_id=session_id,
        )
        raise HTTPException(
            status_code=500,
            detail=f"Failed to process document: {str(e)}",
        )
