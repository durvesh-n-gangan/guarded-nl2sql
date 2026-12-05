"""The small local web page (phase 7 slice 7.3): the same pipeline as the command-line tool.

    nl2sql-web --db shop.sqlite          # serves http://127.0.0.1:8765 on this machine only

Any web page in the browser can send requests to localhost, so every API request must carry
the random token created at start and written into the served page, and a Host header of
127.0.0.1 or localhost (against DNS rebinding); no cross-origin headers are sent. A write is
applied only through ``/api/confirm`` with its id (and the typed table name for a destructive
change); the sentence shown is built by code. Every response forbids framing (against
clickjacking of the Apply button), caching and referrers, and the page runs only its own
nonce-marked script. The API handlers are async, so they run on the server's main thread,
where the model was loaded (MLX generates only on that thread; a worker thread failed with
"no Stream in current thread"), one request at a time; a lock also guards the pipeline.

Threat model: one user on this machine. Any local process that can connect to the port can
read the page and its token; on a shared machine, do not run the web page.
"""

from __future__ import annotations

import argparse
import html
import secrets
import threading
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from nl2sql.executor.mysql_apply import MySQLUndoRefused
from nl2sql.executor.mysql_exec import MySQLRefused
from nl2sql.executor.sqlite_apply import UndoRefused
from nl2sql.executor.sqlite_write import WriteRefused
from nl2sql.pipeline import Answer, AuditNotWritten, ConfirmationNeeded, Pipeline

HOSTS = frozenset({"127.0.0.1", "localhost"})
PORT = 8765


class Ask(BaseModel):
    question: str = Field(max_length=2000)


class Confirm(BaseModel):
    write_id: str
    typed: str | None = None


class Decline(BaseModel):
    write_id: str


class Key(BaseModel):
    key: str
    confirmed: bool


def _json(answer: Answer) -> dict[str, Any]:
    return {"kind": answer.kind, "text": answer.text, "sql": answer.sql,
            "columns": list(answer.columns), "rows": [list(r) for r in answer.rows],
            "warnings": list(answer.warnings), "write_id": answer.write_id,
            "typed_confirmation": answer.typed_confirmation,
            "pending_keys": [k.as_text() for k in answer.pending_keys]}  # fmt: skip


PAGE = (Path(__file__).with_name("web_page.html")).read_text(encoding="utf-8")


def create_app(pipe: Pipeline) -> tuple[FastAPI, str]:
    """The app and its token (the token is also written into the served page)."""
    token = secrets.token_urlsafe(32)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    last_keys: dict[str, Any] = {}
    lock = threading.Lock()

    @app.middleware("http")
    async def headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        nonce = getattr(request.state, "nonce", "")
        response.headers["Content-Security-Policy"] = (
            f"default-src 'none'; script-src 'nonce-{nonce}'; style-src 'unsafe-inline'; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
        )
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def host_ok(request: Request) -> bool:
        host = (request.headers.get("host") or "").lower()
        name = host.split(":", 1)[0] if host.count(":") == 1 else host
        return name in HOSTS

    def guard(request: Request) -> None:
        sent = request.headers.get("x-nl2sql-token", "")
        if not host_ok(request) or not secrets.compare_digest(sent, token):
            raise HTTPException(status_code=403, detail="forbidden")

    @app.get("/", response_class=HTMLResponse)
    def page(request: Request) -> str:
        if not host_ok(request):
            raise HTTPException(status_code=403, detail="forbidden")
        nonce = secrets.token_urlsafe(16)
        request.state.nonce = nonce
        return PAGE.replace("__NL2SQL_TOKEN__", html.escape(token)).replace(
            "__NL2SQL_NONCE__", nonce
        )

    @app.post("/api/ask")
    async def ask(body: Ask, request: Request) -> dict[str, Any]:
        guard(request)
        with lock:
            answer = pipe.ask(body.question)
        last_keys.clear()
        last_keys.update({k.as_text(): k for k in answer.pending_keys})
        return _json(answer)

    @app.post("/api/confirm")
    async def confirm(body: Confirm, request: Request) -> dict[str, Any]:
        guard(request)
        try:
            with lock:
                pipe.confirm(body.write_id, typed=body.typed)
        except AuditNotWritten as exc:
            return {"done": True, "warning": str(exc)}
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="no such write waiting") from exc
        except ConfirmationNeeded as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except (WriteRefused, MySQLRefused) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"done": True}

    @app.post("/api/decline")
    async def decline(body: Decline, request: Request) -> dict[str, Any]:
        guard(request)
        try:
            with lock:
                pipe.decline(body.write_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail="no such write waiting") from exc
        return {"done": True}

    @app.post("/api/undo")
    async def undo(request: Request) -> dict[str, Any]:
        guard(request)
        try:
            with lock:
                pipe.undo()
        except AuditNotWritten as exc:
            return {"done": True, "warning": str(exc)}
        except IndexError as exc:
            raise HTTPException(status_code=409, detail="nothing to undo") from exc
        except (WriteRefused, MySQLRefused, UndoRefused, MySQLUndoRefused) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"done": True}

    @app.post("/api/key")
    async def key(body: Key, request: Request) -> dict[str, Any]:
        guard(request)
        candidate = last_keys.get(body.key)
        if candidate is None:
            raise HTTPException(status_code=404, detail="no such key offered")
        with lock:
            pipe.decide_key(candidate, confirmed=body.confirmed)
        return {"done": True}

    return app, token


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - starts a server
    import uvicorn

    from nl2sql.cli import _model, _state_dir
    from nl2sql.pipeline import MysqlBackend, SqliteBackend

    parser = argparse.ArgumentParser(prog="nl2sql-web")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--db")
    where.add_argument("--mysql")
    parser.add_argument("--state")
    parser.add_argument("--base")
    parser.add_argument("--adapter")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args(argv)
    if args.db:
        backend: SqliteBackend | MysqlBackend = SqliteBackend(Path(args.db))
    else:
        from nl2sql.mysql_setup import load_env

        backend = MysqlBackend(load_env(), args.mysql)
    pipe = Pipeline(backend, _model(args), _state_dir(args.state, backend.identity))
    app, _ = create_app(pipe)
    print(f"nl2sql: http://127.0.0.1:{args.port} (this machine only)")
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
