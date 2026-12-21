"""Business operations. All state changes go through here so rules are enforced in one place."""
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from . import models as m

D = Decimal


def gst_split(taxable, rate_pct, seller_state, buyer_state):
    """Returns (cgst, sgst, igst). Same state: CGST+SGST halves; different state: IGST. No GST charged at 0%."""
    taxable, rate_pct = D(taxable), D(rate_pct)
    zero = D("0.00")
    if rate_pct <= 0:
        return zero, zero, zero
    if not seller_state or not buyer_state:
        raise ValidationError("GST state code is missing for the company or the customer; it decides CGST/SGST vs IGST.")
    tax = (taxable * rate_pct / 100).quantize(D("0.01"), rounding=ROUND_HALF_UP)   # invoices round half up, not banker's rounding
    if seller_state == buyer_state:
        half = (tax / 2).quantize(D("0.01"), rounding=ROUND_HALF_UP)
        return half, tax - half, zero
    return zero, zero, tax


def stock_on_hand(lot, location=None):
    qs = m.StockLedger.objects.filter(lot=lot)
    if location:
        qs = qs.filter(location=location)
    return qs.aggregate(t=Sum("qty_kg"))["t"] or D("0")


def _post(lot, location, qty, txn, src, user):
    return m.StockLedger.objects.create(lot=lot, location=location, qty_kg=qty, txn_type=txn, src_doc=src, user=user)


# ---------------------------------------------------------------- inbound
@transaction.atomic
def receive_material(user, *, supplier, item, vehicle_reg, driver, gross_kg, tare_kg, location, po=None, supplier_batch=""):
    """Gate-in -> weighment -> GRN -> lot in QUARANTINE -> stock receipt."""
    if not supplier.approved or supplier.kind != "supplier":
        raise ValidationError("Supplier is not approved.")
    if item.item_type != "raw":
        raise ValidationError("Only raw materials can be received through gate entry.")
    if po:
        if po.status not in ("approved", "partial"):
            raise ValidationError(f"{po.doc_no} is not open for receipt (status: {po.status}).")
        if po.supplier_id != supplier.id:
            raise ValidationError("PO belongs to a different supplier.")
    vehicle, _ = m.Vehicle.objects.get_or_create(reg_no=vehicle_reg.strip().upper())
    gp = m.GatePass.objects.create(direction="in", vehicle=vehicle, driver_name=driver, party=supplier,
                                   ref_doc=po.doc_no if po else "")
    w = m.Weighment(gate_pass=gp, gross_kg=D(gross_kg), tare_kg=D(tare_kg))
    w.save()
    lot = m.Lot.objects.create(item=item, origin="receipt", supplier=supplier, po=po, weighment=w,
                               supplier_batch=supplier_batch, qc_status="quarantine")
    grn = m.Grn.objects.create(po=po, weighment=w, lot=lot, received_kg=w.net_kg)
    _post(lot, location, w.net_kg, "receipt", grn.doc_no, user)
    if po:
        line = po.lines.filter(item=item).first()
        if line:
            line.received_kg += w.net_kg
            line.save(update_fields=["received_kg"])
        po.status = "closed" if all(l.received_kg >= l.qty_kg for l in po.lines.all()) else "partial"
        po.save(update_fields=["status"])
    return grn


# ---------------------------------------------------------------- quality
def evaluate(spec, readings):
    results = []
    for p in spec.parameters.all():
        if p.parameter not in readings or readings[p.parameter] in (None, ""):
            raise ValidationError(f"Missing reading: {p.parameter}")
        v = D(str(readings[p.parameter]))
        ok = True
        if p.min_value is not None and v < p.min_value:
            ok = False
        if p.max_value is not None:
            ok = ok and (v < p.max_value if p.max_exclusive else v <= p.max_value)
        results.append((p, v, ok))
    return results


def spec_for(lot):
    stage = "incoming" if lot.origin == "receipt" else "finished"
    spec = m.Spec.objects.filter(item=lot.item, stage=stage, active=True).order_by("-version").first()
    if not spec:
        raise ValidationError(f"No active {stage} specification for {lot.item.name}.")
    return spec


@transaction.atomic
def record_inspection(user, lot, readings, decision, sample_id="", reason=""):
    """QC decision. A lot that fails any parameter can never be released."""
    if lot.qc_status in ("released", "rejected"):
        raise ValidationError(f"{lot.lot_no} is already {lot.qc_status}.")
    if decision not in ("release", "hold", "reject"):
        raise ValidationError("Unknown decision.")
    spec = spec_for(lot)
    results = evaluate(spec, readings)
    if decision == "release" and not all(ok for _, _, ok in results):
        raise ValidationError("Cannot release: one or more parameters are outside specification.")
    if decision in ("hold", "reject") and not reason.strip():
        raise ValidationError("A reason is required to hold or reject a lot.")
    insp = m.Inspection.objects.create(lot=lot, spec=spec, sample_id=sample_id, inspector=user, decision=decision, reason=reason)
    for p, v, ok in results:
        m.InspectionResult.objects.create(inspection=insp, parameter=p.parameter, measured=v, unit=p.unit, passed=ok)
    lot.qc_status = {"release": "released", "hold": "held", "reject": "rejected"}[decision]
    lot.save(update_fields=["qc_status"])
    return insp


# ---------------------------------------------------------------- production
@transaction.atomic
def create_batch(user, order, consumption, *, output_kg, reject_kg, location):
    """consumption: list of (lot, qty_kg). Issues stock, creates output lot (quarantine) and genealogy links."""
    recipe = order.recipe
    if recipe.status != "approved":
        raise ValidationError("Recipe is not approved.")
    if not consumption:
        raise ValidationError("Select at least one source lot.")
    output_kg, reject_kg = D(output_kg), D(reject_kg)
    batch = m.ProductionBatch.objects.create(order=order)
    total_in = D("0")
    for lot, qty in consumption:
        qty = D(qty)
        if qty <= 0:
            raise ValidationError("Quantities must be positive.")
        if lot.item.item_type != "raw":
            raise ValidationError(f"{lot.lot_no} is not a raw material lot.")
        if stock_on_hand(lot) < qty:
            raise ValidationError(f"{lot.lot_no}: only {stock_on_hand(lot)} kg available.")
        m.BatchConsumption.objects.create(batch=batch, lot=lot, qty_kg=qty)  # raises if lot not released
        _post(lot, location, -qty, "prod_issue", batch.batch_no, user)
        total_in += qty
    loss = total_in - output_kg - reject_kg
    if loss < 0:
        raise ValidationError("Output plus rejects exceed input; check the weights.")
    out_lot = m.Lot.objects.create(item=recipe.product, origin="production", qc_status="quarantine")
    _post(out_lot, location, output_kg, "prod_output", batch.batch_no, user)
    bag = recipe.product.bag_kg
    bags = int(output_kg // bag)
    loss_pct = (loss / total_in * 100).quantize(D("0.01"))
    flagged = abs(loss_pct - recipe.expected_loss_pct) > recipe.loss_tolerance_pct
    batch.output_lot, batch.input_kg, batch.output_kg, batch.reject_kg = out_lot, total_in, output_kg, reject_kg
    batch.process_loss_kg, batch.bags, batch.loose_kg = loss, bags, output_kg - bags * bag
    batch.variance_flag = flagged
    batch.variance_note = f"Loss {loss_pct}% vs expected {recipe.expected_loss_pct}% (±{recipe.loss_tolerance_pct})" if flagged else ""
    batch.save()
    if order.status == "planned":
        order.status = "running"
        order.save(update_fields=["status"])
    return batch


# ---------------------------------------------------------------- dispatch
@transaction.atomic
def dispatch_goods(user, so, lines, *, vehicle_reg, driver, tare_kg, gross_kg, location):
    """lines: list of (lot, bags). Weighbridge net must equal bags x bag weight."""
    if so.status == "credit_hold":
        raise ValidationError(f"{so.doc_no} is on credit hold; Finance must release it first.")
    if so.status in ("closed", "cancelled"):
        raise ValidationError("Sales order is not open.")
    vehicle, _ = m.Vehicle.objects.get_or_create(reg_no=vehicle_reg.strip().upper())
    gp = m.GatePass.objects.create(direction="out", vehicle=vehicle, driver_name=driver, party=so.customer, ref_doc=so.doc_no)
    w = m.Weighment(gate_pass=gp, gross_kg=D(gross_kg), tare_kg=D(tare_kg))
    w.save()
    dc = m.Dispatch.objects.create(so=so, gate_pass=gp, weighment=w)
    total_kg, taxable, cgst, sgst, igst = D("0"), D("0"), D("0"), D("0"), D("0")
    cs = m.CostSetting.get()
    for lot, bags in lines:
        if lot.origin != "production":
            raise ValidationError(f"{lot.lot_no} is not a finished-goods lot.")
        qty = lot.item.bag_kg * bags
        if stock_on_hand(lot) < qty:
            raise ValidationError(f"{lot.lot_no}: only {stock_on_hand(lot)} kg in stock.")
        sol = so.lines.filter(item=lot.item).first()
        if not sol:
            raise ValidationError(f"{lot.item.name} is not on {so.doc_no}.")
        if sol.dispatched_kg + qty > sol.qty_kg:
            raise ValidationError(f"Dispatch exceeds ordered quantity for {lot.item.name}.")
        m.DispatchLine.objects.create(dispatch=dc, lot=lot, bags=bags, qty_kg=qty)  # raises if not released
        _post(lot, location, -qty, "dispatch", dc.doc_no, user)
        sol.dispatched_kg += qty
        sol.save(update_fields=["dispatched_kg"])
        total_kg += qty
        line_taxable = (qty * sol.rate_per_kg).quantize(D("0.01"))
        if lot.item.gst_rate_pct > 0 and not lot.item.hsn:
            raise ValidationError(f"{lot.item.name} has no HSN code; it is required on a GST invoice.")
        c, s_, i = gst_split(line_taxable, lot.item.gst_rate_pct, cs.company_state_code, so.customer.state_code)
        taxable += line_taxable
        cgst, sgst, igst = cgst + c, sgst + s_, igst + i
    if w.net_kg != total_kg:
        raise ValidationError(f"Weighbridge net {w.net_kg} kg differs from loaded {total_kg} kg; needs an authorised correction.")
    so.status = "closed" if all(l.dispatched_kg >= l.qty_kg for l in so.lines.all()) else "partial"
    so.save(update_fields=["status"])
    dc.invoice_no = m.next_doc_no("INV")
    dc.taxable_value, dc.cgst, dc.sgst, dc.igst = taxable, cgst, sgst, igst
    dc.amount = taxable + cgst + sgst + igst
    dc.save(update_fields=["invoice_no", "amount", "taxable_value", "cgst", "sgst", "igst"])
    gp.out_time = timezone.now()
    gp.save(update_fields=["out_time"])
    m.TallyOutbox.objects.create(
        erp_doc_type="dispatch", erp_doc_id=dc.pk, voucher_type="Sales",
        payload={"invoice_no": dc.invoice_no, "date": timezone.localdate().isoformat(), "customer": so.customer.name,
                 "customer_ledger": so.customer.tally_ledger_ref or so.customer.name, "amount": str(dc.amount),
                 "taxable": str(taxable), "cgst": str(cgst), "sgst": str(sgst), "igst": str(igst),
                 "narration": f"{dc.doc_no} / {so.doc_no}",
                 "lines": [{"item": l.lot.item.name, "qty_kg": str(l.qty_kg), "lot": l.lot.lot_no} for l in dc.lines.all()]})
    return dc


# ---------------------------------------------------------------- traceability and recall
def trace_back(batch):
    return [(c.lot, c.qty_kg) for c in batch.consumption.select_related("lot", "lot__supplier")]


def trace_forward(lot):
    """Supplier lot -> batches that consumed it -> dispatches of those batches."""
    out = []
    for c in lot.consumed_in.select_related("batch", "batch__output_lot"):
        b = c.batch
        sent = m.DispatchLine.objects.filter(lot=b.output_lot).select_related("dispatch", "dispatch__so__customer")
        out.append((b, list(sent)))
    return out


@transaction.atomic
def recall_batch(user, batch, reason):
    """Hold the batch's output lot and report every dispatch that contains it."""
    if not reason.strip():
        raise ValidationError("A reason is required.")
    lot = batch.output_lot
    lot.qc_status = "held"
    lot.save(update_fields=["qc_status"])
    return list(m.DispatchLine.objects.filter(lot=lot).select_related("dispatch", "dispatch__so__customer"))


# ---------------------------------------------------------------- credit control and receipts
def customer_outstanding(customer):
    """Invoiced via dispatch minus receipts. (Tally stays the book of record; this is the operational view.)"""
    inv = m.Dispatch.objects.filter(so__customer=customer).aggregate(t=Sum("amount"))["t"] or D("0")
    rec = m.Receipt.objects.filter(customer=customer).aggregate(t=Sum("amount"))["t"] or D("0")
    cn = m.CreditNote.objects.filter(customer=customer).aggregate(t=Sum("amount"))["t"] or D("0")
    return inv - rec - cn


def open_order_value(customer, exclude=None):
    total = D("0")
    qs = m.SalesOrder.objects.filter(customer=customer, status__in=["open", "partial"])
    if exclude:
        qs = qs.exclude(pk=exclude.pk)
    for so in qs:
        for l in so.lines.select_related("item"):
            total += max(l.qty_kg - l.dispatched_kg, D("0")) * l.rate_per_kg * (1 + l.item.gst_rate_pct / 100)
    return total


@transaction.atomic
def create_sales_order(user, customer, item, qty_kg, rate_per_kg, customer_po=""):
    """Creates the order; places it on credit hold when exposure would exceed the customer's limit."""
    if customer.kind != "customer":
        raise ValidationError("Not a customer.")
    so = m.SalesOrder.objects.create(customer=customer, customer_po=customer_po)
    m.SalesOrderLine.objects.create(so=so, item=item, qty_kg=D(qty_kg), rate_per_kg=D(rate_per_kg))
    exposure = customer_outstanding(customer) + open_order_value(customer, exclude=so) + D(qty_kg) * D(rate_per_kg) * (1 + item.gst_rate_pct / 100)
    if customer.credit_limit is not None and exposure > customer.credit_limit:
        so.status = "credit_hold"
        so.hold_note = f"Exposure {exposure:,.2f} exceeds credit limit {customer.credit_limit:,.2f}"
        so.save(update_fields=["status", "hold_note"])
    return so


@transaction.atomic
def release_credit_hold(user, so, reason):
    if so.status != "credit_hold":
        raise ValidationError("Order is not on credit hold.")
    if not reason.strip():
        raise ValidationError("A reason is required to release a credit hold.")
    so.status, so.hold_note = "open", f"Released by {user}: {reason}"
    so.save(update_fields=["status", "hold_note"])
    return so


def record_receipt(customer, amount, date, reference, source="manual"):
    amount = D(amount)
    if amount <= 0:
        raise ValidationError("Receipt amount must be positive.")
    try:
        with transaction.atomic():
            return m.Receipt.objects.create(customer=customer, amount=amount, date=date, reference=reference.strip(), source=source)
    except IntegrityError:
        raise ValidationError(f"Receipt {reference} already recorded for {customer}.")


# ---------------------------------------------------------------- batch costing
def batch_cost(batch):
    """Provisional batch cost: material (PO rate, else item standard) + bags + conversion. Per good kg of output."""
    cs = m.CostSetting.get()
    material = D("0")
    for c in batch.consumption.select_related("lot__po", "lot__item"):
        rate = None
        if c.lot.po_id:
            line = c.lot.po.lines.filter(item=c.lot.item).first()
            rate = line.rate if line and line.rate else None
        if rate is None:
            rate = c.lot.item.std_cost_per_kg
        material += c.qty_kg * rate
    packaging = cs.bag_cost * batch.bags
    conversion = batch.output_kg * cs.conversion_cost_per_kg
    total = material + packaging + conversion
    per_kg = (total / batch.output_kg).quantize(D("0.01")) if batch.output_kg else D("0")
    return {"material": material.quantize(D("0.01")), "packaging": packaging.quantize(D("0.01")), "conversion": conversion.quantize(D("0.01")),
            "total": total.quantize(D("0.01")), "per_kg": per_kg, "per_mt": (per_kg * 1000).quantize(D("0.01"))}


def avg_selling_rate(item):
    rows = m.SalesOrderLine.objects.filter(item=item, so__status__in=["open", "partial", "closed"])
    qty = sum((r.qty_kg for r in rows), D("0"))
    return (sum((r.qty_kg * r.rate_per_kg for r in rows), D("0")) / qty).quantize(D("0.01")) if qty else None


# ---------------------------------------------------------------- physical stock count
@transaction.atomic
def start_count(user, location):
    if m.StockCount.objects.filter(location=location, status__in=["open", "submitted"]).exists():
        raise ValidationError("A count for this location is already in progress.")
    count = m.StockCount.objects.create(location=location, created_by=user)
    rows = (m.StockLedger.objects.filter(location=location).values("lot").annotate(q=Sum("qty_kg")).exclude(q=0))
    for r in rows:
        m.StockCountLine.objects.create(count=count, lot_id=r["lot"], book_kg=r["q"])
    if not count.lines.exists():
        raise ValidationError("No stock recorded at this location.")
    return count


@transaction.atomic
def submit_count(count, actuals):
    """actuals: {line_id: Decimal}. All lines must be counted."""
    if count.status != "open":
        raise ValidationError("Count is not open.")
    for line in count.lines.all():
        v = actuals.get(line.pk)
        if v is None:
            raise ValidationError(f"Enter the counted quantity for {line.lot.lot_no}.")
        if D(v) < 0:
            raise ValidationError("Counted quantity cannot be negative.")
        line.actual_kg = D(v)
        line.save(update_fields=["actual_kg"])
    count.status = "submitted"
    count.save(update_fields=["status"])
    return count


@transaction.atomic
def approve_count(user, count):
    """Posts adjustments for variances. The approver must differ from whoever started the count."""
    if count.status != "submitted":
        raise ValidationError("Count has not been submitted.")
    if count.created_by_id == user.id:
        raise ValidationError("A count cannot be approved by the person who started it.")
    for line in count.lines.select_related("lot"):
        diff = line.actual_kg - line.book_kg
        if diff != 0:
            _post(line.lot, count.location, diff, "adjustment", count.doc_no, user)
    count.status, count.approved_by = "approved", user
    count.save(update_fields=["status", "approved_by"])
    return count


# ---------------------------------------------------------------- purchase orders
@transaction.atomic
def create_po(user, supplier, item, qty_kg, rate, terms="", zero_cost=False):
    if supplier.kind != "supplier" or not supplier.approved:
        raise ValidationError("Supplier is not approved.")
    if item.item_type != "raw":
        raise ValidationError("Purchase orders here are for raw materials.")
    if D(qty_kg) <= 0 or D(rate) < 0:
        raise ValidationError("Quantity must be positive and the rate cannot be negative.")
    if D(rate) == 0 and not zero_cost:
        raise ValidationError("A zero rate needs the 'zero-cost collection' box ticked; Finance approves it with the PO.")
    po = m.PurchaseOrder.objects.create(supplier=supplier, terms=terms, zero_cost_approved=bool(zero_cost), created_by=user)
    m.PurchaseOrderLine.objects.create(po=po, item=item, qty_kg=D(qty_kg), rate=D(rate))
    return po


@transaction.atomic
def approve_po(user, po):
    if po.status != "draft":
        raise ValidationError(f"{po.doc_no} is {po.status}, not draft.")
    if po.created_by_id == user.id:
        raise ValidationError("A purchase order cannot be approved by the person who created it.")
    if not po.supplier.approved:
        raise ValidationError("Supplier is no longer approved.")
    if not po.lines.exists():
        raise ValidationError("Purchase order has no lines.")
    po.status, po.approved_by = "approved", user
    po.save(update_fields=["status", "approved_by"])
    return po


# ---------------------------------------------------------------- supplier claims
@transaction.atomic
def raise_claim(user, lot, claim_type, qty_kg, amount, note=""):
    if lot.origin != "receipt" or not lot.supplier_id:
        raise ValidationError("Claims can only be raised against supplier receipt lots.")
    qty_kg, amount = D(qty_kg), D(amount)
    if qty_kg <= 0 or amount <= 0:
        raise ValidationError("Quantity and amount must be positive.")
    if lot.weighment and qty_kg > lot.weighment.net_kg:
        raise ValidationError(f"Claim quantity exceeds the received {lot.weighment.net_kg} kg.")
    return m.SupplierClaim.objects.create(lot=lot, claim_type=claim_type, qty_kg=qty_kg, amount=amount, note=note, created_by=user)


def claim_status(user, claim, new_status):
    if claim.status != "open":
        raise ValidationError("Only open claims can be changed.")
    if new_status not in ("settled", "cancelled"):
        raise ValidationError("Unknown status.")
    claim.status = new_status
    claim.save(update_fields=["status"])
    return claim


# ---------------------------------------------------------------- purchase bill matching (PO vs QC-accepted receipt vs bill)
BILL_TOLERANCE_PCT = D("1")


def po_expected_amount(po):
    """Payable = QC-released received kg x PO rate, minus claim deductions. Rejected, held and quarantined lots are not payable."""
    total = D("0")
    for lot in m.Lot.objects.filter(po=po, qc_status="released").select_related("weighment"):
        line = po.lines.filter(item=lot.item).first()
        if line and lot.weighment:
            total += lot.weighment.net_kg * line.rate
    claims = m.SupplierClaim.objects.filter(lot__po=po).exclude(status="cancelled").aggregate(t=Sum("amount"))["t"] or D("0")
    return (total - claims).quantize(D("0.01"))


def _queue_purchase_voucher(bill):
    m.TallyOutbox.objects.get_or_create(
        erp_doc_type="purchase_bill", erp_doc_id=bill.pk, voucher_type="Purchase",
        defaults={"payload": {"bill_no": bill.bill_no, "date": bill.bill_date.isoformat(), "supplier": bill.supplier.name,
                              "supplier_ledger": bill.supplier.tally_ledger_ref or bill.supplier.name, "amount": str(bill.amount),
                              "narration": f"{bill.po.doc_no} / {bill.bill_no}"}})


@transaction.atomic
def verify_bill(user, supplier, bill_no, bill_date, po, amount):
    if po.supplier_id != supplier.id:
        raise ValidationError("The purchase order belongs to a different supplier.")
    amount = D(amount)
    if isinstance(bill_date, str):
        try:
            bill_date = date.fromisoformat(bill_date)
        except ValueError:
            raise ValidationError("Bill date must be YYYY-MM-DD.")
    if amount <= 0:
        raise ValidationError("Bill amount must be positive.")
    if m.PurchaseBill.objects.filter(supplier=supplier, bill_no=bill_no.strip()).exists():
        raise ValidationError(f"Bill {bill_no} from {supplier} was already entered.")
    expected = po_expected_amount(po)
    ok = expected > 0 and abs(amount - expected) <= expected * BILL_TOLERANCE_PCT / 100
    bill = m.PurchaseBill.objects.create(supplier=supplier, bill_no=bill_no.strip(), bill_date=bill_date, po=po, amount=amount,
                                         expected_amount=expected, status="matched" if ok else "mismatch", created_by=user,
                                         note="" if ok else f"Bill {amount:,.2f} vs payable {expected:,.2f}")
    if ok:
        _queue_purchase_voucher(bill)
    return bill


@transaction.atomic
def decide_bill(user, bill, approve, reason):
    if bill.status != "mismatch":
        raise ValidationError("Only mismatched bills need a decision.")
    if bill.created_by_id == user.id:
        raise ValidationError("A mismatched bill must be decided by someone other than the person who entered it.")
    if not reason.strip():
        raise ValidationError("A reason is required.")
    bill.status = "approved" if approve else "rejected"
    bill.decided_by, bill.note = user, f"{bill.note}. {'Approved' if approve else 'Rejected'}: {reason}"[:250]
    bill.save()
    if approve:
        _queue_purchase_voucher(bill)
    return bill


# ---------------------------------------------------------------- maintenance
@transaction.atomic
def log_breakdown(user, asset, description, opened_at=None):
    if not asset.active:
        raise ValidationError("Asset is not active.")
    if not description.strip():
        raise ValidationError("Describe the fault.")
    return m.MaintenanceOrder.objects.create(asset=asset, kind="breakdown", description=description.strip(),
                                             opened_at=opened_at or timezone.now(), created_by=user)


@transaction.atomic
def close_maintenance(user, order, action_taken, technician="", spares_note="", cost=0, closed_at=None):
    if not order.is_open:
        raise ValidationError(f"{order.doc_no} is already closed.")
    if not action_taken.strip():
        raise ValidationError("Record the action taken before closing.")
    closed_at = closed_at or timezone.now()
    if closed_at < order.opened_at:
        raise ValidationError("Closing time cannot be before the fault was logged.")
    order.closed_at, order.action_taken, order.technician = closed_at, action_taken.strip(), technician
    order.spares_note, order.cost = spares_note, D(cost or 0)
    order.save()
    return order


@transaction.atomic
def complete_pm(user, schedule, action_taken="Completed as per routine", technician="", on_date=None):
    on_date = on_date or timezone.localdate()
    now = timezone.now()
    order = m.MaintenanceOrder.objects.create(asset=schedule.asset, kind="preventive", description=schedule.task, opened_at=now,
                                              closed_at=now, action_taken=action_taken, technician=technician, created_by=user)
    schedule.last_done = on_date
    schedule.save(update_fields=["last_done"])
    return order


def maintenance_kpis(days=30):
    since = timezone.now() - timedelta(days=days)
    closed = m.MaintenanceOrder.objects.filter(kind="breakdown", closed_at__isnull=False, opened_at__gte=since)
    down = sum((o.downtime_hours for o in closed), D("0"))
    today = timezone.localdate()
    overdue = [p for p in m.PMSchedule.objects.select_related("asset") if p.next_due < today]
    return {"open_breakdowns": m.MaintenanceOrder.objects.filter(kind="breakdown", closed_at__isnull=True).count(),
            "downtime_hours": down, "breakdowns": closed.count(), "overdue_pm": overdue,
            "mttr_hours": (down / closed.count()).quantize(D("0.01")) if closed.count() else D("0")}


# ---------------------------------------------------------------- quotations
@transaction.atomic
def create_quotation(user, customer, item, qty_kg, rate, valid_until, note=""):
    if isinstance(valid_until, str):
        valid_until = date.fromisoformat(valid_until)
    if valid_until < timezone.localdate():
        raise ValidationError("Validity date is in the past.")
    if D(qty_kg) <= 0 or D(rate) <= 0:
        raise ValidationError("Quantity and rate must be positive.")
    cs = m.CostSetting.get()
    needs = item.list_price_per_kg > 0 and D(rate) < item.list_price_per_kg * (1 - cs.max_discount_pct / 100)
    return m.Quotation.objects.create(customer=customer, item=item, qty_kg=D(qty_kg), rate_per_kg=D(rate), valid_until=valid_until, note=note,
                                      status="needs_approval" if needs else "approved", created_by=user)


@transaction.atomic
def decide_quotation(user, q, approve):
    if q.status != "needs_approval":
        raise ValidationError("This quotation does not need approval.")
    if q.created_by_id == user.id:
        raise ValidationError("A discounted quotation must be approved by someone other than its creator.")
    q.status, q.approved_by = ("approved" if approve else "rejected"), user
    q.save(update_fields=["status", "approved_by"])
    return q


@transaction.atomic
def convert_quotation(user, q):
    if q.status != "approved":
        raise ValidationError("Only approved quotations can become orders.")
    if q.valid_until < timezone.localdate():
        raise ValidationError(f"{q.doc_no} expired on {q.valid_until}.")
    so = create_sales_order(user, q.customer, q.item, q.qty_kg, q.rate_per_kg, customer_po=q.doc_no)
    q.status, q.so = "converted", so
    q.save(update_fields=["status", "so"])
    return so


# ---------------------------------------------------------------- customer returns and credit notes
@transaction.atomic
def register_return(user, dispatch, lot, qty_kg, reason):
    qty_kg = D(qty_kg)
    line = dispatch.lines.filter(lot=lot).first()
    if not line:
        raise ValidationError(f"{lot.lot_no} was not part of {dispatch.doc_no}.")
    if qty_kg <= 0:
        raise ValidationError("Return quantity must be positive.")
    already = m.SalesReturn.objects.filter(dispatch=dispatch, lot=lot).aggregate(t=Sum("qty_kg"))["t"] or D("0")
    if already + qty_kg > line.qty_kg:
        raise ValidationError(f"Only {line.qty_kg - already} kg of {lot.lot_no} can still be returned on {dispatch.doc_no}.")
    if not reason.strip():
        raise ValidationError("State the reason or complaint.")
    return m.SalesReturn.objects.create(dispatch=dispatch, lot=lot, qty_kg=qty_kg, reason=reason.strip(), created_by=user)


@transaction.atomic
def decide_return(user, ret, decision, note, location=None):
    """QC decides. Nothing re-enters stock until QC says restock."""
    if ret.status != "registered":
        raise ValidationError("This return has already been decided.")
    if decision not in ("restock", "dispose", "replace"):
        raise ValidationError("Unknown decision.")
    if decision != "restock" and not note.strip():
        raise ValidationError("A note is required for dispose or replace.")
    if decision == "restock":
        if ret.lot.qc_status != "released":
            raise ValidationError(f"{ret.lot.lot_no} is {ret.lot.qc_status}; returned goods from a non-released lot cannot go back into stock.")
        if location is None:
            raise ValidationError("Choose the location to restock into.")
        _post(ret.lot, location, ret.qty_kg, "sales_return", ret.doc_no, user)
    ret.decision, ret.decision_note, ret.decided_by, ret.status = decision, note.strip(), user, "decided"
    if decision == "replace":
        ret.status = "closed"
    ret.save()
    return ret


@transaction.atomic
def issue_credit_note(user, ret):
    if ret.status != "decided":
        raise ValidationError("A credit note can be issued only after QC has decided the return.")
    so = ret.dispatch.so
    sol = so.lines.filter(item=ret.lot.item).first()
    cs = m.CostSetting.get()
    taxable = (ret.qty_kg * sol.rate_per_kg).quantize(D("0.01"))
    cgst, sgst, igst = gst_split(taxable, ret.lot.item.gst_rate_pct, cs.company_state_code, so.customer.state_code)
    cn = m.CreditNote.objects.create(customer=so.customer, sales_return=ret, taxable_value=taxable, cgst=cgst, sgst=sgst, igst=igst, amount=taxable + cgst + sgst + igst)
    ret.status = "credited"
    ret.save(update_fields=["status"])
    m.TallyOutbox.objects.create(
        erp_doc_type="credit_note", erp_doc_id=cn.pk, voucher_type="Credit Note",
        payload={"note_no": cn.doc_no, "date": timezone.localdate().isoformat(), "customer": so.customer.name,
                 "customer_ledger": so.customer.tally_ledger_ref or so.customer.name, "amount": str(cn.amount), "taxable": str(taxable),
                 "cgst": str(cgst), "sgst": str(sgst), "igst": str(igst), "narration": f"{cn.doc_no} against {ret.dispatch.invoice_no} ({ret.doc_no})"})
    return cn


# ---------------------------------------------------------------- returning rejected material to suppliers
@transaction.atomic
def return_rejected_material(user, lot, qty_kg, mode, note, location):
    if lot.origin != "receipt" or lot.qc_status not in ("rejected", "held"):
        raise ValidationError("Only rejected or held supplier lots can be returned or disposed of.")
    qty_kg = D(qty_kg)
    if qty_kg <= 0 or qty_kg > stock_on_hand(lot):
        raise ValidationError(f"Quantity must be between 0 and the {stock_on_hand(lot)} kg on hand.")
    if mode not in ("return", "disposal"):
        raise ValidationError("Unknown mode.")
    _post(lot, location, -qty_kg, "disposal", f"SRET-{lot.lot_no}", user)
    return m.SupplierReturn.objects.create(lot=lot, qty_kg=qty_kg, mode=mode, note=note, created_by=user)
