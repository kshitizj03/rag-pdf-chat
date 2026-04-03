"""Application configuration using pydantic-settings."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )
    
    # Gemini API
    gemini_api_key: str = ""
    gemini_embedding_model: str = "models/gemini-embedding-001"
    gemini_llm_model: str = "models/gemini-3.1-flash-lite-preview"
    
    # ChromaDB
    chroma_persist_dir: str = "./chroma_store"
    chroma_collection_name: str = "documents"
    
    # Application
    app_name: str = "RAG Document Q&A"
    debug: bool = False
    frontend_url: str = "http://localhost:3000"
    
    # Upload limits
    max_file_size_mb: int = 20
    allowed_extensions: list[str] = [".pdf"]
    
    # Chunking settings
    chunk_size_tokens: int = 512
    chunk_overlap_tokens: int = 50
    
    # Retrieval settings
    top_k_chunks: int = 5
    
    # Rate limiting
    rate_limit_requests: int = 30
    rate_limit_window_seconds: int = 60
    
    # Session settings
    session_cookie_name: str = "rag_session_id"
    session_expiry_hours: int = 24
    
    # Conversation history
    max_conversation_history: int = 5


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
