from django.urls import path

from . import views as v

urlpatterns = [
    path("", v.dashboard, name="dashboard"),
    path("receive/", v.receive, name="receive"),
    path("lots/", v.lots, name="lots"),
    path("lots/<int:pk>/", v.lot_detail, name="lot_detail"),
    path("qc/", v.qc_queue, name="qc_queue"),
    path("qc/<int:pk>/", v.qc_inspect, name="qc_inspect"),
    path("production/", v.production, name="production"),
    path("batches/new/", v.batch_new, name="batch_new"),
    path("batches/", v.batches, name="batches"),
    path("batches/<int:pk>/", v.batch_detail, name="batch_detail"),
    path("sales/", v.sales, name="sales"),
    path("dispatch/new/", v.dispatch_new, name="dispatch_new"),
    path("dispatches/", v.dispatches, name="dispatches"),
    path("trace/", v.trace, name="trace"),
    path("recall/", v.recall, name="recall"),
    path("stock/", v.stock, name="stock"),
    path("tally/", v.tally, name="tally"),
    path("tally/<int:pk>/retry/", v.tally_retry, name="tally_retry"),
    path("audit/", v.audit, name="audit"),
    path("api/tally/pending/", v.agent_pending, name="agent_pending"),
    path("api/tally/ack/", v.agent_ack, name="agent_ack"),
]
