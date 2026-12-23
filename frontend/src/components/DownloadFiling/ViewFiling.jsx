import React, { useState, useEffect, useRef } from "react";
import "./DownloadFiling.css";
import axios from "axios";
import { API_URL } from "../../config.js";
import { auth, isAuthError } from "../../auth.js";
import { filingLabel } from "./filingLabel.js";

const ViewFiling = ({ isOpen, onClose, showCloseButton = true, embedded = false, citation = null }) => {
  const [isLoading, setIsLoading] = useState(false);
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
      const res = await axios.get(`${API_URL}/v1/view/10k`, {
        headers: await auth.authHeaders(),
      });
      const list = res?.data?.files || [];
      setFiles(list);
      if (list.length && !selectedFile) {
        setSelectedFile(list[0]);
      }
      if (!list.length) {
        showToastMessage("No filings found yet.", "error");
      }
    } catch (error) {
      showToastMessage(
        isAuthError(error)
          ? "Please sign in (use the chat's Sign in button) to see the filings."
          : "Error: Unable to load filings list.",
        "error",
      );
    } finally {
      setIsLoading(false);
    }
  };

  useEffect(() => {
    if (isOpen) {
      loadFiles();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  // Show the filing of the clicked citation until another one is picked.
  const [dismissedCitation, setDismissedCitation] = useState(null);
  const activeCitation = citation === dismissedCitation ? null : citation;
  const citedFile =
    activeCitation && files.find((f) => f.filename === activeCitation.filename);
  const shownFile = citedFile || selectedFile;
  const previewUrl = citedFile
    ? `${citedFile.url}#page=${activeCitation.page}`
    : shownFile?.url;

  const handleFileSelectChange = (event) => {
    setDismissedCitation(citation);
    const filename = event.target.value;
    const file = files.find((f) => f.filename === filename);
    if (file) {
      setSelectedFile(file);
    }
  };

  if (!isOpen) return null;

  return (
    <>
      <div
        id="view-panel"
        className={embedded ? "download-panel-inline" : "download-panel"}
        role="dialog"
        aria-modal="true"
        aria-label="10-K filings viewer"
      >
        <div className="view-panel-layout">
          <div className="view-preview-section">
            <div className="view-preview-toolbar">
              <div className="view-preview-toolbar-main">
                <span className="download-label">Preview</span>
                {isLoading && <span className="download-label">Loading filings...</span>}
                {!isLoading && files.length > 0 && (
                  <>
                    <select
                      className="view-file-dropdown"
                      value={shownFile?.filename || ""}
                      onChange={handleFileSelectChange}
                    >
                      {files.map((file) => (
                        <option key={file.filename} value={file.filename}>
                          {filingLabel(file.filename)}
                        </option>
                      ))}
                    </select>
                    <div className="view-preview-controls">
                      <button
                        type="button"
                        className="view-refresh-btn"
                        onClick={loadFiles}
                        title="Refresh filings list"
                      >
                        ⟳
                      </button>
                      {showCloseButton && (
                        <button
                          type="button"
                          className="view-close-btn"
                          onClick={onClose}
                          title="Close viewer"
                        >
                          ×
                        </button>
                      )}
                    </div>
                  </>
                )}
                {!isLoading && !files.length && (
                  <span className="download-label">No filings found.</span>
                )}
              </div>
            </div>
            <div className="view-preview-frame-wrapper">
              {shownFile ? (
                <iframe
                  key={previewUrl}
                  src={previewUrl}
                  title={shownFile.filename || "10-K preview"}
                  className="view-preview-frame"
                />
              ) : (
                <div className="download-label">Select a filing to preview.</div>
              )}
            </div>
          </div>
        </div>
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

export default ViewFiling;
