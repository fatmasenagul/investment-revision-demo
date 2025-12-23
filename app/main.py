from fastapi import FastAPI, UploadFile, File, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates
import os
import uuid
from pathlib import Path
from pypdf import PdfReader
import re
import sqlite3
from datetime import datetime

app = FastAPI(title="Investment Program Revision Request Demo")
templates = Jinja2Templates(directory="app/templates")

UPLOAD_DIR = Path("app/uploads")
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = Path("app/app.db")

def get_conn():
    return sqlite3.connect(DB_PATH)

def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        CREATE TABLE IF NOT EXISTS revision_requests (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            original_name TEXT NOT NULL,
            saved_as TEXT NOT NULL,
            size_bytes INTEGER NOT NULL,
            extracted_text TEXT,
            project_code TEXT,
            requested_amount TEXT,
            justification TEXT,
            status TEXT NOT NULL DEFAULT 'PENDING',
            created_at TEXT NOT NULL,
            decided_at TEXT
        )
    """)
    conn.commit()
    conn.close()

@app.on_event("startup")
def on_startup():
    init_db()


def clean_text(s: str) -> str:
    # Fix common PDF extraction artifacts like \x00
    s = s.replace("\x00", "")
    # Collapse weird spacing
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return s.strip()

def extract_fields(text: str) -> dict:
    """
    Very simple rule-based extraction (MVP).
    Looks for common labels in Turkish.
    """
    # Patterns are intentionally flexible
    patterns = {
        "project_code": [
            r"Proje\s*Kodu\s*[:\-]\s*([A-Z0-9\-_\/\.]+)",
            r"Project\s*Code\s*[:\-]\s*([A-Z0-9\-_\/\.]+)",
        ],
        "requested_amount": [
            r"Talep\s*Tutar[ıi]\s*[:\-]\s*([0-9\.\,\s]+(?:TL|₺)?)",
            r"Requested\s*Amount\s*[:\-]\s*([0-9\.\,\s]+(?:TL|₺)?)",
        ],
        "justification": [
            r"Gerekçe\s*[:\-]\s*(.+)",
            r"Justification\s*[:\-]\s*(.+)",
        ],
    }

    def first_match(regex_list):
        for rgx in regex_list:
            m = re.search(rgx, text, flags=re.IGNORECASE)
            if m:
                return m.group(1).strip()
        return None

    project_code = first_match(patterns["project_code"])
    requested_amount = first_match(patterns["requested_amount"])
    justification = first_match(patterns["justification"])

    # If justification is long, keep it short for UI
    if justification and len(justification) > 300:
        justification = justification[:300] + "..."

    return {
        "project_code": project_code or "NOT FOUND",
        "requested_amount": requested_amount or "NOT FOUND",
        "justification": justification or "NOT FOUND",
    }






@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request, "result": None})

@app.post("/upload", response_class=HTMLResponse)
async def upload(request: Request, file: UploadFile = File(...)):
    safe_name = f"{uuid.uuid4().hex}_{file.filename}"
    save_path = UPLOAD_DIR / safe_name

    contents = await file.read()
    save_path.write_bytes(contents)

    extracted_text = ""
    ext = (Path(file.filename).suffix or "").lower()

    try:
        if ext == ".pdf":
            reader = PdfReader(str(save_path))
            parts = []
            for page in reader.pages:
                parts.append(page.extract_text() or "")
            extracted_text = "\n".join(parts).strip()
        else:
            # txt or any text-like file
            extracted_text = contents.decode("utf-8", errors="ignore").strip()
    except Exception as e:
        extracted_text = f"[TEXT EXTRACTION ERROR] {type(e).__name__}: {e}"

    extracted_text = clean_text(extracted_text)
    fields = extract_fields(extracted_text)
    
    created_at = datetime.utcnow().isoformat()

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO revision_requests (
            original_name, saved_as, size_bytes, extracted_text,
            project_code, requested_amount, justification,
            status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?)
    """, (
        file.filename, safe_name, len(contents), extracted_text,
        fields["project_code"], fields["requested_amount"], fields["justification"],
        created_at
    ))
    conn.commit()
    request_id = cur.lastrowid
    conn.close()


    result = {
        "request_id": request_id,
        "original_name": file.filename,
        "saved_as": safe_name,
        "size_bytes": len(contents),
        "fields": fields,
        "text_preview": extracted_text[:1000],  # show only first 1000 chars
    }
    return templates.TemplateResponse("index.html", {"request": request, "result": result})

from fastapi import Form
from fastapi.responses import RedirectResponse

@app.post("/decide")
def decide(request_id: int = Form(...), decision: str = Form(...)):
    decision = decision.upper().strip()
    if decision not in ("APPROVED", "REJECTED"):
        decision = "REJECTED"

    decided_at = datetime.utcnow().isoformat()

    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        UPDATE revision_requests
        SET status = ?, decided_at = ?
        WHERE id = ?
    """, (decision, decided_at, request_id))
    conn.commit()
    conn.close()

    # After deciding, go back home
    return RedirectResponse(url="/", status_code=303)

