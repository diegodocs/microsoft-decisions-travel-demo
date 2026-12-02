import asyncio
import ipaddress
import json
import logging
import os
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

import accounts
from starlette.applications import Starlette
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from orchestration import run_workflow_details

logger = logging.getLogger(__name__)
FRONTEND = Path(__file__).parent / "frontend"
COOKIE = "rota_session"


@asynccontextmanager
async def lifespan(app):
    public_origin = os.environ.get("ROTA_PUBLIC_ORIGIN")
    if public_origin:
        parsed = urlsplit(public_origin)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
            raise RuntimeError("ROTA_PUBLIC_ORIGIN deve ser uma origem HTTPS válida.")
    await asyncio.to_thread(accounts.initialize)
    yield


def error(message, status):
    return JSONResponse({"error": message}, status_code=status)


async def body_json(request):
    if "application/json" not in request.headers.get("content-type", "").lower():
        return None
    data = await request.body()
    if len(data) > 2_000_000:
        return None
    try:
        value = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


def user_for(request):
    token = request.cookies.get(COOKIE)
    return accounts.session_user(token) if token else None


def client_address(request):
    if os.environ.get("ROTA_TRUST_CONTAINER_APPS_PROXY", "").lower() == "true":
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            pass
    return request.client.host if request.client else "unknown"


async def request_login(request):
    body = await body_json(request)
    email = accounts.normalize_email(body.get("email")) if body else None
    if not email:
        return error("Informe um e-mail válido.", 400)
    address = client_address(request)
    try:
        sent = await asyncio.to_thread(accounts.request_code, email, address)
    except Exception:
        logger.exception("Falha ao enviar código de acesso")
        return error("Não foi possível enviar o código. Verifique a configuração de e-mail.", 503)
    if not sent:
        return error("Aguarde antes de solicitar outro código.", 429)
    return JSONResponse({"message": "Código enviado. Verifique seu e-mail."})


async def verify_login(request):
    body = await body_json(request)
    email = accounts.normalize_email(body.get("email")) if body else None
    code = body.get("code") if body else None
    if not email or not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        return error("Informe um e-mail e um código de seis dígitos.", 400)
    token = await asyncio.to_thread(accounts.verify_code, email, code)
    if not token:
        return error("Código inválido ou expirado.", 401)
    response = JSONResponse({"email": email})
    response.set_cookie(
        COOKIE, token, max_age=accounts.TOKEN_LIFETIME, httponly=True,
        secure=os.environ.get("ROTA_COOKIE_SECURE", "").lower() == "true",
        samesite="strict", path="/",
    )
    return response


async def session(request):
    user = await asyncio.to_thread(user_for, request)
    if not user:
        return error("Entre para continuar.", 401)
    return JSONResponse({"email": user["email"]})


async def logout(request):
    user = await asyncio.to_thread(user_for, request)
    if user:
        await asyncio.to_thread(delete_session, user["session_id"])
    response = JSONResponse({"ok": True})
    response.delete_cookie(COOKIE, path="/", samesite="strict")
    return response


async def conversations(request):
    user = await asyncio.to_thread(user_for, request)
    if not user:
        return error("Entre para continuar.", 401)
    if request.method == "GET":
        return JSONResponse(await asyncio.to_thread(list_conversations, user["id"]))
    body = await body_json(request)
    if not valid_conversation(body):
        return error("Conversa inválida.", 400)
    if not await asyncio.to_thread(create_conversation, user["id"], body):
        return error("Conversa já existe.", 409)
    return JSONResponse(body, status_code=201)


def valid_conversation(body):
    if not isinstance(body, dict):
        return False
    try:
        valid_id = str(uuid.UUID(body.get("id", ""))) == body.get("id")
    except (ValueError, TypeError, AttributeError):
        return False
    return (
        valid_id and isinstance(body.get("title"), str) and len(body["title"]) <= 100
        and isinstance(body.get("messages"), list) and isinstance(body.get("cart"), list)
        and (body.get("decision") is None or isinstance(body["decision"], dict))
    )


async def conversation(request):
    user = await asyncio.to_thread(user_for, request)
    if not user:
        return error("Entre para continuar.", 401)
    chat_id = request.path_params["chat_id"]
    body = None
    if request.method == "PUT":
        body = await body_json(request)
        if not valid_conversation(body) or body["id"] != chat_id:
            return error("Conversa inválida.", 400)
    changed = await asyncio.to_thread(change_conversation, user["id"], chat_id, body)
    if not changed:
        return error("Conversa não encontrada.", 404)
    return JSONResponse({"ok": True})


def delete_session(session_id):
    with accounts.database() as db:
        db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def list_conversations(user_id):
    with accounts.database() as db:
        rows = db.execute(
            "SELECT content FROM conversations WHERE user_id = ? ORDER BY updated DESC",
            (user_id,),
        ).fetchall()
    return [json.loads(row["content"]) for row in rows]


def create_conversation(user_id, body):
    with accounts.database() as db:
        result = db.execute(
            "INSERT INTO conversations VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING",
            (body["id"], user_id, json.dumps(body, ensure_ascii=False), time.time_ns()),
        )
        return result.rowcount != 0


def change_conversation(user_id, chat_id, body):
    with accounts.database() as db:
        if body is None:
            result = db.execute("DELETE FROM conversations WHERE id = ? AND user_id = ?", (chat_id, user_id))
        else:
            result = db.execute(
                "UPDATE conversations SET content = ?, updated = ? WHERE id = ? AND user_id = ?",
                (json.dumps(body, ensure_ascii=False), time.time_ns(), chat_id, user_id),
            )
        return result.rowcount != 0


async def index(request: Request):
    return FileResponse(FRONTEND / "index.html")


async def chat(request: Request):
    if not await asyncio.to_thread(user_for, request):
        return error("Entre para continuar.", 401)
    body = await body_json(request)
    if not isinstance(body, dict) or not isinstance(body.get("message"), str) or not body["message"].strip():
        return JSONResponse({"error": "Informe uma mensagem."}, status_code=400)
    message = body["message"].strip()
    history = body.get("history", [])
    if len(message) > 4000 or not isinstance(history, list) or len(history) > 20:
        return JSONResponse({"error": "Mensagem ou histórico excede o limite."}, status_code=400)
    if any(
        not isinstance(item, dict)
        or item.get("role") not in ("user", "assistant")
        or not isinstance(item.get("text"), str)
        or len(item["text"]) > 4000
        for item in history
    ):
        return JSONResponse({"error": "Histórico inválido."}, status_code=400)
    context = "\n".join(f"{item['role']}: {item['text']}" for item in history)
    prompt = f"Histórico da conversa:\n{context}\n\nPedido atual: {message}" if context else message
    try:
        result = await asyncio.to_thread(run_workflow_details, prompt)
    except Exception:
        logger.exception("Falha ao processar o pedido de viagem")
        return JSONResponse({"error": "Não foi possível processar o pedido. Verifique a configuração do serviço."}, status_code=502)
    return JSONResponse(result)


app = Starlette(lifespan=lifespan, routes=[
    Route("/", index),
    Route("/api/auth/request", request_login, methods=["POST"]),
    Route("/api/auth/verify", verify_login, methods=["POST"]),
    Route("/api/auth/session", session, methods=["GET"]),
    Route("/api/auth/logout", logout, methods=["POST"]),
    Route("/api/conversations", conversations, methods=["GET", "POST"]),
    Route("/api/conversations/{chat_id}", conversation, methods=["PUT", "DELETE"]),
    Route("/api/chat", chat, methods=["POST"]),
    Mount("/static", app=StaticFiles(directory=FRONTEND), name="static"),
])


async def protect_requests(request, call_next):
    if request.method in ("POST", "PUT", "DELETE"):
        origin = request.headers.get("origin")
        if origin:
            parsed = urlsplit(origin)
            configured_origin = os.environ.get("ROTA_PUBLIC_ORIGIN")
            expected = urlsplit(configured_origin) if configured_origin else request.url
            expected_host = expected.netloc if configured_origin else request.headers.get("host", "")
            if parsed.scheme != expected.scheme or parsed.netloc.lower() != expected_host.lower():
                return error("Origem não autorizada.", 403)
        if request.headers.get("sec-fetch-site") == "cross-site":
            return error("Origem não autorizada.", 403)
    response = await call_next(request)
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


app.add_middleware(BaseHTTPMiddleware, dispatch=protect_requests)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="127.0.0.1", port=8080)
