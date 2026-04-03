"""Session management middleware and dependencies."""

import uuid
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware

from config import get_settings


def get_session_id(request: Request) -> str:
    """
    Extract or generate session ID from request.
    
    Checks in order:
    1. X-Session-ID header
    2. Session cookie
    3. Generates new session ID
    
    The session ID is stored in request.state for use in endpoints.
    """
    settings = get_settings()
    
    # Check header first
    session_id = request.headers.get("X-Session-ID")
    
    # Then check cookie
    if not session_id:
        session_id = request.cookies.get(settings.session_cookie_name)
    
    # Generate new if not found
    if not session_id:
        session_id = str(uuid.uuid4())
    
    # Store in request state
    request.state.session_id = session_id
    
    return session_id


class SessionMiddleware(BaseHTTPMiddleware):
    """
    Middleware to handle session ID persistence.
    
    Sets a session cookie if one doesn't exist.
    """
    
    async def dispatch(self, request: Request, call_next):
        settings = get_settings()
        
        # Get or create session ID
        session_id = request.headers.get("X-Session-ID")
        existing_cookie = request.cookies.get(settings.session_cookie_name)
        
        if not session_id:
            session_id = existing_cookie or str(uuid.uuid4())
        
        # Store in request state
        request.state.session_id = session_id
        
        # Process request
        response = await call_next(request)
        
        # Set cookie if it's new
        if not existing_cookie or existing_cookie != session_id:
            response.set_cookie(
                key=settings.session_cookie_name,
                value=session_id,
                max_age=settings.session_expiry_hours * 3600,
                httponly=True,
                samesite="lax",
            )
        
        # Also set header for client reference
        response.headers["X-Session-ID"] = session_id
        
        return response
