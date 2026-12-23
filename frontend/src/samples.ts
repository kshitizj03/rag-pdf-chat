import SAMPLES_JSON from "../public/samples/index.json";
import { type Answer, type AnswerEvent, applyEvent, NEW_ANSWER } from "./answer";
import type { Document } from "./api";

/** A question with the server's events, as scripts/record_samples.py wrote them down. */
export type Sample = {
  id: string;
  question: string;
  recorded_on: string;
  model: string;
  events: AnswerEvent[];
};

// in the bundle, so that they are there without a request
export const SAMPLES = SAMPLES_JSON as unknown as Sample[];

const NAMES = new Map([
  ["3M_2018_10K.pdf", "3M annual report 2018"],
  ["APPLE_2022_10K.pdf", "Apple annual report 2022"],
  ["MICROSOFT_2023_10K.pdf", "Microsoft annual report 2023"],
  ["NETFLIX_2022_10K.pdf", "Netflix annual report 2022"],
  ["NIKE_2021_10K.pdf", "Nike annual report 2021"],
]);

/** What people call an example report. Any other document goes by its file name. */
export const nameOf = (filename: string | null) => NAMES.get(filename ?? "") ?? filename ?? "";

/** The example reports that can be asked about. */
export const exampleReports = (documents: Document[] | null) =>
  (documents ?? []).filter(({ shared, status }) => shared && status === "ready");

/** Whether the reports it quotes are among `reports`. */
export const canBeAsked = ({ events }: Sample, reports: Document[]) =>
  events.every(
    (event) => event.type !== "citation" || reports.some(({ id }) => id === event.document_id),
  );

export const playSample = ({ events }: Sample): Answer => events.reduce(applyEvent, NEW_ANSWER);
