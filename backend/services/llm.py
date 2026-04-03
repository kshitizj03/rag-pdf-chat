"""Gemini LLM service for answer generation."""

import asyncio
import google.generativeai as genai
from typing import AsyncGenerator, Optional
from tenacity import retry, stop_after_attempt, wait_exponential
import structlog

from config import get_settings
from models.schemas import Message
from services.retriever import RetrievalResult

logger = structlog.get_logger()


SYSTEM_PROMPT = """You are a helpful document assistant. Your role is to answer questions based ONLY on the provided document context.

IMPORTANT RULES:
1. Only answer based on the information provided in the context below
2. If the answer is not found in the context, say "I don't have enough information in the documents to answer this question."
3. Always be accurate and cite which document/page the information comes from
4. Keep answers concise but complete
5. If the question is ambiguous, ask for clarification
6. Never make up information that isn't in the provided context

When citing sources, mention the filename and page number naturally in your response."""


class GeminiLLM:
    """Generates answers using Google Gemini API with streaming."""
    
    def __init__(self):
        settings = get_settings()
        genai.configure(api_key=settings.gemini_api_key)
        self.model = genai.GenerativeModel(settings.gemini_llm_model)
        self.max_history = settings.max_conversation_history
        self.system_prompt = SYSTEM_PROMPT
    
    def _build_context(self, chunks: list[RetrievalResult]) -> str:
        """Build context string from retrieved chunks."""
        if not chunks:
            return "No relevant documents found."
        
        context_parts = []
        for i, chunk in enumerate(chunks, 1):
            context_parts.append(
                f"[Source {i}: {chunk.filename}, Page {chunk.page_number}]\n{chunk.text}"
            )
        
        return "\n\n---\n\n".join(context_parts)
    
    def _build_conversation_history(
        self, 
        history: list[Message]
    ) -> list[dict]:
        """Convert message history to Gemini format."""
        gemini_history = []
        
        # Take only the last N messages
        recent_history = history[-self.max_history * 2:] if history else []
        
        for msg in recent_history:
            role = "user" if msg.role == "user" else "model"
            gemini_history.append({
                "role": role,
                "parts": [msg.content],
            })
        
        return gemini_history
    
    async def generate_answer_stream(
        self,
        question: str,
        chunks: list[RetrievalResult],
        conversation_history: Optional[list[Message]] = None,
    ) -> AsyncGenerator[str, None]:
        """
        Generate a streaming answer based on retrieved chunks.
        
        Args:
            question: The user's question
            chunks: Retrieved relevant chunks
            conversation_history: Previous conversation messages
            
        Yields:
            Tokens of the answer as they're generated
        """
        context = self._build_context(chunks)
        
        # Build the prompt with system instructions
        prompt = f"""{self.system_prompt}

Based on the following document context, answer the user's question.

DOCUMENT CONTEXT:
{context}

USER QUESTION: {question}

Please provide a helpful, accurate answer based only on the information in the document context above. If you cite information, mention which source it came from."""

        try:
            # Build conversation for context
            chat_history = []
            if conversation_history:
                chat_history = self._build_conversation_history(conversation_history)
            
            # Create a chat session with history
            chat = self.model.start_chat(history=chat_history)
            
            # Generate streaming response (synchronous, wrapped for async)
            # Use sync API since older google-generativeai doesn't support async properly
            response = chat.send_message(prompt, stream=True)
            
            # Iterate synchronously but yield in async context
            for chunk in response:
                if chunk.text:
                    yield chunk.text
                    # Small yield to allow other async tasks
                    await asyncio.sleep(0)
                    
        except Exception as e:
            logger.error("llm_generation_failed", error=str(e))
            yield f"I encountered an error while generating the answer: {str(e)}"
    
    @retry(
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=2, max=10),
    )
    def generate_answer(
        self,
        question: str,
        chunks: list[RetrievalResult],
        conversation_history: Optional[list[Message]] = None,
    ) -> str:
        """
        Generate a non-streaming answer (for fallback/testing).
        
        Args:
            question: The user's question
            chunks: Retrieved relevant chunks
            conversation_history: Previous conversation messages
            
        Returns:
            The complete answer string
        """
        context = self._build_context(chunks)
        
        prompt = f"""{self.system_prompt}

Based on the following document context, answer the user's question.

DOCUMENT CONTEXT:
{context}

USER QUESTION: {question}

Please provide a helpful, accurate answer based only on the information in the document context above."""

        chat_history = []
        if conversation_history:
            chat_history = self._build_conversation_history(conversation_history)
        
        chat = self.model.start_chat(history=chat_history)
        response = chat.send_message(prompt)
        
        return response.text
