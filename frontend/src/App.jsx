import { useState, useEffect } from "react";
import DownloadFiling from "./components/DownloadFiling/DownloadFiling";
import ViewFiling from "./components/DownloadFiling/ViewFiling";
import "./App.css";

function App() {
  const [showDownload, setShowDownload] = useState(false);
  const [showView, setShowView] = useState(false);
  const [isSidebarOpen, setIsSidebarOpen] = useState(false);
  const [isTooNarrow, setIsTooNarrow] = useState(false);

  useEffect(() => {
    const handleResize = () => {
      if (typeof window === "undefined") return;
      const screenWidth = window.screen?.width || window.innerWidth || 1;
      const ratio = window.innerWidth / screenWidth;
      setIsTooNarrow(ratio < 0.37);
    };

    handleResize();
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  const closeDownload = () => {
    setShowDownload(false);
  };

  const closeView = () => {
    setShowView(false);
  };

  const handleDownloadClick = () => {
    setShowDownload(true);
    setIsSidebarOpen(false);
  };

  const handleViewClick = () => {
    setShowView(true);
    setIsSidebarOpen(false);
  };

  return (
    <div className="app-root">
      {isTooNarrow && (
        <div className="min-width-overlay" aria-hidden="false">
          <div className="min-width-overlay-inner">
            Please use a wider screen
          </div>
        </div>
      )}
      <aside className={`app-sidebar${isSidebarOpen ? " app-sidebar-open" : ""}`}>
        <div className="app-sidebar-header">
          <div className="app-logo-circle">
            {/* Place 10k_assistant_logo.png in frontend/public to display it */}
            <img
              src="/10k_assistant_logo.png"
              alt="10-K AI Assistant logo"
              className="app-logo-image"
            />
          </div>
          <div className="app-title-group">
            <span className="app-title">10-K AI Assistant</span>
            <span className="app-subtitle">Index. Search. Summarize.</span>
          </div>
          <div className="app-sidebar-header-right">
            <button
              type="button"
              className="app-sidebar-menu-toggle"
              aria-label={isSidebarOpen ? "Close navigation menu" : "Open navigation menu"}
              onClick={() => setIsSidebarOpen((open) => !open)}
            >
              ☰
            </button>
          </div>
        </div>

        <div className="app-sidebar-buttons">
          <button
            type="button"
            className={`sidebar-btn sidebar-btn-primary${
              showDownload ? " sidebar-btn-selected" : ""
            }`}
            aria-label="Download a new 10-K filing from the SEC"
            aria-haspopup="dialog"
            onClick={handleDownloadClick}
          >
            <div className="sidebar-btn-icon">+</div>
            <div>
              <span className="sidebar-btn-label-main">Download 10-K</span>
              <span className="sidebar-btn-label-sub">Fetch latest SEC filings</span>
            </div>
          </button>

          <button
            type="button"
            className={`sidebar-btn${showView ? " sidebar-btn-selected" : ""}`}
            aria-label="View indexed 10-K filings"
            aria-haspopup="dialog"
            onClick={handleViewClick}
          >
            <div className="sidebar-btn-icon">
              <span style={{ fontSize: "0.8rem" }}>☰</span>
            </div>
            <div>
              <span className="sidebar-btn-label-main">View Filings</span>
              <span className="sidebar-btn-label-sub">Browse indexed documents</span>
            </div>
          </button>
        </div>

        <div className="app-sidebar-footer">
          <span>Secure workspace</span>
        </div>
      </aside>

      {isSidebarOpen && (
        <div
          className="nav-overlay"
          aria-modal="true"
          role="dialog"
          aria-label="Navigation menu"
        >
          <div className="nav-overlay-header">
            <div className="nav-overlay-logo-group">
              <div className="app-logo-circle">
                <img
                  src="/10k_assistant_logo.png"
                  alt="10-K AI Assistant logo"
                  className="app-logo-image"
                />
              </div>
              <div className="app-title-group">
                <span className="app-title">10-K AI Assistant</span>
                <span className="app-subtitle">Index. Search. Summarize.</span>
              </div>
            </div>
            <button
              type="button"
              className="nav-overlay-close"
              aria-label="Close navigation menu"
              onClick={() => setIsSidebarOpen(false)}
            >
              ✕
            </button>
          </div>

          <div className="nav-overlay-menu">
            <button
              type="button"
              className={`sidebar-btn sidebar-btn-primary${
                showDownload ? " sidebar-btn-selected" : ""
              }`}
              aria-label="Download a new 10-K filing from the SEC"
              aria-haspopup="dialog"
              onClick={handleDownloadClick}
            >
              <div className="sidebar-btn-icon">+</div>
              <div>
                <span className="sidebar-btn-label-main">Download 10-K</span>
                <span className="sidebar-btn-label-sub">Fetch latest SEC filings</span>
              </div>
            </button>

            <button
              type="button"
              className={`sidebar-btn${showView ? " sidebar-btn-selected" : ""}`}
              aria-label="View indexed 10-K filings"
              aria-haspopup="dialog"
              onClick={handleViewClick}
            >
              <div className="sidebar-btn-icon">
                <span style={{ fontSize: "0.8rem" }}>☰</span>
              </div>
              <div>
                <span className="sidebar-btn-label-main">View Filings</span>
                <span className="sidebar-btn-label-sub">Browse indexed documents</span>
              </div>
            </button>

            <div className="nav-overlay-footer">
              <span>Secure workspace</span>
            </div>
          </div>
        </div>
      )}

      <main className="app-main">
        <section className={`chat-shell${showView ? " chat-shell-split" : ""}`}>
          <div className="chat-inner">
            <header className="chat-header">
              <div className="chat-header-left">
                <div>
                  <div className="chat-header-title">10-K AI Assistant</div>
                  <div className="chat-header-subtitle">Ask questions over your filings</div>
                </div>
              </div>
          <div className="chat-header-avatar">You</div>
        </header>

            <div className="chat-window">
              <div className="chat-message-row">
                <div className="chat-message-avatar">B</div>
                <div className="chat-message-bubble">
                  Hello! I&apos;ve indexed 5 filings. What would you like to explore today?
                </div>
              </div>

              <div className="chat-message-row">
                <div className="chat-message-avatar">B</div>
                <div className="chat-message-bubble">
                  Tesla&apos;s revenue has shown significant growth from 2020 to 2023, primarily driven
                  by automotive sales and energy generation.{" "}
                  <a href="#tsla-link" className="chat-message-link">
                    [TSLA 2023 10-K, p. 46]
                  </a>
                </div>
              </div>

              <div className="chat-message-row chat-message-self">
                <div className="chat-message-bubble">
                  Summarize fee revenue growth for Tesla.
                </div>
              </div>
            </div>

            <div className="chat-input-row">
              <div className="chat-input-wrapper">
                <input placeholder="Send a message..." />
              </div>
              <button type="button" className="chat-send-btn">
                <svg
                  className="chat-send-icon"
                  viewBox="0 0 20 20"
                  xmlns="http://www.w3.org/2000/svg"
                >
                  <path d="M3.172 16.828 16.5 10 3.172 3.172 3 9l7 1-7 1z" />
                </svg>
              </button>
            </div>
          </div>

          {showView && (
            <div className="chat-integrated-panel chat-integrated-panel-right">
              <ViewFiling isOpen onClose={closeView} embedded />
            </div>
          )}
        </section>
      </main>

      {showDownload && (
        <div
          className="bottom-sheet-overlay"
          onClick={closeDownload}
          aria-label="Close download panel"
        >
          <div
            className="bottom-sheet"
            onClick={(e) => {
              e.stopPropagation();
            }}
          >
            <button
              type="button"
              className="chat-integrated-close"
              onClick={closeDownload}
              aria-label="Close download panel"
            >
              ×
            </button>
            <DownloadFiling isOpen onClose={closeDownload} embedded />
          </div>
        </div>
      )}
    </div>
  );
}

export default App;
