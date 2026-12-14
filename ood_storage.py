#!/usr/bin/env python3
"""Tufts RCRM storage backend for Linux Open OnDemand. Python 3.8+.

One-shot test: python3 ood_storage.py preview
Service:       python3 ood_storage.py serve
OOD user:      python3 ood_storage.py fetch

Run serve as a dedicated account in a protected runtime directory with the
OOD users' group. Only serve needs a service token. The Unix socket is 0660.
Use a personal token for preview. Linux usernames must equal RCRM UTLNs.
The service trusts the RCRM username filter for allocation membership.
Review returned fields and permissions before enabling multiuser access."""

import argparse
from collections import OrderedDict
from datetime import datetime, timezone
from pathlib import Path
import pwd
import socket
import socketserver
import stat
import struct
import threading
import time
import getpass
import json
import os
import re
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE = "https://rcrm.it.tufts.edu/api/v2/"
LIST_URL = BASE + "allocations/"


class NoRedirect(HTTPRedirectHandler):
    """Keep the authorization token out of redirected requests."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def make_client(token):
    opener = build_opener(NoRedirect())

    def get(url):
        request = Request(url, headers={
            "Authorization": "Token " + token,
            "Accept": "application/json",
        })
        try:
            with opener.open(request, timeout=8) as response:
                return json.load(response)
        except HTTPError as exc:
            hint = {401: "check your RCRM token", 403: "check access permissions"}
            raise RuntimeError("HTTP {}: {}".format(
                exc.code, hint.get(exc.code, exc.reason))) from None
        except (URLError, OSError, ValueError) as exc:
            raise RuntimeError("Request or JSON error: {}".format(exc)) from None

    return get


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


def usage_url(identifier):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", str(identifier)) or identifier is None:
        raise ValueError("Invalid or missing allocation ID")
    return LIST_URL + str(identifier) + "/usage/"


def report(get, username):
    result = {"username": username, "active_storage": []}
    errors = {}
    for area in ("home", "scratch"):
        try:
            result[area] = get(BASE + "users/{}/storage/{}/".format(username, area))
        except RuntimeError as exc:
            errors[area] = str(exc)

    try:
        for index, allocation in enumerate(allocations(get, username)):
            entry = {}
            if isinstance(allocation, dict):
                for key in ("id", "name", "status", "end_date"):
                    if key in allocation and isinstance(allocation[key], (str, int)):
                        entry[key] = allocation[key]
            result["active_storage"].append(entry)
            try:
                identifier = allocation.get("id") if isinstance(allocation, dict) else None
                entry["usage"] = get(usage_url(identifier))
            except (RuntimeError, ValueError) as exc:
                errors["active_storage[{}].usage".format(index)] = str(exc)
    except (RuntimeError, ValueError) as exc:
        errors["active_storage"] = str(exc)
    if errors:
        result["errors"] = errors
    result["updated_at"] = datetime.now(timezone.utc).isoformat()
    return result


DEFAULT_SOCKET = "/run/ood-storage/storage.sock"


def username_for(uid):
    name = pwd.getpwuid(uid).pw_name
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("Linux username is not a valid UTLN")
    return name


def peer_username(conn):
    credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
    _, uid, _ = struct.unpack("3i", credentials)
    return username_for(uid)


class Reports:
    """Bounded, per-user cache. Coalesce concurrent refreshes for the same user."""

    def __init__(self, get):
        self.get = get
        self.cache = OrderedDict()
        self.guard = threading.Lock()
        self.locks = [threading.Lock() for _ in range(64)]

    def read(self, username):
        with self.locks[hash(username) % len(self.locks)]:
            with self.guard:
                hit = self.cache.get(username)
                if hit and time.monotonic() < hit[0]:
                    self.cache.move_to_end(username)
                    return hit[1]
            data = report(self.get, username)
            ttl = 15 if "errors" in data else 300
            with self.guard:
                self.cache[username] = (time.monotonic() + ttl, data)
                self.cache.move_to_end(username)
                if len(self.cache) > 512:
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
    with StorageServer(path, Reports(get)) as server:
        try:
            os.chmod(path, 0o660)
            server.serve_forever()
        finally:
            os.unlink(path)


def fetch(path):
    with socket.socket(socket.AF_UNIX) as conn:
        conn.settimeout(45)
        conn.connect(path)
        with conn.makefile("rb") as stream:
            raw = stream.read()
    if not raw:
        raise RuntimeError("Storage service busy or unavailable")
    return json.loads(raw)


def main():
    parser = argparse.ArgumentParser(description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mode", choices=("preview", "serve", "fetch"))
    parser.add_argument("--socket", default=DEFAULT_SOCKET, help="Local Unix socket path")
    args = parser.parse_args()
    if args.mode == "fetch":
        data = fetch(args.socket)
    else:
        token = os.environ.get("RCRM_TOKEN", "").strip()
        if not token and sys.stdin.isatty():
            token = getpass.getpass("RCRM API token: ").strip()
        if not token or not token.isascii() or not token.isprintable() or " " in token:
            parser.error("Enter a token or set RCRM_TOKEN for this process")
        get = make_client(token)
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

