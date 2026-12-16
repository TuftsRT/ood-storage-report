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
