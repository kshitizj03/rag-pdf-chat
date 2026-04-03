import { useState } from 'react';
import { ChevronDown, ChevronRight, FileText, BookOpen } from 'lucide-react';

/**
 * Collapsible source citations component
 */
export default function SourceCitation({ sources }) {
  const [isExpanded, setIsExpanded] = useState(false);

  if (!sources || sources.length === 0) return null;

  return (
    <div className="text-sm">
      <button
        onClick={() => setIsExpanded(!isExpanded)}
        className="flex items-center gap-1.5 text-gray-500 hover:text-gray-700 transition-colors"
      >
        {isExpanded ? (
          <ChevronDown className="w-4 h-4" />
        ) : (
          <ChevronRight className="w-4 h-4" />
        )}
        <BookOpen className="w-4 h-4" />
        <span>{sources.length} source{sources.length > 1 ? 's' : ''}</span>
      </button>
      
      {isExpanded && (
        <div className="mt-2 space-y-2 pl-5">
          {sources.map((source, index) => (
            <div
              key={index}
              className="bg-gray-50 border border-gray-200 rounded-lg p-3"
            >
              <div className="flex items-start gap-2">
                <FileText className="w-4 h-4 text-primary-500 flex-shrink-0 mt-0.5" />
                <div className="flex-1 min-w-0">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-medium text-gray-900 truncate">
                      {source.filename}
                    </span>
                    <span className="text-gray-400">·</span>
                    <span className="text-gray-500">Page {source.page}</span>
                    <span className="text-gray-400">·</span>
                    <span className="text-xs px-1.5 py-0.5 bg-primary-100 text-primary-700 rounded">
                      {Math.round(source.relevance_score * 100)}% match
                    </span>
                  </div>
                  <p className="mt-1.5 text-gray-600 text-xs leading-relaxed line-clamp-3">
                    {source.chunk_preview}
                  </p>
                </div>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
