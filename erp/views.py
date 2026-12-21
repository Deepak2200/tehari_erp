import json
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count, Sum
from django.forms import formset_factory
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings

from . import forms as f
from . import models as m
from . import services as svc
from .permissions import role_required


def _prep(sections):
    """Turn (text, url) tuple cells into dicts so the template can tell links from plain strings."""
    out = []
    for s in sections:
        s = dict(s)
        s["rows"] = [[{"text": c[0], "url": c[1]} if isinstance(c, tuple) else {"text": c, "url": ""} for c in row] for row in s.get("rows", [])]
        out.append(s)
    return out


def page(request, title, *, sub="", forms=(), submit="", sections=(), status=200):
    return render(request, "erp/page.html", {"title": title, "sub": sub, "forms": list(forms), "submit": submit,
                                             "sections": _prep(sections)}, status=status)


def _err(request, e):
    for msg in (e.messages if hasattr(e, "messages") else [str(e)]):
        messages.error(request, msg)


QC_TAG = {"quarantine": "Quarantine", "released": "Released", "held": "Held", "rejected": "Rejected"}


# ---------------------------------------------------------------- dashboard
@login_required
def dashboard(request):
    def kg(qs):
        return (qs.aggregate(t=Sum("qty_kg"))["t"] or Decimal("0"))
    led = m.StockLedger.objects
    quarantine = kg(led.filter(lot__qc_status="quarantine", lot__origin="receipt"))
    rm_ok = kg(led.filter(lot__qc_status="released", lot__origin="receipt"))
    fg_ok = kg(led.filter(lot__qc_status="released", lot__origin="production"))
    fg_pending = kg(led.filter(lot__qc_status="quarantine", lot__origin="production"))
    tiles = [
        ("Raw material awaiting QC", f"{quarantine:,.0f} kg"), ("Raw material released", f"{rm_ok:,.0f} kg"),
        ("Finished goods awaiting release", f"{fg_pending:,.0f} kg"), ("Finished goods released", f"{fg_ok:,.0f} kg"),
        ("Open sales orders", m.SalesOrder.objects.filter(status__in=["open", "partial"]).count()),
        ("Tally postings pending", m.TallyOutbox.objects.filter(status="pending").count()),
        ("Tally postings failed", m.TallyOutbox.objects.filter(status="failed").count()),
        ("Batches with yield variance", m.ProductionBatch.objects.filter(variance_flag=True).count()),
    ]
    alerts = [[(l.lot_no, f"/lots/{l.pk}/"), l.item.name, str(l.supplier or ""), "Pending QC"]
              for l in m.Lot.objects.filter(qc_status="quarantine").select_related("item", "supplier")[:10]]
    return render(request, "erp/dashboard.html", {"tiles": tiles, "alerts": alerts})


# ---------------------------------------------------------------- inbound
@role_required("Security", "Stores")
def receive(request):
    form = f.ReceiveForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            grn = svc.receive_material(request.user, supplier=d["supplier"], item=d["item"], vehicle_reg=d["vehicle_reg"],
                                       driver=d["driver"], gross_kg=d["gross_kg"], tare_kg=d["tare_kg"],
                                       location=d["location"], po=d["po"], supplier_batch=d["supplier_batch"])
            messages.success(request, f"{grn.doc_no} created. Lot {grn.lot.lot_no} ({grn.received_kg} kg) is in quarantine awaiting QC.")
            return redirect("receive")
        except ValidationError as e:
            _err(request, e)
    recent = [[(g.doc_no, f"/lots/{g.lot_id}/"), g.lot.item.name, str(g.lot.supplier), f"{g.received_kg:,.0f} kg", g.weighment.slip_no]
              for g in m.Grn.objects.select_related("lot__item", "lot__supplier", "weighment").order_by("-id")[:10]]
    return page(request, "Gate entry and weighbridge", sub="Inbound vehicle: gross and tare give net weight, then GRN, then a lot in quarantine.",
                forms=[form], submit="Save weighment and create GRN",
                sections=[{"title": "Recent receipts", "headers": ["GRN", "Material", "Supplier", "Net", "Slip"], "rows": recent}])


@login_required
def lots(request):
    qs = m.Lot.objects.select_related("item", "supplier").order_by("-id")
    status = request.GET.get("status")
    if status:
        qs = qs.filter(qc_status=status)
    rows = [[(l.lot_no, f"/lots/{l.pk}/"), l.item.name, l.origin, str(l.supplier or "-"), f"{l.on_hand_kg:,.0f} kg", QC_TAG[l.qc_status]] for l in qs[:200]]
    return page(request, "Lots", sub="Filter with ?status=quarantine|released|held|rejected",
                sections=[{"title": "", "headers": ["Lot", "Item", "Origin", "Supplier", "On hand", "QC status"], "rows": rows}])


@login_required
def lot_detail(request, pk):
    lot = get_object_or_404(m.Lot.objects.select_related("item", "supplier", "weighment"), pk=pk)
    info = [[k, v] for k, v in [("Item", lot.item.name), ("Origin", lot.origin), ("Supplier", lot.supplier or "-"),
            ("PO", lot.po or "-"), ("Weighment slip", lot.weighment.slip_no if lot.weighment else "-"),
            ("Net weight", f"{lot.weighment.net_kg} kg" if lot.weighment else "-"), ("QC status", QC_TAG[lot.qc_status]),
            ("On hand", f"{lot.on_hand_kg} kg")]]
    insp = [[i.at.strftime("%d %b %H:%M"), i.decision, ", ".join(f"{r.parameter}={r.measured}{'' if r.passed else ' ✗'}" for r in i.results.all()),
             str(i.inspector or "-"), i.reason] for i in lot.inspections.order_by("-id")]
    mv = [[l.at.strftime("%d %b %H:%M"), l.txn_type, f"{l.qty_kg:+,.0f}", l.src_doc, str(l.location)] for l in lot.ledger.order_by("id")]
    sections = [{"title": "Details", "headers": ["", ""], "rows": info},
                {"title": "Inspections", "headers": ["When", "Decision", "Results", "Inspector", "Reason"], "rows": insp},
                {"title": "Stock movements", "headers": ["When", "Type", "Kg", "Document", "Location"], "rows": mv}]
    if lot.qc_status in ("quarantine", "held"):
        sections.insert(0, {"title": "", "headers": [], "rows": [], "link": (f"/qc/{lot.pk}/", "Record QC inspection")})
    return page(request, lot.lot_no, sections=sections)


# ---------------------------------------------------------------- quality
@role_required("QC")
def qc_queue(request):
    qs = m.Lot.objects.filter(qc_status__in=["quarantine", "held"]).select_related("item", "supplier").order_by("id")
    rows = [[(l.lot_no, f"/qc/{l.pk}/"), l.item.name, l.origin, str(l.supplier or "-"), f"{l.on_hand_kg:,.0f} kg", QC_TAG[l.qc_status]] for l in qs]
    return page(request, "QC queue", sub="Incoming and finished lots waiting for a decision. Production and sales cannot override QC.",
                sections=[{"title": "", "headers": ["Lot", "Item", "Origin", "Supplier", "Qty", "Status"], "rows": rows}])


@role_required("QC")
def qc_inspect(request, pk):
    lot = get_object_or_404(m.Lot, pk=pk)
    try:
        spec = svc.spec_for(lot)
    except ValidationError as e:
        _err(request, e)
        return redirect("qc_queue")
    form = f.InspectionForm(spec, request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            svc.record_inspection(request.user, lot, form.readings(), d["decision"], d["sample_id"], d["reason"])
            messages.success(request, f"{lot.lot_no}: decision recorded ({d['decision']}).")
            return redirect("qc_queue")
        except ValidationError as e:
            _err(request, e)
    return page(request, f"Inspect {lot.lot_no}", sub=f"{lot.item.name}. Specification: {spec}. Release is blocked if any parameter fails.",
                forms=[form], submit="Record decision")


# ---------------------------------------------------------------- production
@role_required("Production")
def production(request):
    form = f.ProductionOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        o = form.save()
        messages.success(request, f"Production order {o.doc_no} created.")
        return redirect("production")
    rows = [[o.doc_no, str(o.recipe), f"{o.target_kg:,.0f} kg", o.status, o.batches.count()] for o in m.ProductionOrder.objects.select_related("recipe__product").order_by("-id")[:30]]
    return page(request, "Production orders", forms=[form], submit="Create order",
                sections=[{"title": "Orders", "headers": ["Order", "Recipe", "Target", "Status", "Batches"], "rows": rows}])


@role_required("Production")
def batch_new(request):
    Lines = formset_factory(f.ConsumptionLineForm, extra=4)
    form = f.BatchForm(request.POST or None)
    fs = Lines(request.POST or None)
    if request.method == "POST" and form.is_valid() and fs.is_valid():
        cons = [(l.cleaned_data["lot"], l.cleaned_data["qty_kg"]) for l in fs if l.cleaned_data.get("lot") and l.cleaned_data.get("qty_kg")]
        d = form.cleaned_data
        try:
            b = svc.create_batch(request.user, d["order"], cons, output_kg=d["output_kg"], reject_kg=d["reject_kg"], location=d["location"])
            msg = f"{b.batch_no} created: {b.bags} bags, yield {b.yield_pct}%. Output lot {b.output_lot.lot_no} awaits QC release."
            (messages.warning if b.variance_flag else messages.success)(request, msg + (f" VARIANCE: {b.variance_note}" if b.variance_flag else ""))
            return redirect("batches")
        except ValidationError as e:
            _err(request, e)
    return page(request, "New production batch", sub="Only QC-released raw material lots can be issued. Genealogy is recorded automatically.",
                forms=[form, fs], submit="Create batch")


@login_required
def batches(request):
    rows = [[(b.batch_no, f"/batches/{b.pk}/"), str(b.order.recipe.product), f"{b.input_kg:,.0f}", f"{b.output_kg:,.0f}", f"{b.yield_pct}%", b.bags,
             "Variance" if b.variance_flag else "", QC_TAG[b.output_lot.qc_status] if b.output_lot else ""] for b in m.ProductionBatch.objects.select_related("order__recipe__product", "output_lot").order_by("-id")[:100]]
    return page(request, "Production batches", sections=[{"title": "", "headers": ["Batch", "Product", "Input kg", "Output kg", "Yield", "Bags", "Flag", "FG QC"], "rows": rows}])


@login_required
def batch_detail(request, pk):
    b = get_object_or_404(m.ProductionBatch.objects.select_related("order__recipe__product", "output_lot"), pk=pk)
    info = [["Product", str(b.order.recipe.product)], ["Input", f"{b.input_kg} kg"], ["Output", f"{b.output_kg} kg ({b.bags} bags + {b.loose_kg} kg loose)"],
            ["Rejected", f"{b.reject_kg} kg"], ["Process loss", f"{b.process_loss_kg} kg"], ["Yield", f"{b.yield_pct}%"], ["Variance", b.variance_note or "none"]]
    src = [[(l.lot_no, f"/lots/{l.pk}/"), l.item.name, str(l.supplier or "-"), f"{q:,.0f} kg"] for l, q in svc.trace_back(b)]
    sections = [{"title": "Summary", "headers": ["", ""], "rows": info},
                {"title": "Source lots (genealogy)", "headers": ["Lot", "Material", "Supplier", "Used"], "rows": src}]
    if b.output_lot:
        sections.insert(0, {"title": "", "headers": [], "rows": [], "link": (f"/lots/{b.output_lot_id}/", f"Output lot {b.output_lot.lot_no} ({QC_TAG[b.output_lot.qc_status]})")})
    return page(request, b.batch_no, sections=sections)


# ---------------------------------------------------------------- sales and dispatch
@role_required("Sales")
def sales(request):
    form = f.SalesOrderForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        so = m.SalesOrder.objects.create(customer=d["customer"], customer_po=d["customer_po"])
        m.SalesOrderLine.objects.create(so=so, item=d["item"], qty_kg=d["qty_kg"], rate_per_kg=d["rate_per_kg"])
        messages.success(request, f"Sales order {so.doc_no} created.")
        return redirect("sales")
    rows = []
    for so in m.SalesOrder.objects.select_related("customer").order_by("-id")[:30]:
        for l in so.lines.select_related("item"):
            rows.append([so.doc_no, str(so.customer), l.item.name, f"{l.qty_kg:,.0f}", f"{l.dispatched_kg:,.0f}", so.status])
    return page(request, "Sales orders", forms=[form], submit="Create order",
                sections=[{"title": "Orders", "headers": ["Order", "Customer", "Item", "Ordered kg", "Dispatched kg", "Status"], "rows": rows}])


@role_required("Dispatch")
def dispatch_new(request):
    Lines = formset_factory(f.DispatchLineForm, extra=3)
    form = f.DispatchForm(request.POST or None)
    fs = Lines(request.POST or None)
    if request.method == "POST" and form.is_valid() and fs.is_valid():
        lines = [(l.cleaned_data["lot"], l.cleaned_data["bags"]) for l in fs if l.cleaned_data.get("lot") and l.cleaned_data.get("bags")]
        d = form.cleaned_data
        try:
            if not lines:
                raise ValidationError("Add at least one finished lot.")
            dc = svc.dispatch_goods(request.user, d["so"], lines, vehicle_reg=d["vehicle_reg"], driver=d["driver"],
                                    tare_kg=d["tare_kg"], gross_kg=d["gross_kg"], location=d["location"])
            messages.success(request, f"{dc.doc_no} confirmed, invoice {dc.invoice_no} queued for Tally.")
            return redirect("dispatches")
        except ValidationError as e:
            _err(request, e)
    return page(request, "Dispatch", sub="Only QC-released finished lots. Weighbridge net must equal bags x bag weight.", forms=[form, fs], submit="Confirm dispatch")


@login_required
def dispatches(request):
    rows = [[d.doc_no, d.invoice_no, str(d.so.customer), ", ".join(f"{l.lot.lot_no} x{l.bags}" for l in d.lines.all()), d.weighment.net_kg if d.weighment else ""]
            for d in m.Dispatch.objects.select_related("so__customer", "weighment").prefetch_related("lines__lot").order_by("-id")[:50]]
    return page(request, "Dispatches", sections=[{"title": "", "headers": ["Dispatch", "Invoice", "Customer", "Lots", "Net kg"], "rows": rows}])


# ---------------------------------------------------------------- traceability
@role_required("QC", "Production", "Sales")
def trace(request):
    sections, forms = [], []
    code = request.GET.get("code", "").strip().upper()
    if code:
        lot = m.Lot.objects.filter(lot_no=code).first()
        batch = m.ProductionBatch.objects.filter(batch_no=code).first()
        if batch is None and lot and lot.origin == "production":
            batch = getattr(lot, "productionbatch", None)
        if batch:
            sections.append({"title": f"Trace back: {batch.batch_no}", "headers": ["Source lot", "Material", "Supplier", "Vehicle", "Received", "Kg used"],
                             "rows": [[l.lot_no, l.item.name, str(l.supplier or "-"), l.weighment.gate_pass.vehicle.reg_no if l.weighment else "-", str(l.received_on), f"{q:,.0f}"] for l, q in svc.trace_back(batch)]})
            sent = m.DispatchLine.objects.filter(lot=batch.output_lot).select_related("dispatch__so__customer")
            sections.append({"title": "Trace forward: customers who received this batch", "headers": ["Dispatch", "Customer", "Bags", "Date"],
                             "rows": [[s.dispatch.doc_no, str(s.dispatch.so.customer), s.bags, s.dispatch.created.strftime("%d %b %Y")] for s in sent]})
        elif lot:
            rows = []
            for b, sent in svc.trace_forward(lot):
                if not sent:
                    rows.append([b.batch_no, "(not dispatched)", "", ""])
                for s in sent:
                    rows.append([b.batch_no, str(s.dispatch.so.customer), s.dispatch.doc_no, s.bags])
            sections.append({"title": f"Trace forward: {lot.lot_no}", "headers": ["Batch", "Customer", "Dispatch", "Bags"], "rows": rows})
        else:
            messages.error(request, f"Nothing found for {code}.")
    return render(request, "erp/trace.html", {"title": "Traceability", "sections": _prep(sections), "code": code,
                                              "forms": [], "sub": "Enter a batch number (BAT-…) to trace back to suppliers and forward to customers, or a supplier lot (LOT-…) to find affected batches and customers."})


@role_required("QC")
def recall(request):
    form = f.RecallForm(request.POST or None)
    affected = []
    if request.method == "POST" and form.is_valid():
        try:
            affected = svc.recall_batch(request.user, form.cleaned_data["batch"], form.cleaned_data["reason"])
            messages.warning(request, f"{form.cleaned_data['batch'].batch_no} output lot placed on HOLD. {len(affected)} dispatch(es) affected.")
        except ValidationError as e:
            _err(request, e)
    rows = [[a.dispatch.doc_no, str(a.dispatch.so.customer), a.bags, a.dispatch.created.strftime("%d %b %Y")] for a in affected]
    return page(request, "Recall support", sub="Places the batch's output lot on hold and lists every customer shipment containing it.",
                forms=[form], submit="Hold batch and list affected shipments",
                sections=[{"title": "Affected shipments", "headers": ["Dispatch", "Customer", "Bags", "Date"], "rows": rows}] if affected else [])


# ---------------------------------------------------------------- stock, finance, audit
@login_required
def stock(request):
    agg = (m.StockLedger.objects.values("lot__lot_no", "lot__item__name", "lot__qc_status", "location__code", "lot_id")
           .annotate(q=Sum("qty_kg")).exclude(q=0).order_by("lot__item__name", "lot__lot_no"))
    rows = [[(a["lot__lot_no"], f"/lots/{a['lot_id']}/"), a["lot__item__name"], a["location__code"], QC_TAG[a["lot__qc_status"]], f"{a['q']:,.0f}"] for a in agg]
    return page(request, "Stock on hand", sections=[{"title": "", "headers": ["Lot", "Item", "Location", "QC status", "Kg"], "rows": rows}])


@role_required("Finance")
def tally(request):
    rows = [[o.pk, o.voucher_type, o.payload.get("invoice_no", ""), o.payload.get("customer", ""), o.payload.get("amount", ""), o.status, o.tally_ref, o.error[:60]]
            for o in m.TallyOutbox.objects.order_by("-id")[:100]]
    counts = ", ".join(f"{r['status']}: {r['n']}" for r in m.TallyOutbox.objects.values("status").annotate(n=Count("id")))
    return page(request, "Tally sync queue", sub=counts or "Nothing queued yet.",
                sections=[{"title": "", "headers": ["#", "Type", "Invoice", "Party", "Amount", "Status", "Tally ref", "Error"], "rows": rows}])


@role_required("Finance")
def tally_retry(request, pk):
    o = get_object_or_404(m.TallyOutbox, pk=pk, status="failed")
    o.status, o.error = "pending", ""
    o.save()
    return redirect("tally")


@role_required("Management")
def audit(request):
    rows = [[a.at.strftime("%d %b %H:%M:%S"), str(a.user or "-"), a.entity, a.entity_id, a.action] for a in m.AuditLog.objects.select_related("user")[:200]]
    return page(request, "Audit trail", sections=[{"title": "", "headers": ["When", "User", "Entity", "ID", "Action"], "rows": rows}])


# ---------------------------------------------------------------- Tally agent API (token auth)
def _agent_ok(request):
    tok = settings.TALLY_AGENT_TOKEN
    return bool(tok) and request.headers.get("Authorization") == f"Bearer {tok}"


def agent_pending(request):
    if not _agent_ok(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    items = m.TallyOutbox.objects.filter(status="pending", attempts__lt=5).order_by("id")[:50]
    return JsonResponse({"vouchers": [{"id": o.pk, "type": o.voucher_type, "payload": o.payload} for o in items]})


@csrf_exempt
def agent_ack(request):
    if request.method != "POST" or not _agent_ok(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    d = json.loads(request.body or "{}")
    o = get_object_or_404(m.TallyOutbox, pk=d.get("id"))
    o.attempts += 1
    if d.get("status") == "posted":
        o.status, o.tally_ref, o.posted_at, o.error = "posted", d.get("tally_ref", ""), timezone.now(), ""
    else:
        o.status, o.error = "failed", str(d.get("error", ""))[:500]
    o.save()
    return JsonResponse({"ok": True})
