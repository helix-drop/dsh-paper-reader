#!/usr/bin/env python3
"""Expose OpenCode's ChatGPT OAuth login as an OpenAI-compatible endpoint."""

from __future__ import annotations

import argparse
import json
import re
import logging
import os
import queue
import signal
import subprocess
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any


LOG = logging.getLogger("opencode-subscription-adapter")
ALIASES = {
    "gpt-6-luna-fast": ("openai/gpt-6-luna-fast", "none"),
    "gpt-6-luna-high": ("openai/gpt-6-luna", "high"),
    "gpt-6-luna-xhigh": ("openai/gpt-6-luna", "xhigh"),
    "gpt-6-luna-max": ("openai/gpt-6-luna", "max"),
    "gpt-6-luna": ("openai/gpt-6-luna", "high"),
    "gpt-5.6-luna-high": ("openai/gpt-5.6-luna", "high"),
    "gpt-5.6-luna-xhigh": ("openai/gpt-5.6-luna", "xhigh"),
    "gpt-5.6-luna-max": ("openai/gpt-5.6-luna", "max"),
    "gpt-5.6-luna": ("openai/gpt-5.6-luna", "high"),
}
AGENT_NAME = "translator"
PROJECT_CONFIG = {
    "$schema": "https://opencode.ai/config.json",
    "instructions": [],
    "agent": {
        AGENT_NAME: {
            "description": "Plain-text completion backend without tools",
            "mode": "primary",
            "model": "openai/gpt-5.6-luna",
            "prompt": (
                "Act only as a text-completion backend. Follow the user-supplied "
                "instructions exactly. Return only the requested assistant content."
            ),
            "permission": {"*": "deny"},
        }
    },
}


class AdapterError(RuntimeError):
    pass


def message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in {"text", "input_text"}
        )
    return str(content or "")


def convert_messages(messages: Any) -> str:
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
    sections = [text for text in instructions if text]
    for message in conversation:
        label = "Previous assistant content" if message["role"] == "assistant" else "User content"
        sections.append(f"{label}:\n{message['content']}")
    # LinguaGacha supplies context labels and control-character samples before
    # its jsonline data. Keep those labels out of the translation target.
    user_text = next((m["content"] for m in reversed(conversation) if m["role"] == "user"), "")
    inputs = re.findall(r"```jsonline\s*\n([\s\S]*?)\n```", user_text)
    if inputs:
        rows = []
        try:
            rows = [json.loads(line) for line in inputs[-1].splitlines() if line.strip()]
        except (ValueError, TypeError):
            rows = []
        if rows and all(isinstance(row, dict) and isinstance(row.get("id"), int) and isinstance(row.get("text"), str) for row in rows):
            sections.append(
                "The authoritative translation targets are the following JSON objects. "
                "Translate only each text field according to the system instructions, "
                "retain every id and Markdown structure, including heading prefixes and footnote markers. "
                "Do not translate prompt labels, control-character examples, or reference context. "
                "Return exactly one JSON object per input object, with id and translated text, without commentary.\n"
                + "\n".join(json.dumps(row, ensure_ascii=False) for row in rows)
            )
    sections.append("Return only the requested assistant content.")
    return "\n\n".join(sections)


def resolve_model(payload: dict[str, Any]) -> tuple[str, str, str]:
    requested = str(payload.get("model") or "gpt-5.6-luna-high")
    model, alias_effort = ALIASES.get(requested, (requested, "high"))
    reasoning = payload.get("reasoning")
    nested = reasoning.get("effort") if isinstance(reasoning, dict) else None
    effort = str(payload.get("reasoning_effort") or nested or alias_effort)
    return requested, model, effort


def usage_from_tokens(tokens: dict[str, Any]) -> dict[str, Any]:
    input_tokens = int(tokens.get("input", 0))
    visible_output = int(tokens.get("output", 0))
    reasoning = int(tokens.get("reasoning", 0))
    completion = visible_output + reasoning
    total = int(tokens.get("total", input_tokens + completion))
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    return {
        "prompt_tokens": input_tokens,
        "completion_tokens": completion,
        "total_tokens": total,
        "prompt_tokens_details": {"cached_tokens": int(cache.get("read", 0))},
        "completion_tokens_details": {"reasoning_tokens": reasoning},
    }


class OpenCodeBackend:
    def __init__(self, binary: str, state_dir: Path, timeout: float) -> None:
        self.binary = binary
        self.state_dir = state_dir
        self.timeout = timeout
        state_dir.mkdir(parents=True, exist_ok=True)
        (state_dir / "opencode.json").write_text(
            json.dumps(PROJECT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def complete(
        self,
        *,
        prompt: str,
        model: str,
        effort: str,
        on_heartbeat: callable,
    ) -> tuple[str, dict[str, Any]]:
        shell_command = (
            'exec "$1" run "$2" --pure --format json '
            '--model "$3" --variant "$4" --agent "$5"'
        )
        command = [
            "/bin/zsh",
            "-lc",
            shell_command,
            "opencode-adapter",
            self.binary,
            prompt,
            model,
            effort,
            AGENT_NAME,
        ]
        env = dict(os.environ)
        env["OPENCODE_DISABLE_CLAUDE_CODE"] = "1"
        process = subprocess.Popen(
            command,
            cwd=self.state_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            start_new_session=True,
        )
        events: queue.Queue[tuple[str, str | None]] = queue.Queue()
        stderr_lines: list[str] = []

        def read_stdout() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                events.put(("stdout", line))
            events.put(("eof", None))

        def read_stderr() -> None:
            assert process.stderr is not None
            for line in process.stderr:
                if line.strip():
                    stderr_lines.append(line.rstrip())
                    LOG.info("opencode: %s", line.rstrip())

        stdout_thread = threading.Thread(target=read_stdout, daemon=True)
        stderr_thread = threading.Thread(target=read_stderr, daemon=True)
        stdout_thread.start()
        stderr_thread.start()
        deadline = time.monotonic() + self.timeout
        text = ""
        usage: dict[str, Any] = {}
        try:
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise AdapterError("opencode generation timed out")
                try:
                    kind, line = events.get(timeout=min(15.0, remaining))
                except queue.Empty:
                    on_heartbeat()
                    continue
                if kind == "eof":
                    break
                try:
                    event = json.loads(line or "")
                except json.JSONDecodeError:
                    continue
                if event.get("type") == "error":
                    raise AdapterError("OpenCode model request failed; check subscription login and model availability")
                part = event.get("part") if isinstance(event.get("part"), dict) else {}
                if event.get("type") == "text":
                    text = str(part.get("text") or text)
                elif event.get("type") == "step_finish":
                    usage = usage_from_tokens(part.get("tokens") or {})
            return_code = process.wait(timeout=5)
            stderr_thread.join(timeout=1)
            if return_code != 0:
                raise AdapterError(f"opencode exited with status {return_code}; no valid completion")
            if not text:
                raise AdapterError("opencode returned no assistant text")
            return text, usage
        finally:
            if process.poll() is None:
                try:
                    os.killpg(process.pid, signal.SIGTERM)
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
                except ProcessLookupError:
                    pass


class AdapterHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address: tuple[str, int], backend: OpenCodeBackend, api_key: str):
        super().__init__(address, AdapterHandler)
        self.backend = backend
        self.api_key = api_key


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
        return not self.server.api_key or self.headers.get("Authorization") == f"Bearer {self.server.api_key}"

    def _heartbeat(self) -> None:
        self.wfile.write(b": keep-alive\n\n")
        self.wfile.flush()

    def do_GET(self) -> None:
        if self.path == "/health":
            self._json(HTTPStatus.OK, {"status": "ok", "backend": "opencode-chatgpt-oauth"})
            return
        if self.path.rstrip("/") == "/v1/models":
            if not self._authorized():
                self._json(HTTPStatus.UNAUTHORIZED, {"error": {"message": "invalid local adapter key"}})
                return
            data = [
                {"id": alias, "object": "model", "owned_by": "opencode-chatgpt"}
                for alias in ALIASES
            ]
            self._json(HTTPStatus.OK, {"object": "list", "data": data})
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": {"message": "not found"}})

    def do_POST(self) -> None:
        if self.path.rstrip("/") != "/v1/chat/completions":
            self._json(HTTPStatus.NOT_FOUND, {"error": {"message": "not found"}})
            return
        if not self._authorized():
            self._json(HTTPStatus.UNAUTHORIZED, {"error": {"message": "invalid local adapter key"}})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length))
            requested, model, effort = resolve_model(payload)
            stream = bool(payload.get("stream"))
            completion_id = "chatcmpl-opencode-" + uuid.uuid4().hex
            created = int(time.time())
            if stream:
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                self._chunk(completion_id, created, requested, {"role": "assistant"}, None)
            text, usage = self.server.backend.complete(
                prompt=convert_messages(payload.get("messages")),
                model=model,
                effort=effort,
                on_heartbeat=self._heartbeat if stream else (lambda: None),
            )
            if stream:
                self._chunk(completion_id, created, requested, {"content": text}, None)
                self._chunk(completion_id, created, requested, {}, "stop", usage)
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
                        "model": requested,
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}],
                        "usage": usage,
                    },
                )
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception as exc:
            LOG.exception("completion failed")
            if not self.wfile.closed:
                self._json(HTTPStatus.BAD_REQUEST, {"error": {"message": str(exc)}})

    def _chunk(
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
        self.wfile.write(b"data: " + json.dumps(chunk, ensure_ascii=False, separators=(",", ":")).encode() + b"\n\n")
        self.wfile.flush()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8768)
    parser.add_argument("--api-key", default=os.environ.get("OPENCODE_ADAPTER_API_KEY", "opencode-local"))
    parser.add_argument("--opencode-bin", default=os.environ.get("OPENCODE_BIN", "opencode"))
    parser.add_argument("--state-dir", type=Path, default=Path(os.environ.get("TMPDIR", "/tmp")) / "linguagacha-opencode-adapter")
    parser.add_argument("--generation-timeout", type=float, default=900.0)
    parser.add_argument("--log-level", default="INFO")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    logging.basicConfig(level=getattr(logging, args.log_level.upper()), format="%(asctime)s %(levelname)s %(message)s")
    backend = OpenCodeBackend(args.opencode_bin, args.state_dir, args.generation_timeout)
    server = AdapterHTTPServer((args.host, args.port), backend, args.api_key)

    def stop(_signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    LOG.info("listening on http://%s:%s/v1", args.host, args.port)
    server.serve_forever(poll_interval=0.2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
