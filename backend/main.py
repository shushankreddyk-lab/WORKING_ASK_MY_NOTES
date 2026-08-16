import io
import os
import re

from pypdf import PdfReader
import pypdfium2 as pdfium
from docx import Document
from pptx import Presentation
import pandas as pd

from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from google import genai
from google.genai import types
from dotenv import load_dotenv

load_dotenv()

app = FastAPI(
    title="AskMyNotes Multi-Format API",
    description="FastAPI backend supporting PDFs (incl. scanned/OCR), Word, Excel, PowerPoint, images, and Gemini synthesis",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "https://working-ask-my-notes-frontend.onrender.com",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API key must come from an environment variable — never hardcode it.
GEMINI_KEY = os.environ.get("GEMINI_API_KEY")
if not GEMINI_KEY:
    raise RuntimeError(
        "GEMINI_API_KEY environment variable is not set. "
        "Add it to a local .env file, or set it in Render's Environment tab."
    )

client = genai.Client(api_key=GEMINI_KEY)

# In-memory storage. Resets whenever the server restarts.
stored_chunks = []

CANDIDATE_TEXT_MODELS = ["gemini-2.5-flash", "gemini-3.5-flash"]
CANDIDATE_VISION_MODELS = ["gemini-2.5-flash", "gemini-3.5-flash"]


def call_gemini_vision(image_bytes: bytes, prompt: str) -> str:
    """Sends image bytes directly to Gemini for OCR/description."""
    image_part = types.Part.from_bytes(data=image_bytes, mime_type="image/png")

    for model_name in CANDIDATE_VISION_MODELS:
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

    # Plain text-like formats
    if ext in [".txt", ".md", ".csv", ".json", ".py", ".js", ".html"]:
        text = contents.decode("utf-8", errors="ignore")

    # PDF: direct extraction first, OCR fallback for scanned pages
    elif ext == ".pdf":
        try:
            reader = PdfReader(io.BytesIO(contents))
            for page in reader.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + "\n"
        except Exception:
            text = ""

        if len(text.strip()) < 30:
            pdf = pdfium.PdfDocument(contents)
            extracted_pages = []
            for i in range(len(pdf)):
                page = pdf[i]
                pil_image = page.render(scale=2).to_pil()
                img_byte_arr = io.BytesIO()
                pil_image.save(img_byte_arr, format="PNG")
                img_bytes = img_byte_arr.getvalue()

                page_text = call_gemini_vision(
                    img_bytes,
                    "Extract and transcribe all text, marks, and tables verbatim.",
                )
                if page_text:
                    extracted_pages.append(page_text)
            text = "\n\n".join(extracted_pages)

    # Word documents
    elif ext == ".docx":
        doc = Document(io.BytesIO(contents))
        text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())

    # PowerPoint
    elif ext == ".pptx":
        prs = Presentation(io.BytesIO(contents))
        for slide in prs.slides:
            for shape in slide.shapes:
                if shape.has_text_frame:
                    for paragraph in shape.text_frame.paragraphs:
                        text += paragraph.text + "\n"

    # Excel
    elif ext in [".xlsx", ".xls"]:
        excel_data = pd.read_excel(io.BytesIO(contents), sheet_name=None)
        for sheet_name, df in excel_data.items():
            text += f"\n--- Sheet: {sheet_name} ---\n"
            text += df.to_string(index=False) + "\n"

    # Direct image uploads
    elif ext in [".png", ".jpg", ".jpeg", ".webp"]:
        text = call_gemini_vision(
            contents,
            "Extract all text, numbers, tables, and notes verbatim.",
        )

    else:
        raise ValueError(f"Unsupported file format: {ext}")

    return text.strip()


def chunk_text(text: str, chunk_size: int = 100, overlap: int = 20):
    words = text.split()
    chunks = []
    step = max(chunk_size - overlap, 1)
    for i in range(0, len(words), step):
        chunk = " ".join(words[i:i + chunk_size])
        if chunk.strip():
            chunks.append(chunk)
    return chunks


def score_chunk(chunk: str, question_words: set) -> int:
    """Lightweight keyword-overlap relevance score — no ML libraries needed."""
    chunk_words = set(re.findall(r"\w+", chunk.lower()))
    return len(chunk_words & question_words)


@app.get("/")
def home():
    return {"message": "AskMyNotes backend is running"}


@app.get("/health")
def health_check():
    return {"status": "healthy"}


@app.post("/upload")
async def upload_file(file: UploadFile = File(...)):
    global stored_chunks

    try:
        contents = await file.read()
        extracted_text = extract_text_from_file(file.filename, contents)
    except Exception as e:
        print("Upload processing error:", str(e))
        raise HTTPException(status_code=400, detail=f"Failed to process file: {str(e)}")

    if not extracted_text:
        raise HTTPException(status_code=400, detail="No readable text found in file.")

    stored_chunks = chunk_text(extracted_text)

    return {
        "filename": file.filename,
        "characters_extracted": len(extracted_text),
        "chunks_stored": len(stored_chunks),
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
            answer="Please upload a file first before asking a question.",
        )

    all_text = "\n\n".join(stored_chunks)

    if len(all_text) < 15000:
        retrieved_context = all_text
    else:
        question_words = set(re.findall(r"\w+", cleaned_question.lower()))
        scored = sorted(stored_chunks, key=lambda c: score_chunk(c, question_words), reverse=True)
        retrieved_context = "\n\n".join(scored[:5])

    prompt = f"""
You are an intelligent study and document assistant.

Instructions:
1. Carefully search the Document Context to answer the user's Question.
2. For tables, sheets, and lists, locate the exact matching row and report specific figures.
3. If the exact answer is not explicitly stated, but related details exist in the context, synthesize an informed answer from them.
4. Give a complete, well-formatted response.

Document Context:
{retrieved_context}

Question:
{cleaned_question}
"""

    generation_config = types.GenerateContentConfig(
        max_output_tokens=1500,
        temperature=0.2,
    )

    ai_answer = ""
    last_error = ""

    for model_name in CANDIDATE_TEXT_MODELS:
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