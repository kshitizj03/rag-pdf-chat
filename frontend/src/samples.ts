import SAMPLES_JSON from "../public/samples/index.json";
import { type Answer, type AnswerEvent, applyEvent, NEW_ANSWER } from "./answer";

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

export const playSample = ({ events }: Sample): Answer => events.reduce(applyEvent, NEW_ANSWER);
