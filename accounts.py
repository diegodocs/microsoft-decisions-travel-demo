import hashlib
import hmac
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
import uuid
from contextlib import contextmanager
from email.message import EmailMessage
from pathlib import Path

import certifi
import jwt
import psycopg
from psycopg.rows import dict_row
from azure.communication.email import EmailClient
from azure.identity import DefaultAzureCredential

CODE_LIFETIME = 600
TOKEN_LIFETIME = 12 * 60 * 60
EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")


def signing_key():
    key = os.environ.get("JWT_SECRET", "")
    if len(key.encode()) < 32:
        raise RuntimeError("JWT_SECRET deve conter pelo menos 32 bytes.")
    return key


def database_path():
    return Path(os.environ.get("ROTA_DB_PATH", "rota.sqlite3"))


@contextmanager
def database():
    url = os.environ.get("ROTA_DATABASE_URL")
    if url:
        db = psycopg.connect(url, row_factory=dict_row, sslmode="verify-full",
                             sslrootcert=certifi.where(), connect_timeout=10)
        adapter = PostgresDatabase(db)
    else:
        db = sqlite3.connect(database_path(), timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        adapter = db
    try:
        yield adapter
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


class PostgresDatabase:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, query, parameters=()):
        return self.connection.execute(query.replace("?", "%s"), parameters)


def lock_transaction(db, *keys):
    if isinstance(db, PostgresDatabase):
        for key in keys:
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(?, 0))", (key,))
    else:
        db.execute("BEGIN IMMEDIATE")


def initialize():
    signing_key()
    with database() as db:
        lock_transaction(db, "schema:init")
        statements = """
            CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE
            );
            CREATE TABLE IF NOT EXISTS login_codes (
                email TEXT PRIMARY KEY, digest TEXT NOT NULL,
                expires BIGINT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                requested BIGINT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS login_requests (
                address TEXT NOT NULL, requested BIGINT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS login_requests_address ON login_requests(address, requested);
            CREATE TABLE IF NOT EXISTS sessions (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                expires BIGINT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS conversations (
                id TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id),
                content TEXT NOT NULL, updated BIGINT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS conversations_user ON conversations(user_id, updated);
        """
        for statement in statements.split(";"):
            if statement.strip():
                db.execute(statement)


def normalize_email(value):
    if not isinstance(value, str):
        return None
    email = value.strip().lower()
    return email if len(email) <= 254 and EMAIL_RE.fullmatch(email) else None


def code_digest(email, code):
    return hmac.new(signing_key().encode(), f"{email}:{code}".encode(), hashlib.sha256).hexdigest()


def request_code(email, address):
    now = int(time.time())
    code = f"{secrets.randbelow(1_000_000):06d}"
    digest = code_digest(email, code)
    with database() as db:
        lock_transaction(db, f"address:{address}", f"email:{email}")
        db.execute("DELETE FROM login_requests WHERE requested < ?", (now - 600,))
        previous = db.execute("SELECT requested FROM login_codes WHERE email = ?", (email,)).fetchone()
        count = db.execute("SELECT COUNT(*) AS total FROM login_requests WHERE address = ?", (address,)).fetchone()["total"]
        if (previous and previous["requested"] > now - 60) or count >= 10:
            return False
        db.execute("INSERT INTO login_requests VALUES (?, ?)", (address, now))
        db.execute(
            "INSERT INTO login_codes(email, digest, expires, requested) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(email) DO UPDATE SET digest=excluded.digest, expires=excluded.expires, "
            "requested=excluded.requested, attempts=0",
            (email, digest, now + CODE_LIFETIME, now),
        )
    try:
        send_code(email, code)
    except Exception:
        with database() as db:
            db.execute("DELETE FROM login_codes WHERE email = ? AND digest = ?", (email, digest))
        raise
    return True


def send_code(email, code):
    provider = os.environ.get("EMAIL_PROVIDER", "smtp")
    if provider == "azure":
        send_azure_code(email, code)
        return
    if provider != "smtp":
        raise RuntimeError("EMAIL_PROVIDER deve ser smtp ou azure.")
    host = os.environ.get("SMTP_HOST")
    sender = os.environ.get("SMTP_FROM")
    if not host or not sender:
        raise RuntimeError("Configure SMTP_HOST e SMTP_FROM para enviar códigos.")
    port = int(os.environ.get("SMTP_PORT", "587"))
    mode = os.environ.get("SMTP_SECURITY", "starttls")
    if mode not in ("starttls", "ssl", "none"):
        raise RuntimeError("SMTP_SECURITY deve ser starttls, ssl ou none.")
    username = os.environ.get("SMTP_USERNAME")
    password = os.environ.get("SMTP_PASSWORD")
    if bool(username) != bool(password):
        raise RuntimeError("Configure SMTP_USERNAME e SMTP_PASSWORD juntos.")
    if mode == "none" and host not in ("localhost", "127.0.0.1", "::1"):
        raise RuntimeError("SMTP sem TLS é permitido apenas no localhost.")
    message = EmailMessage()
    message["From"] = sender
    message["To"] = email
    message["Subject"] = "Seu código de acesso ao Rota"
    message.set_content(f"Seu código de acesso é {code}. Ele expira em 10 minutos.")
    connection = smtplib.SMTP_SSL if mode == "ssl" else smtplib.SMTP
    with connection(host, port, timeout=15) as smtp:
        if mode == "starttls":
            smtp.starttls(context=ssl.create_default_context())
        if username:
            smtp.login(username, password)
        smtp.send_message(message)


def send_azure_code(email, code):
    endpoint = os.environ.get("AZURE_COMMUNICATION_ENDPOINT")
    sender = os.environ.get("AZURE_COMMUNICATION_SENDER")
    if not endpoint or not sender:
        raise RuntimeError("Configure AZURE_COMMUNICATION_ENDPOINT e AZURE_COMMUNICATION_SENDER.")
    message = {
        "senderAddress": sender,
        "recipients": {"to": [{"address": email}]},
        "content": {
            "subject": "Seu código de acesso ao Rota",
            "plainText": f"Seu código de acesso é {code}. Ele expira em 10 minutos.",
        },
    }
    with DefaultAzureCredential() as credential, EmailClient(endpoint, credential, polling_interval=2) as client:
        result = client.begin_send(message).result(timeout=30)
    if not result or result.get("status") != "Succeeded":
        raise RuntimeError("O serviço de e-mail não confirmou o envio.")


def verify_code(email, code):
    now = int(time.time())
    with database() as db:
        lock_transaction(db, f"email:{email}")
        row = db.execute("SELECT * FROM login_codes WHERE email = ?", (email,)).fetchone()
        if not row or row["expires"] <= now or row["attempts"] >= 5:
            return None
        if not hmac.compare_digest(row["digest"], code_digest(email, code)):
            db.execute("UPDATE login_codes SET attempts = attempts + 1 WHERE email = ?", (email,))
            return None
        db.execute("DELETE FROM login_codes WHERE email = ?", (email,))
        user = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        user_id = user["id"] if user else str(uuid.uuid4())
        if not user:
            db.execute("INSERT INTO users VALUES (?, ?)", (user_id, email))
        session_id = str(uuid.uuid4())
        expires = now + TOKEN_LIFETIME
        db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
        db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (session_id, user_id, expires))
    return jwt.encode({"sub": user_id, "jti": session_id, "iat": now, "exp": expires}, signing_key(), algorithm="HS256")


def session_user(token):
    try:
        claims = jwt.decode(token, signing_key(), algorithms=["HS256"], options={"require": ["sub", "jti", "iat", "exp"]})
    except jwt.InvalidTokenError:
        return None
    with database() as db:
        return db.execute(
            "SELECT users.id, users.email, sessions.id AS session_id FROM sessions "
            "JOIN users ON users.id = sessions.user_id "
            "WHERE sessions.id = ? AND users.id = ? AND sessions.expires > ?",
            (claims["jti"], claims["sub"], int(time.time())),
        ).fetchone()
