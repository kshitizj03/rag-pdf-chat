import type { KeyboardEvent } from "react";

const MAX_QUESTION = 500;

type Props = {
  label: string;
  placeholder: string;
  /** The id of what is said about it. */
  describedBy: string;
  draft: string;
  onDraft: (draft: string) => void;
  /** There is something to search. */
  ready: boolean;
  onSubmit: () => void;
  streaming?: boolean;
  onStop?: () => void;
};

export function QuestionBox({ draft, onDraft, streaming = false, onStop, ...props }: Props) {
  const ready = props.ready && !streaming && draft.trim() !== "";
  const submit = () => ready && props.onSubmit();

  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== "Enter" || event.shiftKey || event.nativeEvent.isComposing) return;
    event.preventDefault();
    submit();
  }

  return (
    <div className="question-box flex items-end gap-2 rounded-[11px] border-[1.5px] border-muted p-2">
      <textarea
        rows={1}
        aria-label={props.label}
        aria-describedby={props.describedBy}
        placeholder={props.placeholder}
        maxLength={MAX_QUESTION}
        className="field-sizing-content max-h-40 min-w-0 grow resize-none px-2 py-2 placeholder:text-muted focus:outline-none"
        value={draft}
        onChange={(event) => onDraft(event.target.value)}
        onKeyDown={onKeyDown}
      />
      {/* one button, so that the focus stays when it changes */}
      <button
        type="button"
        className="button"
        aria-disabled={!streaming && !ready}
        // the second click of a double click would stop the answer
        onClick={(event) => (streaming ? event.detail < 2 && onStop?.() : submit())}
      >
        {streaming ? "Stop" : "Ask"}
      </button>
    </div>
  );
}
