"""Start durable invoice dispatchers after fork, including --preload deployments."""


def post_worker_init(worker):
    from app import app, association
    association.start_mail_worker(app)
    association.start_push_worker(app)
    from modules.invoices import start_invoice_worker
    from modules.asset_supplier_jobs import start_supplier_refresh_worker
    start_invoice_worker()
    start_supplier_refresh_worker()
