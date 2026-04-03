import { useState, useEffect, useCallback } from 'react';
import { FileText } from 'lucide-react';
import UploadPanel from './components/UploadPanel';
import DocumentList from './components/DocumentList';
import ChatWindow from './components/ChatWindow';
import { getDocuments, deleteDocument } from './services/api';

function App() {
  const [documents, setDocuments] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);

  // Fetch documents on mount
  const fetchDocuments = useCallback(async () => {
    setLoading(true);
    try {
      const result = await getDocuments();
      setDocuments(result.documents || []);
      setError(null);
    } catch (err) {
      setError(err.message);
      console.error('Failed to fetch documents:', err);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchDocuments();
  }, [fetchDocuments]);

  // Handle successful upload
  const handleUploadSuccess = useCallback((uploadResult) => {
    // Refresh the document list
    fetchDocuments();
  }, [fetchDocuments]);

  // Handle document deletion
  const handleDelete = useCallback(async (docId) => {
    try {
      await deleteDocument(docId);
      setDocuments(prev => prev.filter(doc => doc.id !== docId));
    } catch (err) {
      setError(err.message);
      console.error('Failed to delete document:', err);
    }
  }, []);

  return (
    <div className="h-screen flex flex-col bg-gray-50">
      {/* Header */}
      <header className="bg-white border-b border-gray-200 px-6 py-4">
        <div className="flex items-center gap-3">
          <div className="w-10 h-10 bg-primary-100 rounded-lg flex items-center justify-center">
            <FileText className="w-6 h-6 text-primary-600" />
          </div>
          <div>
            <h1 className="text-xl font-bold text-gray-900">RAG Document Q&A</h1>
            <p className="text-sm text-gray-500">Upload PDFs and chat with your documents</p>
          </div>
        </div>
      </header>

      {/* Main content */}
      <main className="flex-1 flex overflow-hidden">
        {/* Left panel - Document management */}
        <aside className="w-80 bg-white border-r border-gray-200 flex flex-col">
          <UploadPanel onUploadSuccess={handleUploadSuccess} />
          
          <div className="border-t border-gray-200 flex-1 overflow-y-auto">
            <DocumentList
              documents={documents}
              loading={loading}
              onDelete={handleDelete}
              onRefresh={fetchDocuments}
            />
          </div>
        </aside>

        {/* Right panel - Chat */}
        <section className="flex-1 flex flex-col bg-gray-50">
          <ChatWindow 
            documents={documents}
            hasDocuments={documents.length > 0}
          />
        </section>
      </main>

      {/* Global error toast */}
      {error && (
        <div className="fixed bottom-4 right-4 max-w-sm bg-red-50 border border-red-200 rounded-lg p-4 shadow-lg">
          <div className="flex items-start gap-3">
            <div className="text-red-500">
              <svg className="w-5 h-5" fill="currentColor" viewBox="0 0 20 20">
                <path fillRule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zM8.707 7.293a1 1 0 00-1.414 1.414L8.586 10l-1.293 1.293a1 1 0 101.414 1.414L10 11.414l1.293 1.293a1 1 0 001.414-1.414L11.414 10l1.293-1.293a1 1 0 00-1.414-1.414L10 8.586 8.707 7.293z" clipRule="evenodd" />
              </svg>
            </div>
            <div className="flex-1">
              <p className="text-sm font-medium text-red-800">Error</p>
              <p className="text-sm text-red-700 mt-1">{error}</p>
            </div>
            <button
              onClick={() => setError(null)}
              className="text-red-400 hover:text-red-600"
            >
              <svg className="w-5 h-5" fill="currentColor" viewBox="0 0 20 20">
                <path fillRule="evenodd" d="M4.293 4.293a1 1 0 011.414 0L10 8.586l4.293-4.293a1 1 0 111.414 1.414L11.414 10l4.293 4.293a1 1 0 01-1.414 1.414L10 11.414l-4.293 4.293a1 1 0 01-1.414-1.414L8.586 10 4.293 5.707a1 1 0 010-1.414z" clipRule="evenodd" />
              </svg>
            </button>
          </div>
        </div>
      )}
    </div>
  );
}

export default App;
