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
| Purchasing | PO creation and approval (creator cannot approve; zero-rate needs a zero-cost flag), receipts only against approved POs |
| Supplier claims and bills | Claims against receipt lots; three-way bill match (PO rate x QC-released kg, less claims, 1% tolerance); duplicate bills blocked; mismatches need a second person's decision; matched bills queue a Purchase voucher for Tally |
| Reports | Report centre with CSV export and date filters: supplier quality, production yield, sales and outstanding, stock ageing, and a sustainability report (food waste turned into feed, from recorded weights only) |
| GST invoicing | Per-item GST rate and HSN; CGST+SGST (same state) or IGST (different state) from state codes; half-up rounding; printable tax invoice; taxable value, taxes and total sent to Tally; credit exposure uses the GST-inclusive total. A missing customer state code or item HSN blocks the invoice instead of guessing |
| Maintenance | Asset register, breakdown logging and closure with downtime hours, MTTR, preventive schedules with overdue tracking |
| Quotations | Quotes checked against list price and a maximum discount; deeper discounts need approval by someone other than the creator; expiry; approved quotes convert to sales orders (with the credit check) |
| Customer returns | Return registered against the original dispatch (cannot exceed dispatched kg); QC decides restock, dispose or replace; only restock adds stock back (and never from a held or recalled lot); credit note with GST reduces the customer's outstanding and is queued for Tally |
| Supplier returns | Return or dispose of rejected or held material, reducing stock |
| Credit control | Orders that would push a customer past their credit limit (outstanding + open orders + this order) go on credit hold; dispatch is blocked until Finance releases with a reason. Receipts reduce outstanding (manual entry, or import API, idempotent by reference) |
| Costing | Provisional batch cost: material (PO rate, else item standard cost) + bags + conversion cost, cost per kg and per MT, margin vs average order rate |
| Expenses | Capture by head and cost centre with totals |
| Stock counts | Frozen book quantities, count entry, variance approval by a different user, adjustments posted to the ledger |
| Controls | Role-based access (10 roles), audit trail, Django admin for masters, POs, recipes, specs |

Not yet built (see `docs/Taheri_ERP_Screen_Spec.xlsx` for the full 107-screen scope): e-invoice/e-way bill generation, label printing, automated weighbridge reading, and the agent-side reader that pulls receipts and balances out of Tally (the ERP side, `/api/tally/receipts/`, is ready).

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

72 tests cover gate rules, QC gates, genealogy, yield variance, dispatch weight checks, rollback on failure, recall, role restrictions, the audit trail, the Tally agent API and credit holds, receipts, costing arithmetic, stock counts, and a full workflow driven through the HTML forms.

## Configuration

| Variable | Purpose |
|---|---|
| `DJANGO_SECRET_KEY` | **Required whenever debug is off** (always on Vercel). Any long random string |
| `DJANGO_DEBUG` | `1` for local development (the default off Vercel); `0` on Vercel (the default there) |
| `DJANGO_ALLOWED_HOSTS` | Comma separated; `.vercel.app` is added automatically on Vercel |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | Comma separated extra origins, for a custom domain (e.g. `https://erp.example.com`) |
| `AUTO_SETUP` | `1` runs migrations, admin creation and seeding on first request (default on Vercel, off elsewhere) |
| `DATABASE_URL` | PostgreSQL connection string (Neon, Vercel Postgres, any host). **Required on Vercel**; SQLite is only the local default |
| `DB_SSLMODE` | Defaults to `require`; use `disable` for a local Postgres without SSL |
| `DB_ENGINE=postgres`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT` | Alternative to `DATABASE_URL` |
| `TALLY_AGENT_TOKEN` | Shared secret for the Tally agent; the API is disabled when empty |

## Deploying on Vercel (no commands to run)

The app sets itself up on its first request: it creates the database tables, your admin login and the starter master data. You only need a database and a few environment variables.

1. **Create a PostgreSQL database.** Easiest: in your Vercel project open **Storage**, add **Neon** (Postgres) and connect it to the project. That adds `POSTGRES_URL` / `DATABASE_URL` for you. Any other PostgreSQL works too: just set `DATABASE_URL`.
2. **Add these environment variables** in Project Settings, Environment Variables (Production):

   | Variable | Value |
   |---|---|
   | `DJANGO_SECRET_KEY` | any long random string (required) |
   | `DJANGO_SUPERUSER_USERNAME` | the admin login you want, e.g. `admin` |
   | `DJANGO_SUPERUSER_PASSWORD` | a strong password |
   | `SEED_DEMO_PASSWORD` | *optional*: also creates the 10 role demo users (security, stores, purchase, qc, production, sales, dispatch, maintenance, finance, management) with this password |

   When adding each variable, tick **Production** (and Preview if you use it). Variables added after a deployment only apply to the next one.
3. **Redeploy** (Deployments, Redeploy). Open the site and sign in with the admin login. The first page load takes a few seconds longer while it sets up.

Notes
- If a required variable is missing, the build still succeeds and the site shows a **"configuration incomplete"** page (HTTP 503) naming exactly what to set. It never runs with an unsafe key or without a database.
- The admin login is created only if no admin exists, so changing the password variable later does not reset it. Change passwords in `/admin/`.
- Debug is off on Vercel and must stay off: the debug error page prints settings. Look at Vercel's function logs for errors instead.
- Disable the self-setup with `AUTO_SETUP=0` if you prefer to run `python manage.py migrate` yourself.
- New versions that add database tables migrate themselves on the next cold start.
- Vercel suits a demo or pilot. For daily plant use, a normal server next to the Tally PC is the better home (see `docs/ARCHITECTURE_AND_PLAN.md`).

## Tally agent

`tally_agent/agent.py` runs next to TallyPrime, polls `/api/tally/pending/`, posts sales vouchers to Tally's XML endpoint and acknowledges via `/api/tally/ack/`. The voucher XML, ledger names and company must be validated against the client's Tally setup first.

## Repository layout

```
config/          Django project settings and URLs
erp/             The application: models, services (business rules), views, forms, templates, tests
tally_agent/     Outbound-only Tally connector
docs/            Management demo script, pilot guide and staff quick reference, architecture and plan, discovery questionnaire, 107-screen spec, reference SQL schema
prototype/       Early clickable HTML prototype
```

Business rules live in `erp/services.py`; model `save()` methods add a second layer (for example, a non-released lot cannot be attached to a batch or dispatch even from the admin).

## Known limits

- Single-currency, single-company, single-plant defaults; GST rates are not preset: set each item's GST % and HSN, each customer's GST state code, and the company GSTIN/state in Admin (Items, Parties, Cost settings) as advised by the company's accountant; e-invoice (IRN) and e-way bill generation are not implemented. Purchase-side GST/input credit is handled in Tally. Customer outstanding is an operational figure (dispatch invoices minus recorded receipts); Tally remains the book of record. Costing rates (item standard cost, conversion cost, bag cost) are placeholders to be set in Admin.
- Stock ledger immutability is enforced at the model layer; add database-level permissions in production.
- Approval workflows are limited to role checks; value-band approvals are not yet built.
- Not load tested. The 72 tests pass on both SQLite and PostgreSQL 16.

## Demo data and dashboard

`python manage.py seed_demo` creates roles and master data. `python manage.py seed_history` then adds about 60 days of invented but
realistic activity (receipts, QC, batches, sales, dispatches, receipts of cash, expenses, maintenance, bills, quotations, a customer return
and a stock count) through the normal business rules, so every screen and every dashboard chart has something to show. It does nothing if
history already exists. The figures are illustrative only; do not run it on a live company database.

To fill the Vercel/Neon database, run it once from your own computer (it is too long for a serverless request):

    set DATABASE_URL=<your Neon connection string>
    python manage.py migrate
    python manage.py seed_demo
    python manage.py seed_history

**No terminal needed:** sign in as the admin and open **Load demo data** at the bottom of the left menu (`/demo-data/`). On an empty system it loads
the history in small steps with a progress bar (about a minute) and refuses to run if real transactions already exist.
