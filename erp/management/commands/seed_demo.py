"""Create roles, demo users and starter master data.

QC limits below are ILLUSTRATIVE (ReNourish/FatBoost targets come from the company brochure).
Replace them with Taheri's approved specifications before real use.
"""
from decimal import Decimal as D

from django.contrib.auth.models import Group, User
from django.core.management.base import BaseCommand

from erp import models as m
from erp.permissions import ROLES

RAW = [("RM-BIS", "Biscuit waste"), ("RM-WAF", "Wafer waste"), ("RM-CHO", "Chocolate residue"),
       ("RM-NDL", "Noodle waste"), ("RM-MIX", "Mixed food residue")]
SUPPLIERS = ["Parle Products", "ITC Limited", "Nestle India", "Ferrero India", "Monginis Foods"]
CUSTOMERS = ["Hindustan Feeds", "Kanhaiyya Agro", "JaiHind Feeds", "Nandan Dairy"]


class Command(BaseCommand):
    help = "Seed roles, demo users and master data"

    def add_arguments(self, p):
        p.add_argument("--password", default=None, help="Password for demo users (required to create them)")

    def handle(self, *a, **o):
        for r in ROLES:
            Group.objects.get_or_create(name=r)
        if o["password"]:
            for r in ROLES:
                u, created = User.objects.get_or_create(username=r.lower(), defaults={"is_staff": r == "Management"})
                if created:
                    u.set_password(o["password"])
                    u.save()
                u.groups.set([Group.objects.get(name=r)])
            self.stdout.write("Demo users created: " + ", ".join(r.lower() for r in ROLES))

        mum = m.Plant.objects.get_or_create(code="MUM", defaults={"name": "Mumbra office", "kind": "office"})[0]
        brm = m.Plant.objects.get_or_create(code="BRM", defaults={"name": "Baramati plant"})[0]
        for code, kind in [("QUAR", "quarantine"), ("RMW", "warehouse"), ("LINE1", "line"), ("FGW", "fg")]:
            m.Location.objects.get_or_create(plant=brm, code=code, defaults={"kind": kind})

        raws = {}
        for code, name in RAW:
            raws[code] = m.Item.objects.get_or_create(code=code, defaults={"name": name, "item_type": "raw", "std_cost_per_kg": D("2.00")})[0]
        m.Item.objects.get_or_create(code="PK-BAG40", defaults={"name": "Bag 40 kg", "item_type": "packaging"})
        rn = m.Item.objects.get_or_create(code="FG-RN", defaults={"name": "ReNourish", "item_type": "finished", "hsn": "2309"})[0]
        fb = m.Item.objects.get_or_create(code="FG-FB", defaults={"name": "FatBoost", "item_type": "finished", "hsn": "2309"})[0]
        for n in SUPPLIERS:
            m.Party.objects.get_or_create(kind="supplier", name=n, defaults={"approved": True})
        for n in CUSTOMERS:
            m.Party.objects.get_or_create(kind="customer", name=n, defaults={"approved": True, "credit_limit": D("1000000")})

        def spec(item, stage, params):
            s, created = m.Spec.objects.get_or_create(item=item, stage=stage, version=1)
            if created:
                for name, unit, lo, hi, excl in params:
                    m.SpecParameter.objects.create(spec=s, parameter=name, unit=unit, min_value=lo, max_value=hi, max_exclusive=excl)

        for item in raws.values():
            spec(item, "incoming", [("moisture", "%", None, D(14), False), ("sand_silica", "%", None, D(2), False), ("aflatoxin", "ppb", None, D(20), True)])
        common = [("moisture", "%", None, D(11), False), ("sand_silica", "%", None, D(2), False), ("aflatoxin", "ppb", None, D(20), True)]
        spec(rn, "finished", [("fat", "%", D(8), None, False), ("protein", "%", D(10), None, False), ("fibre", "%", D(10), None, False)] + common)
        spec(fb, "finished", [("fat", "%", D(14), None, False)] + common)

        def recipe(product, mix):
            r, created = m.Recipe.objects.get_or_create(product=product, version=1)
            if created:
                for code, pct in mix:
                    m.RecipeLine.objects.create(recipe=r, item=raws[code], pct=D(pct))
                r.status = "approved"  # demo only; real recipes need a named approver
                r.save()

        # Illustrative costing parameters; replace with Taheri's real figures.
        cs = m.CostSetting.get()
        if not cs.conversion_cost_per_kg:
            cs.conversion_cost_per_kg, cs.bag_cost = D("3.50"), D("6.00")
            cs.save()

        from datetime import date
        for code, name, pm_days in [("MILL-1", "Hammer mill", 30), ("BLEND-1", "Ribbon blender", 45), ("PACK-1", "Packing and stitching line", 15)]:
            asset = m.Asset.objects.get_or_create(code=code, defaults={"name": name})[0]
            m.PMSchedule.objects.get_or_create(asset=asset, task="Inspection and lubrication", defaults={"every_days": pm_days, "start_date": date.today()})

        recipe(rn, [("RM-BIS", 40), ("RM-WAF", 25), ("RM-NDL", 20), ("RM-MIX", 15)])
        recipe(fb, [("RM-CHO", 40), ("RM-BIS", 30), ("RM-WAF", 30)])
        self.stdout.write(self.style.SUCCESS("Seed data ready."))
