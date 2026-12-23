import SAMPLES_JSON from "../public/samples/index.json";
import { type Answer, type AnswerEvent, applyEvent, NEW_ANSWER } from "./answer";
import type { Document } from "./api";

/** A question with the server's events, as scripts/record_samples.py wrote them down. */
export type Sample = {
  id: string;
  question: string;
  /** The reports it is about, for people. None if they don't have the answer. */
  documents: string[];
  recorded_on: string;
  model: string;
  events: AnswerEvent[];
};

// in the bundle, so that they are there without a request
export const SAMPLES = SAMPLES_JSON as unknown as Sample[];

/** The example reports that can be asked about. */
export const exampleReports = (documents: Document[] | null) =>
  (documents ?? []).filter(({ shared, status }) => shared && status === "ready");

/** Whether the reports it quotes are among `reports`. One without a quote needs any report. */
export const canBeAsked = ({ events }: Sample, reports: Document[]) =>
  reports.length > 0 &&
  events.every(
    (event) => event.type !== "citation" || reports.some(({ id }) => id === event.document_id),
  );

export const playSample = ({ events }: Sample): Answer => events.reduce(applyEvent, NEW_ANSWER);
