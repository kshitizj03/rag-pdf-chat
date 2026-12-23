import { useState } from "react";
import type { Document } from "./api";
import { Documents } from "./Documents";

export function App() {
  const [documents, setDocuments] = useState<Document[] | null>(null);
  const [unticked, setUnticked] = useState<ReadonlySet<string>>(new Set());
  return (
    <div className="flex min-h-screen flex-col bg-white text-slate-900 md:flex-row">
      <aside className="border-b border-slate-300 p-4 md:w-80 md:border-r md:border-b-0">
        <Documents
          documents={documents}
          onDocuments={setDocuments}
          unticked={unticked}
          onUnticked={setUnticked}
        />
      </aside>
      <main className="grow p-4">
        <h1 className="text-xl font-semibold">Ask your filings</h1>
        <p>You can't ask questions yet.</p>
      </main>
    </div>
  );
}
