# ==============================================================================
# 1. IMPORTY I ZALEŻNOŚCI
# ==============================================================================
import io
import os
import re
import secrets
import string
from contextlib import asynccontextmanager
from typing import Optional

import psycopg2
from psycopg2.extras import RealDictCursor
import qrcode
import redis
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import RedirectResponse, StreamingResponse
from pydantic import BaseModel, HttpUrl


# ==============================================================================
# 2. KONFIGURACJA ŚRODOWISKOWA I STAŁE
# ==============================================================================
DB_HOST = os.getenv("DB_HOST", "postgres")
DB_PORT = os.getenv("DB_PORT", "5432")
DB_NAME = os.getenv("DB_NAME", "shortener_db")
DB_USER = os.getenv("DB_USER", "shortener")
DB_PASS = os.getenv("DB_PASS", "shortener_pass")

REDIS_HOST = os.getenv("REDIS_HOST", "redis")
REDIS_PORT = int(os.getenv("REDIS_PORT", "6379"))

RESERVED_ALIASES = {"api", "health", "nginx_status", "style.css", "docs", "openapi.json"}
ALIAS_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{3,30}$")


# ==============================================================================
# 3. POŁĄCZENIA Z BAZĄ DANYCH (POSTGRESQL) I CACHE (REDIS)
# ==============================================================================
redis_client = redis.Redis(host=REDIS_HOST, port=REDIS_PORT, decode_responses=True)


def get_db_connection():
    return psycopg2.connect(
        host=DB_HOST,
        port=DB_PORT,
        dbname=DB_NAME,
        user=DB_USER,
        password=DB_PASS,
        cursor_factory=RealDictCursor,
    )


def init_db():
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS links (
                    id SERIAL PRIMARY KEY,
                    alias VARCHAR(30) UNIQUE NOT NULL,
                    original_url TEXT NOT NULL,
                    clicks INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                );
                """
            )
        conn.commit()
    finally:
        conn.close()


# ==============================================================================
# 4. INICJALIZACJA APLIKACJI FASTAPI
# ==============================================================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="URL Shortener API", lifespan=lifespan)


# ==============================================================================
# 5. MODELE DANYCH I FUNKCJE POMOCNICZE
# ==============================================================================
class ShortenRequest(BaseModel):
    original_url: HttpUrl
    custom_alias: Optional[str] = None


def generate_random_alias(length: int = 6) -> str:
    alphabet = string.ascii_letters + string.digits
    return "".join(secrets.choice(alphabet) for _ in range(length))


# ==============================================================================
# 6. ENDPOINT DIAGNOSTYCZNY (HEALTHCHECK)
# ==============================================================================
@app.get("/health")
def health_check():
    # Weryfikacja połączenia z PostgreSQL oraz Redis
    try:
        conn = get_db_connection()
        conn.close()
        redis_client.ping()
        return {"status": "ok", "database": "connected", "redis": "connected"}
    except Exception as e:
        raise HTTPException(status_code=503, detail=f"Dependency error: {str(e)}")


# ==============================================================================
# 7. ENDPOINTY ZARZĄDZANIA LINKAMI (API CRUD)
# ==============================================================================
@app.post("/api/shorten")
def create_short_link(payload: ShortenRequest):
    original_url_str = str(payload.original_url)
    conn = get_db_connection()

    try:
        with conn.cursor() as cur:
            if payload.custom_alias:
                alias = payload.custom_alias.strip()
                if alias.lower() in RESERVED_ALIASES:
                    raise HTTPException(status_code=400, detail="Ten alias jest zarezerwowany przez system.")
                if not ALIAS_PATTERN.match(alias):
                    raise HTTPException(
                        status_code=400,
                        detail="Alias musi mieć 3–30 znaków (litery, cyfry, '-' lub '_').",
                    )

                cur.execute("SELECT id FROM links WHERE alias = %s;", (alias,))
                if cur.fetchone():
                    raise HTTPException(status_code=409, detail="Podany alias jest już zajęty.")
            else:
                # Generowanie unikalnego losowego aliasu
                for _ in range(10):
                    candidate = generate_random_alias()
                    cur.execute("SELECT id FROM links WHERE alias = %s;", (candidate,))
                    if not cur.fetchone():
                        alias = candidate
                        break
                else:
                    raise HTTPException(status_code=500, detail="Nie udało się wygenerować unikalnego aliasu.")

            cur.execute(
                "INSERT INTO links (alias, original_url) VALUES (%s, %s) RETURNING alias, original_url, clicks;",
                (alias, original_url_str),
            )
            created = cur.fetchone()
        conn.commit()

        # Zapis do cache Redis (TTL 24h)
        redis_client.setex(f"link:{alias}", 86400, original_url_str)
        return created
    finally:
        conn.close()


@app.get("/api/links")
def list_links():
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT alias, original_url, clicks, created_at FROM links ORDER BY created_at DESC;")
            return cur.fetchall()
    finally:
        conn.close()


@app.delete("/api/links/{alias}")
def delete_link(alias: str):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM links WHERE alias = %s RETURNING id;", (alias,))
            deleted = cur.fetchone()
        conn.commit()
        if not deleted:
            raise HTTPException(status_code=404, detail="Link nie istnieje.")

        redis_client.delete(f"link:{alias}")
        return {"deleted": alias}
    finally:
        conn.close()


# ==============================================================================
# 8. GENERATOR KODÓW QR
# ==============================================================================
@app.get("/api/qr/{alias}")
def get_qr_code(alias: str, request: Request):
    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT alias FROM links WHERE alias = %s;", (alias,))
            if not cur.fetchone():
                raise HTTPException(status_code=404, detail="Link nie istnieje.")
    finally:
        conn.close()

    base_url = str(request.base_url).rstrip("/")
    short_url = f"{base_url}/{alias}"

    qr = qrcode.QRCode(version=1, box_size=8, border=2)
    qr.add_data(short_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)

    return StreamingResponse(buf, media_type="image/png")


# ==============================================================================
# 9. OBSŁUGA PRZEKIEROWAŃ (CACHE + FALLBACK DO BAZY)
# ==============================================================================
@app.get("/{alias}")
def redirect_to_original(alias: str):
    # 1. Sprawdzenie w Redis Cache
    cached_url = redis_client.get(f"link:{alias}")

    conn = get_db_connection()
    try:
        with conn.cursor() as cur:
            if cached_url:
                cur.execute("UPDATE links SET clicks = clicks + 1 WHERE alias = %s;", (alias,))
                conn.commit()
                return RedirectResponse(url=cached_url, status_code=302)

            # 2. Fallback do PostgreSQL przy braku w cache
            cur.execute(
                "UPDATE links SET clicks = clicks + 1 WHERE alias = %s RETURNING original_url;",
                (alias,),
            )
            row = cur.fetchone()
        conn.commit()

        if not row:
            raise HTTPException(status_code=404, detail="Skrócony link nie istnieje.")

        original_url = row["original_url"]
        redis_client.setex(f"link:{alias}", 86400, original_url)
        return RedirectResponse(url=original_url, status_code=302)
    finally:
        conn.close()