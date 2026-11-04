import { describe, expect, it } from "vitest";

import { formatEvaluationDataset, parseEvaluationDataset } from "./evaluation-dataset";

describe("evaluation dataset imports", () => {
  it("parses JSON, JSONL and CSV into the persisted case shape", () => {
    expect(parseEvaluationDataset('[{"case_id":"a","input":{"q":"hi"}}]', "data.json")).toEqual([
      { case_id: "a", input: { q: "hi" } },
    ]);
    expect(parseEvaluationDataset('{"case_id":"a","input":{"text":"one"}}\n{"case_id":"b","input":{"text":"two"}}', "data.jsonl")).toEqual([
      { case_id: "a", input: { text: "one" } }, { case_id: "b", input: { text: "two" } },
    ]);
    expect(parseEvaluationDataset('case_id,input,expected_output\na,"{""q"":""hi""}","{""answer"":""hello""}"', "data.csv")).toEqual([
      { case_id: "a", input: { q: "hi" }, expected_output: { answer: "hello" } },
    ]);
  });

  it("rejects duplicate IDs, missing inputs, malformed CSV and oversized imports", () => {
    expect(() => parseEvaluationDataset('[{"case_id":"a","input":{}},{"case_id":"a","input":{}}]', "x.json")).toThrow("repeated");
    expect(() => parseEvaluationDataset('[{"case_id":"a"}]', "x.json")).toThrow("JSON object input");
    expect(() => parseEvaluationDataset('input\n"unfinished', "x.csv")).toThrow("unclosed");
    expect(() => parseEvaluationDataset("x".repeat(900_001), "x.json")).toThrow("900 KiB");
  });

  it("round-trips preview edits as JSON", () => {
    const cases = [{ case_id: "a", input: { prompt: "hello" } }];
    expect(parseEvaluationDataset(formatEvaluationDataset(cases), "preview.json")).toEqual(cases);
  });
});
