"""OpenAI-compatible and native Ollama chat clients."""

import errno
from http.client import HTTPConnection, HTTPSConnection, HTTPException, IncompleteRead, InvalidURL
import json
import math
import os
import re
import socket
from threading import Timer
import time
from urllib.parse import urlsplit, urlunsplit

from .data import asset_root

HTTP_TIMEOUTS = {408, 504}
TIMEOUT_CODES = ("timeout", "request_timeout", "gateway_timeout")
ERROR_PREFIX_CHARS = 500
CONNECTION_ERRNOS = {errno.EHOSTUNREACH, errno.ENETUNREACH, errno.ENETDOWN}


class ProtocolError(ValueError):
    pass


def endpoint(base_url, api):
    parts = urlsplit(base_url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment):
        raise ValueError("Use an HTTP(S) base URL without credentials, a query or a fragment")
    path = parts.path.rstrip("/")
    if api == "ollama":
        path = path.removesuffix("/v1").removesuffix("/api") + "/api/chat"
    else:
        path = (path or "/v1") + "/chat/completions"
    return urlunsplit((parts.scheme, parts.netloc, path, "", "")), parts.hostname


def api_key():
    return os.environ.get("TELEDET_API_KEY") or os.environ.get("OPENAI_API_KEY") or ""


def redact(value, key):
    if not key:
        return value
    if isinstance(value, str):
        return value.replace(key, "[REDACTED]")
    if isinstance(value, dict):
        return {redact(k, key): redact(v, key) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, key) for v in value]
    return value


def options_for(api, model, paper_config=None, supplied=None):
    catalog = json.loads((asset_root() / "configs" / "paper_options.json").read_text(encoding="utf-8"))
    profiles = catalog["profiles"]
    if paper_config:
        if paper_config not in profiles:
            raise ValueError("Unknown paper configuration")
        profile = profiles[paper_config]
        options = profile[api].copy()
        wall = profile["wall_time_seconds"]
    else:
        models = json.loads((asset_root() / "configs" / "paper_models.json").read_text(encoding="utf-8"))
        match = next((m["id"] for m in models if model in (m["id"], m["ollama_tag"])), None)
        profile = profiles[match or catalog["default_profile"]]
        cap = profile["ollama"]["options"]["num_predict"]
        options = {"temperature": 0, "max_tokens": cap} if api == "openai" else {
            "options": {"temperature": 0, "num_predict": cap}, "stream": False}
        wall = profile["wall_time_seconds"]
    supplied = {} if supplied is None else supplied
    if not isinstance(supplied, dict):
        raise ValueError("Options must be a JSON object")
    if set(supplied) & {"messages", "model", "api_key", "authorization", "headers"}:
        raise ValueError("Set the model on the command line and provide credentials in the environment")
    wall = supplied.get("wall_time_seconds", wall)
    if type(wall) not in (int, float) or not math.isfinite(wall) or wall <= 0:
        raise ValueError("wall_time_seconds must be positive and finite")
    excluded = {"wall_time_seconds", "options"} if api == "ollama" else {"wall_time_seconds"}
    options.update({k: v for k, v in supplied.items() if k not in excluded})
    if api == "ollama" and "options" in supplied:
        if not isinstance(supplied["options"], dict):
            raise ValueError("Native generation options must be a JSON object")
        options["options"] = options["options"] | supplied["options"]
    if api == "openai" and "max_completion_tokens" in options and "max_tokens" not in supplied:
        options.pop("max_tokens", None)
    return options, wall


def chunks(response, api, stream, deadline):
    if not stream:
        parts = []
        while chunk := response.read1(65536):
            if time.monotonic() >= deadline:
                raise TimeoutError
            parts.append(chunk)
        yield json.loads(b"".join(parts))
        return
    event = []
    for raw in response:
        if time.monotonic() >= deadline:
            raise TimeoutError
        if api == "ollama":
            if raw.strip():
                yield json.loads(raw)
        elif raw.startswith(b"data:"):
            event.append(raw[5:].strip())
        elif not raw.strip() and event:
            data = b"\n".join(event)
            event.clear()
            if data == b"[DONE]":
                return
            yield json.loads(data)
    if event:
        data = b"\n".join(event)
        if data != b"[DONE]":
            yield json.loads(data)


def consume(result, doc, api):
    if not isinstance(doc, dict):
        raise ProtocolError
    if error := doc.get("error"):
        if isinstance(error, dict) and (error.get("code") in TIMEOUT_CODES or error.get("type") in TIMEOUT_CODES):
            raise TimeoutError
        raise ProtocolError
    if api == "ollama":
        message = doc.get("message") or {}
        if doc.get("done") is True:
            result["finish_reason"] = doc.get("done_reason")
            result["usage"] = {target: doc[source] for source, target in (
                ("prompt_eval_count", "prompt_tokens"), ("eval_count", "completion_tokens")) if source in doc}
    else:
        choices = doc.get("choices") or []
        if isinstance(doc.get("usage"), dict):
            result["usage"] = doc["usage"]
        if not choices:
            if "choices" not in doc:
                raise ProtocolError
            return
        choice = choices[0]
        message = choice.get("delta", choice.get("message")) or {}
        if choice.get("finish_reason") is not None:
            result["finish_reason"] = choice["finish_reason"]
    content = message.get("content")
    reasoning = message.get("reasoning_content") or message.get("thinking") or message.get("reasoning")
    for field, value in (("text", content), ("reasoning", reasoning)):
        if isinstance(value, str):
            result[field] += value
        elif value is not None:
            raise ProtocolError
    count = message.get("public_tokens", doc.get("public_tokens"))
    if type(count) is int and count >= 0:
        result["public_tokens"] = count


def error_prefix(response, key):
    spellings = set()
    if key:
        spellings = {key, json.dumps(key)[1:-1], json.dumps(key, ensure_ascii=False)[1:-1]}
    lookahead = max((len(value.encode()) for value in spellings), default=0)
    try:
        raw = response.read(4 * ERROR_PREFIX_CHARS + lookahead)
    except IncompleteRead as exc:
        raw = exc.partial
    except (OSError, HTTPException):
        return ""
    content = raw.decode("utf-8", errors="replace")
    end = ERROR_PREFIX_CHARS
    if spellings:
        # Mask credentials that begin inside the prefix and continue past its end.
        pattern = re.compile("|".join(map(re.escape, sorted(spellings, key=len, reverse=True))))
        for match in pattern.finditer(content):
            if match.start() >= ERROR_PREFIX_CHARS:
                break
            end = max(end, match.end())
        content = pattern.sub("[REDACTED]", content[:end])
    return content[:ERROR_PREFIX_CHARS]


def response_attempt(url, body, headers, api, stream, wall, result, key):
    parts = urlsplit(url)
    connection_class = HTTPSConnection if parts.scheme == "https" else HTTPConnection
    connection = connection_class(parts.netloc, timeout=wall)
    deadline = time.monotonic() + wall
    timer = None
    try:
        connection.connect()
        peer = connection.sock

        def interrupt():
            try:
                peer.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        peer.settimeout(remaining)
        timer = Timer(remaining, interrupt)
        timer.daemon = True
        timer.start()
        connection.request("POST", parts.path, body=body, headers=headers)
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                kind = "timeout" if response.status in HTTP_TIMEOUTS else "http"
                result["error"] = {"kind": kind, "status": response.status,
                                   "body_prefix": error_prefix(response, key)}
                return
            for doc in chunks(response, api, stream, deadline):
                consume(result, doc, api)
                if result["finish_reason"] in TIMEOUT_CODES:
                    raise TimeoutError
            if result["finish_reason"] is None:
                raise ProtocolError
    except (OSError, HTTPException, ValueError):
        if time.monotonic() >= deadline:
            raise TimeoutError from None
        raise
    finally:
        if timer is not None:
            timer.cancel()
        connection.close()


def completion(url, api, model, messages, options, wall, key, *, attempts=3):
    start = time.monotonic()
    body = json.dumps(options | {"model": model, "messages": messages}, allow_nan=False).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    for attempt in range(1, attempts + 1):
        result = {"text": "", "reasoning": "", "finish_reason": None, "usage": {},
                  "public_tokens": None, "error": None, "attempts": attempt}
        try:
            response_attempt(url, body, headers, api, options.get("stream", False), wall, result, key)
        except TimeoutError as exc:
            result["error"] = {"kind": "timeout", "type": type(exc).__name__}
        except (KeyError, IndexError, AttributeError, TypeError, ValueError, InvalidURL) as exc:
            result["error"] = {"kind": "protocol", "type": type(exc).__name__}
        except (OSError, HTTPException) as exc:
            connection_error = (isinstance(exc, (ConnectionError, socket.gaierror))
                                or getattr(exc, "errno", None) in CONNECTION_ERRNOS)
            kind = "transport" if isinstance(exc, OSError) else "protocol"
            result["error"] = {"kind": kind, "type": type(exc).__name__}
            if connection_error and attempt < attempts:
                time.sleep(0.25 * 2 ** (attempt - 1))
                continue
        break
    for field in ("text", "reasoning", "finish_reason", "usage"):
        result[field] = redact(result[field], key)
    return result | {"latency_seconds": time.monotonic() - start}
