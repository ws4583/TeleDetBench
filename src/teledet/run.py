"""Select benchmark requests and durably append terminal responses."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from importlib.metadata import PackageNotFoundError, version
import json
import os
from urllib.parse import urlsplit

from . import client
from .data import json_line, matches_data, read_jsonl, select_suites, suite_dir, validate

IDENTITY_FIELDS = ("model", "base_url_host", "api", "paper_config", "options",
                   "wall_time_seconds")
RETRY_ON_RESUME = {"http", "transport", "protocol", "timeout", "unexpected_hidden_channel"}


def utc():
    return datetime.now(timezone.utc).isoformat()


def package_version():
    try:
        return version("teledetbench")
    except PackageNotFoundError:
        import re
        from .data import asset_root
        match = re.search(r'^version = "([^"]+)"$', (asset_root() / "pyproject.toml").read_text(), re.M)
        return match[1]


def write_metadata(path, metadata):
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(json_line(metadata))
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def attempt_outcomes(stream):
    """Keep a complete final record after interruption, or remove a torn tail."""
    stream.seek(0)
    outcomes = {}
    while True:
        offset = stream.tell()
        line = stream.readline()
        if not line:
            break
        try:
            response = json.loads(line)
            request_id = response["request_id"]
        except (ValueError, KeyError, TypeError):
            if line.endswith(b"\n"):
                raise ValueError("Invalid response log entry") from None
            stream.truncate(offset)
            break
        outcomes[request_id] = (response.get("error") or {}).get("kind", "ok")
        if not line.endswith(b"\n"):
            stream.write(b"\n")
    return outcomes


def lock_log(log):
    if os.name == "nt":
        import msvcrt

        log.seek(0)
        msvcrt.locking(log.fileno(), msvcrt.LK_NBLCK, 1)
        log.seek(0, os.SEEK_END)
    else:
        import fcntl

        fcntl.flock(log, fcntl.LOCK_EX | fcntl.LOCK_NB)


def run(args):
    suites = select_suites(args.suite)
    sums = {suite: validate(suite, requests_only=True) for suite in suites}
    supplied = json.loads(args.options.read_text(encoding="utf-8")) if args.options else None
    options, wall = client.options_for(args.api, args.model, args.paper_config, supplied)
    url, host = client.endpoint(args.base_url, args.api)
    key = client.api_key()
    requests = []
    for suite in suites:
        eligible = [r for r in read_jsonl(suite_dir(suite) / "requests.jsonl") if r["arm"] in args.arms]
        requests.extend(eligible[:args.limit])
    endpoint_path = client.redact(urlsplit(url).path, key)
    config = {"model": client.redact(args.model, key), "base_url_host": client.redact(host, key),
              "api": args.api, "paper_config": args.paper_config, "options": client.redact(options, key),
              "wall_time_seconds": wall, "version": package_version(), "data_sha256sums": sums}
    output = args.out
    output.mkdir(parents=True, exist_ok=True)
    meta_path = output / "run.json"
    with (output / "responses.jsonl").open("a+b") as log:
        try:
            lock_log(log)
        except OSError:
            raise ValueError("This output already has an active writer") from None
        if meta_path.exists():
            previous = json.loads(meta_path.read_text(encoding="utf-8"))
            if any(previous.get(k) != config[k] for k in IDENTITY_FIELDS):
                raise ValueError("Run identity changed. Choose a different output directory")
            previous_sums = previous["data_sha256sums"]
            if any(not matches_data(suite, sums[suite], previous_sums[suite]) for suite in previous_sums.keys() & sums.keys()):
                raise ValueError("Run data changed. Choose a different output directory")
            config["data_sha256sums"] = previous_sums | sums
            started = previous["started_utc"]
            paths = previous.get("api_paths", [None])
        else:
            if log.tell():
                raise ValueError("Existing responses have no run metadata")
            started = utc()
            paths = []
        outcomes = attempt_outcomes(log)
        finished = {rid for rid, outcome in outcomes.items() if args.no_retry_errors or outcome not in RETRY_ON_RESUME}
        selected = [r for r in requests if r["request_id"] not in finished]
        if selected and endpoint_path not in paths:
            paths.append(endpoint_path)
        metadata = config | {"started_utc": started, "api_paths": paths}
        write_metadata(meta_path, metadata)

        def send(request):
            response = client.completion(url, args.api, args.model, request["messages"], options, wall, key)
            if (args.api == "ollama" and args.paper_config and options.get("think") in (False, None)
                    and response["finish_reason"] == "stop" and response["reasoning"] and not response["error"]):
                response["error"] = {"kind": "unexpected_hidden_channel"}
            return response | {"request_id": request["request_id"], "suite": request["suite"],
                               "model": config["model"]}

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            futures = [pool.submit(send, request) for request in selected]
            try:
                for future in as_completed(futures):
                    response = future.result()
                    log.write(json_line(response).encode("utf-8"))
                    log.flush()
                    os.fsync(log.fileno())
                    outcomes[response["request_id"]] = (response["error"] or {}).get("kind", "ok")
            except BaseException:
                for future in futures:
                    future.cancel()
                raise
        write_metadata(meta_path, metadata | {"ended_utc": utc()})
    return len(selected), len(requests) - len(selected), Counter(outcomes[r["request_id"]] for r in requests)
