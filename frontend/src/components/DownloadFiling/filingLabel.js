// Turns a stored file name into words for the filing list:
//   TSLA_2024_10K.pdf   -> "TSLA · FY2024 · 10-K"
//   TSLA_2024_10KA1.pdf -> "TSLA · FY2024 · 10-K/A No. 1 (amendment)"
// A name that doesn't follow the pattern is shown as it is.
const NAME = /^([A-Z0-9.-]+)_(\d{4})_(10K|10KA(\d+))\.pdf$/;

export function filingLabel(filename) {
  const match = NAME.exec(filename || "");
  if (!match) return filename || "";
  const [, ticker, year, doc, amendmentNumber] = match;
  const form = doc === "10K" ? "10-K" : `10-K/A No. ${amendmentNumber} (amendment)`;
  return `${ticker} · FY${year} · ${form}`;
}
