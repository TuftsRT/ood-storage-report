#!/usr/bin/env python3
"""Tufts RCRM storage backend for the Open OnDemand "Storage Report" app.

Python 3.8+, standard library only.

  One-shot test (personal token):  python3 rcrm_storage.py preview
  Service (holds service token):   python3 rcrm_storage.py serve [--socket PATH]
  As an OOD user:                  python3 rcrm_storage.py fetch [--socket PATH]

Run `serve` as a dedicated unprivileged account in a protected runtime
directory (see deploy/). The Unix socket is 0660 and group-owned by a group
that every OOD user belongs to. A client sends nothing: the service identifies
it by the socket's peer credentials (SO_PEERCRED) and returns only that user's
report. Linux usernames must equal RCRM UTLNs. The service trusts the RCRM
`username` filter for allocation membership.

The token is read from $RCRM_TOKEN, from the file named by $RCRM_TOKEN_FILE,
or interactively. A token file must be owned by the caller and must not be
readable by group or others.
"""

import argparse
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
import getpass
import json
import os
import pwd
import re
import signal
import socket
import socketserver
import stat
import struct
import sys
import threading
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE = "https://rcrm.it.tufts.edu/api/v2/"
LIST_URL = BASE + "allocations/"
DEFAULT_SOCKET = "/run/ood-storage/storage.sock"

# Where each personal area lives on the cluster (shown in the UI only).
AREA_PATHS = {
    "home": "/cluster/home/{user}",
    "scratch": "/cluster/scratch/{user}",
}
AREA_FIELDS = ("limit_bytes", "used_bytes", "state", "measured_at", "limit_reported_at")

TB = 10 ** 12  # RCRM reports allocation quotas in decimal terabytes.
QUOTA_ATTR = "Storage Quota (TB)"
PATH_ATTRS = ("Storage Path", "Globus Path")

NAME_RE = re.compile(r"[A-Za-z0-9_-]+")


# --------------------------------------------------------------------------
# RCRM client
# --------------------------------------------------------------------------

class HTTPStatusError(RuntimeError):
    """An RCRM HTTP error; .code holds the status."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


class NoRedirect(HTTPRedirectHandler):
    """Keep the authorization token out of redirected requests."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_client(token, timeout=10):
    opener = build_opener(NoRedirect())

    def get(url):
        request = Request(url, headers={
            "Authorization": "Token " + token,
            "Accept": "application/json",
        })
        try:
            with opener.open(request, timeout=timeout) as response:
                return json.load(response)
        except HTTPError as exc:
            hint = {401: "check the RCRM token", 403: "check access permissions"}
            raise HTTPStatusError(exc.code, "HTTP {}: {}".format(
                exc.code, hint.get(exc.code, exc.reason))) from None
        except (URLError, OSError, ValueError) as exc:
            raise RuntimeError("Request or JSON error: {}".format(exc)) from None

    return get


def valid_token(token):
    return bool(token) and token.isascii() and token.isprintable() and " " not in token


def read_token_file(path):
    """Read a token file only if it is private to the calling user."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "r") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Token file is not a regular file")
        if info.st_uid != os.geteuid():
            raise RuntimeError("Token file is not owned by the current user")
        if info.st_mode & 0o077:
            raise RuntimeError("Token file must not be accessible to group or others "
                               "(chmod 600 {})".format(path))
        token = handle.read(4096).strip()
    if not valid_token(token):
        raise RuntimeError("Token file does not contain a valid token")
    return token


# --------------------------------------------------------------------------
# Report
# --------------------------------------------------------------------------

def allocations(get, username):
    filters = {"username": username, "resource_type": "storage", "status": "Active"}
    url = LIST_URL + "?" + urlencode(filters)
    seen = set()
    while url:
        if url in seen:
            raise RuntimeError("Repeated allocation page")
        seen.add(url)
        page = get(url)
        if isinstance(page, list):
            yield from page
            return
        if not isinstance(page, dict) or not isinstance(page.get("results"), list):
            raise RuntimeError("Expected an allocation list or a results array")
        yield from page["results"]
        link = page.get("next")
        if not link:
            return
        if not isinstance(link, str):
            raise RuntimeError("Invalid pagination link")
        url = urljoin(url, link)
        if urlsplit(url)._replace(query="", fragment="").geturl() != LIST_URL:
            raise RuntimeError("Unexpected allocation pagination URL")


def _text(value):
    return value if isinstance(value, str) else None


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def summarize_allocation(raw):
    """Reduce an RCRM allocation to an explicit allow-list of public fields."""
    if not isinstance(raw, dict):
        return None
    project = raw.get("project") if isinstance(raw.get("project"), dict) else {}
    resources = [r for r in raw.get("resources") or [] if isinstance(r, dict)]
    attrs = {}
    for attr in raw.get("allocation_attributes") or []:
        if isinstance(attr, dict) and not attr.get("is_private") and isinstance(attr.get("name"), str):
            attrs[attr["name"]] = attr

    entry = {
        "id": raw.get("id") if isinstance(raw.get("id"), int) else None,
        "project": _text(project.get("title")),
        "pi": _text(project.get("pi")),
        "resource": ", ".join(r["name"] for r in resources if isinstance(r.get("name"), str)) or None,
        "status": _text(raw.get("status")),
        "start_date": _text(raw.get("start_date")),
        "end_date": _text(raw.get("end_date")),
        "path": None,
        "path_kind": None,
        "quota_bytes": None,
        "used_bytes": None,
    }
    for name in PATH_ATTRS:
        value = _text((attrs.get(name) or {}).get("value"))
        if value:
            entry["path"] = value
            entry["path_kind"] = name
            break
    quota = attrs.get(QUOTA_ATTR) or {}
    limit_tb = _number(quota.get("value"))
    used_tb = _number(quota.get("usage"))
    if limit_tb is not None:
        entry["quota_bytes"] = int(round(limit_tb * TB))
    if used_tb is not None:
        entry["used_bytes"] = int(round(used_tb * TB))
    return entry


def summarize_area(raw, area, username):
    if not isinstance(raw, dict):
        raise RuntimeError("Unexpected {} response".format(area))
    entry = {key: raw[key] for key in AREA_FIELDS
             if key in raw and isinstance(raw[key], (str, int, float)) and not isinstance(raw[key], bool)}
    entry["path"] = AREA_PATHS[area].format(user=username)
    return entry


def report(get, username):
    if not NAME_RE.fullmatch(username or ""):
        raise ValueError("Invalid username")
    result = {"username": username, "areas": {}, "allocations": []}
    errors = {}
    for area in AREA_PATHS:
        try:
            raw = get(BASE + "users/{}/storage/{}/".format(username, area))
            result["areas"][area] = summarize_area(raw, area, username)
        except HTTPStatusError as exc:
            if exc.code != 404:  # 404: the user has no such area (e.g. no scratch)
                errors[area] = str(exc)
        except RuntimeError as exc:
            errors[area] = str(exc)
    try:
        for raw in allocations(get, username):
            entry = summarize_allocation(raw)
            if entry is not None:
                result["allocations"].append(entry)
    except (RuntimeError, ValueError) as exc:
        errors["allocations"] = str(exc)
    if errors:
        result["errors"] = errors
    result["updated_at"] = datetime.now(timezone.utc).isoformat()
    return result


# --------------------------------------------------------------------------
# Service (multi-user, holds the service token)
# --------------------------------------------------------------------------

def username_for(uid):
    name = pwd.getpwuid(uid).pw_name
    if not NAME_RE.fullmatch(name):
        raise ValueError("Linux username is not a valid UTLN")
    return name


def peer_username(conn):
    credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _, uid, _ = struct.unpack("3i", credentials)
    return username_for(uid)


class Reports:
    """Bounded per-user cache. Coalesces concurrent refreshes for the same user."""

    def __init__(self, get, ttl=600, error_ttl=15, size=512):
        self.get = get
        self.ttl = ttl
        self.error_ttl = error_ttl
        self.size = size
        self.cache = OrderedDict()
        self.guard = threading.Lock()
        self.locks = [threading.Lock() for _ in range(64)]

    def read(self, username, max_age=None):
        with self.locks[hash(username) % len(self.locks)]:
            with self.guard:
                hit = self.cache.get(username)
                if hit and time.monotonic() < hit[0]:
                    if max_age is None or time.monotonic() - hit[2] <= max_age:
                        self.cache.move_to_end(username)
                        return hit[1]
            data = report(self.get, username)
            now = time.monotonic()
            ttl = self.error_ttl if "errors" in data else self.ttl
            with self.guard:
                self.cache[username] = (now + ttl, data, now)
                self.cache.move_to_end(username)
                while len(self.cache) > self.size:
                    self.cache.popitem(last=False)
            return data


class StorageHandler(socketserver.BaseRequestHandler):
    def handle(self):
        # The client sends no arguments. Its OS identity selects the report.
        try:
            name = peer_username(self.request)
            data = self.server.reports.read(name)
        except (OSError, KeyError, ValueError, RuntimeError):
            data = {"errors": {"service": "Unable to retrieve storage report"}}
        try:
            self.request.settimeout(5)
            self.request.sendall(json.dumps(data).encode("utf-8"))
        except OSError:
            pass  # Client may have left before the upstream calls finished.


class StorageServer(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True
    request_queue_size = 32

    def __init__(self, path, reports):
        self.reports = reports
        self.slots = threading.BoundedSemaphore(12)
        super().__init__(path, StorageHandler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()


def serve(path, get):
    if not sys.platform.startswith("linux") or not hasattr(socket, "SO_PEERCRED"):
        raise RuntimeError("Service mode requires Linux SO_PEERCRED")
    if os.geteuid() == 0:
        raise RuntimeError("Run as a dedicated unprivileged service account")
    parent = Path(path).parent.stat()
    if parent.st_uid != os.geteuid() or parent.st_mode & 0o022:
        raise RuntimeError("Socket directory must be service-owned and writable only by its owner")
    # A terminated service may leave a stale socket. Never remove a live socket.
    if os.path.lexists(path):
        info = os.lstat(path)
        if not stat.S_ISSOCK(info.st_mode) or info.st_uid != os.geteuid():
            raise RuntimeError("Refusing to replace existing path")
        with socket.socket(socket.AF_UNIX) as probe:
            try:
                probe.connect(path)
            except ConnectionRefusedError:
                os.unlink(path)
            else:
                raise RuntimeError("Storage service already running")
    os.umask(0o117)
    # systemd stops services with SIGTERM: exit through the cleanup below.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with StorageServer(path, Reports(get)) as server:
        try:
            os.chmod(path, 0o660)
            server.serve_forever()
        finally:
            os.unlink(path)


def fetch(path, timeout=45):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(timeout)
        conn.connect(path)
        with conn.makefile("rb") as stream:
            raw = stream.read()
    if not raw:
        raise RuntimeError("Storage service busy or unavailable")
    return json.loads(raw)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cli_token(parser):
    token = os.environ.get("RCRM_TOKEN", "").strip()
    token_file = os.environ.get("RCRM_TOKEN_FILE", "").strip()
    if not token and token_file:
        token = read_token_file(token_file)
    if not token and sys.stdin.isatty():
        token = getpass.getpass("RCRM API token: ").strip()
    if not valid_token(token):
        parser.error("Enter a token, or set RCRM_TOKEN or RCRM_TOKEN_FILE")
    return token


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("preview", "serve", "fetch"))
    parser.add_argument("--socket", default=DEFAULT_SOCKET, help="Local Unix socket path")
    args = parser.parse_args()
    if args.mode == "fetch":
        data = fetch(args.socket)
    else:
        get = make_client(cli_token(parser))
        if args.mode == "serve":
            serve(args.socket, get)
            return 0
        data = report(get, username_for(os.geteuid()))
    print(json.dumps(data, indent=2))
    return 1 if data.get("errors") else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, KeyError, ValueError, RuntimeError) as exc:
        sys.exit("Storage: {}".format(exc))
