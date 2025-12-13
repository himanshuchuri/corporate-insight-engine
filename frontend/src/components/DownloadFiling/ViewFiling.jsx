import React, { useState, useEffect, useRef } from "react";
import "./DownloadFiling.css";
import axios from "axios";

const ViewFiling = () => {
  const [isLoading, setIsLoading] = useState(false);
  const [isOpen, setIsOpen] = useState(false);
  const [files, setFiles] = useState([]);
  const [selectedFile, setSelectedFile] = useState(null);

  const [toastMessage, setToastMessage] = useState("");
  const [toastType, setToastType] = useState("success"); // success | error
  const [showToast, setShowToast] = useState(false);

  const hideTimerRef = useRef(null);

  useEffect(() => {
    return () => hideTimerRef.current && clearTimeout(hideTimerRef.current);
  }, []);

  const showToastMessage = (msg, type = "success") => {
    setToastMessage(msg);
    setToastType(type);
    setShowToast(true);
    if (hideTimerRef.current) clearTimeout(hideTimerRef.current);
    hideTimerRef.current = setTimeout(() => setShowToast(false), 3000);
  };

  const loadFiles = async () => {
    try {
      setIsLoading(true);
      const res = await axios.get("http://127.0.0.1:8000/v1/view/10k");
      const list = res?.data?.files || [];
      setFiles(list);
      if (list.length && !selectedFile) {
        setSelectedFile(list[0]);
      }
      if (!list.length) {
        showToastMessage("No filings found yet.", "error");
      }
    } catch {
      showToastMessage("Error: Unable to load filings list.", "error");
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      loadFiles();
    }
  }, [isOpen]);

  return (
    <>
      <div className="download-filing view-filing-offset">
        {!isOpen ? (
          <button
            type="button"
            className="dl-pill-only"
            onClick={() => setIsOpen(true)}
            aria-expanded={isOpen}
            aria-controls="view-panel"
          >
            View filings
          </button>
        ) : null}
      </div>

      {isOpen && (
        <div className="view-page">
          <div
            id="view-panel"
            className="download-panel"
            role="dialog"
            aria-modal="true"
            aria-label="10-K filings viewer"
          >
            <div className="view-panel-layout">
              <div className="view-list-section">
                <div className="view-list-header">
                  <span className="view-col view-col-name">File name</span>
                  <span className="view-col view-col-date">Downloaded date</span>
                  <span className="view-col view-col-size">Size</span>
                </div>

                {isLoading ? (
                  <div className="download-label">Loading...</div>
                ) : (
                  <ul className="view-file-list">
                    {files.map((file) => {
                      const isActive =
                        selectedFile && selectedFile.filename === file.filename;
                      return (
                        <li key={file.filename}>
                          <button
                            type="button"
                            className={`view-file-row${
                              isActive ? " view-file-row-active" : ""
                            }`}
                            onClick={() => setSelectedFile(file)}
                          >
                            <span className="view-col view-col-name">
                              {file.filename}
                            </span>
                            <span className="view-col view-col-date">
                              {file.downloaded_at
                                ? new Date(
                                    file.downloaded_at
                                  ).toLocaleString(undefined, {
                                    year: "numeric",
                                    month: "short",
                                    day: "2-digit",
                                    hour: "2-digit",
                                    minute: "2-digit",
                                  })
                                : "-"}
                            </span>
                            <span className="view-col view-col-size">
                              {typeof file.size_bytes === "number"
                                ? `${Math.max(
                                    1,
                                    Math.round(file.size_bytes / 1024)
                                  )} KB`
                                : "-"}
                            </span>
                          </button>
                        </li>
                      );
                    })}
                    {!files.length && (
                      <li className="download-label">No filings found.</li>
                    )}
                  </ul>
                )}
              </div>

              <div className="view-preview-section">
                {selectedFile ? (
                  <>
                    <div className="view-preview-toolbar">
                      <span className="download-label">Preview</span>
                      <div className="view-preview-controls">
                        <button
                          type="button"
                          className="view-zoom-btn view-zoom-reset"
                          onClick={() => setIsOpen(false)}
                        >
                          Close
                        </button>
                      </div>
                    </div>
                    <div className="view-preview-frame-wrapper">
                      <iframe
                        key={selectedFile.url}
                        src={selectedFile.url}
                        title={selectedFile.filename || "10-K preview"}
                        className="view-preview-frame"
                      />
                    </div>
                  </>
                ) : (
                  <div className="download-label">
                    Select a filing to preview.
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {showToast && (
        <div
          className={`toast ${
            toastType === "success" ? "toast-success" : "toast-error"
          }`}
          role="status"
          onClick={() => setShowToast(false)}
        >
          {toastMessage}
        </div>
      )}
    </>
  );
};

export default ViewFiling;
