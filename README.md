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

1. Install the app (as root):

       git clone https://github.com/TuftsRT/ood-storage-report.git \
           /var/www/ood/apps/sys/ood-storage-report

   It works straight away using the shared token file (see "Interim setup
   without the service").
2. Keep the token private: see "Keep the token private (service account)".
3. Show it inside the dashboard: see "Show it inside the dashboard".

To update later: `git -C /var/www/ood/apps/sys/ood-storage-report pull`, then
`systemctl restart ood-storage` if the service is installed.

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
but **anyone who can log in to the server can read that token**. To fix that,
follow "Keep the token private (service account)".

Home/scratch paths shown in the UI are set in `AREA_PATHS` in
`rcrm_storage.py`. Thresholds (90% "Nearly full", 100% "Over quota") are at the
top of `static/app.js`.

## Keep the token private (service account)

While the app reads the token itself, the token file must be readable by every
user, because the app runs as whoever is logged in. Instead, a small service
running as a dedicated `ood-storage` account can be the only reader of the
token. Users' pages ask it for their report over a local socket; it identifies
each caller by their Linux account and returns only that user's report. The app
switches to the service automatically as soon as its socket exists.

Run as root on the OnDemand server, after the app is installed in
`/var/www/ood/apps/sys/ood-storage-report`:

```bash
TOKEN=/etc/ood/config/apps/dashboard/batch_connect/partials/storage-token

# 0. Recommended: rotate the token in RCRM first (the current one has been
#    readable by every user) and put the new token in $TOKEN.

# 1. Create the service account (no login, no home directory)
useradd --system --no-create-home --shell /sbin/nologin ood-storage

# 2. Make the token readable only by that account
chown ood-storage:ood-storage "$TOKEN"
chmod 0600 "$TOKEN"

# 3. Install the systemd unit. Group= must be a group that every OnDemand user
#    belongs to (only its members can reach the service). Check with:
#      getent group tts_rsch_hpc_cluster_login
install -m 0644 /var/www/ood/apps/sys/ood-storage-report/deploy/ood-storage.service \
        /etc/systemd/system/ood-storage.service
sed -i 's/^Group=CHANGE_ME_ALL_USERS_GROUP$/Group=tts_rsch_hpc_cluster_login/' \
       /etc/systemd/system/ood-storage.service
systemctl daemon-reload
systemctl enable --now ood-storage

# 4. Make the app use only the service (never try to read the token itself)
install -d -m 0755 /etc/ood/config/apps/ood-storage-report
printf 'OOD_STORAGE_MODE=service\nOOD_STORAGE_SHARED_TOKEN_FILE=\n' \
       > /etc/ood/config/apps/ood-storage-report/env
chmod 0644 /etc/ood/config/apps/ood-storage-report/env
```

Check it:

```bash
systemctl status ood-storage            # active (running)
ls -l /run/ood-storage/storage.sock     # srw-rw---- ood-storage <group>

# as a normal (non-root) user:
cat /etc/ood/config/apps/dashboard/batch_connect/partials/storage-token
                                        # -> Permission denied
python3 /var/www/ood/apps/sys/ood-storage-report/rcrm_storage.py fetch
                                        # -> your report as JSON
```

Then restart your web server (Help → Restart Web Server) and reload the page.
`/pun/sys/ood-storage-report/api/report` should now show `"source": "service"`.
Reports are cached for 10 minutes per user. Logs: `journalctl -u ood-storage`.

A user who is not in the `Group=` group gets "permission denied" from the
service; choose a group that really contains every OnDemand user.

To undo (back to the interim shared token):

```bash
systemctl disable --now ood-storage
rm /etc/systemd/system/ood-storage.service /etc/ood/config/apps/ood-storage-report/env
systemctl daemon-reload
chown root:root "$TOKEN" && chmod 0644 "$TOKEN"
```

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
