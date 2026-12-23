import type { Ref } from "react";
import type { Document } from "./api";
import { QuestionBox } from "./QuestionBox";
import { exampleReports, SAMPLES, type Sample } from "./samples";

type Props = {
  ref: Ref<HTMLDivElement>;
  documents: Document[] | null;
  draft: string;
  onDraft: (draft: string) => void;
  onAsk: () => void;
  onPick: (sample: Sample) => void;
};

/** What a new visitor sees, above the upload. */
export function Start({ ref, documents, draft, onDraft, onAsk, onPick }: Props) {
  const ready = exampleReports(documents).length > 0;
  return (
    <main ref={ref} tabIndex={-1} className="px-4 pt-8 pb-4 wide:pt-[9vh]">
      <h2 className="font-serif text-[2.75rem] leading-[1.08] tracking-[-0.015em] wide:text-[4.125rem]">
        Ask a PDF, then <span className="band">check the answer on its page</span>
      </h2>
      {ready || !documents ? (
        <>
          <p className="mt-5 mb-6 max-w-[36rem] text-[1.0625rem] text-pretty text-muted">
            Ask about the annual reports of 3M, Apple, Microsoft, Netflix and Nike. Every quote in
            the answer opens its page.
          </p>
          <QuestionBox
            label="Your question"
            placeholder="Ask a question"
            describedBy="server-news"
            draft={draft}
            onDraft={onDraft}
            ready={ready}
            onSubmit={onAsk}
          />
        </>
      ) : (
        <p className="mt-5 max-w-[36rem] text-[1.0625rem] text-pretty text-muted">
          Upload a PDF and ask about it. Every quote in the answer opens its page.
        </p>
      )}
      <p className="mt-7 mb-2 text-sm text-muted">Or try a sample question</p>
      <ul aria-label="Sample questions" className="border-t border-line">
        {SAMPLES.map((sample) => (
          <li key={sample.id} className="border-b border-line">
            <button
              type="button"
              className="w-full cursor-pointer py-2.5 text-left font-medium text-pretty underline-offset-4 hover:underline"
              onClick={() => onPick(sample)}
            >
              {sample.question}
            </button>
          </li>
        ))}
      </ul>
    </main>
  );
}

export const TryAgain = ({ onClick }: { onClick: () => void }) => (
  <button type="button" className="cursor-pointer underline" onClick={onClick}>
    Try again
  </button>
);
