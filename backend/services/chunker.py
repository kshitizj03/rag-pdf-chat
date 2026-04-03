"""PDF chunking service using PyMuPDF and tiktoken."""

import fitz  # PyMuPDF
import tiktoken
from dataclasses import dataclass
from typing import BinaryIO
import structlog

from config import get_settings

logger = structlog.get_logger()


@dataclass
class Chunk:
    """A text chunk from a document."""
    text: str
    page_number: int
    chunk_index: int
    token_count: int
    start_char: int
    end_char: int


class PDFChunker:
    """Chunks PDF documents into overlapping text segments."""
    
    def __init__(self):
        settings = get_settings()
        self.chunk_size = settings.chunk_size_tokens
        self.chunk_overlap = settings.chunk_overlap_tokens
        # Use cl100k_base encoding (same as GPT-4, good approximation for Gemini)
        self.tokenizer = tiktoken.get_encoding("cl100k_base")
    
    def extract_text_from_pdf(self, file: BinaryIO) -> tuple[str, int, list[tuple[int, int]]]:
        """
        Extract text from PDF file.
        
        Returns:
            Tuple of (full_text, num_pages, page_boundaries)
            page_boundaries is a list of (start_char, end_char) for each page
        """
        try:
            pdf_bytes = file.read()
            doc = fitz.open(stream=pdf_bytes, filetype="pdf")
            
            full_text = ""
            page_boundaries: list[tuple[int, int]] = []
            
            for page_num, page in enumerate(doc):
                start_char = len(full_text)
                page_text = page.get_text("text")
                
                # Clean up the text
                page_text = self._clean_text(page_text)
                
                full_text += page_text
                if not page_text.endswith("\n"):
                    full_text += "\n"
                
                end_char = len(full_text)
                page_boundaries.append((start_char, end_char))
            
            doc.close()
            
            logger.info(
                "pdf_text_extracted",
                num_pages=len(page_boundaries),
                total_chars=len(full_text),
            )
            
            return full_text, len(page_boundaries), page_boundaries
            
        except Exception as e:
            logger.error("pdf_extraction_failed", error=str(e))
            raise ValueError(f"Failed to extract text from PDF: {str(e)}")
    
    def _clean_text(self, text: str) -> str:
        """Clean extracted text."""
        # Replace multiple newlines with double newline
        import re
        text = re.sub(r'\n{3,}', '\n\n', text)
        # Replace multiple spaces with single space
        text = re.sub(r' {2,}', ' ', text)
        return text.strip()
    
    def _get_page_for_char_position(
        self, 
        char_pos: int, 
        page_boundaries: list[tuple[int, int]]
    ) -> int:
        """Get 1-indexed page number for a character position."""
        for page_idx, (start, end) in enumerate(page_boundaries):
            if start <= char_pos < end:
                return page_idx + 1
        # Default to last page if position is beyond boundaries
        return len(page_boundaries)
    
    def chunk_text(
        self, 
        text: str, 
        page_boundaries: list[tuple[int, int]]
    ) -> list[Chunk]:
        """
        Split text into overlapping chunks based on token count.
        
        Uses a sliding window approach with sentence-aware boundaries.
        """
        if not text.strip():
            return []
        
        tokens = self.tokenizer.encode(text)
        chunks: list[Chunk] = []
        
        start_token = 0
        chunk_index = 0
        
        while start_token < len(tokens):
            # Calculate end position for this chunk
            end_token = min(start_token + self.chunk_size, len(tokens))
            
            # Get the text for this chunk
            chunk_tokens = tokens[start_token:end_token]
            chunk_text = self.tokenizer.decode(chunk_tokens)
            
            # Find character positions for page mapping
            # Decode tokens before this chunk to find start position
            prefix_text = self.tokenizer.decode(tokens[:start_token])
            start_char = len(prefix_text)
            end_char = start_char + len(chunk_text)
            
            # Determine the primary page for this chunk (based on start position)
            page_number = self._get_page_for_char_position(start_char, page_boundaries)
            
            chunk = Chunk(
                text=chunk_text.strip(),
                page_number=page_number,
                chunk_index=chunk_index,
                token_count=len(chunk_tokens),
                start_char=start_char,
                end_char=end_char,
            )
            
            if chunk.text:  # Only add non-empty chunks
                chunks.append(chunk)
                chunk_index += 1
            
            # Move start position forward (with overlap)
            start_token = start_token + self.chunk_size - self.chunk_overlap
            
            # Ensure we make progress even with large overlap
            if start_token <= chunks[-1].chunk_index if chunks else 0:
                start_token = end_token
        
        logger.info(
            "text_chunked",
            num_chunks=len(chunks),
            total_tokens=len(tokens),
            avg_chunk_tokens=len(tokens) // len(chunks) if chunks else 0,
        )
        
        return chunks
    
    def process_pdf(self, file: BinaryIO) -> tuple[list[Chunk], int]:
        """
        Process a PDF file into chunks.
        
        Returns:
            Tuple of (chunks, num_pages)
        """
        text, num_pages, page_boundaries = self.extract_text_from_pdf(file)
        chunks = self.chunk_text(text, page_boundaries)
        return chunks, num_pages
