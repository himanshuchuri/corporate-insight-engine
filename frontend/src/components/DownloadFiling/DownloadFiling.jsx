import React, { useState, useRef, useEffect } from "react";
import "./DownloadFiling.css";
import axios from "axios";

const DownloadFiling = () => {
  const [ticker, setTicker] = useState("");
  const [yearInput, setYearInput] = useState("");
  const [year, setYear] = useState(null);
  const [isLoading, setIsLoading] = useState(false);
  const [isOpen, setIsOpen] = useState(false);

  const [toastMessage, setToastMessage] = useState("");
  const [toastType, setToastType] = useState("success"); // success | error
  const [showToast, setShowToast] = useState(false);

  const wrapperRef = useRef(null);
  const tickerRef = useRef(null);
  const hideTimerRef = useRef(null);

  // Close on outside click
  useEffect(() => {
    const onDocClick = (e) => {
      if (!isOpen) return;
      if (wrapperRef.current && !wrapperRef.current.contains(e.target)) {
        setIsOpen(false);
      }
    };
    document.addEventListener("mousedown", onDocClick);
    return () => document.removeEventListener("mousedown", onDocClick);
  }, [isOpen]);

  // Focus first field when opening
  useEffect(() => {
    if (isOpen && tickerRef.current) {
      setTimeout(() => tickerRef.current?.focus(), 0);
    }
  }, [isOpen]);

  useEffect(() => {
    return () => hideTimerRef.current && clearTimeout(hideTimerRef.current);
  }, []);

  const handleYearChange = (e) => {
    const val = e.target.value;
    setYearInput(val);
    const parsed = parseInt(val, 10);
    setYear(!isNaN(parsed) ? parsed : null);
  };

  const showToastMessage = (msg, type = "success") => {
    setToastMessage(msg);
    setToastType(type);
    setShowToast(true);
    if (hideTimerRef.current) clearTimeout(hideTimerRef.current);
    hideTimerRef.current = setTimeout(() => setShowToast(false), 3000);
  };

  const handleDownload = async () => {
    const trimmedTicker = ticker.trim();
    if (!trimmedTicker) return showToastMessage("Please enter a ticker symbol.", "error");
    if (!year) return showToastMessage("Please enter a valid numeric year.", "error");

    try {
      setIsLoading(true);
      const payload = { ticker_symbol: trimmedTicker.toUpperCase(), year };
      const res = await axios.post("http://127.0.0.1:8000/v1/download/10k", payload, {
        headers: { "Content-Type": "application/json" },
      });

      const msg = res?.data?.message || "Download request sent.";
      showToastMessage(msg, "success");
      setIsOpen(false); // close after success
    } catch {
      showToastMessage("Error: Unable to process filing request.", "error");
    } finally {
      setIsLoading(false);
    }
  };

  return (
    <>
      <div className="download-filing" ref={wrapperRef}>
        {/* Show either the pill OR the form (not both) */}
        {!isOpen ? (
          <button
            type="button"
            className="dl-pill-only"
            onClick={() => setIsOpen(true)}
            aria-expanded={isOpen}
            aria-controls="download-panel"
          >
            Download filing
          </button>
        ) : (
          <div id="download-panel" className="download-panel" role="dialog" aria-modal="false">
            <label className="download-label" htmlFor="ticker-input">Ticker symbol</label>
            <input
              id="ticker-input"
              type="text"
              className="download-input"
              placeholder="Enter ticker (e.g., AAPL)"
              value={ticker}
              onChange={(e) => setTicker(e.target.value)}
              ref={tickerRef}
            />

            <label className="download-label" htmlFor="year-input">Year</label>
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
        )}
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
