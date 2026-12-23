// Run with: node --test src/components/DownloadFiling/filingLabel.test.js
import assert from "node:assert/strict";
import { test } from "node:test";
import { filingLabel } from "./filingLabel.js";

test("an original report is labelled 10-K", () => {
  assert.equal(filingLabel("TSLA_2024_10K.pdf"), "TSLA · FY2024 · 10-K");
});

test("an amendment says it is one, with its number", () => {
  assert.equal(filingLabel("TSLA_2024_10KA1.pdf"), "TSLA · FY2024 · 10-K/A No. 1 (amendment)");
  assert.equal(filingLabel("BRK.B_2023_10KA12.pdf"), "BRK.B · FY2023 · 10-K/A No. 12 (amendment)");
});

test("a name that does not follow the pattern is shown unchanged", () => {
  assert.equal(filingLabel("notes.pdf"), "notes.pdf");
  assert.equal(filingLabel("tsla_2024_10K.pdf"), "tsla_2024_10K.pdf");
  assert.equal(filingLabel(undefined), "");
});
