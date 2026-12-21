# Taheri ERP

Manufacturing ERP for Taheri Enterprises (cattle feed from industrial food by-products): lot-level traceability from supplier consignment to customer dispatch, QC gates, production yield control, and Tally integration.

**Status:** working core (phase 1 and 2 flows). Built from the discovery documents in `docs/`. Specifications, recipes and QC limits in the seed data are illustrative and must be replaced with Taheri's approved values.

## What works today

| Area | Implemented |
|---|---|
| Gate and weighbridge | Inbound gate pass, gross/tare/net, locked slips, GRN, lot created in quarantine |
| Quality | Spec-driven inspection (incoming and finished). A lot failing any parameter can never be released; hold/reject need a reason |
| Inventory | Append-only stock ledger, stock on hand by lot/location, lot history |
| Production | Orders, approved recipes (must total 100%), batches that issue only QC-released lots, yield and loss variance flag, output lot in quarantine |
| Sales and dispatch | Sales orders, dispatch of released lots only, outbound weighment must match bags x bag weight, order balance tracking, invoice number |
| Traceability | Batch to supplier lots and vehicles, supplier lot to batches and customers, recall hold with affected shipments |
| Tally | Outbox with duplicate prevention, token-protected agent API, retry of failed postings, sample outbound agent (untested against live Tally) |
| Controls | Role-based access (8 roles), audit trail, Django admin for masters, POs, recipes, specs |

Not yet built (see `docs/Taheri_ERP_Screen_Spec.xlsx` for the full 107-screen scope): quotations and credit control, supplier claims, physical counts, maintenance, expenses and batch costing, report centre, sustainability report, label printing, automated weighbridge reading, inbound Tally pull (receipts and balances).

## Run it

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python manage.py migrate
python manage.py seed_demo --password "choose-a-password"   # roles, demo users, sample masters
python manage.py createsuperuser                              # for /admin/
python manage.py runserver
```

Demo users (one per role: security, stores, qc, production, sales, dispatch, finance, management) are created only when `--password` is given. Do not use them in production.

Typical walk-through: **Stores** receives a vehicle, **QC** releases the lot, **Production** creates a batch, **QC** releases the finished lot, **Sales** creates an order, **Dispatch** loads and confirms, **QC** traces the batch, **Finance** sees the invoice queued for Tally.

Before first use, in `/admin/`: confirm locations, items, supplier approvals, QC specifications and recipes.

## Tests

```bash
python manage.py test
```

26 tests cover gate rules, QC gates, genealogy, yield variance, dispatch weight checks, rollback on failure, recall, role restrictions, the audit trail, the Tally agent API and a full workflow driven through the HTML forms.

## Configuration

| Variable | Purpose |
|---|---|
| `DJANGO_SECRET_KEY` | Required in production |
| `DJANGO_DEBUG` | `0` in production |
| `DJANGO_ALLOWED_HOSTS` | Comma separated |
| `DB_ENGINE=postgres`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | PostgreSQL (also install `psycopg`); SQLite is the default for development |
| `TALLY_AGENT_TOKEN` | Shared secret for the Tally agent; the API is disabled when empty |

## Tally agent

`tally_agent/agent.py` runs next to TallyPrime, polls `/api/tally/pending/`, posts sales vouchers to Tally's XML endpoint and acknowledges via `/api/tally/ack/`. The voucher XML, ledger names and company must be validated against the client's Tally setup first.

## Repository layout

```
config/          Django project settings and URLs
erp/             The application: models, services (business rules), views, forms, templates, tests
tally_agent/     Outbound-only Tally connector
docs/            Architecture and plan, discovery questionnaire, 107-screen spec, reference SQL schema
prototype/       Early clickable HTML prototype
```

Business rules live in `erp/services.py`; model `save()` methods add a second layer (for example, a non-released lot cannot be attached to a batch or dispatch even from the admin).

## Known limits

- Single-currency, single-company, single-plant defaults; GST calculation is not implemented (invoice amount is quantity x rate).
- Stock ledger immutability is enforced at the model layer; add database-level permissions in production.
- Approval workflows are limited to role checks; value-band approvals are not yet built.
- Not load tested; tested on SQLite. The reference `docs/schema.sql` was verified on PostgreSQL 16, but the Django models have not yet been run on PostgreSQL.
