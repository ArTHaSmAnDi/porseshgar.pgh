from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import fitz
from fastapi import Depends, FastAPI, HTTPException, Request as FastRequest, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(os.getenv("DATA_DIR", str(BASE_DIR / "runtime")))
DATA_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DATA_DIR / "assistant.sqlite3"
PDF_PATH = Path(os.getenv("PDF_PATH", str(BASE_DIR / "data" / "aiinname_moamelat.pdf")))
STATIC_DIR = BASE_DIR / "static"

APP_NAME = "دستیار هوشمند معاملات"
APP_USERNAME = os.getenv("APP_USERNAME", "admin")
APP_PASSWORD = os.getenv("APP_PASSWORD", "change-this-before-deploy")
SESSION_SECRET = os.getenv("SESSION_SECRET", "change-this-session-secret-before-deploy")
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "false").lower() == "true"
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", "text-embedding-3-small")

# تکمیل ماده ۳ بر اساس ارقام اعلام‌شده توسط مدیر سامانه.
# فایل PDF اصلی در این قسمت ارقام را به‌صورت نقطه‌چین نشان می‌دهد.
SMALL_LIMIT_RIAL = 4_000_000_000
MEDIUM_LIMIT_RIAL = 20_000_000_000
THRESHOLD_NOTE = (
    "تکمیل نصاب ماده ۳ بر اساس اعلام مدیر سامانه: "
    "معاملات جزئی تا سقف ۴٬۰۰۰٬۰۰۰٬۰۰۰ ریال (شامل این مبلغ)؛ "
    "معاملات متوسط بیش از ۴٬۰۰۰٬۰۰۰٬۰۰۰ ریال تا سقف ۲۰٬۰۰۰٬۰۰۰٬۰۰۰ ریال (شامل این مبلغ)؛ "
    "معاملات عمده بیش از ۲۰٬۰۰۰٬۰۰۰٬۰۰۰ ریال. "
    "توجه: در PDF اصلی، محل ارقام ماده ۳ نقطه‌چین است؛ این مبالغ از سوی مدیر سامانه اعلام و به‌عنوان تکمیل اطلاعات ثبت شده‌اند، نه اینکه از خود PDF استخراج شده باشند."
)

app = FastAPI(title=APP_NAME, docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db() -> None:
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS chunks (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            pdf_page INTEGER NOT NULL,
            printed_page INTEGER,
            article TEXT,
            content TEXT NOT NULL,
            normalized TEXT NOT NULL,
            embedding TEXT
        );
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            title TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            conversation_id TEXT NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            sources_json TEXT NOT NULL DEFAULT '[]',
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_conversations_user_updated ON conversations(username, updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);
        CREATE TABLE IF NOT EXISTS sessions (
            token_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            expires_at TEXT NOT NULL
        );
        """)


def normalize(text: str) -> str:
    text = text.replace("ي", "ی").replace("ك", "ک").replace("ۀ", "ه")
    text = text.replace("ؤ", "و").replace("إ", "ا").replace("أ", "ا")
    text = text.replace("\u200c", " ").replace("\u200f", " ").replace("\u200e", " ")
    # Normalize Arabic/Persian digits to ASCII for robust matching.
    trans = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
    text = text.translate(trans)
    text = re.sub(r"\s+", " ", text)
    return text.strip().lower()


def tokens(text: str) -> list[str]:
    norm = normalize(text)
    raw = re.findall(r"[\u0600-\u06FF]+|[a-z0-9]+", norm)
    stop = {
        "از", "به", "در", "را", "با", "برای", "و", "یا", "که", "این", "آن", "چه", "چگونه",
        "چقدر", "است", "هست", "شود", "می", "کند", "کرد", "شده", "های", "ها", "یک", "تا",
        "بر", "طبق", "مورد", "موارد", "آیین", "نامه", "معاملات", "شرکت", "میباشد", "باشد"
    }
    return [t for t in raw if len(t) > 1 and t not in stop]


def split_into_chunks(text: str, max_chars: int = 1250, overlap: int = 180) -> list[str]:
    text = re.sub(r"[ \t]+", " ", text)
    paragraphs = [p.strip() for p in re.split(r"\n\s*\n|\n", text) if p.strip()]
    chunks: list[str] = []
    current = ""
    for para in paragraphs:
        if len(para) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            start = 0
            while start < len(para):
                end = min(start + max_chars, len(para))
                chunks.append(para[start:end])
                if end == len(para):
                    break
                start = max(0, end - overlap)
            continue
        candidate = (current + "\n" + para).strip() if current else para
        if len(candidate) <= max_chars:
            current = candidate
        else:
            if current:
                chunks.append(current)
            current = (current[-overlap:] + "\n" + para).strip() if current else para
    if current:
        chunks.append(current)
    return chunks


def build_document_index(force: bool = False) -> int:
    if not PDF_PATH.exists():
        raise RuntimeError(f"PDF not found: {PDF_PATH}")
    with db() as con:
        count = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        if count and not force:
            return int(count)
        if force:
            con.execute("DELETE FROM chunks")
        document = fitz.open(PDF_PATH)
        current_article = None
        for page_index, page in enumerate(document):
            raw = page.get_text("text") or ""
            raw = raw.replace("\x00", " ").strip()
            pdf_page = page_index + 1
            printed_page = None if pdf_page == 1 else pdf_page - 1
            if not raw or pdf_page < 5:  # Skip cover and table-of-contents pages.
                continue
            # In this edition, printed page numbers are one less than PDF viewer pages.
            # This edition has short, page-oriented clauses. Keeping each PDF
            # page intact preserves headings and the paragraphs that follow them.
            page_chunks = [raw] if len(raw) <= 3600 else split_into_chunks(raw, max_chars=3000, overlap=220)
            for chunk in page_chunks:
                # Only headings at the beginning of a line count as article
                # headings; references such as ماده ۹۵ قانون مالیات are not.
                heading_text = chunk.replace("ي", "ی").replace("ك", "ک").replace("\u200c", " ")
                heading_numbers = re.findall(r"(?m)^[ \t]*ماده[ \t]*[:：]?[ \t]*([۰-۹0-9]{1,2})[ \t]*[:：]", heading_text)
                lines = heading_text.splitlines()
                for line_index, line in enumerate(lines[:-1]):
                    standalone = re.match(r"^[ \t]*ماده[ \t]*[:：]?[ \t]*([۰-۹0-9]{1,2})[ \t]*$", line)
                    if standalone and re.match(r"^[ \t]*[:：]", lines[line_index + 1]):
                        heading_numbers.append(standalone.group(1))
                headings = [normalize(x) for x in heading_numbers]
                if headings:
                    unique = list(dict.fromkeys(headings))
                    current_article = "مواد " + " و ".join(unique) if len(unique) > 1 else f"ماده {unique[0]}"
                article = current_article
                con.execute(
                    "INSERT INTO chunks(pdf_page, printed_page, article, content, normalized) VALUES(?,?,?,?,?)",
                    (pdf_page, printed_page, article, chunk, normalize(chunk)),
                )
        document.close()
        return int(con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0])


def openai_post(endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not OPENAI_API_KEY:
        raise RuntimeError("کلید API هوش مصنوعی روی سرور تنظیم نشده است.")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = Request(
        f"https://api.openai.com/v1/{endpoint}",
        data=body,
        headers={"Authorization": f"Bearer {OPENAI_API_KEY}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=90) as response:
            return json.loads(response.read().decode("utf-8"))
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:1200]
        raise RuntimeError(f"خطا از سرویس هوش مصنوعی ({exc.code}): {detail}") from exc
    except URLError as exc:
        raise RuntimeError(f"ارتباط با سرویس هوش مصنوعی برقرار نشد: {exc.reason}") from exc


def embed_texts(texts: list[str]) -> list[list[float]]:
    result = openai_post("embeddings", {"model": EMBEDDING_MODEL, "input": texts})
    data = sorted(result["data"], key=lambda x: x["index"])
    return [item["embedding"] for item in data]


def ensure_chunk_embeddings() -> bool:
    if not OPENAI_API_KEY:
        return False
    with db() as con:
        rows = con.execute("SELECT id, content FROM chunks WHERE embedding IS NULL").fetchall()
    if not rows:
        return True
    # One request is sufficient for this 41-page document in normal use.
    for start in range(0, len(rows), 80):
        batch = rows[start:start + 80]
        vectors = embed_texts([r["content"] for r in batch])
        with db() as con:
            for row, vector in zip(batch, vectors):
                con.execute("UPDATE chunks SET embedding=? WHERE id=?", (json.dumps(vector), row["id"]))
    return True


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def bm25_scores(query_tokens: list[str], rows: list[sqlite3.Row]) -> list[float]:
    if not rows:
        return []
    docs = [tokens(row["content"]) for row in rows]
    n_docs = len(docs)
    avg_len = sum(len(d) for d in docs) / max(1, n_docs)
    df: dict[str, int] = {}
    for doc in docs:
        for term in set(doc):
            df[term] = df.get(term, 0) + 1
    scores = []
    for doc in docs:
        tf: dict[str, int] = {}
        for term in doc:
            tf[term] = tf.get(term, 0) + 1
        score = 0.0
        for term in query_tokens:
            freq = tf.get(term, 0)
            if not freq:
                continue
            idf = math.log(1 + (n_docs - df.get(term, 0) + 0.5) / (df.get(term, 0) + 0.5))
            denom = freq + 1.5 * (1 - 0.75 + 0.75 * len(doc) / max(1, avg_len))
            score += idf * (freq * 2.5) / denom
        scores.append(score)
    return scores


def is_threshold_question(question: str) -> bool:
    q = normalize(question)
    terms = ("نصاب", "حدنصاب", "حد نصاب", "سقف معاملات", "معاملات جزئی", "معاملات متوسط", "معاملات عمده")
    return any(term in q for term in terms)


def retrieve(question: str, limit: int = 6) -> list[dict[str, Any]]:
    with db() as con:
        rows = con.execute("SELECT * FROM chunks").fetchall()
    if not rows:
        return []
    q_tokens = tokens(question)
    # Lightweight Persian query expansion helps with common variants used in
    # procurement language (e.g. تضمین/تضامین/سپرده and نصاب/سقف).
    synonym_groups = [
        {"روش", "روشها", "روشهای", "شیوه", "شیوهها", "شیوههای"},
        {"خرید", "خریداری", "خریدهای", "مامور", "استعلام", "فروشنده"},
        {"تضمین", "تضامین", "ضمانت", "ضمانتنامه", "سپرده"},
        {"نصاب", "حدنصاب", "حد", "سقف"},
        {"عضو", "اعضا", "اعضای"},
        {"مناقصه", "مناقصات", "مناقصهگر"},
        {"مزایده", "مزایدات", "مزایدهگر"},
        {"متوسط", "متوسطی", "استعلام", "بها", "فروشنده", "حداقل", "سه"},
    ]
    expanded = set(q_tokens)
    for group in synonym_groups:
        if expanded.intersection(group):
            expanded.update(group)
    q_tokens = list(expanded)
    lexical = bm25_scores(q_tokens, rows)
    max_lex = max(lexical) if lexical else 0.0
    query_vector = None
    if OPENAI_API_KEY:
        try:
            query_vector = embed_texts([question])[0]
        except Exception:
            query_vector = None
    ranked = []
    for i, row in enumerate(rows):
        lex_norm = lexical[i] / max_lex if max_lex else 0.0
        sem = 0.0
        if query_vector and row["embedding"]:
            try:
                sem = max(0.0, cosine(query_vector, json.loads(row["embedding"])))
            except Exception:
                sem = 0.0
        score = (0.72 * sem + 0.28 * lex_norm) if query_vector else lex_norm
        content_norm = row["normalized"]
        q_norm = normalize(question)
        # Intent-specific boosts improve precision for common procurement questions.
        if "اعضا" in q_norm or "اعضای" in q_norm or "عضو" in q_norm:
            if "اعضای کمیسیون معاملات" in content_norm or "اعضای کمیسیون" in content_norm:
                score += 0.62
        if "ترک تشریفات مناقصه" in q_norm and "ترک تشریفات مناقصه" in content_norm:
            score += 0.78
            if row["article"] and "25" in row["article"]:
                score += 0.45
        if "تضامین" in q_norm or "تضمین" in q_norm or "ضمانت" in q_norm:
            if "قرارداد" in content_norm and ("تضمین" in content_norm or "تضامین" in content_norm):
                score += 0.22
        if "متوسط" in q_norm and "خرید" in q_norm:
            if "متوسط" in content_norm and "خرید" in content_norm and ("استعلام" in content_norm or "فروشنده" in content_norm):
                score += 0.42
        if score > 0:
            ranked.append((score, row))
    ranked.sort(key=lambda x: x[0], reverse=True)
    # If retrieval has no lexical signal, return no source rather than inventing.
    out = []
    for score, row in ranked[:limit]:
        out.append({
            "score": round(float(score), 4),
            "pdf_page": int(row["pdf_page"]),
            "printed_page": row["printed_page"],
            "article": row["article"],
            "text": row["content"],
            "source_type": "pdf",
        })
    if is_threshold_question(question):
        # The PDF's printed page 7 (PDF page 8) contains Article 3, but its
        # two threshold amounts are blank. Keep the manager-supplied values
        # visibly distinct from the original PDF text.
        out.insert(0, {
            "score": 1.0,
            "pdf_page": 8,
            "printed_page": 7,
            "article": "ماده ۳ · تکمیل ارقام اعلامی مدیر سامانه",
            "text": THRESHOLD_NOTE,
            "source_type": "user_supplied_update",
        })
    return out[:limit + (1 if is_threshold_question(question) else 0)]


def make_answer(question: str, sources: list[dict[str, Any]]) -> str:
    if not sources:
        return "در متن قابل جست‌وجوی نسخه بارگذاری‌شده، مستند کافی برای پاسخ به این سؤال پیدا نکردم. برای جلوگیری از ارائه پاسخ حدسی، نمی‌توانم نتیجه قطعی اعلام کنم."

    if is_threshold_question(question):
        return (
            "بر اساس ارقام تکمیلی اعلام‌شده برای ماده ۳ آیین‌نامه:\n\n"
            "• معاملات جزئی: مبلغ کمتر یا مساوی ۴٬۰۰۰٬۰۰۰٬۰۰۰ ریال (۴ میلیارد ریال).\n"
            "• معاملات متوسط: بیش از ۴٬۰۰۰٬۰۰۰٬۰۰۰ ریال و کمتر یا مساوی ۲۰٬۰۰۰٬۰۰۰٬۰۰۰ ریال (۲۰ میلیارد ریال).\n"
            "• معاملات عمده: بیش از ۲۰٬۰۰۰٬۰۰۰٬۰۰۰ ریال.\n\n"
            "نکته درباره منبع: در نسخه PDF ارسالی، ارقام ماده ۳ به‌صورت نقطه‌چین درج شده‌اند. مبالغ بالا بر اساس اعلام شما ثبت شده‌اند و تکمیل اطلاعات PDF محسوب می‌شوند. ماده ۳ در صفحه چاپی ۷ (صفحه ۸ فایل PDF) قرار دارد."
        )

    if not OPENAI_API_KEY:
        excerpts = []
        for src in sources[:3]:
            label = src.get("article") or "بخش مرتبط"
            excerpts.append(f"{label}:\n{src['text'][:1500]}")
        return (
            "جست‌وجو در متن آیین‌نامه انجام شد. برای تولید پاسخ تشریحی به سبک گفت‌وگو، مدیر سامانه باید کلید API را در تنظیمات سرور ثبت کند. "
            "فعلاً متن‌های مرتبط بازیابی‌شده را بدون تفسیر اضافه می‌آورم تا بتوانید مستقیماً بررسی کنید.\n\n"
            + "\n\n---\n\n".join(excerpts)
        )

    context_parts = []
    for i, src in enumerate(sources, 1):
        p = f"صفحه چاپی {src['printed_page']} (صفحه PDF {src['pdf_page']})" if src["printed_page"] else f"صفحه PDF {src['pdf_page']}"
        art = src["article"] or "ماده مشخص نشده در قطعه"
        context_parts.append(f"[منبع {i} | {art} | {p}]\n{src['text']}")
    context = "\n\n---\n\n".join(context_parts)
    system = f"""تو دستیار تخصصی آیین‌نامه معاملات شرکت صنایع پتروشیمی خلیج فارس و شرکت‌های تابعه هستی.
فقط بر اساس متن منابع بازیابی‌شده از PDF و تکمیل رسمیِ ثبت‌شده در تنظیمات این سامانه پاسخ بده. از دانش عمومی، قوانین دیگر، عرف اداری یا حدس برای تکمیل پاسخ استفاده نکن.
اگر پاسخ صریحاً در منابع نیست یا منابع برای نتیجه‌گیری کافی نیستند، روشن بگو: «در نسخه بارگذاری‌شده آیین‌نامه، مستند کافی برای پاسخ قطعی پیدا نشد.»
پاسخ را فارسی، روشن، کاربردی و دقیق بنویس. اگر چند شرط یا مرحله وجود دارد، آن‌ها را مرتب و کامل توضیح بده.
در پایان پاسخ، بخش «مستند آیین‌نامه» بیاور و شماره ماده/تبصره را فقط وقتی متن منبع پشتیبانی می‌کند ذکر کن؛ شماره صفحه چاپی و شماره صفحه PDF را هم درج کن.

تکمیل ثبت‌شده برای ماده ۳ بر اساس اعلام مدیر سامانه:
{THRESHOLD_NOTE}

در توضیح منبع، بین متن PDF و ارقام تکمیلی مدیر سامانه تفاوت روشن بگذار. این فایل مربوط به فروردین ۱۴۰۰ است و به‌تنهایی جاری بودن سایر مقررات یا ارقام سال جاری را ثابت نمی‌کند.
از ارجاع به ماده یا تبصره‌ای که در متن ارائه‌شده نیست خودداری کن."""
    user = f"سؤال: {question}\n\nمتن‌های بازیابی‌شده از PDF و تکمیل سامانه:\n{context}"
    result = openai_post("chat/completions", {
        "model": OPENAI_MODEL,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "temperature": 0.1,
        "max_tokens": 1100,
    })
    return result["choices"][0]["message"]["content"].strip()

def session_hash(token: str) -> str:
    return hmac.new(SESSION_SECRET.encode(), token.encode(), hashlib.sha256).hexdigest()


def current_user(request: FastRequest) -> str:
    token = request.cookies.get("txn_session")
    if not token:
        raise HTTPException(status_code=401, detail="لطفاً وارد سامانه شوید.")
    hashed = session_hash(token)
    with db() as con:
        row = con.execute("SELECT username, expires_at FROM sessions WHERE token_hash=?", (hashed,)).fetchone()
        if not row:
            raise HTTPException(status_code=401, detail="نشست شما معتبر نیست. دوباره وارد شوید.")
        if datetime.fromisoformat(row["expires_at"]) < datetime.now(timezone.utc):
            con.execute("DELETE FROM sessions WHERE token_hash=?", (hashed,))
            raise HTTPException(status_code=401, detail="نشست شما منقضی شده است.")
        return str(row["username"])


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=300)


class AskBody(BaseModel):
    question: str = Field(min_length=2, max_length=4000)
    conversation_id: str | None = None


@app.on_event("startup")
def startup() -> None:
    init_db()
    build_document_index()
    if OPENAI_API_KEY:
        try:
            ensure_chunk_embeddings()
        except Exception as exc:
            print(f"Embedding index unavailable; lexical search will be used: {exc}")


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/")
def home():
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/document")
def document():
    return FileResponse(PDF_PATH, media_type="application/pdf", filename="aiinname_moamelat.pdf", content_disposition_type="inline")


@app.post("/api/login")
def login(body: LoginBody, response: Response):
    good_user = hmac.compare_digest(body.username, APP_USERNAME)
    good_pass = hmac.compare_digest(body.password, APP_PASSWORD)
    if not (good_user and good_pass):
        raise HTTPException(status_code=401, detail="نام کاربری یا رمز عبور اشتباه است.")
    token = secrets.token_urlsafe(40)
    expires = datetime.now(timezone.utc) + timedelta(days=14)
    with db() as con:
        con.execute("INSERT INTO sessions(token_hash, username, expires_at) VALUES(?,?,?)",
                    (session_hash(token), APP_USERNAME, expires.isoformat()))
    response.set_cookie("txn_session", token, httponly=True, secure=COOKIE_SECURE,
                        samesite="lax", max_age=14 * 24 * 3600, path="/")
    return {"ok": True, "username": APP_USERNAME}


@app.post("/api/logout")
def logout(request: FastRequest, response: Response):
    token = request.cookies.get("txn_session")
    if token:
        with db() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (session_hash(token),))
    response.delete_cookie("txn_session", path="/")
    return {"ok": True}


@app.get("/api/status")
def status(username: str = Depends(current_user)):
    with db() as con:
        chunks = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
    return {
        "app": APP_NAME,
        "document": "آیین‌نامه معاملات شرکت صنایع پتروشیمی خلیج فارس و شرکت‌های تابعه",
        "document_date": "فروردین ۱۴۰۰",
        "pdf_pages": 41,
        "indexed_chunks": chunks,
        "ai_enabled": bool(OPENAI_API_KEY),
        "model": OPENAI_MODEL if OPENAI_API_KEY else None,
        "thresholds": {
            "small_max_rial": SMALL_LIMIT_RIAL,
            "medium_max_rial": MEDIUM_LIMIT_RIAL,
            "source": "user_supplied_update",
        },
    }


@app.get("/api/conversations")
def list_conversations(username: str = Depends(current_user)):
    with db() as con:
        rows = con.execute("""
            SELECT c.id, c.title, c.created_at, c.updated_at,
                   (SELECT COUNT(*) FROM messages m WHERE m.conversation_id=c.id) AS message_count
            FROM conversations c WHERE c.username=? ORDER BY c.updated_at DESC LIMIT 100
        """, (username,)).fetchall()
    return [dict(row) for row in rows]


@app.get("/api/conversations/{conversation_id}")
def get_conversation(conversation_id: str, username: str = Depends(current_user)):
    with db() as con:
        conv = con.execute("SELECT * FROM conversations WHERE id=? AND username=?", (conversation_id, username)).fetchone()
        if not conv:
            raise HTTPException(status_code=404, detail="گفت‌وگو پیدا نشد.")
        messages = con.execute("SELECT id, role, content, sources_json, created_at FROM messages WHERE conversation_id=? ORDER BY id",
                               (conversation_id,)).fetchall()
    return {"conversation": dict(conv), "messages": [
        {"id": m["id"], "role": m["role"], "content": m["content"],
         "sources": json.loads(m["sources_json"] or "[]"), "created_at": m["created_at"]}
        for m in messages
    ]}


@app.delete("/api/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, username: str = Depends(current_user)):
    with db() as con:
        cur = con.execute("DELETE FROM conversations WHERE id=? AND username=?", (conversation_id, username))
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="گفت‌وگو پیدا نشد.")
    return {"ok": True}


@app.post("/api/ask")
def ask(body: AskBody, username: str = Depends(current_user)):
    question = body.question.strip()
    conversation_id = body.conversation_id
    with db() as con:
        if conversation_id:
            conv = con.execute("SELECT id FROM conversations WHERE id=? AND username=?", (conversation_id, username)).fetchone()
            if not conv:
                raise HTTPException(status_code=404, detail="گفت‌وگو پیدا نشد.")
        else:
            conversation_id = str(uuid.uuid4())
            title = question[:54] + ("…" if len(question) > 54 else "")
            stamp = now_iso()
            con.execute("INSERT INTO conversations(id, username, title, created_at, updated_at) VALUES(?,?,?,?,?)",
                        (conversation_id, username, title, stamp, stamp))
        con.execute("INSERT INTO messages(conversation_id, role, content, created_at) VALUES(?,?,?,?)",
                    (conversation_id, "user", question, now_iso()))
        con.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now_iso(), conversation_id))
    sources = retrieve(question, 6)
    try:
        answer = make_answer(question, sources)
    except Exception as exc:
        answer = ("در بازیابی متن آیین‌نامه مشکلی رخ داد و پاسخ هوشمند تولید نشد. "
                  "لطفاً تنظیمات اتصال هوش مصنوعی را بررسی کنید.\n\nجزئیات فنی: " + str(exc)[:500])
    with db() as con:
        con.execute("INSERT INTO messages(conversation_id, role, content, sources_json, created_at) VALUES(?,?,?,?,?)",
                    (conversation_id, "assistant", answer, json.dumps(sources, ensure_ascii=False), now_iso()))
        con.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now_iso(), conversation_id))
    return {"conversation_id": conversation_id, "answer": answer, "sources": sources}


@app.exception_handler(HTTPException)
async def http_exception_handler(request: FastRequest, exc: HTTPException):
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
