import React, { useState, useRef, useEffect } from "react";
import "./DownloadFiling.css";
import axios from "axios";
import { API_URL } from "../../config.js";
import { auth, isAuthError } from "../../auth.js";
import { waitForJob } from "./jobsApi.js";

const DownloadFiling = ({ isOpen, onClose, embedded = false }) => {
  const [ticker, setTicker] = useState("");
  const [yearInput, setYearInput] = useState("");
  const [year, setYear] = useState(null);
  const [isLoading, setIsLoading] = useState(false);

  const [toastMessage, setToastMessage] = useState("");
  const [toastType, setToastType] = useState("success"); // success | error
  const [showToast, setShowToast] = useState(false);

  const panelRef = useRef(null);
  const tickerRef = useRef(null);
  const hideTimerRef = useRef(null);
  const downloadRef = useRef(null);

  // Focus first field when opening
  useEffect(() => {
    if (isOpen && tickerRef.current) {
      setTimeout(() => tickerRef.current?.focus(), 0);
    }
  }, [isOpen]);

  useEffect(() => {
    return () => {
      hideTimerRef.current && clearTimeout(hideTimerRef.current);
      downloadRef.current?.abort();
    };
  }, []);

  const handleYearChange = (e) => {
    const val = e.target.value;
    setYearInput(val);
    const parsed = parseInt(val, 10);
    setYear(!isNaN(parsed) ? parsed : null);
  };

  const showToastMessage = (msg, type = "success", duration = 3000) => {
    setToastMessage(msg);
    setToastType(type);
    setShowToast(true);
    if (hideTimerRef.current) clearTimeout(hideTimerRef.current);
    hideTimerRef.current = setTimeout(() => setShowToast(false), duration);
  };

  const handleDownload = async () => {
    const trimmedTicker = ticker.trim();
    if (!trimmedTicker) return showToastMessage("Please enter a ticker symbol.", "error");
    if (!year) return showToastMessage("Please enter a valid numeric year.", "error");

    const request = new AbortController();
    downloadRef.current = request;
    try {
      setIsLoading(true);
      const payload = { ticker_symbol: trimmedTicker.toUpperCase(), year };
      // The backend starts a job and answers at once. Then we ask how it is going.
      const started = await axios.post(`${API_URL}/v1/download/10k`, payload, {
        headers: { "Content-Type": "application/json", ...(await auth.authHeaders()) },
        signal: request.signal,
      });
      const job = await waitForJob(started.data.job_id, {
        signal: request.signal,
        isFatal: isAuthError,
        // The token is fetched again for every check, so a refresh mid-download works.
        fetchJob: async (id) =>
          (
            await axios.get(`${API_URL}/v1/jobs/${id}`, {
              headers: await auth.authHeaders(),
              signal: request.signal,
            })
          ).data,
      });

      const msg = job.message || "Download finished.";
      if (job.status === "succeeded") {
        showToastMessage(msg, "success");
        if (onClose) onClose();
      } else {
        // Some or all tickers failed. Failures need longer on screen to be read.
        showToastMessage(msg, "error", 10000);
      }
    } catch (error) {
      if (!request.signal.aborted) {
        showToastMessage(
          isAuthError(error)
            ? "Please sign in (use the chat's Sign in button), then try again."
            : "Error: Unable to process filing request.",
          "error",
        );
      }
    } finally {
      if (downloadRef.current === request) setIsLoading(false);
    }
  };

  if (!isOpen) return null;

  return (
    <>
      <div
        id="download-panel"
        className={embedded ? "download-panel-inline" : "download-panel"}
        role="dialog"
        aria-modal="false"
        ref={panelRef}
      >
        <label className="download-label" htmlFor="ticker-input">
          Ticker symbol
        </label>
        <input
          id="ticker-input"
          type="text"
          className="download-input"
          placeholder="Enter ticker (e.g., AAPL)"
          value={ticker}
          onChange={(e) => setTicker(e.target.value)}
          ref={tickerRef}
        />

        <label className="download-label" htmlFor="year-input">
          Year
        </label>
        <input
          id="year-input"
          type="text"
          className="download-input"
          placeholder="Enter year (e.g., 2020)"
          value={yearInput}
          onChange={handleYearChange}
        />

        <button
          type="button"
          className="download-button"
          onClick={handleDownload}
          disabled={isLoading}
        >
          {isLoading ? "Processing..." : "Download"}
        </button>
      </div>

      {showToast && (
        <div
          className={`toast ${toastType === "success" ? "toast-success" : "toast-error"}`}
          role="status"
          onClick={() => setShowToast(false)}
        >
          {toastMessage}
        </div>
      )}
    </>
  );
};

export default DownloadFiling;
