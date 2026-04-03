import { useState, useRef, useEffect } from 'react';
import { Send, Loader2, AlertCircle } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import MessageBubble from './MessageBubble';
import { queryDocuments } from '../services/api';

/**
 * Chat window component with streaming support
 */
export default function ChatWindow({ documents, hasDocuments }) {
  const [messages, setMessages] = useState([]);
  const [inputValue, setInputValue] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const [error, setError] = useState(null);
  const messagesEndRef = useRef(null);
  const inputRef = useRef(null);

  // Auto-scroll to bottom when messages change
  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  // Build conversation history for context
  const getConversationHistory = () => {
    return messages.slice(-10).map(msg => ({
      role: msg.role,
      content: msg.content,
    }));
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    
    if (!inputValue.trim() || isStreaming || !hasDocuments) return;

    const question = inputValue.trim();
    setInputValue('');
    setError(null);

    // Add user message
    const userMessage = {
      id: Date.now(),
      role: 'user',
      content: question,
    };
    setMessages(prev => [...prev, userMessage]);

    // Add placeholder for assistant message
    const assistantMessageId = Date.now() + 1;
    setMessages(prev => [...prev, {
      id: assistantMessageId,
      role: 'assistant',
      content: '',
      sources: [],
      isStreaming: true,
    }]);

    setIsStreaming(true);

    try {
      await queryDocuments({
        question,
        conversationHistory: getConversationHistory(),
        docId: null, // Query all documents
        onToken: (token) => {
          setMessages(prev => prev.map(msg => 
            msg.id === assistantMessageId
              ? { ...msg, content: msg.content + token }
              : msg
          ));
        },
        onSources: (sources) => {
          setMessages(prev => prev.map(msg => 
            msg.id === assistantMessageId
              ? { ...msg, sources }
              : msg
          ));
        },
        onError: (err) => {
          setError(err.message);
          setMessages(prev => prev.map(msg => 
            msg.id === assistantMessageId
              ? { ...msg, isStreaming: false, error: err.message }
              : msg
          ));
        },
        onDone: () => {
          setMessages(prev => prev.map(msg => 
            msg.id === assistantMessageId
              ? { ...msg, isStreaming: false }
              : msg
          ));
        },
      });
    } catch (err) {
      setError(err.message);
    } finally {
      setIsStreaming(false);
    }
  };

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      handleSubmit(e);
    }
  };

  return (
    <div className="flex flex-col h-full">
      {/* Messages area */}
      <div className="flex-1 overflow-y-auto p-4 space-y-4">
        {messages.length === 0 ? (
          <div className="flex flex-col items-center justify-center h-full text-center">
            <div className="w-16 h-16 bg-primary-100 rounded-full flex items-center justify-center mb-4">
              <svg className="w-8 h-8 text-primary-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M8 10h.01M12 10h.01M16 10h.01M9 16H5a2 2 0 01-2-2V6a2 2 0 012-2h14a2 2 0 012 2v8a2 2 0 01-2 2h-5l-5 5v-5z" />
              </svg>
            </div>
            <h3 className="text-lg font-semibold text-gray-900 mb-2">
              Chat with your documents
            </h3>
            <p className="text-gray-500 text-sm max-w-md">
              {hasDocuments 
                ? "Ask questions about your uploaded documents. I'll find relevant information and cite my sources."
                : "Upload a PDF document to start chatting. You can ask questions and get answers with source citations."
              }
            </p>
          </div>
        ) : (
          messages.map((message) => (
            <MessageBubble key={message.id} message={message} />
          ))
        )}
        <div ref={messagesEndRef} />
      </div>

      {/* Error banner */}
      {error && (
        <div className="mx-4 mb-2 flex items-center gap-2 p-3 bg-red-50 border border-red-200 rounded-lg">
          <AlertCircle className="w-5 h-5 text-red-500 flex-shrink-0" />
          <p className="text-sm text-red-700 flex-1">{error}</p>
          <button 
            onClick={() => setError(null)}
            className="text-red-500 hover:text-red-700"
          >
            ×
          </button>
        </div>
      )}

      {/* Input area */}
      <div className="border-t border-gray-200 p-4">
        <form onSubmit={handleSubmit} className="flex gap-2">
          <div className="flex-1 relative">
            <textarea
              ref={inputRef}
              value={inputValue}
              onChange={(e) => setInputValue(e.target.value)}
              onKeyDown={handleKeyDown}
              placeholder={hasDocuments ? "Ask a question about your documents..." : "Upload a document first..."}
              disabled={!hasDocuments || isStreaming}
              rows={1}
              className={`
                w-full px-4 py-3 pr-12 border rounded-lg resize-none
                focus:outline-none focus:ring-2 focus:ring-primary-500 focus:border-transparent
                ${!hasDocuments || isStreaming 
                  ? 'bg-gray-100 text-gray-500 cursor-not-allowed' 
                  : 'bg-white text-gray-900'
                }
              `}
              style={{ minHeight: '48px', maxHeight: '120px' }}
            />
          </div>
          
          <button
            type="submit"
            disabled={!hasDocuments || isStreaming || !inputValue.trim()}
            className={`
              px-4 py-3 rounded-lg font-medium flex items-center gap-2
              transition-colors
              ${!hasDocuments || isStreaming || !inputValue.trim()
                ? 'bg-gray-200 text-gray-500 cursor-not-allowed'
                : 'bg-primary-600 text-white hover:bg-primary-700'
              }
            `}
          >
            {isStreaming ? (
              <Loader2 className="w-5 h-5 animate-spin" />
            ) : (
              <Send className="w-5 h-5" />
            )}
          </button>
        </form>
        
        {!hasDocuments && (
          <p className="text-xs text-gray-400 mt-2 text-center">
            Upload a PDF document to enable chat
          </p>
        )}
      </div>
    </div>
  );
}
