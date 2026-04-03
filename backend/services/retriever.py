"""Document retrieval service using ChromaDB."""

from dataclasses import dataclass
from typing import Optional
import structlog

from config import get_settings
from db import get_collection
from services.embedder import GeminiEmbedder

logger = structlog.get_logger()


@dataclass
class RetrievalResult:
    """A single retrieval result."""
    chunk_id: str
    text: str
    filename: str
    page_number: int
    chunk_index: int
    doc_id: str
    relevance_score: float


class DocumentRetriever:
    """Retrieves relevant document chunks based on query similarity."""
    
    def __init__(self):
        self.embedder = GeminiEmbedder()
        settings = get_settings()
        self.top_k = settings.top_k_chunks
    
    def retrieve(
        self,
        query: str,
        session_id: str,
        doc_id: Optional[str] = None,
        top_k: Optional[int] = None,
    ) -> list[RetrievalResult]:
        """
        Retrieve the most relevant chunks for a query.
        
        Args:
            query: The user's question
            session_id: Session ID for filtering
            doc_id: Optional document ID to filter to specific document
            top_k: Number of results to return (defaults to config value)
            
        Returns:
            List of RetrievalResult objects sorted by relevance
        """
        if top_k is None:
            top_k = self.top_k
        
        collection = get_collection()
        
        # Build the where filter - ChromaDB requires $and for multiple conditions
        if doc_id:
            where_filter = {
                "$and": [
                    {"session_id": session_id},
                    {"doc_id": doc_id},
                ]
            }
        else:
            where_filter = {"session_id": session_id}
        
        # Generate query embedding
        query_embedding = self.embedder.embed_query(query)
        
        # Query ChromaDB
        try:
            results = collection.query(
                query_embeddings=[query_embedding],
                n_results=top_k,
                where=where_filter,
                include=["documents", "metadatas", "distances"],
            )
        except Exception as e:
            logger.error("retrieval_failed", error=str(e), session_id=session_id)
            raise
        
        # Process results
        retrieval_results: list[RetrievalResult] = []
        
        if results and results['ids'] and results['ids'][0]:
            ids = results['ids'][0]
            documents = results['documents'][0] if results['documents'] else []
            metadatas = results['metadatas'][0] if results['metadatas'] else []
            distances = results['distances'][0] if results['distances'] else []
            
            for i, chunk_id in enumerate(ids):
                # Convert distance to similarity score (cosine distance -> similarity)
                # ChromaDB returns L2 distance by default, but we configured cosine
                # For cosine: distance = 1 - similarity, so similarity = 1 - distance
                distance = distances[i] if i < len(distances) else 0
                relevance_score = max(0, 1 - distance)
                
                metadata = metadatas[i] if i < len(metadatas) else {}
                
                result = RetrievalResult(
                    chunk_id=chunk_id,
                    text=documents[i] if i < len(documents) else "",
                    filename=metadata.get("filename", "Unknown"),
                    page_number=metadata.get("page_number", 0),
                    chunk_index=metadata.get("chunk_index", 0),
                    doc_id=metadata.get("doc_id", ""),
                    relevance_score=relevance_score,
                )
                retrieval_results.append(result)
        
        logger.info(
            "retrieval_complete",
            query_length=len(query),
            num_results=len(retrieval_results),
            session_id=session_id,
            doc_id=doc_id,
        )
        
        return retrieval_results
    
    def get_document_chunks(
        self,
        session_id: str,
        doc_id: str,
    ) -> list[dict]:
        """
        Get all chunks for a specific document.
        
        Args:
            session_id: Session ID
            doc_id: Document ID
            
        Returns:
            List of chunk metadata dictionaries
        """
        collection = get_collection()
        
        results = collection.get(
            where={
                "$and": [
                    {"session_id": session_id},
                    {"doc_id": doc_id},
                ]
            },
            include=["metadatas"],
        )
        
        return results.get("metadatas", [])
    
    def delete_document_chunks(
        self,
        session_id: str,
        doc_id: str,
    ) -> int:
        """
        Delete all chunks for a specific document.
        
        Args:
            session_id: Session ID
            doc_id: Document ID
            
        Returns:
            Number of chunks deleted
        """
        collection = get_collection()
        
        # First get the IDs to delete
        results = collection.get(
            where={
                "$and": [
                    {"session_id": session_id},
                    {"doc_id": doc_id},
                ]
            },
        )
        
        ids_to_delete = results.get("ids", [])
        
        if ids_to_delete:
            collection.delete(ids=ids_to_delete)
            logger.info(
                "chunks_deleted",
                doc_id=doc_id,
                num_deleted=len(ids_to_delete),
            )
        
        return len(ids_to_delete)
