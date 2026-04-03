"""Gemini embedding service."""

import google.generativeai as genai
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
import structlog

from config import get_settings

logger = structlog.get_logger()


class GeminiEmbedder:
    """Generates embeddings using Google Gemini API."""
    
    def __init__(self):
        settings = get_settings()
        genai.configure(api_key=settings.gemini_api_key)
        self.model_name = settings.gemini_embedding_model
        self._initialized = False
    
    def _ensure_initialized(self):
        """Lazy initialization check."""
        if not self._initialized:
            settings = get_settings()
            if not settings.gemini_api_key:
                raise ValueError("GEMINI_API_KEY environment variable is not set")
            self._initialized = True
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((Exception,)),
        before_sleep=lambda retry_state: logger.warning(
            "embedding_retry",
            attempt=retry_state.attempt_number,
            error=str(retry_state.outcome.exception()) if retry_state.outcome else None,
        ),
    )
    def embed_text(self, text: str) -> list[float]:
        """
        Generate embedding for a single text.
        
        Args:
            text: The text to embed
            
        Returns:
            List of floats representing the embedding vector
        """
        self._ensure_initialized()
        
        result = genai.embed_content(
            model=self.model_name,
            content=text,
            task_type="retrieval_document",
        )
        
        return result['embedding']
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
        retry=retry_if_exception_type((Exception,)),
    )
    def embed_query(self, query: str) -> list[float]:
        """
        Generate embedding for a query (uses different task type for better retrieval).
        
        Args:
            query: The query text to embed
            
        Returns:
            List of floats representing the embedding vector
        """
        self._ensure_initialized()
        
        result = genai.embed_content(
            model=self.model_name,
            content=query,
            task_type="retrieval_query",
        )
        
        return result['embedding']
    
    def embed_batch(self, texts: list[str], batch_size: int = 100) -> list[list[float]]:
        """
        Generate embeddings for multiple texts in batches.
        
        Args:
            texts: List of texts to embed
            batch_size: Number of texts to embed per API call
            
        Returns:
            List of embedding vectors
        """
        self._ensure_initialized()
        
        all_embeddings: list[list[float]] = []
        
        for i in range(0, len(texts), batch_size):
            batch = texts[i:i + batch_size]
            
            try:
                # Gemini supports batch embedding
                result = genai.embed_content(
                    model=self.model_name,
                    content=batch,
                    task_type="retrieval_document",
                )
                
                # Handle both single and batch responses
                if isinstance(result['embedding'][0], list):
                    all_embeddings.extend(result['embedding'])
                else:
                    all_embeddings.append(result['embedding'])
                    
            except Exception as e:
                logger.error(
                    "batch_embedding_failed",
                    batch_start=i,
                    batch_size=len(batch),
                    error=str(e),
                )
                # Fall back to individual embeddings
                for text in batch:
                    embedding = self.embed_text(text)
                    all_embeddings.append(embedding)
        
        logger.info(
            "batch_embedding_complete",
            total_texts=len(texts),
            total_embeddings=len(all_embeddings),
        )
        
        return all_embeddings
