import csv
import json
from datetime import date
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.models import User
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count, Q, Sum
from django import forms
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


def wa_link(text):
    """WhatsApp click-to-chat link carrying a prepared message; the user picks the contact."""
    from urllib.parse import quote
    return f"https://wa.me/?text={quote(text)}"


def _prep(sections):
    """Turn (text, url) tuple cells into dicts so the template can tell links from plain strings."""
    out = []
    for s in sections:
        s = dict(s)
        s["rows"] = [[{"text": c[0], "url": c[1], "icon": c[2] if len(c) > 2 else ""} if isinstance(c, tuple) else {"text": c, "url": "", "icon": ""} for c in row] for row in s.get("rows", [])]
        out.append(s)
    return out


def page(request, title, *, sub="", forms=(), submit="", sections=(), status=200, buttons=(), daterange=None):
    """buttons: [(name, label)] shown as POST buttons. daterange: {'from':..,'to':..,'csv':bool} shows a date filter bar."""
    return render(request, "erp/page.html", {"title": title, "sub": sub, "forms": list(forms), "submit": submit, "buttons": list(buttons),
                                             "daterange": daterange, "sections": _prep(sections)}, status=status)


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
        ("Open machine breakdowns", m.MaintenanceOrder.objects.filter(kind="breakdown", closed_at__isnull=True).count()),
    ]
    alerts = [[(l.lot_no, f"/lots/{l.pk}/"), l.item.name, str(l.supplier or ""), "Pending QC"]
              for l in m.Lot.objects.filter(qc_status="quarantine").select_related("item", "supplier")[:10]]
    ctx = _dashboard_charts()
    summary = "Taheri ERP summary\n" + "\n".join(f"{a}: {b}" for a, b in ctx["kpis"])
    return render(request, "erp/dashboard.html", {"tiles": tiles, "alerts": alerts, "wa_summary": wa_link(summary), **ctx})


def _dashboard_charts():
    from datetime import timedelta
    from django.db.models.functions import TruncDate, TruncWeek
    from django.utils import timezone
    from . import charts as ch
    today = timezone.localdate()
    out = {}

    # 1. production output vs dispatch, last 30 days
    days = [today - timedelta(days=i) for i in range(29, -1, -1)]
    since = days[0]
    made = {r["d"]: r["t"] for r in m.ProductionBatch.objects.filter(created__date__gte=since).annotate(d=TruncDate("created"))
            .values("d").annotate(t=Sum("output_kg"))}
    sent = {r["d"]: r["t"] for r in m.DispatchLine.objects.filter(dispatch__created__date__gte=since).annotate(d=TruncDate("dispatch__created"))
            .values("d").annotate(t=Sum("qty_kg"))}
    labels = [d.strftime("%d %b") for d in days]
    out["c_flow"] = ch.line_chart(labels, [("Produced", [made.get(d, 0) or 0 for d in days], "#1f6f50"),
                                           ("Dispatched", [sent.get(d, 0) or 0 for d in days], "#c8102e")], unit="kg")

    # 2. invoiced vs collected, last 8 weeks
    w0 = today - timedelta(days=today.weekday() + 49)
    inv = {r["w"].date() if hasattr(r["w"], "date") else r["w"]: r["t"] for r in m.Dispatch.objects.filter(created__date__gte=w0)
           .annotate(w=TruncWeek("created")).values("w").annotate(t=Sum("amount"))}
    col = {r["w"]: r["t"] for r in m.Receipt.objects.filter(date__gte=w0).annotate(w=TruncWeek("date")).values("w").annotate(t=Sum("amount"))}
    weeks = [w0 + timedelta(days=7 * i) for i in range(8)]
    out["c_cash"] = ch.column_chart([w.strftime("%d %b") for w in weeks],
                                    [("Invoiced", [inv.get(w, 0) or 0 for w in weeks], "#c8102e"),
                                     ("Collected", [col.get(w, 0) or 0 for w in weeks], "#1f6f50")], unit="Rs")

    # 3. stock mix
    mix = {}
    for r in m.StockLedger.objects.values("lot__origin", "lot__qc_status").annotate(t=Sum("qty_kg")):
        mix[(r["lot__origin"], r["lot__qc_status"])] = r["t"] or 0
    parts = [("Raw material released", mix.get(("receipt", "released"), 0), "#1f6f50"),
             ("Raw material awaiting QC", mix.get(("receipt", "quarantine"), 0), "#e0a100"),
             ("Finished goods released", mix.get(("production", "released"), 0), "#2f5d8a"),
             ("Finished goods awaiting QC", mix.get(("production", "quarantine"), 0), "#7a5a9e"),
             ("Held or rejected", sum(v for (o, st), v in mix.items() if st in ("held", "rejected")), "#c8102e")]
    tot = sum(max(p[1], 0) for p in parts)
    out["c_stock"] = ch.donut([(a, max(b, 0), c) for a, b, c in parts], unit="kg", centre=f"{tot/1000:,.0f} t")

    # 4. suppliers by quantity received, last 60 days
    sup = m.Grn.objects.filter(created__date__gte=today - timedelta(days=60)).values("lot__supplier__name").annotate(t=Sum("received_kg")).order_by("-t")[:6]
    out["c_sup"] = ch.hbar_chart([(r["lot__supplier__name"], r["t"]) for r in sup], unit="kg", colour="#2f5d8a")

    # 5. yield per batch (last 24) vs target band
    bs = list(m.ProductionBatch.objects.exclude(input_kg=0).order_by("-pk")[:24])[::-1]
    out["c_yield"] = ch.line_chart([b.batch_no[-4:] for b in bs], [("Yield", [float(b.yield_pct) for b in bs], "#1f6f50")], unit="%", band=(90, 96), area=False, ymin=80, ymax=100)

    # 6. receivables by customer
    rec = sorted(((c.name, svc.customer_outstanding(c)) for c in m.Party.objects.filter(kind="customer")), key=lambda x: -x[1])
    out["c_recv"] = ch.hbar_chart([(n, v) for n, v in rec if v > 0], unit="Rs", colour="#c8102e")

    # headline KPIs
    month = today.replace(day=1)
    sales_m = m.Dispatch.objects.filter(created__date__gte=month).aggregate(t=Sum("amount"))["t"] or 0
    coll_m = m.Receipt.objects.filter(date__gte=month).aggregate(t=Sum("amount"))["t"] or 0
    kg_m = m.DispatchLine.objects.filter(dispatch__created__date__gte=month).aggregate(t=Sum("qty_kg"))["t"] or 0
    ins = m.Inspection.objects.filter(at__date__gte=today - timedelta(days=60))
    pass_rate = (ins.filter(decision="release").count() * 100 / ins.count()) if ins.count() else 0
    avg_yield = (sum(float(b.yield_pct) for b in bs) / len(bs)) if bs else 0
    out["kpis"] = [("Sales this month", f"Rs {float(sales_m)/1e5:,.1f} L"), ("Collected this month", f"Rs {float(coll_m)/1e5:,.1f} L"),
                   ("Dispatched this month", f"{float(kg_m)/1000:,.1f} t"), ("QC first-pass rate (60 d)", f"{pass_rate:.0f}%"),
                   ("Average batch yield", f"{avg_yield:.1f}%")]
    return out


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
        try:
            so = svc.create_sales_order(request.user, d["customer"], d["item"], d["qty_kg"], d["rate_per_kg"], d["customer_po"])
        except ValidationError as e:
            _err(request, e)
        else:
            if so.status == "credit_hold":
                messages.warning(request, f"{so.doc_no} is on CREDIT HOLD: {so.hold_note}. Finance must release it before dispatch.")
            else:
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
    rows = [[d.doc_no, (d.invoice_no, f"/dispatches/{d.pk}/invoice/"), str(d.so.customer), ", ".join(f"{l.lot.lot_no} x{l.bags}" for l in d.lines.all()), d.weighment.net_kg if d.weighment else "", f"{d.amount:,.2f}",
             ("Send", wa_link(f"Taheri Enterprises\nInvoice {d.invoice_no} dated {d.created:%d %b %Y}\nOrder {d.so.doc_no}, challan {d.doc_no}\nAmount: Rs {d.amount:,.2f}\nVehicle: {d.weighment.gate_pass.vehicle.reg_no if d.weighment else '-'}\nThank you for your business."), "wa")]
            for d in m.Dispatch.objects.select_related("so__customer", "weighment__gate_pass__vehicle").prefetch_related("lines__lot").order_by("-id")[:50]]
    return page(request, "Dispatches", sections=[{"title": "", "headers": ["Dispatch", "Invoice", "Customer", "Lots", "Net kg", "Invoice total", "WhatsApp"], "rows": rows}])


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


# ---------------------------------------------------------------- credit control and receipts
@role_required("Finance", "Sales")
def credit(request):
    held = [[so.doc_no, str(so.customer), so.hold_note, (("Release", f"/credit/{so.pk}/release/") if request.user.is_superuser or request.user.groups.filter(name__in=["Finance", "Management"]).exists() else "")]
            for so in m.SalesOrder.objects.filter(status="credit_hold").select_related("customer")]
    rows = []
    for c in m.Party.objects.filter(kind="customer", active=True).order_by("name"):
        out = svc.customer_outstanding(c)
        lim = c.credit_limit
        rows.append([c.name, f"{lim:,.0f}" if lim is not None else "no limit", f"{out:,.2f}", f"{svc.open_order_value(c):,.2f}",
                     "OVER LIMIT" if lim is not None and out + svc.open_order_value(c) > lim else "",
                     (("Remind", wa_link(f"Dear {c.name}, greetings from Taheri Enterprises. Our records show Rs {out:,.2f} outstanding against your account. Kindly arrange payment at the earliest. Thank you."), "wa") if out > 0 else "")])
    return page(request, "Credit control", sub="Outstanding = dispatch invoices minus receipts. Orders that would breach a customer's credit limit are held.",
                sections=[{"title": "Orders on credit hold", "headers": ["Order", "Customer", "Reason", ""], "rows": held},
                          {"title": "Customer exposure", "headers": ["Customer", "Credit limit", "Outstanding", "Open order value", "Flag", "WhatsApp"], "rows": rows}])


@role_required("Finance")
def credit_release(request, pk):
    so = get_object_or_404(m.SalesOrder, pk=pk, status="credit_hold")
    form = f.ReasonForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            svc.release_credit_hold(request.user, so, form.cleaned_data["reason"])
            messages.success(request, f"{so.doc_no} released.")
            return redirect("credit")
        except ValidationError as e:
            _err(request, e)
    return page(request, f"Release credit hold: {so.doc_no}", sub=f"{so.customer}. {so.hold_note}", forms=[form], submit="Release order")


@role_required("Finance")
def receipts(request):
    form = f.ReceiptForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            svc.record_receipt(d["customer"], d["amount"], d["date"], d["reference"])
            messages.success(request, "Receipt recorded.")
            return redirect("receipts")
        except ValidationError as e:
            _err(request, e)
    rows = [[str(r.date), str(r.customer), f"{r.amount:,.2f}", r.reference, r.source] for r in m.Receipt.objects.select_related("customer").order_by("-date", "-id")[:50]]
    return page(request, "Customer receipts", sub="Final receipt entry is made in Tally; record the reference here (or let the Tally agent import it) so credit control stays current.",
                forms=[form], submit="Record receipt",
                sections=[{"title": "Recent receipts", "headers": ["Date", "Customer", "Amount", "Reference", "Source"], "rows": rows}])


# ---------------------------------------------------------------- costing and expenses
@role_required("Finance", "Production")
def costing(request):
    rows = []
    for b in m.ProductionBatch.objects.select_related("order__recipe__product").exclude(output_kg=0).order_by("-id")[:50]:
        c = svc.batch_cost(b)
        rate = svc.avg_selling_rate(b.order.recipe.product)
        margin = f"{rate - c['per_kg']:,.2f}" if rate is not None else "-"
        rows.append([(b.batch_no, f"/batches/{b.pk}/"), str(b.order.recipe.product), f"{b.output_kg:,.0f}", f"{c['material']:,.0f}", f"{c['packaging']:,.0f}", f"{c['conversion']:,.0f}",
                     f"{c['per_kg']:,.2f}", f"{c['per_mt']:,.0f}", f"{rate:,.2f}" if rate is not None else "-", margin])
    cs = m.CostSetting.get()
    return page(request, "Batch costing", sub=f"Provisional. Material uses the PO rate, else the item's standard cost. Conversion {cs.conversion_cost_per_kg}/kg and bag cost {cs.bag_cost} are set in Admin, Cost settings. Margin = average order rate minus cost per kg.",
                sections=[{"title": "", "headers": ["Batch", "Product", "Output kg", "Material", "Packaging", "Conversion", "Cost/kg", "Cost/MT", "Avg sell/kg", "Margin/kg"], "rows": rows}])


@role_required("Finance")
def expenses(request):
    form = f.ExpenseForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        e = form.save(commit=False)
        e.created_by = request.user
        e.save()
        messages.success(request, "Expense recorded.")
        return redirect("expenses")
    by_head = [[dict(m.Expense.HEADS)[r["head"]], f"{r['t']:,.2f}"] for r in m.Expense.objects.values("head").annotate(t=Sum("amount")).order_by("head")]
    rows = [[str(e.date), e.get_head_display(), f"{e.amount:,.2f}", e.cost_centre, e.note, str(e.created_by or "")] for e in m.Expense.objects.select_related("created_by").order_by("-date", "-id")[:50]]
    return page(request, "Expenses", forms=[form], submit="Record expense",
                sections=[{"title": "Totals by head", "headers": ["Head", "Amount"], "rows": by_head},
                          {"title": "Recent expenses", "headers": ["Date", "Head", "Amount", "Cost centre", "Note", "By"], "rows": rows}])


# ---------------------------------------------------------------- physical stock counts
@role_required("Stores")
def counts(request):
    form = f.StartCountForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            c = svc.start_count(request.user, form.cleaned_data["location"])
            messages.success(request, f"{c.doc_no} started with {c.lines.count()} lots. Book quantities are frozen.")
            return redirect("count_detail", pk=c.pk)
        except ValidationError as e:
            _err(request, e)
    rows = [[(c.doc_no, f"/counts/{c.pk}/"), str(c.location), c.status, str(c.created_by or ""), str(c.approved_by or "")] for c in m.StockCount.objects.select_related("location", "created_by", "approved_by").order_by("-id")[:30]]
    return page(request, "Physical stock counts", sub="Start a count for a location, enter the counted quantities, then a different user approves the variances.",
                forms=[form], submit="Start count", sections=[{"title": "Counts", "headers": ["Count", "Location", "Status", "Started by", "Approved by"], "rows": rows}])


@role_required("Stores")
def count_detail(request, pk):
    count = get_object_or_404(m.StockCount.objects.select_related("location"), pk=pk)
    lines = list(count.lines.select_related("lot__item"))
    Lines = formset_factory(f.CountLineForm, extra=0)
    initial = [{"line_id": l.pk, "actual_kg": l.actual_kg} for l in lines]
    fs = Lines(request.POST or None, initial=initial)
    if request.method == "POST" and count.status == "open" and fs.is_valid():
        actuals = {c.cleaned_data["line_id"]: c.cleaned_data["actual_kg"] for c in fs if c.cleaned_data.get("line_id")}
        try:
            svc.submit_count(count, actuals)
            messages.success(request, f"{count.doc_no} submitted for approval.")
            return redirect("count_detail", pk=pk)
        except ValidationError as e:
            _err(request, e)
    table = [[(l.lot.lot_no, f"/lots/{l.lot_id}/"), l.lot.item.name, f"{l.book_kg:,.3f}", "" if l.actual_kg is None else f"{l.actual_kg:,.3f}",
              "" if l.variance_kg is None else f"{l.variance_kg:+,.3f}"] for l in lines]
    sections = [{"title": f"{count.doc_no} at {count.location} ({count.status})", "headers": ["Lot", "Item", "Book kg", "Counted kg", "Variance"], "rows": table}]
    if count.status == "open":
        lbl = {l.pk: f"{l.lot.lot_no} {l.lot.item.name} (book {l.book_kg} kg)" for l in lines}
        for fm in fs:
            fm.fields["actual_kg"].label = lbl.get(fm.initial.get("line_id"), "Counted kg")
        return page(request, count.doc_no, sub="Enter the physically counted kg for every lot.", forms=[fs], submit="Submit count", sections=sections)
    if count.status == "submitted":
        can_approve = request.user.is_superuser or request.user.groups.filter(name="Management").exists()
        if can_approve and request.method == "POST":
            try:
                svc.approve_count(request.user, count)
                messages.success(request, f"{count.doc_no} approved; adjustments posted.")
                return redirect("count_detail", pk=pk)
            except ValidationError as e:
                _err(request, e)
        return page(request, count.doc_no, sub="Awaiting approval by a manager other than the person who started the count." if can_approve else "Submitted. Waiting for a manager to approve.",
                    forms=[forms.Form()] if can_approve else [], submit="Approve and post adjustments", sections=sections)
    return page(request, count.doc_no, sub="Approved; adjustments posted to the stock ledger.", sections=sections)


# ---------------------------------------------------------------- Tally agent: receipts import
@csrf_exempt
def agent_receipts(request):
    """Agent posts customer receipts read from Tally: [{customer, amount, date, reference}]. Idempotent by reference."""
    if request.method != "POST" or not _agent_ok(request):
        return JsonResponse({"error": "unauthorized"}, status=401)
    imported, skipped, unknown = 0, 0, []
    for r in json.loads(request.body or "[]"):
        cust = m.Party.objects.filter(kind="customer").filter(Q(tally_ledger_ref=r.get("customer")) | Q(name=r.get("customer"))).first()
        if not cust:
            unknown.append(r.get("customer"))
            continue
        try:
            svc.record_receipt(cust, r["amount"], r["date"], r["reference"], source="tally")
            imported += 1
        except ValidationError:
            skipped += 1
    return JsonResponse({"imported": imported, "skipped": skipped, "unknown_customers": unknown})


# ---------------------------------------------------------------- purchase orders
def _is_mgr(user, *groups):
    return user.is_superuser or user.groups.filter(name__in=set(groups) | {"Management"}).exists()


@role_required("Purchase", "Finance")
def purchase(request):
    form = f.POForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            po = svc.create_po(request.user, d["supplier"], d["item"], d["qty_kg"], d["rate"], d["terms"], d["zero_cost"])
            messages.success(request, f"{po.doc_no} created as draft. Someone else must approve it before receipt.")
            return redirect("purchase_detail", pk=po.pk)
        except ValidationError as e:
            _err(request, e)
    rows = []
    for po in m.PurchaseOrder.objects.select_related("supplier").prefetch_related("lines__item").order_by("-id")[:40]:
        ln = po.lines.first()
        rows.append([(po.doc_no, f"/purchase/{po.pk}/"), str(po.supplier), ln.item.name if ln else "", f"{ln.qty_kg:,.0f}" if ln else "", f"{ln.rate}" if ln else "",
                     f"{ln.received_kg:,.0f}" if ln else "", po.status,
                     ("Send", wa_link(f"Taheri Enterprises purchase order {po.doc_no}\n{ln.item.name}: {ln.qty_kg:,.0f} kg at Rs {ln.rate}/kg\nPlease confirm supply schedule."), "wa") if ln else ""])
    return page(request, "Purchase orders", sub="A PO must be approved by someone other than its creator before material can be received against it.",
                forms=[form], submit="Create purchase order",
                sections=[{"title": "Orders", "headers": ["PO", "Supplier", "Material", "Ordered kg", "Rate", "Received kg", "Status", "WhatsApp"], "rows": rows}])


@role_required("Purchase", "Finance")
def purchase_detail(request, pk):
    po = get_object_or_404(m.PurchaseOrder.objects.select_related("supplier", "created_by", "approved_by"), pk=pk)
    lines = [[l.item.name, f"{l.qty_kg:,.0f}", f"{l.rate}", f"{l.received_kg:,.0f}"] for l in po.lines.select_related("item")]
    lots = [[(l.lot_no, f"/lots/{l.pk}/"), f"{l.weighment.net_kg:,.0f}" if l.weighment else "", QC_TAG[l.qc_status]] for l in po.lot_set.select_related("weighment")]
    info = [["Supplier", str(po.supplier)], ["Status", po.status], ["Created by", str(po.created_by or "-")], ["Approved by", str(po.approved_by or "-")],
            ["Payable so far (QC-released x rate less claims)", f"{svc.po_expected_amount(po):,.2f}"]]
    sections = [{"title": "", "headers": ["", ""], "rows": info}, {"title": "Lines", "headers": ["Material", "Ordered kg", "Rate", "Received kg"], "rows": lines},
                {"title": "Receipts against this PO", "headers": ["Lot", "Net kg", "QC"], "rows": lots}]
    if po.status == "draft":
        can = _is_mgr(request.user, "Finance")
        if can and request.method == "POST":
            try:
                svc.approve_po(request.user, po)
                messages.success(request, f"{po.doc_no} approved.")
                return redirect("purchase_detail", pk=pk)
            except ValidationError as e:
                _err(request, e)
        return page(request, po.doc_no, sub="Draft: awaiting approval." if can else "Draft: waiting for Finance or Management to approve.",
                    forms=[forms.Form()] if can else [], submit="Approve purchase order", sections=sections)
    return page(request, po.doc_no, sections=sections)


# ---------------------------------------------------------------- supplier claims and bills
@role_required("Purchase", "QC", "Stores")
def claims(request):
    form = f.ClaimForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            c = svc.raise_claim(request.user, d["lot"], d["claim_type"], d["qty_kg"], d["amount"], d["note"])
            messages.success(request, f"Claim of {c.amount:,.2f} raised against {c.lot.supplier}.")
            return redirect("claims")
        except ValidationError as e:
            _err(request, e)
    rows = [[(str(c.pk), f"/claims/{c.pk}/"), str(c.lot.supplier), c.lot.lot_no, c.get_claim_type_display(), f"{c.qty_kg:,.0f}", f"{c.amount:,.2f}", c.status]
            for c in m.SupplierClaim.objects.select_related("lot__supplier").order_by("-id")[:50]]
    return page(request, "Supplier claims", sub="Deductions are subtracted from the payable amount when the supplier's bill is verified.",
                forms=[form], submit="Raise claim",
                sections=[{"title": "Claims", "headers": ["#", "Supplier", "Lot", "Type", "Kg", "Amount", "Status"], "rows": rows}])


@role_required("Finance")
def claim_detail(request, pk):
    c = get_object_or_404(m.SupplierClaim.objects.select_related("lot__supplier"), pk=pk)
    if request.method == "POST" and c.status == "open":
        try:
            svc.claim_status(request.user, c, "settled" if "settle" in request.POST else "cancelled")
            messages.success(request, "Claim updated.")
            return redirect("claims")
        except ValidationError as e:
            _err(request, e)
    info = [["Supplier", str(c.lot.supplier)], ["Lot", c.lot.lot_no], ["Type", c.get_claim_type_display()], ["Quantity", f"{c.qty_kg} kg"],
            ["Amount", f"{c.amount:,.2f}"], ["Note", c.note], ["Status", c.status]]
    return page(request, f"Claim #{c.pk}", sections=[{"title": "", "headers": ["", ""], "rows": info}],
                buttons=[("settle", "Mark settled"), ("cancel", "Cancel claim")] if c.status == "open" else [])


@role_required("Finance", "Purchase")
def bills(request):
    form = f.BillForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            b = svc.verify_bill(request.user, d["supplier"], d["bill_no"], d["bill_date"], d["po"], d["amount"])
            (messages.success if b.status == "matched" else messages.warning)(request, f"Bill {b.bill_no}: {b.get_status_display()}. {b.note}")
            return redirect("bills")
        except ValidationError as e:
            _err(request, e)
    rows = [[(b.bill_no, f"/bills/{b.pk}/"), str(b.supplier), b.po.doc_no, f"{b.amount:,.2f}", f"{b.expected_amount:,.2f}", b.get_status_display()]
            for b in m.PurchaseBill.objects.select_related("supplier", "po").order_by("-id")[:50]]
    return page(request, "Supplier bill verification", sub="Three-way match: PO rate x QC-released received kg, less claims, against the bill (1% tolerance). Matched bills are queued to Tally.",
                forms=[form], submit="Verify bill",
                sections=[{"title": "Bills", "headers": ["Bill", "Supplier", "PO", "Bill amount", "Payable per ERP", "Status"], "rows": rows}])


@role_required("Finance")
def bill_detail(request, pk):
    b = get_object_or_404(m.PurchaseBill.objects.select_related("supplier", "po", "created_by", "decided_by"), pk=pk)
    info = [["Supplier", str(b.supplier)], ["PO", b.po.doc_no], ["Bill amount", f"{b.amount:,.2f}"], ["Payable per ERP", f"{b.expected_amount:,.2f}"],
            ["Difference", f"{b.amount - b.expected_amount:+,.2f}"], ["Status", b.get_status_display()], ["Entered by", str(b.created_by or "")], ["Decided by", str(b.decided_by or "")], ["Note", b.note]]
    sections = [{"title": "", "headers": ["", ""], "rows": info}]
    if b.status == "mismatch":
        form = f.BillDecisionForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            try:
                svc.decide_bill(request.user, b, form.cleaned_data["decision"] == "approve", form.cleaned_data["reason"])
                messages.success(request, "Decision recorded.")
                return redirect("bills")
            except ValidationError as e:
                _err(request, e)
        return page(request, f"Bill {b.bill_no}", sub="Mismatch: decide as an exception.", forms=[form], submit="Record decision", sections=sections)
    return page(request, f"Bill {b.bill_no}", sections=sections)


# ---------------------------------------------------------------- reports
def _range(request):
    def parse(v):
        try:
            return date.fromisoformat(v)
        except (TypeError, ValueError):
            return None
    return parse(request.GET.get("from")), parse(request.GET.get("to"))


def _r_supplier_quality(d1, d2):
    lots = m.Lot.objects.filter(origin="receipt").select_related("supplier", "weighment")
    if d1: lots = lots.filter(received_on__gte=d1)
    if d2: lots = lots.filter(received_on__lte=d2)
    agg = {}
    for l in lots:
        a = agg.setdefault(str(l.supplier), {"n": 0, "kg": D0, "rel": D0, "rej": D0, "held": D0, "claims": D0})
        kg = l.weighment.net_kg if l.weighment else D0
        a["n"] += 1; a["kg"] += kg
        if l.qc_status == "released": a["rel"] += kg
        elif l.qc_status == "rejected": a["rej"] += kg
        elif l.qc_status in ("held", "quarantine"): a["held"] += kg
    for c in m.SupplierClaim.objects.exclude(status="cancelled").select_related("lot__supplier"):
        if str(c.lot.supplier) in agg: agg[str(c.lot.supplier)]["claims"] += c.amount
    rows = [[k, a["n"], f"{a['kg']:,.0f}", f"{a['rel']:,.0f}", f"{a['rej']:,.0f}", f"{a['held']:,.0f}",
             f"{(a['rej'] / a['kg'] * 100) if a['kg'] else 0:.1f}%", f"{a['claims']:,.2f}"] for k, a in sorted(agg.items())]
    return ["Supplier", "Lots", "Received kg", "Released kg", "Rejected kg", "Held/pending kg", "Reject %", "Claims"], rows


def _r_yield(d1, d2):
    qs = m.ProductionBatch.objects.exclude(output_kg=0).select_related("order__recipe__product")
    if d1: qs = qs.filter(created__date__gte=d1)
    if d2: qs = qs.filter(created__date__lte=d2)
    agg = {}
    for b in qs:
        a = agg.setdefault(b.order.recipe.product.name, {"n": 0, "i": D0, "o": D0, "r": D0, "l": D0, "v": 0})
        a["n"] += 1; a["i"] += b.input_kg; a["o"] += b.output_kg; a["r"] += b.reject_kg; a["l"] += b.process_loss_kg; a["v"] += int(b.variance_flag)
    rows = [[k, a["n"], f"{a['i']:,.0f}", f"{a['o']:,.0f}", f"{a['r']:,.0f}", f"{a['l']:,.0f}", f"{(a['o'] / a['i'] * 100) if a['i'] else 0:.1f}%", a["v"]] for k, a in sorted(agg.items())]
    return ["Product", "Batches", "Input kg", "Output kg", "Rejected kg", "Process loss kg", "Yield", "Variance flags"], rows


def _r_sales_customer(d1, d2):
    qs = m.Dispatch.objects.select_related("so__customer").prefetch_related("lines")
    if d1: qs = qs.filter(created__date__gte=d1)
    if d2: qs = qs.filter(created__date__lte=d2)
    agg = {}
    for dc in qs:
        a = agg.setdefault(dc.so.customer, {"n": 0, "kg": D0, "amt": D0})
        a["n"] += 1; a["kg"] += sum((l.qty_kg for l in dc.lines.all()), D0); a["amt"] += dc.amount
    rows = [[str(c), a["n"], f"{a['kg']:,.0f}", f"{a['amt']:,.2f}", f"{svc.customer_outstanding(c):,.2f}"] for c, a in sorted(agg.items(), key=lambda x: str(x[0]))]
    return ["Customer", "Dispatches", "Dispatched kg", "Invoiced", "Outstanding (all time)"], rows


def _r_stock_ageing(d1, d2):
    today = date.today()
    agg = (m.StockLedger.objects.values("lot_id").annotate(q=Sum("qty_kg")).exclude(q__lte=0))
    lots = {l.pk: l for l in m.Lot.objects.filter(pk__in=[a["lot_id"] for a in agg]).select_related("item")}
    rows = sorted(([lots[a["lot_id"]].lot_no, lots[a["lot_id"]].item.name, QC_TAG[lots[a["lot_id"]].qc_status], str(lots[a["lot_id"]].received_on),
                    (today - lots[a["lot_id"]].received_on).days, f"{a['q']:,.0f}"] for a in agg), key=lambda r: -r[4])
    return ["Lot", "Item", "QC status", "Received", "Age (days)", "On hand kg"], rows


def _r_sustainability(d1, d2):
    lots = m.Lot.objects.filter(origin="receipt").select_related("weighment")
    batches = m.ProductionBatch.objects.all()
    if d1: lots, batches = lots.filter(received_on__gte=d1), batches.filter(created__date__gte=d1)
    if d2: lots, batches = lots.filter(received_on__lte=d2), batches.filter(created__date__lte=d2)
    received = sum((l.weighment.net_kg for l in lots if l.weighment), D0)
    rejected = sum((l.weighment.net_kg for l in lots if l.weighment and l.qc_status == "rejected"), D0)
    agg = batches.aggregate(i=Sum("input_kg"), o=Sum("output_kg"), r=Sum("reject_kg"), l=Sum("process_loss_kg"))
    inp, out, rej, loss = (agg[k] or D0 for k in ("i", "o", "r", "l"))
    diverted = out
    rows = [["Food by-product received (recorded weighment)", f"{received:,.0f} kg"], ["Rejected at QC (not used as feed)", f"{rejected:,.0f} kg"],
            ["Processed in production batches", f"{inp:,.0f} kg"], ["Finished feed produced", f"{out:,.0f} kg"], ["Rejected in production", f"{rej:,.0f} kg"],
            ["Process loss", f"{loss:,.0f} kg"], ["Waste turned into feed (finished output)", f"{diverted:,.0f} kg"],
            ["Share of received material turned into feed", f"{(diverted / received * 100) if received else 0:.1f}%"]]
    return ["Measure", "Value"], rows


D0 = Decimal("0")
REPORTS = {
    "supplier-quality": ("Supplier receipts and quality", _r_supplier_quality, "Received, released, rejected and held kg by supplier, with claims."),
    "yield": ("Production yield by product", _r_yield, "Input, output, loss and yield per product."),
    "sales-customer": ("Sales and outstanding by customer", _r_sales_customer, "Dispatched quantity, invoiced value and current outstanding."),
    "stock-ageing": ("Stock ageing", _r_stock_ageing, "Every lot with stock on hand, oldest first."),
    "sustainability": ("Sustainability: food waste turned into feed", _r_sustainability, "Based only on recorded weighments and batch weights, not estimates."),
}


@login_required
def reports(request):
    rows = [[(title, f"/reports/{slug}/"), desc] for slug, (title, _, desc) in REPORTS.items()]
    return page(request, "Report centre", sub="Open a report, filter by date where it applies, and export to CSV (opens in Excel).",
                sections=[{"title": "", "headers": ["Report", "What it shows"], "rows": rows}])


@login_required
def report_view(request, slug):
    if slug not in REPORTS:
        from django.http import Http404
        raise Http404
    title, fn, desc = REPORTS[slug]
    d1, d2 = _range(request)
    headers, rows = fn(d1, d2)
    if request.GET.get("format") == "csv":
        from django.http import HttpResponse
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{slug}.csv"'
        w = csv.writer(resp)
        w.writerow(headers)
        w.writerows(rows)
        return resp
    rng = f" ({d1 or 'start'} to {d2 or 'today'})" if (d1 or d2) else ""
    return page(request, title + rng, sub=desc, sections=[{"title": "", "headers": headers, "rows": rows}],
                daterange={"from": d1.isoformat() if d1 else "", "to": d2.isoformat() if d2 else "", "csv": True})


# ---------------------------------------------------------------- tax invoice
@role_required("Dispatch", "Sales", "Finance")
def invoice(request, pk):
    dc = get_object_or_404(m.Dispatch.objects.select_related("so__customer", "weighment__gate_pass__vehicle"), pk=pk)
    cs = m.CostSetting.get()
    cust = dc.so.customer
    head = [["Seller", f"{cs.company_name}. {cs.company_address}"], ["Seller GSTIN / state", f"{cs.company_gstin or 'not set'} / {cs.company_state_code}"],
            ["Buyer", f"{cust.name}. {cust.address}"], ["Buyer GSTIN / state", f"{cust.gstin or 'not set'} / {cust.state_code or 'not set'}"],
            ["Invoice no. / date", f"{dc.invoice_no} / {dc.created.strftime('%d %b %Y')}"], ["Delivery challan / order", f"{dc.doc_no} / {dc.so.doc_no}"],
            ["Vehicle", dc.weighment.gate_pass.vehicle.reg_no if dc.weighment else ""]]
    lines = []
    for l in dc.lines.select_related("lot__item"):
        sol = dc.so.lines.filter(item=l.lot.item).first()
        rate = sol.rate_per_kg if sol else Decimal("0")
        lines.append([l.lot.item.name, l.lot.item.hsn, l.lot.lot_no, l.bags, f"{l.qty_kg:,.3f}", f"{rate}", f"{l.qty_kg * rate:,.2f}", f"{l.lot.item.gst_rate_pct}%"])
    tax = [["Taxable value", f"{dc.taxable_value:,.2f}"], ["CGST", f"{dc.cgst:,.2f}"], ["SGST", f"{dc.sgst:,.2f}"], ["IGST", f"{dc.igst:,.2f}"], ["Invoice total", f"{dc.amount:,.2f}"]]
    return page(request, f"Tax invoice {dc.invoice_no}", sub="Use the browser's print function; menus are hidden when printing.",
                sections=[{"title": "", "actions": [("print", "Print invoice", ""), ("wa", "Send on WhatsApp", wa_link(f"Taheri Enterprises\nTax invoice {dc.invoice_no} dated {dc.created:%d %b %Y}\nAmount: Rs {dc.amount:,.2f}\nOrder {dc.so.doc_no}"))]},
                          {"title": "", "headers": ["", ""], "rows": head},
                          {"title": "Items", "headers": ["Item", "HSN", "Lot", "Bags", "Qty kg", "Rate/kg", "Taxable", "GST"], "rows": lines},
                          {"title": "Tax summary", "headers": ["", "Amount"], "rows": tax}])


# ---------------------------------------------------------------- maintenance
@role_required("Maintenance", "Production")
def maintenance(request):
    form = f.BreakdownForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            o = svc.log_breakdown(request.user, form.cleaned_data["asset"], form.cleaned_data["description"])
            messages.warning(request, f"{o.doc_no} logged for {o.asset}.")
            return redirect("maintenance")
        except ValidationError as e:
            _err(request, e)
    k = svc.maintenance_kpis()
    kp = [["Open breakdowns", k["open_breakdowns"]], ["Breakdowns closed (30 days)", k["breakdowns"]], ["Downtime hours (30 days)", f"{k['downtime_hours']}"],
          ["Mean time to repair (hours)", f"{k['mttr_hours']}"], ["Preventive tasks overdue", len(k["overdue_pm"])]]
    opened = [[(o.doc_no, f"/maintenance/{o.pk}/"), str(o.asset), o.description, o.opened_at.strftime("%d %b %H:%M")]
              for o in m.MaintenanceOrder.objects.filter(closed_at__isnull=True).select_related("asset").order_by("opened_at")]
    today = date.today()
    pm = [[(f"{p.asset.code} {p.task}", f"/maintenance/pm/{p.pk}/"), str(p.next_due), "OVERDUE" if p.next_due < today else ""]
          for p in sorted(m.PMSchedule.objects.select_related("asset"), key=lambda p: p.next_due)[:20]]
    hist = [[o.doc_no, str(o.asset), o.kind, o.description[:50], f"{o.downtime_hours}", o.technician] for o in m.MaintenanceOrder.objects.filter(closed_at__isnull=False).select_related("asset").order_by("-closed_at")[:15]]
    return page(request, "Maintenance", sub="Log a fault when a machine stops; close it when repaired. Closed breakdowns give downtime hours.",
                forms=[form], submit="Log breakdown",
                sections=[{"title": "Last 30 days", "headers": ["Measure", "Value"], "rows": kp},
                          {"title": "Open work orders", "headers": ["Order", "Asset", "Fault", "Logged"], "rows": opened},
                          {"title": "Preventive maintenance schedule", "headers": ["Task", "Next due", ""], "rows": pm},
                          {"title": "Recent history", "headers": ["Order", "Asset", "Type", "Description", "Downtime h", "Technician"], "rows": hist}])


@role_required("Maintenance")
def maintenance_close(request, pk):
    o = get_object_or_404(m.MaintenanceOrder.objects.select_related("asset"), pk=pk)
    form = f.CloseMaintenanceForm(request.POST or None)
    if request.method == "POST" and form.is_valid() and o.is_open:
        d = form.cleaned_data
        try:
            svc.close_maintenance(request.user, o, d["action_taken"], d["technician"], d["spares_note"], d["cost"] or 0)
            messages.success(request, f"{o.doc_no} closed. Downtime {o.downtime_hours} h.")
            return redirect("maintenance")
        except ValidationError as e:
            _err(request, e)
    info = [["Asset", str(o.asset)], ["Type", o.kind], ["Fault", o.description], ["Logged", o.opened_at.strftime("%d %b %Y %H:%M")]]
    return page(request, o.doc_no, forms=[form] if o.is_open else [], submit="Close work order", sections=[{"title": "", "headers": ["", ""], "rows": info}])


@role_required("Maintenance")
def pm_complete(request, pk):
    p = get_object_or_404(m.PMSchedule.objects.select_related("asset"), pk=pk)
    form = f.CloseMaintenanceForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        svc.complete_pm(request.user, p, d["action_taken"], d["technician"])
        messages.success(request, f"{p.task} recorded; next due {p.next_due}.")
        return redirect("maintenance")
    return page(request, f"Complete: {p.task}", sub=f"{p.asset}. Due {p.next_due}, every {p.every_days} days.", forms=[form], submit="Record as done")


# ---------------------------------------------------------------- quotations
@role_required("Sales")
def quotations(request):
    form = f.QuotationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            q = svc.create_quotation(request.user, d["customer"], d["item"], d["qty_kg"], d["rate_per_kg"], d["valid_until"], d["note"])
            (messages.warning if q.status == "needs_approval" else messages.success)(request, f"{q.doc_no} created: {q.get_status_display()}.")
            return redirect("quotation_detail", pk=q.pk)
        except ValidationError as e:
            _err(request, e)
    rows = [[(q.doc_no, f"/quotations/{q.pk}/"), str(q.customer), q.item.name, f"{q.qty_kg:,.0f}", f"{q.rate_per_kg}", str(q.valid_until), q.get_status_display(),
             ("Send", wa_link(f"Taheri Enterprises quotation {q.doc_no}\n{q.item.name}: {q.qty_kg:,.0f} kg at Rs {q.rate_per_kg}/kg\nValid until {q.valid_until:%d %b %Y}"), "wa")]
            for q in m.Quotation.objects.select_related("customer", "item").order_by("-id")[:40]]
    return page(request, "Quotations", sub="A quote more than the allowed discount below list price needs approval from someone other than its creator.",
                forms=[form], submit="Create quotation",
                sections=[{"title": "Quotations", "headers": ["Quote", "Customer", "Item", "Kg", "Rate/kg", "Valid until", "Status", "WhatsApp"], "rows": rows}])


@role_required("Sales")
def quotation_detail(request, pk):
    q = get_object_or_404(m.Quotation.objects.select_related("customer", "item", "so", "created_by", "approved_by"), pk=pk)
    if request.method == "POST":
        try:
            if "convert" in request.POST:
                so = svc.convert_quotation(request.user, q)
                messages.success(request, f"Converted to {so.doc_no}" + (" (on credit hold)." if so.status == "credit_hold" else "."))
            elif _is_mgr(request.user):
                svc.decide_quotation(request.user, q, "approve" in request.POST)
                messages.success(request, "Decision recorded.")
            else:
                raise ValidationError("Only Management can approve discounted quotations.")
            return redirect("quotation_detail", pk=pk)
        except ValidationError as e:
            _err(request, e)
    info = [["Customer", str(q.customer)], ["Item", q.item.name], ["Quantity", f"{q.qty_kg} kg"], ["Rate", f"{q.rate_per_kg} per kg (list {q.item.list_price_per_kg})"],
            ["Valid until", str(q.valid_until)], ["Status", q.get_status_display()], ["Created by", str(q.created_by or "")], ["Approved by", str(q.approved_by or "")],
            ["Order", q.so.doc_no if q.so else ""]]
    buttons = []
    if q.status == "needs_approval" and _is_mgr(request.user):
        buttons = [("approve", "Approve"), ("reject", "Reject")]
    elif q.status == "approved":
        buttons = [("convert", "Convert to sales order")]
    return page(request, q.doc_no, buttons=buttons, sections=[{"title": "", "headers": ["", ""], "rows": info}])


# ---------------------------------------------------------------- customer returns and credit notes
@role_required("Sales", "Dispatch", "QC", "Finance")
def returns(request):
    form = f.ReturnForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            r = svc.register_return(request.user, d["dispatch"], d["lot"], d["qty_kg"], d["reason"])
            messages.success(request, f"{r.doc_no} registered. QC must decide before anything returns to stock.")
            return redirect("returns")
        except ValidationError as e:
            _err(request, e)
    rows = [[(r.doc_no, f"/returns/{r.pk}/"), r.dispatch.doc_no, str(r.dispatch.so.customer), r.lot.lot_no, f"{r.qty_kg:,.0f}", r.reason[:40], r.get_status_display(), r.get_decision_display()]
            for r in m.SalesReturn.objects.select_related("dispatch__so__customer", "lot").order_by("-id")[:40]]
    return page(request, "Customer returns and complaints", forms=[form], submit="Register return",
                sections=[{"title": "Returns", "headers": ["Return", "Dispatch", "Customer", "Lot", "Kg", "Reason", "Status", "QC decision"], "rows": rows}])


@role_required("QC", "Finance", "Sales")
def return_detail(request, pk):
    r = get_object_or_404(m.SalesReturn.objects.select_related("dispatch__so__customer", "lot"), pk=pk)
    info = [["Dispatch / invoice", f"{r.dispatch.doc_no} / {r.dispatch.invoice_no}"], ["Customer", str(r.dispatch.so.customer)], ["Lot", f"{r.lot.lot_no} ({r.lot.qc_status})"],
            ["Quantity", f"{r.qty_kg} kg"], ["Reason", r.reason], ["Status", r.get_status_display()], ["QC decision", f"{r.get_decision_display()}. {r.decision_note}"]]
    sections = [{"title": "", "headers": ["", ""], "rows": info}]
    if hasattr(r, "creditnote"):
        cn = r.creditnote
        sections.append({"title": f"Credit note {cn.doc_no}", "headers": ["Taxable", "CGST", "SGST", "IGST", "Total"], "rows": [[f"{cn.taxable_value:,.2f}", f"{cn.cgst:,.2f}", f"{cn.sgst:,.2f}", f"{cn.igst:,.2f}", f"{cn.amount:,.2f}"]]})
    is_qc, is_fin = _is_mgr(request.user, "QC"), _is_mgr(request.user, "Finance")
    if r.status == "registered" and is_qc:
        form = f.ReturnDecisionForm(request.POST or None)
        if request.method == "POST" and form.is_valid():
            d = form.cleaned_data
            try:
                svc.decide_return(request.user, r, d["decision"], d["note"], d["location"])
                messages.success(request, "QC decision recorded.")
                return redirect("return_detail", pk=pk)
            except ValidationError as e:
                _err(request, e)
        return page(request, r.doc_no, sub="QC decision: nothing returns to stock unless you choose restock.", forms=[form], submit="Record decision", sections=sections)
    if r.status == "decided" and r.decision != "replace" and is_fin:
        if request.method == "POST":
            try:
                cn = svc.issue_credit_note(request.user, r)
                messages.success(request, f"Credit note {cn.doc_no} for {cn.amount:,.2f} issued and queued for Tally.")
                return redirect("return_detail", pk=pk)
            except ValidationError as e:
                _err(request, e)
        return page(request, r.doc_no, buttons=[("issue", "Issue credit note")], sections=sections)
    return page(request, r.doc_no, sections=sections)


@role_required("Stores", "QC", "Purchase")
def supplier_returns(request):
    form = f.SupplierReturnForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            svc.return_rejected_material(request.user, d["lot"], d["qty_kg"], d["mode"], d["note"], d["location"])
            messages.success(request, "Recorded; stock reduced.")
            return redirect("supplier_returns")
        except ValidationError as e:
            _err(request, e)
    rows = [[str(x.created.date()), x.lot.lot_no, str(x.lot.supplier), f"{x.qty_kg:,.0f}", x.get_mode_display(), x.note] for x in m.SupplierReturn.objects.select_related("lot__supplier").order_by("-id")[:30]]
    return page(request, "Return or dispose of rejected material", sub="Only rejected or held supplier lots. Raise a claim separately if money is to be recovered.",
                forms=[form], submit="Record", sections=[{"title": "History", "headers": ["Date", "Lot", "Supplier", "Kg", "Mode", "Note"], "rows": rows}])


# ---------------------------------------------------------------- demo data loader
DEMO_DAYS = 60
DEMO_STEP = 5
DEMO_TAIL = 4


def _demo_missing():
    """Finishing sections that a half-finished earlier load left empty."""
    return [n for n, ok in [("Maintenance", m.MaintenanceOrder.objects.exists()), ("Supplier bills", m.PurchaseBill.objects.exists()),
                            ("Quotations", m.Quotation.objects.exists()), ("Customer returns", m.SalesReturn.objects.exists())] if not ok]


@role_required()
def demo_data(request):
    has = m.Grn.objects.exists()
    miss = _demo_missing() if has and User.objects.filter(username="demo.purchase").exists() else []
    return render(request, "erp/demo_data.html", {"empty": not has, "missing": miss, "days": DEMO_DAYS})


@role_required()
def demo_data_step(request):
    """Loads the demonstration history in small slices so each request stays within serverless time limits."""
    from django.core.management import call_command
    if request.method != "POST":
        return JsonResponse({"error": "POST only"}, status=405)
    try:
        start, tail = int(request.POST.get("from_back", DEMO_DAYS)), int(request.POST.get("tail", 0))
    except ValueError:
        return JsonResponse({"error": "bad step"}, status=400)
    has = m.Grn.objects.exists()
    if tail:  # finishing parts; also used to complete a half-finished load
        if not has or not User.objects.filter(username="demo.purchase").exists():
            return JsonResponse({"error": "There is no demo history to complete."}, status=409)
        call_command("seed_history", tail=tail, verbosity=0)
        done = tail >= DEMO_TAIL
        return JsonResponse({"done": done, "next": None if done else 0, "next_tail": None if done else tail + 1,
                             "percent": 100 if done else 80 + tail * 5})
    if start >= DEMO_DAYS and has:
        return JsonResponse({"error": "This system already has transactions, so demo data was not loaded."}, status=409)
    if start < DEMO_DAYS and not has:
        return JsonResponse({"error": "Start again from the beginning."}, status=409)
    if start >= DEMO_DAYS:
        call_command("seed_demo", verbosity=0)
    end = 0 if start == 0 else max(start - DEMO_STEP, 1)
    call_command("seed_history", from_back=start, to_back=end, no_tail=True, verbosity=0)
    if end == 0:
        return JsonResponse({"done": False, "next": 0, "next_tail": 1, "percent": 80})
    return JsonResponse({"done": False, "next": end - 1 if end > 1 else 0, "next_tail": 0, "percent": round((DEMO_DAYS - end) * 80 / DEMO_DAYS)})
