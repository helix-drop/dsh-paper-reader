#!/usr/bin/env python3
"""Expose the local Codex ChatGPT session as a small OpenAI-compatible server.

The adapter never reads or stores ChatGPT OAuth tokens.  It starts
``codex app-server`` and lets Codex own login, token refresh, model discovery,
and subscription accounting.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import tomllib
import uuid
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterator


LOG = logging.getLogger("codex-subscription-adapter")
DEFAULT_MODEL = "gpt-5.6-luna"
MODEL_ALIASES = {
    "gpt-5.6-luna-max": ("gpt-5.6-luna", "max"),
    "5.6-luna-max": ("gpt-5.6-luna", "max"),
    "gpt-5.6-luna-high": ("gpt-5.6-luna", "high"),
    "5.6-luna-high": ("gpt-5.6-luna", "high"),
}
BASE_INSTRUCTIONS = """You are a text-completion backend for a translation application.
Follow the supplied developer instructions and conversation exactly.
Do not use tools, inspect files, browse, run commands, or modify anything.
Return only the requested assistant content. Do not add commentary, a preface,
an explanation, Markdown fences, or a sign-off unless the request requires it.
"""


def default_codex_bin() -> str:
    bundled = Path("/Applications/ChatGPT.app/Contents/Resources/codex")
    return str(bundled) if bundled.is_file() else "codex"


def minimal_thread_config() -> dict[str, Any]:
    """Disable optional tools that add prompt cost but are irrelevant to translation."""
    result: dict[str, Any] = {
        "web_search": "disabled",
        "tools": {"view_image": False, "web_search": False},
        "apps": {"_default": {"enabled": False}},
        "features": {"memories": False},
    }
    config_path = Path.home() / ".codex" / "config.toml"
    try:
        with config_path.open("rb") as handle:
            config = tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError):
        return result
    result["plugins"] = {
        name: {"enabled": False} for name in (config.get("plugins") or {})
    }
    result["mcp_servers"] = {
        name: {"enabled": False} for name in (config.get("mcp_servers") or {})
    }
    return result


class AdapterError(RuntimeError):
    pass


@dataclass
class CompletionSession:
    thread_id: str
    turn_id: str | None = None
    events: queue.Queue[dict[str, Any]] = field(default_factory=queue.Queue)
    usage: dict[str, int] = field(default_factory=dict)


class CodexAppServer:
    def __init__(self, codex_bin: str, state_dir: Path, timeout: float) -> None:
        self.timeout = timeout
        self._next_id = 1
        self._id_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pending: dict[int, queue.Queue[dict[str, Any]]] = {}
        self._pending_lock = threading.Lock()
        self._sessions: dict[str, CompletionSession] = {}
        self._sessions_lock = threading.Lock()
        self._closed = threading.Event()
        state_dir.mkdir(parents=True, exist_ok=True)
        self.proc = subprocess.Popen(
            [codex_bin, "app-server", "--listen", "stdio://"],
            cwd=state_dir,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._stderr = threading.Thread(target=self._read_stderr, daemon=True)
        self._reader.start()
        self._stderr.start()
        self.request(
            "initialize",
            {
                "clientInfo": {
                    "name": "linguagacha_codex_adapter",
                    "title": "LinguaGacha Codex Adapter",
                    "version": "0.1.0",
                },
                "capabilities": {
                    "optOutNotificationMethods": [
                        "item/reasoning/summaryTextDelta",
                        "item/reasoning/summaryPartAdded",
                        "item/reasoning/textDelta",
                    ]
                },
            },
        )
        self.notify("initialized", {})

    def _new_id(self) -> int:
        with self._id_lock:
            value = self._next_id
            self._next_id += 1
            return value

    def _send(self, message: dict[str, Any]) -> None:
        if self.proc.poll() is not None or self.proc.stdin is None:
            raise AdapterError("codex app-server is not running")
        encoded = json.dumps(message, ensure_ascii=False, separators=(",", ":"))
        with self._write_lock:
            self.proc.stdin.write(encoded + "\n")
            self.proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        request_id = self._new_id()
        response_queue: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=1)
        with self._pending_lock:
            self._pending[request_id] = response_queue
        try:
            self._send({"method": method, "id": request_id, "params": params})
            try:
                response = response_queue.get(timeout=self.timeout)
            except queue.Empty as exc:
                raise AdapterError(f"codex request timed out: {method}") from exc
        finally:
            with self._pending_lock:
                self._pending.pop(request_id, None)
        if "error" in response:
            error = response.get("error") or {}
            raise AdapterError(str(error.get("message") or error))
        return response.get("result") or {}

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"method": method, "params": params})

    def _read_stdout(self) -> None:
        assert self.proc.stdout is not None
        try:
            for line in self.proc.stdout:
                try:
                    message = json.loads(line)
                except json.JSONDecodeError:
                    LOG.warning("Ignoring non-JSON app-server output")
                    continue
                request_id = message.get("id")
                if request_id is not None and ("result" in message or "error" in message):
                    with self._pending_lock:
                        target = self._pending.get(request_id)
                    if target is not None:
                        target.put(message)
                    continue
                params = message.get("params") or {}
                thread_id = params.get("threadId")
                if thread_id is None and isinstance(params.get("turn"), dict):
                    thread_id = params["turn"].get("threadId")
                if thread_id:
                    with self._sessions_lock:
                        session = self._sessions.get(thread_id)
                    if session is not None:
                        session.events.put(message)
        finally:
            self._closed.set()
            failure = {"method": "adapter/error", "params": {"message": "codex app-server stopped"}}
            with self._sessions_lock:
                sessions = list(self._sessions.values())
            for session in sessions:
                session.events.put(failure)

    def _read_stderr(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            line = line.rstrip()
            if line:
                LOG.info("codex: %s", line)

    def list_models(self) -> list[dict[str, Any]]:
        result = self.request("model/list", {"limit": 100, "includeHidden": False})
        return list(result.get("data") or [])

    def start_completion(
        self,
        *,
        model: str,
        effort: str,
        developer_instructions: str,
        prompt: str,
    ) -> CompletionSession:
        thread_result = self.request(
            "thread/start",
            {
                "model": model,
                "cwd": str(Path(os.environ.get("TMPDIR", "/tmp")) / "linguagacha-codex-adapter"),
                "approvalPolicy": "never",
                "sandbox": "read-only",
                "ephemeral": True,
                "baseInstructions": BASE_INSTRUCTIONS,
                "developerInstructions": developer_instructions or None,
                "serviceName": "linguagacha_codex_adapter",
                "config": minimal_thread_config(),
            },
        )
        thread = thread_result.get("thread") or {}
        thread_id = thread.get("id")
        if not thread_id:
            raise AdapterError("codex did not return a thread id")
        session = CompletionSession(thread_id=thread_id)
        with self._sessions_lock:
            self._sessions[thread_id] = session
        try:
            turn_result = self.request(
                "turn/start",
                {
                    "threadId": thread_id,
                    "input": [{"type": "text", "text": prompt}],
                    "approvalPolicy": "never",
                    "sandboxPolicy": {"type": "readOnly", "networkAccess": False},
                    "model": model,
                    "effort": effort,
                    "summary": "none",
                },
            )
            turn = turn_result.get("turn") or {}
            session.turn_id = turn.get("id")
            return session
        except Exception:
            with self._sessions_lock:
                self._sessions.pop(thread_id, None)
            raise

    def finish_session(self, session: CompletionSession) -> None:
        with self._sessions_lock:
            self._sessions.pop(session.thread_id, None)

    def close(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if isinstance(part, dict) and part.get("type") in {"text", "input_text"}:
                parts.append(str(part.get("text") or ""))
        return "\n".join(parts)
    return str(content or "")


def convert_messages(messages: Any) -> tuple[str, str]:
    if not isinstance(messages, list) or not messages:
        raise AdapterError("messages must be a non-empty array")
    instructions: list[str] = []
    conversation: list[dict[str, str]] = []
    for raw in messages:
        if not isinstance(raw, dict):
            continue
        role = str(raw.get("role") or "user")
        text = message_text(raw.get("content"))
        if role in {"system", "developer"}:
            instructions.append(text)
        else:
            conversation.append({"role": role, "content": text})
    if not conversation:
        raise AdapterError("messages contain no user conversation")
    prompt = (
        "Complete the following conversation. Respond only with the next assistant message.\n"
        + json.dumps(conversation, ensure_ascii=False, separators=(",", ":"))
    )
    return "\n\n".join(instructions), prompt


def resolve_model_and_effort(payload: dict[str, Any]) -> tuple[str, str]:
    requested = str(payload.get("model") or DEFAULT_MODEL)
    model, alias_effort = MODEL_ALIASES.get(requested, (requested, None))
    reasoning = payload.get("reasoning")
    nested_effort = reasoning.get("effort") if isinstance(reasoning, dict) else None
    effort = str(payload.get("reasoning_effort") or nested_effort or alias_effort or "medium")
    return model, effort


def openai_usage(session: CompletionSession) -> dict[str, Any]:
    usage = session.usage
    return {
        "prompt_tokens": int(usage.get("inputTokens", 0)),
        "completion_tokens": int(usage.get("outputTokens", 0)),
        "total_tokens": int(usage.get("totalTokens", 0)),
        "prompt_tokens_details": {
            "cached_tokens": int(usage.get("cachedInputTokens", 0)),
        },
        "completion_tokens_details": {
            "reasoning_tokens": int(usage.get("reasoningOutputTokens", 0)),
        },
    }


def completion_events(
    session: CompletionSession,
    timeout: float,
    heartbeat_interval: float = 15.0,
) -> Iterator[tuple[str, Any]]:
    phases: dict[str, str | None] = {}
    emitted: dict[str, str] = {}
    completed_texts: list[tuple[str | None, str]] = []
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AdapterError("codex generation timed out")
        try:
            message = session.events.get(timeout=min(heartbeat_interval, remaining))
        except queue.Empty:
            yield "heartbeat", None
            continue
        deadline = time.monotonic() + timeout
        method = message.get("method")
        params = message.get("params") or {}
        if method == "adapter/error":
            raise AdapterError(str(params.get("message") or "codex app-server stopped"))
        if method == "thread/tokenUsage/updated":
            token_usage = params.get("tokenUsage") or {}
            session.usage = dict(token_usage.get("last") or token_usage.get("total") or {})
        elif method == "item/started":
            item = params.get("item") or {}
            if item.get("type") == "agentMessage":
                phases[str(item.get("id"))] = item.get("phase")
        elif method == "item/agentMessage/delta":
            item_id = str(params.get("itemId"))
            phase = phases.get(item_id)
            if phase in {None, "final_answer"}:
                delta = str(params.get("delta") or "")
                emitted[item_id] = emitted.get(item_id, "") + delta
                if delta:
                    yield "delta", delta
        elif method == "item/completed":
            item = params.get("item") or {}
            if item.get("type") == "agentMessage":
                completed_texts.append((item.get("phase"), str(item.get("text") or "")))
        elif method == "turn/completed":
            turn = params.get("turn") or {}
            status = turn.get("status")
            if status != "completed":
                error = turn.get("error") or {}
                raise AdapterError(str(error.get("message") or f"codex turn ended with {status}"))
            final_text = ""
            for phase, text in completed_texts:
                if phase in {None, "final_answer"}:
                    final_text = text
            already = "".join(emitted.values())
            if final_text and final_text != already:
                if final_text.startswith(already):
                    yield "delta", final_text[len(already) :]
                elif not already:
                    yield "delta", final_text
            yield "done", None
            return


class AdapterHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], backend: CodexAppServer, api_key: str, timeout: float):
        super().__init__(address, AdapterHandler)
        self.backend = backend
        self.api_key = api_key
        self.generation_timeout = timeout
        self.model_cache = backend.list_models()


class AdapterHandler(BaseHTTPRequestHandler):
    server: AdapterHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.info("%s - %s", self.client_address[0], fmt % args)

    def _json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _authorized(self) -> bool:
        if not self.server.api_key:
            return True
        return self.headers.get("Authorization") == f"Bearer {self.server.api_key}"

    def _require_auth(self) -> bool:
        if self._authorized():
            return True
        self._json(HTTPStatus.UNAUTHORIZED, {"error": {"message": "invalid local adapter key"}})
        return False

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok", "backend": "codex-app-server"})
            return
        if self.path.rstrip("/") == "/v1/models":
            if not self._require_auth():
                return
            data = [
                {"id": row.get("model") or row.get("id"), "object": "model", "owned_by": "chatgpt-codex"}
                for row in self.server.model_cache
            ]
            data.append({"id": "gpt-5.6-luna-max", "object": "model", "owned_by": "local-alias"})
            data.append({"id": "gpt-5.6-luna-high", "object": "model", "owned_by": "local-alias"})
            self._json(HTTPStatus.OK, {"object": "list", "data": data})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/v1/chat/completions":
            self._json(HTTPStatus.NOT_FOUND, {"error": {"message": "not found"}})
            return
        if not self._require_auth():
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise AdapterError("request body must be an object")
            self._complete(payload)
        except (AdapterError, ValueError, json.JSONDecodeError) as exc:
            if not self.wfile.closed:
                self._json(HTTPStatus.BAD_REQUEST, {"error": {"message": str(exc)}})
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:  # pragma: no cover - defensive HTTP boundary
            LOG.exception("completion failed")
            if not self.wfile.closed:
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": {"message": str(exc)}})

    def _complete(self, payload: dict[str, Any]) -> None:
        model, effort = resolve_model_and_effort(payload)
        available = {str(row.get("model") or row.get("id")) for row in self.server.model_cache}
        if model not in available:
            raise AdapterError(f"model is not available in this ChatGPT login: {model}")
        developer_instructions, prompt = convert_messages(payload.get("messages"))
        session = self.server.backend.start_completion(
            model=model,
            effort=effort,
            developer_instructions=developer_instructions,
            prompt=prompt,
        )
        completion_id = "chatcmpl-codex-" + uuid.uuid4().hex
        created = int(time.time())
        stream = bool(payload.get("stream"))
        chunks: list[str] = []
        try:
            if stream:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self._sse_chunk(completion_id, created, model, {"role": "assistant"}, None)
            for kind, value in completion_events(session, self.server.generation_timeout):
                if kind == "delta":
                    chunks.append(value)
                    if stream:
                        self._sse_chunk(completion_id, created, model, {"content": value}, None)
                elif kind == "heartbeat" and stream:
                    self.wfile.write(b": keep-alive\n\n")
                    self.wfile.flush()
            if stream:
                self._sse_chunk(completion_id, created, model, {}, "stop", openai_usage(session))
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                self.close_connection = True
            else:
                self._json(
                    HTTPStatus.OK,
                    {
                        "id": completion_id,
                        "object": "chat.completion",
                        "created": created,
                        "model": model,
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "".join(chunks)},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": openai_usage(session),
                    },
                )
        finally:
            self.server.backend.finish_session(session)

    def _sse_chunk(
        self,
        completion_id: str,
        created: int,
        model: str,
        delta: dict[str, str],
        finish_reason: str | None,
        usage: dict[str, Any] | None = None,
    ) -> None:
        chunk: dict[str, Any] = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
        }
        if usage is not None:
            chunk["usage"] = usage
        data = json.dumps(chunk, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.wfile.write(b"data: " + data + b"\n\n")
        self.wfile.flush()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--api-key", default=os.environ.get("CODEX_ADAPTER_API_KEY", "codex-local"))
    parser.add_argument("--codex-bin", default=os.environ.get("CODEX_BIN", default_codex_bin()))
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path(os.environ.get("TMPDIR", "/tmp")) / "linguagacha-codex-adapter",
    )
    parser.add_argument("--rpc-timeout", type=float, default=30.0)
    parser.add_argument("--generation-timeout", type=float, default=900.0)
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level.upper()), format="%(asctime)s %(levelname)s %(message)s")
    if args.host not in {"127.0.0.1", "localhost", "::1"}:
        LOG.warning("The adapter is listening beyond loopback; use a strong --api-key")
    backend = CodexAppServer(args.codex_bin, args.state_dir, args.rpc_timeout)
    server = AdapterHTTPServer((args.host, args.port), backend, args.api_key, args.generation_timeout)

    def stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    LOG.info("listening on http://%s:%s/v1", args.host, args.port)
    LOG.info("available Codex models: %s", ", ".join(str(m.get("model") or m.get("id")) for m in server.model_cache))
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        backend.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
