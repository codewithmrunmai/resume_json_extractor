"""Resume Service: a tiny REST API around the resume extractor.

POST /resumes:  Validate -> AuthN -> Idempotency -> Rate limit -> Extract -> Transaction
GET  /resumes/{id}: adds AuthZ (owner only)

Run:  uvicorn service.app:app --reload   then open http://127.0.0.1:8000/docs
"""
import hashlib
import json
import os
import secrets
import sqlite3
import threading
import time
from typing import Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Response
import ollama
from pydantic import BaseModel, Field

from resume_parser import Resume, extract  # Chapter 3 pipeline: prompt -> LLM -> validate -> retry

DB_PATH = os.getenv("DB_PATH", "resumes.db")
app = FastAPI(title="Resume Service")


# ---------- Database ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL,
    salt TEXT NOT NULL, pw_hash TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS tokens (
    token TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id));
CREATE TABLE IF NOT EXISTS resumes (
    id INTEGER PRIMARY KEY, owner_id INTEGER NOT NULL REFERENCES users(id),
    data_json TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_resumes_owner ON resumes(owner_id);
CREATE TABLE IF NOT EXISTS idempotency_keys (
    user_id INTEGER NOT NULL, key TEXT NOT NULL, resume_id INTEGER NOT NULL,
    PRIMARY KEY (user_id, key));
"""


def get_db():
    db = sqlite3.connect(DB_PATH, check_same_thread=False)
    db.row_factory = sqlite3.Row
    try:
        yield db
    finally:
        db.close()


with sqlite3.connect(DB_PATH) as _db:
    _db.executescript(SCHEMA)


# ---------- Models (Pydantic in -> 422; response_model out) ----------
class Credentials(BaseModel):
    username: str = Field(min_length=3, max_length=50)
    password: str = Field(min_length=6)


class ResumeIn(BaseModel):
    text: str = Field(min_length=20, max_length=20_000)


class ResumeOut(BaseModel):
    id: int
    resume: Resume


# ---------- AuthN: who are you? ----------
def hash_pw(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 100_000).hex()


@app.post("/signup", status_code=201)
def signup(body: Credentials, db: sqlite3.Connection = Depends(get_db)):
    salt = secrets.token_hex(16)
    try:
        with db:
            db.execute("INSERT INTO users (username, salt, pw_hash) VALUES (?, ?, ?)",
                       (body.username, salt, hash_pw(body.password, salt)))
    except sqlite3.IntegrityError:
        raise HTTPException(409, "Username already taken")
    return {"username": body.username}


@app.post("/login")
def login(body: Credentials, db: sqlite3.Connection = Depends(get_db)):
    user = db.execute("SELECT * FROM users WHERE username = ?", (body.username,)).fetchone()
    if not user or not secrets.compare_digest(user["pw_hash"], hash_pw(body.password, user["salt"])):
        raise HTTPException(401, "Wrong username or password")
    token = secrets.token_urlsafe(32)
    with db:
        db.execute("INSERT INTO tokens VALUES (?, ?)", (token, user["id"]))
    return {"access_token": token, "token_type": "bearer"}


def current_user(authorization: Optional[str] = Header(default=None),
                 db: sqlite3.Connection = Depends(get_db)) -> int:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(401, "Missing Bearer token", headers={"WWW-Authenticate": "Bearer"})
    row = db.execute("SELECT user_id FROM tokens WHERE token = ?",
                     (authorization.removeprefix("Bearer "),)).fetchone()
    if not row:
        raise HTTPException(401, "Invalid token", headers={"WWW-Authenticate": "Bearer"})
    return row["user_id"]


# ---------- Rate limit: token bucket per user ----------
class TokenBucket:
    def __init__(self, capacity: int = 5, refill_per_sec: float = 0.2):
        self.capacity, self.rate = capacity, refill_per_sec
        self.buckets: dict[int, tuple[float, float]] = {}  # user -> (tokens, last_time)
        self.lock = threading.Lock()

    def take(self, user_id: int) -> float:
        """Use one token. Returns 0 if allowed, else seconds to wait."""
        with self.lock:
            now = time.monotonic()
            tokens, last = self.buckets.get(user_id, (self.capacity, now))
            tokens = min(self.capacity, tokens + (now - last) * self.rate)
            if tokens >= 1:
                self.buckets[user_id] = (tokens - 1, now)
                return 0
            self.buckets[user_id] = (tokens, now)
            return (1 - tokens) / self.rate


limiter = TokenBucket()


# ---------- Extract: Chapter 3's LLM step (resume_parser.extract) ----------
def extract_resume(text: str) -> Resume:
    try:
        resume, attempts, failed = extract(text)  # LLM + Pydantic + one retry
    except (ConnectionError, ollama.ResponseError) as e:
        raise HTTPException(503, f"LLM unavailable: {e}")
    if resume is None:  # still invalid after the retry -> human review
        raise HTTPException(422, {"message": "Could not extract a valid resume; needs human review",
                                  "errors": [f["errors"] for f in failed]})
    return resume


# ---------- Resumes ----------
def find_replay(db, user_id: int, key: str):
    """Stored result for (user, Idempotency-Key), or None."""
    return db.execute("SELECT r.id, r.data_json FROM idempotency_keys k "
                      "JOIN resumes r ON r.id = k.resume_id "
                      "WHERE k.user_id = ? AND k.key = ?", (user_id, key)).fetchone()


@app.post("/resumes", status_code=201, response_model=ResumeOut)
def create_resume(body: ResumeIn, response: Response,
                  idempotency_key: Optional[str] = Header(default=None),
                  user_id: int = Depends(current_user),
                  db: sqlite3.Connection = Depends(get_db)):
    if idempotency_key and (row := find_replay(db, user_id, idempotency_key)):
        response.headers["Idempotent-Replayed"] = "true"  # retry: replay
        return {"id": row["id"], "resume": json.loads(row["data_json"])}

    wait = limiter.take(user_id)  # per-user bucket
    if wait:
        raise HTTPException(429, "Too many requests",
                            headers={"Retry-After": str(max(1, round(wait)))})

    resume = extract_resume(body.text)  # slow AI step

    try:
        with db:  # ONE transaction: both or neither
            rid = db.execute("INSERT INTO resumes (owner_id, data_json) VALUES (?, ?)",
                             (user_id, resume.model_dump_json())).lastrowid
            if idempotency_key:
                db.execute("INSERT INTO idempotency_keys VALUES (?, ?, ?)",
                           (user_id, idempotency_key, rid))
    except sqlite3.IntegrityError:  # a concurrent retry won the race
        row = find_replay(db, user_id, idempotency_key)
        response.headers["Idempotent-Replayed"] = "true"
        return {"id": row["id"], "resume": json.loads(row["data_json"])}
    return {"id": rid, "resume": resume}


@app.get("/resumes", response_model=list[ResumeOut])
def list_resumes(user_id: int = Depends(current_user),
                 db: sqlite3.Connection = Depends(get_db)):
    rows = db.execute("SELECT id, data_json FROM resumes WHERE owner_id = ? ORDER BY id",
                      (user_id,)).fetchall()
    return [{"id": r["id"], "resume": json.loads(r["data_json"])} for r in rows]


@app.get("/resumes/{resume_id}", response_model=ResumeOut)
def get_resume(resume_id: int, user_id: int = Depends(current_user),
               db: sqlite3.Connection = Depends(get_db)):
    row = db.execute("SELECT * FROM resumes WHERE id = ?", (resume_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Resume not found")
    if row["owner_id"] != user_id:  # AuthZ: are you allowed?
        raise HTTPException(403, "Not your resume")
    return {"id": row["id"], "resume": json.loads(row["data_json"])}
