"""ChromaDB client and collection management."""

import chromadb
from chromadb.config import Settings as ChromaSettings
from functools import lru_cache
from typing import Optional

from config import get_settings


class ChromaManager:
    """Manages ChromaDB client and collections."""
    
    _client: Optional[chromadb.PersistentClient] = None
    _collection: Optional[chromadb.Collection] = None
    
    @classmethod
    def get_client(cls) -> chromadb.PersistentClient:
        """Get or create ChromaDB persistent client."""
        if cls._client is None:
            settings = get_settings()
            cls._client = chromadb.PersistentClient(
                path=settings.chroma_persist_dir,
                settings=ChromaSettings(
                    anonymized_telemetry=False,
                    allow_reset=True,
                ),
            )
        return cls._client
    
    @classmethod
    def get_collection(cls) -> chromadb.Collection:
        """Get or create the documents collection."""
        if cls._collection is None:
            settings = get_settings()
            client = cls.get_client()
            cls._collection = client.get_or_create_collection(
                name=settings.chroma_collection_name,
                metadata={"hnsw:space": "cosine"},
            )
        return cls._collection
    
    @classmethod
    def reset(cls) -> None:
        """Reset the client and collection (for testing)."""
        cls._client = None
        cls._collection = None


@lru_cache
def get_chroma_client() -> chromadb.PersistentClient:
    """Get cached ChromaDB client."""
    return ChromaManager.get_client()


def get_collection() -> chromadb.Collection:
    """Get the documents collection."""
    return ChromaManager.get_collection()
