import { type Ref, useState } from "react";
import { firstFound } from "./answer";
import type { Document } from "./api";
import { QuestionBox } from "./QuestionBox";
import { Marks } from "./Source";
import { exampleReports, playSample, SAMPLES, type Sample } from "./samples";

type Picking = { onPick: (sample: Sample) => void };

type Props = Picking & {
  ref: Ref<HTMLDivElement>;
  documents: Document[] | null;
  draft: string;
  onDraft: (draft: string) => void;
  onAsk: () => void;
};

const NUMBERS = ["", "", "two ", "three ", "four ", "five ", "six ", "seven ", "eight ", "nine "];

/** What a new visitor sees, above the upload. */
export function Start({ ref, documents, draft, onDraft, onAsk, onPick }: Props) {
  const count = exampleReports(documents).length;
  const reports = `${NUMBERS[count] ?? `${count} `}${count === 1 ? "report" : "reports"}`;
  const label = `Ask your own question about ${count ? "the" : "these"} ${reports}`;
  return (
    <main ref={ref} tabIndex={-1} className="px-4 pt-6 wide:px-11 wide:pt-5">
      <h2 className="max-w-[37.5rem] font-serif text-[2.75rem] leading-[1.08] tracking-[-0.015em] wide:text-[4.125rem]">
        Ask a PDF, then <span className="band">check the answer on its page</span>
      </h2>
      <p className="mt-4 mb-5 max-w-[32.5rem] text-[1.0625rem] text-pretty text-muted">
        Every quote in an answer is looked up in the document and opens the page with its words
        highlighted. Try a question:
      </p>
      <SampleList samples={SAMPLES} onPick={onPick} />
      {(count > 0 || !documents) && (
        <div className="mt-4">
          <QuestionBox
            label={label}
            placeholder={label}
            describedBy="server-news"
            draft={draft}
            onDraft={onDraft}
            ready={count > 0}
            onSubmit={onAsk}
          />
        </div>
      )}
    </main>
  );
}

export function SampleList({ samples, onPick }: Picking & { samples: Sample[] }) {
  return (
    <ul aria-label="Sample questions" className="@container border-t border-line">
      {samples.map((sample) => (
        <li key={sample.id} className="border-b border-line">
          <button
            type="button"
            className="flex w-full cursor-pointer flex-col gap-x-6 py-2.5 text-left underline-offset-4 hover:underline @lg:flex-row @lg:items-baseline @lg:justify-between"
            // the second click of a double click may hit a sample in another list
            onClick={(event) => event.detail < 2 && onPick(sample)}
          >
            <span className="font-medium text-pretty">{sample.question}</span>{" "}
            <span className="shrink-0 text-[0.9375rem] text-muted">
              {sample.documents.join(", ") || "Not in the reports"}
            </span>
          </button>
        </li>
      ))}
    </ul>
  );
}

export const TryAgain = ({ onClick }: { onClick: () => void }) => (
  <button type="button" className="cursor-pointer underline" onClick={onClick}>
    Try again
  </button>
);

const EXAMPLE = firstFound(playSample(SAMPLES[0]));

/** The page that the first sample's first quote opens, as an example. */
export function ExamplePage() {
  const [loaded, setLoaded] = useState(false);
  if (!EXAMPLE?.recorded) return null;
  const { page, filename, pieces, recorded } = EXAMPLE;
  return (
    <aside aria-label="Example of a source" className="source">
      <div className="flex items-baseline gap-3 px-4 pt-5 wide:px-6 wide:pt-6">
        <h2 className="shrink-0 font-medium">Page {page}</h2>
        <p className="text-[0.9375rem] text-desk-muted [overflow-wrap:anywhere]">{filename}</p>
      </div>
      <p className="px-4 pt-3 pb-5 font-serif text-[1.375rem] leading-[1.2] wide:px-6 wide:text-[1.6875rem]">
        <q>{pieces.join(" ... ")}</q>
      </p>
      <div className="px-4 pb-6 wide:px-6">
        <div className="relative isolate bg-white shadow-page">
          <img
            src={recorded.image}
            alt={`Page ${page} of ${filename}`}
            // its place until it is there
            className={`block w-full text-black/70 ${loaded ? "" : "aspect-[17/22]"}`}
            onLoad={() => setLoaded(true)}
          />
          {loaded && <Marks boxes={recorded.boxes} />}
        </div>
      </div>
    </aside>
  );
}
