import io
import os
import faiss
import numpy as np
import pandas as pd
from PIL import Image
import pypdfium2 as pdfium
from pypdf import PdfReader
from docx import Document
from pptx import Presentation
from sentence_transformers import SentenceTransformer
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from google import genai
from google.genai import types
from dotenv import load_dotenv

# Load local .env file if present
load_dotenv()

app = FastAPI(
    title="AskMyNotes Robust Multi-Format API",
    description="FastAPI backend supporting standard files, scanned PDFs/OCR, and Gemini synthesis",
    version="1.0.0",
)

# Enable CORS for React frontend (local and deployed Render origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "https://askmynotes-frontend-eize.onrender.com",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Initialize Gemini Client with environment variable
GEMINI_KEY = os.environ.get("GEMINI_API_KEY")
if not GEMINI_KEY:
    GEMINI_KEY = "AQ.Ab8RN6Ji7fO15MaE6zDftrHJ4y1z4tCurd7l_A6EjD4vZ-iocA"

client = genai.Client(api_key=GEMINI_KEY)

# Load lightweight sentence transformer model once at startup
embedding_model = SentenceTransformer("all-MiniLM-L6-v2")

# In-memory FAISS vector index & text store
faiss_index = None
stored_chunks = []


def call_gemini_vision(image_bytes: bytes, prompt: str) -> str:
    """Sends image bytes directly to Gemini Vision."""
    candidate_models = ["gemini-2.5-flash", "gemini-3.5-flash", "gemini-3.7-flash"]

    image_part = types.Part.from_bytes(
        data=image_bytes,
        mime_type="image/png",
    )

    for model_name in candidate_models:
        try:
            res = client.models.generate_content(
                model=model_name,
                contents=[image_part, prompt],
            )
            if res.text:
                return res.text
        except Exception as e:
            print(f"Vision model {model_name} failed: {e}")
            continue
    return ""


def extract_text_from_file(filename: str, contents: bytes) -> str:
    ext = os.path.splitext(filename)[1].lower()
    text = ""

    # 1. Plain Text, Markdown, Code, CSV
    if ext in [".txt", ".md", ".csv", ".json", ".py", ".js", ".html"]:
        text = contents.decode("utf-8", errors="ignore")

    # 2. PDF Files (Direct extraction + Vision OCR for scanned sheets)
    elif ext == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(contents))
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + "\n"
        except Exception:
            text = ""

        # If scanned document or empty text
        if len(text.strip()) < 30:
            pdf = pdfium.PdfDocument(contents)
            extracted_pages = []
            for i in range(len(pdf)):
                page = pdf[i]
                pil_image = page.render(scale=2).to_pil()

                # Convert PIL Image to PNG bytes
                img_byte_arr = io.BytesIO()
                pil_image.save(img_byte_arr, format="PNG")
                img_bytes = img_byte_arr.getvalue()

                page_text = call_gemini_vision(
                    img_bytes,
                    "Extract and transcribe all text, marks, grades, subject codes, and tables verbatim.",
                )
                if page_text:
                    extracted_pages.append(page_text)
            text = "\n\n".join(extracted_pages)

    # 3. Microsoft Word (.docx)
    elif ext == ".docx":
        doc = Document(io.BytesIO(contents))
        text = "\n".join([p.text for p in doc.paragraphs if p.text.strip()])

    # 4. Microsoft PowerPoint (.pptx)
    elif ext == ".pptx":
        prs = Presentation(io.BytesIO(contents))
        for slide in prs.slides:
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        text += paragraph.text + "\n"

    # 5. Microsoft Excel (.xlsx, .xls)
    elif ext in [".xlsx", ".xls"]:
        excel_data = pd.read_excel(io.BytesIO(contents), sheet_name=None)
        for sheet_name, df in excel_data.items():
            text += f"\n--- Sheet: {sheet_name} ---\n"
            text += df.to_string(index=False) + "\n"

    # 6. Direct Image uploads (.png, .jpg, .jpeg, .webp)
    elif ext in [".png", ".jpg", ".jpeg", ".webp"]:
        text = call_gemini_vision(
            contents,
            "Extract all text, numbers, grades, tables, and notes verbatim.",
        )

    else:
        raise ValueError(f"Unsupported file format: {ext}")

    return text.strip()


def chunk_text(text: str, chunk_size: int = 100, overlap: int = 20):
    words = text.split()
    chunks = []
    step = max(chunk_size - overlap, 1)
    for i in range(0, len(words), step):
        chunk = " ".join(words[i : i + chunk_size])
        if chunk.strip():
            chunks.append(chunk)
    return chunks


@app.get("/")
def home():
    return {"message": "AskMyNotes backend is running"}


@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.post("/upload")
async def upload_file(file: UploadFile = File(...)):
    global faiss_index, stored_chunks

    try:
        contents = await file.read()
        extracted_text = extract_text_from_file(file.filename, contents)
    except Exception as e:
        print("Upload processing error:", str(e))
        raise HTTPException(
            status_code=400, detail=f"Failed to process file: {str(e)}"
        )

    if not extracted_text:
        raise HTTPException(
            status_code=400, detail="No readable text found in file."
        )

    chunks = chunk_text(extracted_text)

    # Encode embeddings and load into FAISS
    embeddings = embedding_model.encode(chunks)
    embeddings = np.array(embeddings).astype("float32")

    faiss_index = faiss.IndexFlatL2(embeddings.shape[1])
    faiss_index.add(embeddings)
    stored_chunks = chunks

    return {
        "filename": file.filename,
        "characters_extracted": len(extracted_text),
        "chunks_stored": len(chunks),
    }


class QuestionRequest(BaseModel):
    question: str


class QuestionResponse(BaseModel):
    question: str
    answer: str


@app.post("/ask", response_model=QuestionResponse)
def ask_question(request: QuestionRequest):
    cleaned_question = request.question.strip()

    if not cleaned_question:
        return QuestionResponse(question="", answer="Please enter a question.")

    if not stored_chunks:
        return QuestionResponse(
            question=cleaned_question,
            answer="Please upload a document first before asking a question.",
        )

    # Full context strategy for concise documents (like grade sheets/memos)
    all_text = "\n\n".join(stored_chunks)
    if len(all_text) < 15000:
        retrieved_context = all_text
    else:
        # Vector retrieval for larger documents
        question_embedding = embedding_model.encode([cleaned_question])
        question_embedding = np.array(question_embedding).astype("float32")
        k = min(5, len(stored_chunks))
        distances, indices = faiss_index.search(question_embedding, k)
        relevant_chunks = [
            stored_chunks[i] for i in indices[0] if i < len(stored_chunks)
        ]
        retrieved_context = "\n\n".join(relevant_chunks)

    # Synthesis prompt
    prompt = f"""
You are an intelligent study and document assistant.

Instructions:
1. Carefully search the Document Context to answer the user's Question.
2. For tables, mark sheets, and lists, locate the exact matching row and report specific figures, grades, and marks.
3. If the exact answer is not explicitly stated, but related details exist in the context, synthesize an informed answer from them.
4. Give a complete, well-formatted response without cutting off.

Document Context:
{retrieved_context}

Question:
{cleaned_question}
"""

    # Expanded token limit to prevent truncating
    generation_config = types.GenerateContentConfig(
        max_output_tokens=1500,
        temperature=0.2,
    )

    candidate_models = [
        "gemini-2.5-flash",
        "gemini-3.5-flash",
        "gemini-3.7-flash",
    ]

    ai_answer = ""
    last_error = ""

    for model_name in candidate_models:
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=generation_config,
            )
            ai_answer = response.text.strip()
            break
        except Exception as e:
            last_error = str(e)
            continue

    if not ai_answer:
        ai_answer = f"Error generating answer: {last_error}"

    return QuestionResponse(
        question=cleaned_question,
        answer=ai_answer,
    )