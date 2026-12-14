"""Passenger WSGI entry point for the Open OnDemand "Storage Report" app.

Standard library only; runs under the PUN as the logged-in user.

Routes (relative to the app's URL prefix, e.g. /pun/sys/ood-storage-report/):
  GET  /              the report page
  GET  /api/report    the current user's storage report as JSON
  GET  /static/<f>    the page's CSS / JS

Where the data comes from (OOD_STORAGE_MODE):
  service  ask the shared rcrm_storage.py service over its Unix socket.
           The service holds the RCRM service token; users never see it.
  direct   call RCRM from the PUN with a token the user owns privately
           (for development, or sites where users have personal tokens).
  auto     (default) service if its socket exists, otherwise direct.

Settings are read from the environment, then from
/etc/ood/config/apps/<app-dir-name>/env and <app>/config.env (KEY=VALUE).
"""

import json
import mimetypes
import os
import stat
import sys
import threading
import time
from html import escape

APP_ROOT = os.path.dirname(os.path.abspath(__file__))
if APP_ROOT not in sys.path:
    sys.path.insert(0, APP_ROOT)

import rcrm_storage as rcrm  # noqa: E402

APP_NAME = os.path.basename(APP_ROOT)
STATIC_DIR = os.path.join(APP_ROOT, "static")
TEMPLATE = os.path.join(APP_ROOT, "templates", "index.html")
DIRECT_TTL = 600  # seconds a report is cached per user (10 min)


def _load_settings():
    settings = {}
    for path in (os.path.join("/etc/ood/config/apps", APP_NAME, "env"),
                 os.path.join(APP_ROOT, "config.env")):
        try:
            with open(path) as handle:
                for line in handle:
                    line = line.strip()
                    if not line or line.startswith("#") or "=" not in line:
                        continue
                    key, value = line.split("=", 1)
                    settings.setdefault(key.strip(), value.strip().strip("'\""))
        except OSError:
            continue
    settings.update({k: v for k, v in os.environ.items() if k.startswith(("OOD_STORAGE_", "RCRM_TOKEN"))})
    return settings


SETTINGS = _load_settings()
MODE = SETTINGS.get("OOD_STORAGE_MODE", "auto").lower()
SOCKET = SETTINGS.get("OOD_STORAGE_SOCKET", rcrm.DEFAULT_SOCKET)
FILES_URL = SETTINGS.get("OOD_STORAGE_FILES_URL", "/pun/sys/dashboard/files/fs")
# INTERIM, until the storage service is set up: a root-owned token file that every
# user can read. Anyone on the server can copy this token, so once the service
# (which keeps the token private) is running, lock this file down to the service
# account; the app then stops reading it. Set the variable empty to disable.
DEFAULT_SHARED_TOKEN_FILE = "/etc/ood/config/apps/dashboard/batch_connect/partials/storage-token"
SHARED_TOKEN_FILE = SETTINGS.get("OOD_STORAGE_SHARED_TOKEN_FILE", DEFAULT_SHARED_TOKEN_FILE).strip()
SUPPORT_URL = SETTINGS.get("OOD_STORAGE_SUPPORT_URL", "https://rtguides.it.tufts.edu/hpc/help.html")


# --------------------------------------------------------------------------
# Data sources
# --------------------------------------------------------------------------

def _direct_token():
    """Find a token private to this user. Never accepts a shared/readable file."""
    token = SETTINGS.get("RCRM_TOKEN", "").strip()
    if token:
        if not rcrm.valid_token(token):
            raise RuntimeError("RCRM_TOKEN is not a valid token")
        return token
    candidates = [SETTINGS.get("RCRM_TOKEN_FILE", "").strip(),
                  os.path.expanduser("~/.config/ood-storage-report/token"),
                  os.path.join(APP_ROOT, "token")]
    problems = []
    for path in filter(None, candidates):
        if not os.path.lexists(path):
            continue
        try:
            return rcrm.read_token_file(path)
        except (OSError, RuntimeError) as exc:
            problems.append("{}: {}".format(path, exc))
    if SHARED_TOKEN_FILE:
        try:
            return _read_shared_token(SHARED_TOKEN_FILE)
        except (OSError, RuntimeError) as exc:
            problems.append("{}: {}".format(SHARED_TOKEN_FILE, exc))
    if problems:
        raise RuntimeError("; ".join(problems))
    raise RuntimeError("The storage service is not running and no personal RCRM token was found")


def _read_shared_token(path):
    """Read the interim shared token. It may be readable by everyone, but it must be
    a regular file owned by root that only root can modify, so no user can swap it."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "r") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise RuntimeError("Shared token file is not a regular file")
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError("Shared token file must be owned by root and writable only by root")
        token = handle.read(4096).strip()
    if not rcrm.valid_token(token):
        raise RuntimeError("Shared token file does not contain a valid token")
    return token


_direct_lock = threading.Lock()
_direct_cache = {}


def _direct_report(username, refresh):
    with _direct_lock:
        hit = _direct_cache.get(username)
        if hit and not refresh and time.monotonic() < hit[0]:
            return hit[1]
        data = rcrm.report(rcrm.make_client(_direct_token()), username)
        _direct_cache[username] = (time.monotonic() + (15 if data.get("errors") else DIRECT_TTL), data)
        return data


def get_report(refresh=False):
    username = rcrm.username_for(os.geteuid())
    use_service = MODE == "service" or (MODE == "auto" and os.path.exists(SOCKET))
    if use_service:
        return "service", rcrm.fetch(SOCKET)
    if MODE not in ("auto", "direct"):
        raise RuntimeError("Unknown OOD_STORAGE_MODE: {}".format(MODE))
    return "direct", _direct_report(username, refresh)


# --------------------------------------------------------------------------
# WSGI
# --------------------------------------------------------------------------

SECURITY_HEADERS = [
    ("Content-Security-Policy",
     "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
     "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "same-origin"),
]


def _respond(start_response, status, body, content_type, extra=()):
    if isinstance(body, str):
        body = body.encode("utf-8")
    headers = [("Content-Type", content_type), ("Content-Length", str(len(body)))]
    headers += SECURITY_HEADERS + list(extra)
    start_response(status, headers)
    return [body]


def _json(start_response, status, payload):
    return _respond(start_response, status, json.dumps(payload), "application/json; charset=utf-8",
                    [("Cache-Control", "no-store")])


def _base(environ):
    """The app's URL prefix, e.g. /pun/dev/ood-storage-report (no trailing slash)."""
    base = environ.get("SCRIPT_NAME", "").rstrip("/")
    if not base:
        # Fall back to the request URI if Passenger did not set SCRIPT_NAME.
        parts = environ.get("REQUEST_URI", "").split("?", 1)[0].split("/")
        if len(parts) >= 4 and parts[1] == "pun":
            base = "/".join(parts[:4])
    return base


def _page(environ, start_response):
    with open(TEMPLATE, encoding="utf-8") as handle:
        html = handle.read()
    values = {
        "base": _base(environ),
        "files_url": FILES_URL.rstrip("/"),
        "support_url": SUPPORT_URL,
        "dashboard_url": "/pun/sys/dashboard",
    }
    for key, value in values.items():
        html = html.replace("{{" + key + "}}", escape(value, quote=True))
    return _respond(start_response, "200 OK", html, "text/html; charset=utf-8",
                    [("Cache-Control", "no-store")])


def _static(name, start_response):
    if name not in ("app.css", "app.js"):
        return _json(start_response, "404 Not Found", {"error": "Not found"})
    with open(os.path.join(STATIC_DIR, name), "rb") as handle:
        body = handle.read()
    content_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
    return _respond(start_response, "200 OK", body, content_type + "; charset=utf-8",
                    [("Cache-Control", "no-cache")])


def _api_report(environ, start_response):
    refresh = "refresh=1" in environ.get("QUERY_STRING", "").split("&")
    try:
        source, data = get_report(refresh)
    except FileNotFoundError:
        return _json(start_response, "503 Service Unavailable",
                     {"error": "The storage report service is not running."})
    except ConnectionRefusedError:
        return _json(start_response, "503 Service Unavailable",
                     {"error": "The storage report service is not accepting connections."})
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        return _json(start_response, "502 Bad Gateway", {"error": str(exc)})
    return _json(start_response, "200 OK", {"source": source, "report": data})


def application(environ, start_response):
    method = environ.get("REQUEST_METHOD", "GET")
    path = environ.get("PATH_INFO", "")
    base = _base(environ)
    if base and not environ.get("SCRIPT_NAME") and (path == base or path.startswith(base + "/")):
        path = path[len(base):]
    if method not in ("GET", "HEAD"):
        return _json(start_response, "405 Method Not Allowed", {"error": "Method not allowed"})
    if path in ("", "/", "/index.html"):
        return _page(environ, start_response)
    if path == "/api/report":
        return _api_report(environ, start_response)
    if path.startswith("/static/"):
        return _static(path[len("/static/"):], start_response)
    return _json(start_response, "404 Not Found", {"error": "Not found"})
