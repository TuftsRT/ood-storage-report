#!/bin/bash
# Show the Storage Report as its own dashboard page with the OnDemand top menu,
# at /pun/sys/dashboard/storage-report (Clusters -> Storage Report).
# Same approach as the nf-core page: route initializer + controller + view.
# Uses the app already installed in $APP (no git pull).
#
# Run as root on the OnDemand server:
#   install_dashboard_page.sh           set it up
#   install_dashboard_page.sh --undo    remove the dashboard page again
#
# Afterwards: Help -> Restart Web Server (or nginx_stage nginx_clean --force
# for everyone).

set -euo pipefail
cd /        # never run from an NFS home that root cannot read
umask 022   # root's umask (027) would make new files unreadable to users

APP=/var/www/ood/apps/sys/ood-storage-report
DASH_CONF=/etc/ood/config/apps/dashboard
VIEW_DIR=$DASH_CONF/views/storage_report
INIT_LINK=$DASH_CONF/initializers/storage_report_route.rb
CTRL_LINK=/var/www/ood/apps/sys/dashboard/app/controllers/storage_report_controller.rb

say() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || die "run as root"
[ -f "$APP/views/dashboard_iframe.html.erb" ] || die "$APP is not installed (no views/dashboard_iframe.html.erb)"

# Remove a link we made; refuse to delete a real file in its place.
remove_link() {
  if [ -L "$1" ]; then
    rm "$1" && say "removed $1"
  elif [ -e "$1" ]; then
    die "$1 exists but is not a symlink; not touching it"
  fi
}

if [ "${1:-}" = "--undo" ]; then
  remove_link "$INIT_LINK"
  remove_link "$CTRL_LINK"
  remove_link "$VIEW_DIR/index.html.erb"
  rmdir "$VIEW_DIR" 2>/dev/null || true
  # Menu item back to the standalone app page
  sed -i '/^url: storage-report$/d' "$APP/manifest.yml"
  chmod 0644 "$APP/manifest.yml"
  say "done. Restart your web server (Help -> Restart Web Server)."
  exit 0
fi

# --- 1. Add the route initializer and controller to the app ---
install -d -m 0755 "$APP/initializers" "$APP/controllers"

cat > "$APP/initializers/storage_report_route.rb" <<'RUBY'
# Linked into /etc/ood/config/apps/dashboard/initializers/.
# Adds the dashboard route /pun/sys/dashboard/storage-report, which shows the
# Storage Report inside the dashboard (StorageReportController#index renders
# /etc/ood/config/apps/dashboard/views/storage_report/index.html.erb).
# Same approach as the nf-core dashboard route on this server.
Rails.application.config.after_initialize do
  Rails.application.routes.append do
    get 'storage-report', to: 'storage_report#index', as: 'storage_report'
  end

  Rails.application.routes_reloader.reload!
end
RUBY

cat > "$APP/controllers/storage_report_controller.rb" <<'RUBY'
# frozen_string_literal: true

# Linked into /var/www/ood/apps/sys/dashboard/app/controllers/.
# The page itself is views/dashboard_iframe.html.erb, linked as
# /etc/ood/config/apps/dashboard/views/storage_report/index.html.erb.
class StorageReportController < ApplicationController
  def index; end
end
RUBY
say "wrote $APP/initializers/storage_report_route.rb"
say "wrote $APP/controllers/storage_report_controller.rb"

# A Ruby syntax error in an initializer breaks the whole dashboard: check first.
if command -v ruby >/dev/null; then
  ruby -c "$APP/initializers/storage_report_route.rb" >/dev/null || die "initializer has a syntax error"
  ruby -c "$APP/controllers/storage_report_controller.rb" >/dev/null || die "controller has a syntax error"
fi

# --- 2. Menu item: Clusters -> Storage Report, opening the dashboard page ---
M=$APP/manifest.yml
if grep -q '^category:' "$M"; then
  sed -i 's/^category:.*/category: Clusters/' "$M"
else
  echo 'category: Clusters' >> "$M"
fi
if grep -q '^url:' "$M"; then
  sed -i 's/^url:.*/url: storage-report/' "$M"
else
  echo 'url: storage-report' >> "$M"
fi
say "manifest: $(grep -E '^(category|url):' "$M" | tr '\n' ' ')"

# Every user's web server must be able to read the app (fixes the 0640 manifest).
chmod -R a+rX "$APP"

# --- 3. Route, controller, page links ---
install -d -m 0755 "$VIEW_DIR"
ln -sfn "$APP/initializers/storage_report_route.rb"     "$INIT_LINK"
ln -sfn "$APP/controllers/storage_report_controller.rb" "$CTRL_LINK"
ln -sfn "$APP/views/dashboard_iframe.html.erb"          "$VIEW_DIR/index.html.erb"
ls -l "$INIT_LINK" "$CTRL_LINK" "$VIEW_DIR/index.html.erb"

say "done. Restart your web server (Help -> Restart Web Server), then open"
say "Clusters -> Storage Report (/pun/sys/dashboard/storage-report)."
