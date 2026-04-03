import { User, Bot } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import SourceCitation from './SourceCitation';

/**
 * Single message bubble component
 */
export default function MessageBubble({ message }) {
  const isUser = message.role === 'user';

  return (
    <div className={`flex gap-3 ${isUser ? 'justify-end' : 'justify-start'}`}>
      {!isUser && (
        <div className="w-8 h-8 rounded-full bg-primary-100 flex items-center justify-center flex-shrink-0">
          <Bot className="w-5 h-5 text-primary-600" />
        </div>
      )}
      
      <div className={`max-w-[80%] ${isUser ? 'order-first' : ''}`}>
        <div
          className={`
            px-4 py-3 rounded-2xl
            ${isUser 
              ? 'bg-primary-600 text-white rounded-br-md' 
              : 'bg-white border border-gray-200 text-gray-800 rounded-bl-md shadow-sm'
            }
          `}
        >
          {isUser ? (
            <p className="whitespace-pre-wrap">{message.content}</p>
          ) : (
            <div className="markdown-content">
              {message.content ? (
                <ReactMarkdown>{message.content}</ReactMarkdown>
              ) : message.isStreaming ? (
                <span className="typing-cursor">Thinking</span>
              ) : message.error ? (
                <p className="text-red-600">Error: {message.error}</p>
              ) : null}
              
              {message.isStreaming && message.content && (
                <span className="typing-cursor"></span>
              )}
            </div>
          )}
        </div>
        
        {/* Source citations for assistant messages */}
        {!isUser && message.sources && message.sources.length > 0 && !message.isStreaming && (
          <div className="mt-2">
            <SourceCitation sources={message.sources} />
          </div>
        )}
      </div>

      {isUser && (
        <div className="w-8 h-8 rounded-full bg-gray-200 flex items-center justify-center flex-shrink-0">
          <User className="w-5 h-5 text-gray-600" />
        </div>
      )}
    </div>
  );
}
