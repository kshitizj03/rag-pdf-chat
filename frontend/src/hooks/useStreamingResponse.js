import { useState, useCallback, useRef } from 'react';
import { queryDocuments } from '../services/api';

/**
 * Hook to handle streaming responses from the API
 */
export function useStreamingResponse() {
  const [isStreaming, setIsStreaming] = useState(false);
  const [streamedContent, setStreamedContent] = useState('');
  const [sources, setSources] = useState([]);
  const [error, setError] = useState(null);
  const abortControllerRef = useRef(null);

  const startStreaming = useCallback(async ({
    question,
    conversationHistory = [],
    docId = null,
  }) => {
    // Reset state
    setIsStreaming(true);
    setStreamedContent('');
    setSources([]);
    setError(null);

    try {
      await queryDocuments({
        question,
        conversationHistory,
        docId,
        onToken: (token) => {
          setStreamedContent(prev => prev + token);
        },
        onSources: (newSources) => {
          setSources(newSources);
        },
        onError: (err) => {
          setError(err.message);
          setIsStreaming(false);
        },
        onDone: () => {
          setIsStreaming(false);
        },
      });
    } catch (err) {
      setError(err.message);
      setIsStreaming(false);
    }
  }, []);

  const stopStreaming = useCallback(() => {
    if (abortControllerRef.current) {
      abortControllerRef.current.abort();
    }
    setIsStreaming(false);
  }, []);

  const reset = useCallback(() => {
    setStreamedContent('');
    setSources([]);
    setError(null);
    setIsStreaming(false);
  }, []);

  return {
    isStreaming,
    streamedContent,
    sources,
    error,
    startStreaming,
    stopStreaming,
    reset,
  };
}
