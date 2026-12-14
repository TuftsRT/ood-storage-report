# Storage Report — Open OnDemand app

Shows a user their **home**, **scratch** and **project storage allocations**
(quota, usage, % full, tier, path, PI, end date) from the Tufts RCRM API.

* Passenger WSGI app, Python 3.8+ **standard library only** (runs on the
  system `/usr/bin/python`; nothing to install).
* Home/scratch come from `users/<utln>/storage/{home,scratch}/`.
  Project quotas/usage come from each allocation's `Storage Quota (TB)`
  attribute (`value` = quota, `usage` = used), so one list call covers all
  allocations. (The `allocations/<id>/usage/` endpoint currently returns 404.)
* Only allow-listed, non-private fields are passed to the browser.

## Layout

| Path | Purpose |
|---|---|
| `manifest.yml` | OOD app metadata (Files menu, `fa://hdd` icon) |
| `passenger_wsgi.py` | Web app: `/`, `/api/report`, `/static/*` |
| `rcrm_storage.py` | RCRM client + report builder + multi-user socket service (CLI: `preview`, `serve`, `fetch`) |
| `templates/index.html`, `static/` | Page, CSS, JS (no CDN; strict CSP) |
| `config.env.example` | Optional settings |
| `deploy/ood-storage.service` | systemd unit for the service |

## How data is fetched

The PUN runs as the user, so the app must never be able to read a shared
service token. Two modes (`OOD_STORAGE_MODE`, default `auto`):

* **service** (production): a small daemon (`rcrm_storage.py serve`) runs as a
  dedicated account, holds the service token, and listens on
  `/run/ood-storage/storage.sock` (mode 0660). The app connects and sends
  nothing; the daemon identifies the caller via `SO_PEERCRED` and returns only
  that user's report. Reports are cached 10 min per user (15 s on error), in both modes.
* **direct** (development): the app calls RCRM itself with a token the user
  owns privately — `$RCRM_TOKEN`, `$RCRM_TOKEN_FILE`,
  `~/.config/ood-storage-report/token`, or `<app dir>/token`. Token files are
  refused unless owned by the user and `chmod 600`. The report is always for
  the PUN's own user.
* **auto**: service if the socket exists, else direct.

## Develop (sandbox)

This directory is already in `~/ondemand/dev/`, so open:

    https://<ondemand-host>/pun/dev/ood-storage-report/

It runs in direct mode using `./token`. After editing Python files, restart
with `touch tmp/restart.txt` (or "Restart Web Server" in the Develop menu).

CLI checks:

    RCRM_TOKEN_FILE=./token python3 rcrm_storage.py preview

## Deploy for all users

1. Install the service (as root) — see the header of
   `deploy/ood-storage.service`: create the `ood-storage` account, put the
   **service** token in
   `/etc/ood/config/apps/dashboard/batch_connect/partials/storage-token`
   (owned by `ood-storage`, mode 0600; anything looser is refused),
   copy `rcrm_storage.py` to `/opt/ood-storage/`, set `Group=` to a group all
   OOD users belong to, then `systemctl enable --now ood-storage`.
2. Copy the app **without any token file**:

       rsync -a --exclude token --exclude config.env --exclude tmp \
             --exclude __pycache__ --exclude ood_storage.py \
             ./ /var/www/ood/apps/sys/ood-storage-report/

3. Pin service mode: `/etc/ood/config/apps/ood-storage-report/env` containing
   `OOD_STORAGE_MODE=service`.
4. Test as a normal user: `python3 rcrm_storage.py fetch` and the web page.

Optional: pin it on the dashboard via `pinned_apps: [sys/ood-storage-report]`.

## Settings

| Variable | Default |
|---|---|
| `OOD_STORAGE_MODE` | `auto` |
| `OOD_STORAGE_SOCKET` | `/run/ood-storage/storage.sock` |
| `OOD_STORAGE_FILES_URL` | `/pun/sys/dashboard/files/fs` (path links) |
| `OOD_STORAGE_SUPPORT_URL` | RT help page |
| `RCRM_TOKEN_FILE` | — (direct mode only) |
| `OOD_STORAGE_SHARED_TOKEN_FILE` | `/etc/ood/config/apps/dashboard/batch_connect/partials/storage-token` (interim, see below) |

## Interim setup without the service

Until the `ood-storage` service exists, the app reads the shared token itself
from `/etc/ood/config/apps/dashboard/batch_connect/partials/storage-token` (the
built-in default; no configuration needed). The file must be a regular file
owned by root and writable only by root. Users still only see their own report,
but **anyone who can log in to the server can read that token**. Remove the
setting, and make the token file `ood-storage`-owned and 0600, when the service
is installed.

Home/scratch paths shown in the UI are set in `AREA_PATHS` in
`rcrm_storage.py`. Thresholds (90% "Nearly full", 100% "Over quota") are at the
top of `static/app.js`.

## Show it inside the dashboard (replaces "Module Browser")

The app's own page has no OnDemand top menu. To show it inside the dashboard,
reuse the built-in Module Browser page (`/pun/sys/dashboard/module-browser`),
the same way `system_status` and `active_jobs` are overridden on this server.
The page detects that it is embedded and hides its own blue bar; this app's
manifest has `category: ""`, so it adds no second menu entry.

Run as root on the OnDemand server, in this order (the Module Browser is
unavailable to all users afterwards):

```bash
# 1. Install the app (skip if already installed)
git clone https://github.com/TuftsRT/ood-storage-report.git \
    /var/www/ood/apps/sys/ood-storage-report

# 2. Replace the Module Browser page with the Storage Report
install -d -m 0755 /etc/ood/config/apps/dashboard/views/module_browser
ln -s /var/www/ood/apps/sys/ood-storage-report/views/dashboard_iframe.html.erb \
      /etc/ood/config/apps/dashboard/views/module_browser/index.html.erb

# 3. Rename the menu item (keeps it in the Clusters menu; use Files to move it)
cp -p /var/www/ood/apps/sys/module-browser/manifest.yml \
      /var/www/ood/apps/sys/module-browser/manifest.yml.orig
cat > /var/www/ood/apps/sys/module-browser/manifest.yml <<'YAML'
---
name: Storage Report
category: Clusters
description: |-
  See how much of your home, scratch and project storage you are using.
icon: fa://hdd
url: module-browser
new_window: false
YAML
```

4. Restart your web server (Help → Restart Web Server) and open
   **Clusters → Storage Report**. Other users see the change when their web
   server next restarts. To apply it to everyone at once (this also ends
   everyone's open dashboard pages, not their jobs or interactive sessions):

   ```bash
   /opt/ood/nginx_stage/sbin/nginx_stage nginx_clean --force
   ```

To undo:

```bash
rm /etc/ood/config/apps/dashboard/views/module_browser/index.html.erb
rmdir /etc/ood/config/apps/dashboard/views/module_browser
mv /var/www/ood/apps/sys/module-browser/manifest.yml.orig \
   /var/www/ood/apps/sys/module-browser/manifest.yml
```
