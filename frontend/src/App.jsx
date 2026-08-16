import { useState } from "react";
import "./App.css";

function App() {
  const [fileName, setFileName] = useState("");
  const [uploadStatus, setUploadStatus] = useState("No file uploaded yet.");
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState("");
  const [uploading, setUploading] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const BACKEND_URL = "http://localhost:8000";

  // Auto-upload trigger as soon as file is chosen
  const handleFileChange = async (event) => {
    const selectedFile = event.target.files[0];
    if (!selectedFile) return;

    setFileName(selectedFile.name);
    setUploading(true);
    setUploadStatus("Uploading and extracting text...");
    setError("");

    const formData = new FormData();
    formData.append("file", selectedFile);

    try {
      const response = await fetch(`${BACKEND_URL}/upload`, {
        method: "POST",
        body: formData,
      });

      if (!response.ok) {
        const errData = await response.json().catch(() => ({}));
        throw new Error(errData.detail || "Upload failed");
      }

      const data = await response.json();
      setUploadStatus(
        `Uploaded successfully (${data.characters_extracted || data.text_length || 0} characters extracted).`
      );
    } catch (err) {
      console.error(err);
      setUploadStatus("Upload failed. Please try again.");
      setError(err.message || "Failed to upload document.");
    } finally {
      setUploading(false);
    }
  };

  const handleAsk = async () => {
    const cleanedQuestion = question.trim();

    if (!cleanedQuestion) {
      setError("Please enter a question.");
      setAnswer("");
      return;
    }

    setLoading(true);
    setError("");
    setAnswer("");

    try {
      const response = await fetch(`${BACKEND_URL}/ask`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
        },
        body: JSON.stringify({
          question: cleanedQuestion,
        }),
      });

      if (!response.ok) {
        const errData = await response.json().catch(() => ({}));
        throw new Error(errData.detail || `Backend returned status ${response.status}`);
      }

      const data = await response.json();
      setAnswer(data.answer);
    } catch (err) {
      console.error(err);
      setError(
        err.message || "Unable to connect to backend. Please make sure FastAPI is running."
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <main className="page">
      <section className="card">
        <h1>AskMyNotes</h1>
        <p className="subtitle">Chat with your notes using AI-powered retrieval.</p>

        <label className="section-label">Upload your notes</label>
        <div className="upload-row">
          <label className="file-button">
            {uploading ? "Uploading..." : "Choose File"}
            <input
              type="file"
              accept=".pdf,.docx,.doc,.pptx,.ppt,.xlsx,.xls,.png,.jpg,.jpeg,.webp,.txt,.md,.csv,.json,.py,.js"
              onChange={handleFileChange}
              disabled={uploading}
              hidden
            />
          </label>
          <span className="file-name">
            {fileName ? fileName : "No file chosen"}
          </span>
        </div>
        <p className="upload-status">{uploadStatus}</p>

        <label className="section-label" htmlFor="question">
          Your question
        </label>
        <textarea
          id="question"
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="What do my notes say about..."
          rows="5"
          disabled={loading}
        />

        <div className="submit-row">
          <button onClick={handleAsk} disabled={loading || uploading}>
            {loading ? "Thinking..." : "Submit"}
          </button>
        </div>

        {error && <div className="error">{error}</div>}

        <label className="section-label">Answer</label>
        <div className="answer-box">
          {answer || <span className="placeholder">Your answer will appear here...</span>}
        </div>
      </section>
    </main>
  );
}

export default App;