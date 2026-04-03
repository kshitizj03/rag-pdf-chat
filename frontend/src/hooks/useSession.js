import { useState, useEffect } from 'react';

/**
 * Hook to manage session ID
 * @returns {string} Session ID
 */
export function useSession() {
  const [sessionId, setSessionId] = useState(() => {
    let id = localStorage.getItem('rag_session_id');
    if (!id) {
      id = crypto.randomUUID();
      localStorage.setItem('rag_session_id', id);
    }
    return id;
  });

  useEffect(() => {
    localStorage.setItem('rag_session_id', sessionId);
  }, [sessionId]);

  const resetSession = () => {
    const newId = crypto.randomUUID();
    setSessionId(newId);
    return newId;
  };

  return { sessionId, resetSession };
}
