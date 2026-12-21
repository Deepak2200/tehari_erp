"""Fill the system with ~60 days of realistic ILLUSTRATIVE history so every screen and chart has data.

Everything goes through the normal service layer (so QC gates, genealogy, GST, credit rules all apply) and is then
back-dated. Safe to run twice: it does nothing if history already exists. Use --force to add another run.
All figures are invented for demonstration; they are not Taheri's data.
"""
import random
from datetime import date, datetime, time, timedelta
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from erp import models as m
from erp import services as svc

DAYS = 60
WEIGHT = {"RM-BIS": 36, "RM-WAF": 26, "RM-NDL": 15, "RM-CHO": 15, "RM-MIX": 10}
STAMPED = [(m.PurchaseOrder, "order_date", True), (m.GatePass, "in_time", False), (m.Lot, "received_on", True), (m.Grn, "created", False),
           (m.StockLedger, "at", False), (m.Inspection, "at", False), (m.ProductionOrder, "created", False),
           (m.ProductionBatch, "created", False), (m.SalesOrder, "created", False), (m.Dispatch, "created", False),
           (m.TallyOutbox, "queued_at", False), (m.AuditLog, "at", False), (m.StockCount, "created", False),
           (m.SupplierClaim, "created", False), (m.PurchaseBill, "created", False), (m.Quotation, "created", False),
           (m.SalesReturn, "created", False), (m.CreditNote, "created", False), (m.SupplierReturn, "created", False)]


def _user(name, group):
    u, created = User.objects.get_or_create(username=name, defaults={"first_name": name.split(".")[-1].title()})
    if created:
        u.set_unusable_password()  # cannot log in; only used to author history
        u.save()
    u.groups.add(Group.objects.get_or_create(name=group)[0])
    return u


class Command(BaseCommand):
    help = "Seed 60 days of demonstration transactions"

    def add_arguments(self, p):
        p.add_argument("--force", action="store_true")
        p.add_argument("--from-back", type=int, default=DAYS, help="first day to create, counted in days before today")
        p.add_argument("--tail", type=int, default=0, help="run only finishing part 1-4 (maintenance; bills; counts and quotations; returns and open orders)")
        p.add_argument("--no-tail", action="store_true", help="create the days but skip the finishing parts")
        p.add_argument("--to-back", type=int, default=0, help="last day to create (0 = today; the finishing touches run only then)")

    def handle(self, *a, **o):
        first_chunk = o["from_back"] >= DAYS and not o["tail"]
        if first_chunk and m.Grn.objects.exists() and not o["force"]:
            self.stdout.write("History already present; nothing to do.")
            return
        rnd = random.Random(7 + o["from_back"])
        today = timezone.localdate()
        buyer, boss = _user("demo.purchase", "Purchase"), _user("demo.finance", "Finance")
        qc, prod = _user("demo.qc", "QC"), _user("demo.production", "Production")
        sales, store = _user("demo.sales", "Sales"), _user("demo.stores", "Stores")

        loc = {l.code: l for l in m.Location.objects.all()}
        quar, fgw = loc["QUAR"], loc["FGW"]
        raws = list(m.Item.objects.filter(item_type="raw"))
        fgs = {i.code: i for i in m.Item.objects.filter(item_type="finished")}
        sup = list(m.Party.objects.filter(kind="supplier"))
        cust = list(m.Party.objects.filter(kind="customer"))
        for c in cust:
            c.state_code, c.credit_limit = c.state_code or "27", D("3000000")
            c.gstin = c.gstin or ""
            c.save()
        for s, st in zip(sup, ["27", "27", "27", "27", "27"]):
            s.state_code = s.state_code or st
            s.save()
        for code, price, cost in [("FG-RN", "24.00", "17.50"), ("FG-FB", "29.00", "21.00")]:
            it = fgs[code]
            it.list_price_per_kg = it.list_price_per_kg or D(price)
            it.std_cost_per_kg = it.std_cost_per_kg or D(cost)
            it.reorder_level_kg = it.reorder_level_kg or D("4000")
            it.save()
        for r in raws:
            r.reorder_level_kg = r.reorder_level_kg or D("8000")
            r.save()
        price = {i.code: i.list_price_per_kg for i in fgs.values()}
        rm_rate = {"RM-BIS": "3.20", "RM-WAF": "2.60", "RM-CHO": "4.10", "RM-NDL": "2.80", "RM-MIX": "1.90"}
        recipes = {r.product.code: r for r in m.Recipe.objects.filter(status="approved").prefetch_related("lines__item")}

        marks = {}

        def snapshot():
            for model, *_ in STAMPED:
                marks[model] = (model.objects.order_by("-pk").values_list("pk", flat=True).first() or 0)

        def stamp(day, hour):
            when = timezone.make_aware(datetime.combine(day, time(hour, rnd.randint(0, 59))))
            for model, field, is_date in STAMPED:
                model.objects.filter(pk__gt=marks[model]).update(**{field: day if is_date else when})
            snapshot()

        snapshot()
        reasons = ["Moisture above limit", "Visible mould in load", "Aflatoxin above limit", "Sand content high"]
        rel_bad = m.SupplierClaim.objects.count()
        paid = set(m.Receipt.objects.values_list("reference", flat=True))
        invoices = [(d, d.created.astimezone().date()) for d in m.Dispatch.objects.select_related("so__customer").order_by("pk")
                    if f"NEFT-{d.invoice_no}" not in paid]

        for back in ([] if o["tail"] else range(o["from_back"], o["to_back"] - 1, -1)):
            day = today - timedelta(days=back)
            wd = day.weekday()
            if wd == 6:  # Sunday: plant closed
                continue
            with transaction.atomic():
                # ---- purchase + inbound (1-2 trucks a day)
                for _ in range(rnd.choice([2, 2, 2, 1])):
                    s = rnd.choice(sup)
                    it = rnd.choices(raws, weights=[WEIGHT.get(r.code, 10) for r in raws])[0]
                    net = D(rnd.randint(70, 130) * 100)
                    po = None
                    if rnd.random() < 0.6:
                        po = svc.create_po(buyer, s, it, net, D(rm_rate[it.code]), terms="30 days")
                        svc.approve_po(boss, po)
                    tare = D(rnd.randint(55, 80) * 100)
                    grn = svc.receive_material(store, supplier=s, item=it, vehicle_reg=f"MH{rnd.randint(10, 48)}{rnd.choice(['AB','CD','EF','GH'])}{rnd.randint(1000, 9999)}",
                                               driver=rnd.choice(["Ramesh", "Sunil", "Anil", "Vijay", "Imran"]), gross_kg=tare + net, tare_kg=tare,
                                               location=quar, po=po, supplier_batch=f"{s.name[:3].upper()}-{rnd.randint(100, 999)}")
                    lot = grn.lot
                    bad = rnd.random() < 0.12 and back > 3
                    mo = D(str(round(rnd.uniform(8, 12.5), 1))) if not bad else D(str(round(rnd.uniform(15, 19), 1)))
                    readings = {"moisture": mo, "sand_silica": D(str(round(rnd.uniform(0.3, 1.6), 2))), "aflatoxin": D(str(rnd.randint(2, 15)))}
                    if bad:
                        svc.record_inspection(qc, lot, readings, rnd.choice(["reject", "reject", "reject", "hold"]), sample_id=f"S-{lot.pk}", reason=rnd.choice(reasons))
                        if lot.qc_status == "rejected" and rel_bad < 5:
                            rel_bad += 1
                            svc.raise_claim(qc, lot, "quality", min(net, D(2000)), D(rnd.randint(4, 9) * 1000), "Moisture above agreed limit")
                    elif back > 0 or rnd.random() < 0.5:
                        svc.record_inspection(qc, lot, readings, "release", sample_id=f"S-{lot.pk}")
                stamp(day, rnd.randint(8, 12))

                # ---- production: 1 batch most days, from released raw lots (FIFO)
                if wd != 5 or rnd.random() < 0.5:
                    def feasible(rc):
                        t = D(rnd.randint(100, 150) * 100)
                        for line in rc.lines.all():  # cannot plan more than the released stock supports
                            have = sum(svc.stock_on_hand(l) for l in m.Lot.objects.filter(item=line.item, origin="receipt", qc_status="released"))
                            t = min(t, (have * 100 / line.pct).quantize(D("1")))
                        return t
                    code = rnd.choice(["FG-RN", "FG-RN", "FG-FB"])
                    rec = recipes.get(code)
                    if rec and feasible(rec) < 3000:
                        code = "FG-FB" if code == "FG-RN" else "FG-RN"
                        rec = recipes.get(code)
                    if rec:
                        target = feasible(rec)
                        po_ = m.ProductionOrder.objects.create(recipe=rec, target_kg=target)
                        pick, ok = [], target >= 3000
                        for line in rec.lines.all():
                            need = (target * line.pct / 100).quantize(D("1"))
                            for lot in m.Lot.objects.filter(item=line.item, origin="receipt", qc_status="released").order_by("pk"):
                                if need <= 0:
                                    break
                                take = min(need, svc.stock_on_hand(lot))
                                if take > 0:
                                    pick.append((lot, take))
                                    need -= take
                            if need > 0:
                                ok = False
                                break
                        if ok:
                            total_in = sum(q for _, q in pick)
                            loss = D(str(rnd.choice([5.2, 5.8, 6.4, 7.0, 7.5, 6.1, 14.0 if rnd.random() < 0.08 else 6.6])))
                            rej = (total_in * D("0.01")).quantize(D("1"))
                            out = (total_in * (100 - loss) / 100).quantize(D("1")) - rej
                            batch = svc.create_batch(prod, po_, pick, output_kg=out, reject_kg=rej, location=loc["LINE1"])
                            ol = batch.output_lot
                            fb = code == "FG-FB"
                            rd = {"fat": D(str(round(rnd.uniform(14.4, 17), 1))) if fb else D(str(round(rnd.uniform(8.4, 10.5), 1))),
                                  "protein": D(str(round(rnd.uniform(10.5, 13), 1))), "fibre": D(str(round(rnd.uniform(10.5, 13), 1))),
                                  "moisture": D(str(round(rnd.uniform(8, 10.5), 1))), "sand_silica": D(str(round(rnd.uniform(0.4, 1.5), 2))),
                                  "aflatoxin": D(str(rnd.randint(2, 14)))}
                            names = {p.parameter for p in svc.spec_for(ol).parameters.all()}
                            rd = {k: v for k, v in rd.items() if k in names}
                            if rnd.random() < 0.06 and back > 2:
                                rd["moisture"] = D("12.4")
                                svc.record_inspection(qc, ol, rd, "hold", reason="Moisture slightly high; re-test after cooling")
                            elif back > 0 or rnd.random() < 0.5:
                                svc.record_inspection(qc, ol, rd, "release")
                            po_.status = "closed" if back > 0 else "running"
                            po_.save(update_fields=["status"])
                stamp(day, rnd.randint(13, 16))

                # ---- sales orders (about every other day)
                if rnd.random() < 0.85:
                    c, code = rnd.choice(cust), rnd.choice(["FG-RN", "FG-RN", "FG-FB"])
                    qty = D(rnd.randint(60, 200) * 100)
                    rate = (price[code] * D(str(round(rnd.uniform(0.95, 1.03), 3)))).quantize(D("0.01"))
                    so = svc.create_sales_order(sales, c, fgs[code], qty, rate, customer_po=f"PO/{c.name[:3].upper()}/{rnd.randint(1000, 9999)}")
                    if so.status == "credit_hold" and back > 8:
                        svc.release_credit_hold(boss, so, "Approved by management; payment promised")
                stamp(day, rnd.randint(9, 11))

                # ---- dispatch: serve the oldest open orders from released finished lots
                for so in m.SalesOrder.objects.filter(status__in=["open", "partial"]).order_by("pk"):
                    if rnd.random() < 0.35 and back > 0:
                        continue
                    sol = so.lines.first()
                    need_bags = int((sol.qty_kg - sol.dispatched_kg) // sol.item.bag_kg)
                    lines = []
                    for lot in m.Lot.objects.filter(item=sol.item, origin="production", qc_status="released").order_by("pk"):
                        if need_bags <= 0:
                            break
                        bags = min(need_bags, int(svc.stock_on_hand(lot) // sol.item.bag_kg))
                        if bags > 0:
                            lines.append((lot, bags))
                            need_bags -= bags
                    if not lines:
                        continue
                    kg = sum(sol.item.bag_kg * b for _, b in lines)
                    tare = D(rnd.randint(60, 80) * 100)
                    dc = svc.dispatch_goods(store, so, lines, vehicle_reg=f"MH{rnd.randint(10, 48)}XY{rnd.randint(1000, 9999)}",
                                            driver=rnd.choice(["Ganesh", "Sanjay", "Pravin"]), tare_kg=tare, gross_kg=tare + kg, location=fgw)
                    invoices.append((dc, day))
                stamp(day, rnd.randint(15, 18))

                # ---- cash receipts: customers pay ~85% of invoices 12-25 days after dispatch
                for dc, d0 in list(invoices):
                    if (day - d0).days >= rnd.randint(12, 25) and rnd.random() < 0.85:
                        svc.record_receipt(dc.so.customer, dc.amount, day, f"NEFT-{dc.invoice_no}", source=rnd.choice(["manual", "tally"]))
                        invoices.remove((dc, d0))

                # ---- running costs
                if rnd.random() < 0.5:
                    m.Expense.objects.create(date=day, head="freight", amount=D(rnd.randint(8, 30) * 500), cost_centre="Baramati", created_by=boss)
                if wd == 0:
                    m.Expense.objects.create(date=day, head="power", amount=D(rnd.randint(30, 48) * 1000), cost_centre="Baramati", created_by=boss)
                if day.day in (1, 2):
                    m.Expense.objects.create(date=day, head="labour", amount=D(rnd.randint(180, 230) * 1000), cost_centre="Baramati", note="Monthly wages", created_by=boss)
                if rnd.random() < 0.15:
                    m.Expense.objects.create(date=day, head="packaging", amount=D(rnd.randint(10, 25) * 1000), cost_centre="Baramati", created_by=boss)

        if o["to_back"] > 0 or o["no_tail"]:
            self.stdout.write(f"Seeded days back {o['from_back']} to {o['to_back']}.")
            return

        if o["tail"] in (0, 1) and not m.MaintenanceOrder.objects.exists():
            # ---- maintenance history
            assets = {a.code: a for a in m.Asset.objects.all()}
            faults = [("MILL-1", "Hammer mill screen worn, output uneven", 41, 5, "Screen replaced", 6500),
                      ("BLEND-1", "Blender motor overheating", 27, 9, "Bearing and belt changed", 14200),
                      ("PACK-1", "Stitching head jammed", 19, 2, "Head cleaned and re-timed", 1200),
                      ("MILL-1", "Unusual vibration", 8, 7, "Rotor re-balanced", 9800)]
            for code, desc, ago, hours, act, cost in faults:
                op = timezone.now() - timedelta(days=ago)
                order = svc.log_breakdown(store, assets[code], desc, opened_at=op)
                svc.close_maintenance(store, order, act, technician="Vendor engineer", spares_note="As per job card", cost=cost, closed_at=op + timedelta(hours=hours))
            svc.log_breakdown(store, assets["PACK-1"], "Conveyor belt slipping", opened_at=timezone.now() - timedelta(hours=5))
            for sch in m.PMSchedule.objects.all()[:2]:
                svc.complete_pm(store, sch, technician="In-house", on_date=today - timedelta(days=10))

            stamp(today - timedelta(days=1), 11)

        if o["tail"] in (0, 2) and not m.PurchaseBill.objects.exists():
            # ---- procurement extras: bills, one return, one stock count, quotations, a customer return
            for po in m.PurchaseOrder.objects.filter(status="closed").order_by("-pk")[:12]:
                try:
                    exp = svc.po_expected_amount(po)
                    amt = exp if po.pk % 3 else exp * D("1.06")
                    if exp > 0:
                        bill = svc.verify_bill(buyer, po.supplier, f"BILL-{po.pk:04d}", today - timedelta(days=3), po, amt.quantize(D("0.01")))
                        if bill.status == "mismatch" and po.pk % 2:
                            svc.decide_bill(boss, bill, True, "Rate revision agreed by phone")
                except ValidationError:
                    pass
            stamp(today - timedelta(days=1), 11)

        if o["tail"] in (0, 3) and not m.Quotation.objects.exists():
            bad_lots = list(m.Lot.objects.filter(origin="receipt", qc_status__in=["rejected", "held"]).order_by("pk"))
            for i, rejected in enumerate(bad_lots):
                if svc.stock_on_hand(rejected) > 0 and i < len(bad_lots) - 2:
                    try:
                        svc.return_rejected_material(store, rejected, svc.stock_on_hand(rejected), "return" if i % 2 else "disposal",
                                                     "Sent back to supplier" if i % 2 else "Disposed as unfit", quar)
                    except ValidationError:
                        pass
            try:
                cnt = svc.start_count(store, fgw)
                svc.submit_count(cnt, {l.pk: l.book_kg - (D("40") if i == 0 else D("0")) for i, l in enumerate(cnt.lines.all())})
                svc.approve_count(boss, cnt)
            except ValidationError:
                pass
            for c, code, disc in [(cust[0], "FG-RN", "1.0"), (cust[1], "FG-FB", "0.88"), (cust[2], "FG-RN", "0.90"), (cust[3], "FG-FB", "1.0"), (cust[0], "FG-FB", "0.99"), (cust[1], "FG-RN", "0.86")]:
                try:
                    q = svc.create_quotation(sales, c, fgs[code], D("6000"), (price[code] * D(disc)).quantize(D("0.01")), today + timedelta(days=14))
                    if q.status == "needs_approval" and disc == "0.90":
                        svc.decide_quotation(boss, q, True)
                    if q.status == "approved" and disc == "1.0" and c is cust[0]:
                        svc.convert_quotation(sales, q)
                except ValidationError:
                    pass
            stamp(today - timedelta(days=1), 11)

        if o["tail"] in (0, 4) and not m.SalesReturn.objects.exists():
            complaints = [("Bags damaged in transit", "restock", "Re-bagged and checked", 200),
                          ("Customer reported lumps in feed", "dispose", "Moisture pick-up in transit; disposed", 120),
                          ("Short quantity claimed", "replace", "Replacement bags sent with next load", 80),
                          ("Packing torn at stitching", "restock", "Re-stitched, released again", 160)]
            for k, dc in enumerate(m.Dispatch.objects.order_by("pk")[:len(complaints) * 3:3]):
                reason, decision, note, qty = complaints[k]
                try:
                    ln = dc.lines.first()
                    ret = svc.register_return(sales, dc, ln.lot, D(qty), reason)
                    if k < 3:
                        svc.decide_return(qc, ret, decision, note, location=fgw)
                    if k in (0, 1):
                        svc.issue_credit_note(boss, ret)
                except ValidationError:
                    pass
            # one order held for credit and one open order, so Credit control and Sales show live items
            try:
                big = cust[0]
                svc.create_sales_order(sales, big, fgs["FG-FB"], D("90000"), price["FG-FB"], customer_po="PO/BULK/2087")
                svc.create_sales_order(sales, cust[3], fgs["FG-RN"], D("8000"), price["FG-RN"], customer_po="PO/NAN/5521")
            except ValidationError:
                pass
            # a second stock count left waiting for approval
            try:
                cnt = svc.start_count(store, quar)
                svc.submit_count(cnt, {l.pk: l.book_kg - (D("120") if i == 1 else D("0")) for i, l in enumerate(cnt.lines.all())})
            except ValidationError:
                pass
            m.ProductionOrder.objects.filter(batches__isnull=True, target_kg__lt=3000).delete()
            old = timezone.now() - timedelta(days=3)
            m.TallyOutbox.objects.filter(queued_at__lt=old).update(status="posted", posted_at=old, tally_ref="Posted by agent", attempts=1)
            bad = m.TallyOutbox.objects.filter(status="pending").first()
            if bad:
                bad.status, bad.attempts, bad.error = "failed", 2, "Ledger not found in Tally company; create the customer ledger and retry"
                bad.save()
            stamp(today - timedelta(days=1), 11)

        self.stdout.write(self.style.SUCCESS(
            f"History seeded: {m.Grn.objects.count()} receipts, {m.ProductionBatch.objects.count()} batches, "
            f"{m.Dispatch.objects.count()} dispatches, {m.Receipt.objects.count()} receipts of cash."))
