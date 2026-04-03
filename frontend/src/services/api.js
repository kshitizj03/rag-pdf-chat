/**
 * API service for communicating with the backend
 */

const API_URL = import.meta.env.VITE_API_URL || 'http://localhost:8000';

/**
 * Get stored session ID or generate a new one
 */
function getSessionId() {
  let sessionId = localStorage.getItem('rag_session_id');
  if (!sessionId) {
    sessionId = crypto.randomUUID();
    localStorage.setItem('rag_session_id', sessionId);
  }
  return sessionId;
}

/**
 * Get default headers for API requests
 */
function getHeaders() {
  return {
    'X-Session-ID': getSessionId(),
  };
}

/**
 * Upload a PDF document
 * @param {File} file - The PDF file to upload
 * @param {function} onProgress - Progress callback (0-100)
 * @returns {Promise<object>} Upload response
 */
export async function uploadDocument(file, onProgress) {
  const formData = new FormData();
  formData.append('file', file);

  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    
    xhr.upload.addEventListener('progress', (event) => {
      if (event.lengthComputable && onProgress) {
        const progress = Math.round((event.loaded / event.total) * 100);
        onProgress(progress);
      }
    });

    xhr.addEventListener('load', () => {
      if (xhr.status >= 200 && xhr.status < 300) {
        resolve(JSON.parse(xhr.responseText));
      } else {
        try {
          const error = JSON.parse(xhr.responseText);
          reject(new Error(error.detail || error.error || 'Upload failed'));
        } catch {
          reject(new Error(`Upload failed with status ${xhr.status}`));
        }
      }
    });

    xhr.addEventListener('error', () => {
      reject(new Error('Network error during upload'));
    });

    xhr.open('POST', `${API_URL}/upload`);
    xhr.setRequestHeader('X-Session-ID', getSessionId());
    xhr.send(formData);
  });
}

/**
 * Get list of uploaded documents
 * @returns {Promise<object>} List of documents
 */
export async function getDocuments() {
  const response = await fetch(`${API_URL}/documents`, {
    headers: getHeaders(),
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || 'Failed to fetch documents');
  }

  return response.json();
}

/**
 * Delete a document
 * @param {string} docId - Document ID to delete
 * @returns {Promise<object>} Delete response
 */
export async function deleteDocument(docId) {
  const response = await fetch(`${API_URL}/documents/${docId}`, {
    method: 'DELETE',
    headers: getHeaders(),
  });

  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(error.detail || 'Failed to delete document');
  }

  return response.json();
}

/**
 * Query documents with streaming response
 * @param {string} question - The question to ask
 * @param {Array} conversationHistory - Previous messages
 * @param {string|null} docId - Optional specific document ID
 * @param {function} onToken - Callback for each token
 * @param {function} onSources - Callback for sources
 * @param {function} onError - Callback for errors
 * @param {function} onDone - Callback when complete
 */
export async function queryDocuments({
  question,
  conversationHistory = [],
  docId = null,
  onToken,
  onSources,
  onError,
  onDone,
}) {
  try {
    const response = await fetch(`${API_URL}/query`, {
      method: 'POST',
      headers: {
        ...getHeaders(),
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({
        question,
        doc_id: docId,
        conversation_history: {
          messages: conversationHistory,
        },
      }),
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || 'Query failed');
    }

    // Read the SSE stream
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';

    while (true) {
      const { done, value } = await reader.read();
      
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      
      // Process complete events from buffer
      const lines = buffer.split('\n');
      buffer = lines.pop() || ''; // Keep incomplete line in buffer

      for (const line of lines) {
        if (line.startsWith('event:')) {
          continue; // Event type line
        }
        
        if (line.startsWith('data:')) {
          const data = line.slice(5).trim();
          if (!data) continue;

          try {
            const parsed = JSON.parse(data);
            
            if (parsed.token !== undefined && onToken) {
              onToken(parsed.token);
            } else if (parsed.sources && onSources) {
              onSources(parsed.sources);
            } else if (parsed.status === 'complete' && onDone) {
              onDone();
            } else if (parsed.error && onError) {
              onError(new Error(parsed.error));
            }
          } catch (e) {
            console.warn('Failed to parse SSE data:', data);
          }
        }
      }
    }

    if (onDone) onDone();
  } catch (error) {
    if (onError) onError(error);
    throw error;
  }
}

/**
 * Check API health
 * @returns {Promise<object>} Health status
 */
export async function checkHealth() {
  const response = await fetch(`${API_URL}/health`);
  return response.json();
}
