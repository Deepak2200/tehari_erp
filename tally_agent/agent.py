"""Tally connector agent (outbound-only).

Run on the PC that can reach TallyPrime. It polls the ERP for pending vouchers, posts them to Tally's
XML-over-HTTP endpoint (default http://localhost:9000) and acknowledges the result to the ERP.

NOT yet tested against a live TallyPrime. Voucher XML, ledger names and the company name must be
validated in the connectivity and voucher-mapping assessment before any production use.

Environment: ERP_URL, TALLY_AGENT_TOKEN, TALLY_URL (default http://localhost:9000), TALLY_COMPANY.
"""
import json
import os
import time
import urllib.request
from xml.sax.saxutils import escape

ERP = os.environ.get("ERP_URL", "http://localhost:8000").rstrip("/")
TOKEN = os.environ["TALLY_AGENT_TOKEN"]
TALLY = os.environ.get("TALLY_URL", "http://localhost:9000")
COMPANY = os.environ.get("TALLY_COMPANY", "")
SALES_LEDGER = os.environ.get("TALLY_SALES_LEDGER", "Sales")
PURCHASE_LEDGER = os.environ.get("TALLY_PURCHASE_LEDGER", "Purchase")
TAX_LEDGERS = {"cgst": os.environ.get("TALLY_CGST_LEDGER", "Output CGST"), "sgst": os.environ.get("TALLY_SGST_LEDGER", "Output SGST"),
               "igst": os.environ.get("TALLY_IGST_LEDGER", "Output IGST")}


def erp(path, body=None):
    req = urllib.request.Request(ERP + path, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def tax_entries(p):
    out = ""
    for key, ledger in TAX_LEDGERS.items():
        if float(p.get(key, 0) or 0) > 0:
            out += f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(ledger)}</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{escape(p[key])}</AMOUNT></ALLLEDGERENTRIES.LIST>\n"
    return out


def sales_voucher_xml(p):
    date = p["date"].replace("-", "")
    amt = escape(p["amount"])
    return f"""<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA>
<REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(COMPANY)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>
<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="Sales" ACTION="Create">
<DATE>{date}</DATE><VOUCHERNUMBER>{escape(p['invoice_no'])}</VOUCHERNUMBER><NARRATION>{escape(p['narration'])}</NARRATION>
<PARTYLEDGERNAME>{escape(p['customer_ledger'])}</PARTYLEDGERNAME>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(p['customer_ledger'])}</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-{amt}</AMOUNT></ALLLEDGERENTRIES.LIST>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(SALES_LEDGER)}</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{escape(p.get('taxable', p['amount']))}</AMOUNT></ALLLEDGERENTRIES.LIST>
{tax_entries(p)}</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"""


def credit_note_xml(p):
    """Credit note: mirror image of the sales voucher (customer credited, sales and tax ledgers debited)."""
    date = p["date"].replace("-", "")
    amt = escape(p["amount"])
    tax = "".join(f"<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(l)}</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-{escape(p[k])}</AMOUNT></ALLLEDGERENTRIES.LIST>\n"
                  for k, l in TAX_LEDGERS.items() if float(p.get(k, 0) or 0) > 0)
    return f"""<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA>
<REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(COMPANY)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>
<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="Credit Note" ACTION="Create">
<DATE>{date}</DATE><VOUCHERNUMBER>{escape(p['note_no'])}</VOUCHERNUMBER><NARRATION>{escape(p['narration'])}</NARRATION>
<PARTYLEDGERNAME>{escape(p['customer_ledger'])}</PARTYLEDGERNAME>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(p['customer_ledger'])}</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{amt}</AMOUNT></ALLLEDGERENTRIES.LIST>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(SALES_LEDGER)}</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-{escape(p['taxable'])}</AMOUNT></ALLLEDGERENTRIES.LIST>
{tax}</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"""


def purchase_voucher_xml(p):
    date = p["date"].replace("-", "")
    amt = escape(p["amount"])
    return f"""<ENVELOPE><HEADER><TALLYREQUEST>Import Data</TALLYREQUEST></HEADER><BODY><IMPORTDATA>
<REQUESTDESC><REPORTNAME>Vouchers</REPORTNAME><STATICVARIABLES><SVCURRENTCOMPANY>{escape(COMPANY)}</SVCURRENTCOMPANY></STATICVARIABLES></REQUESTDESC>
<REQUESTDATA><TALLYMESSAGE xmlns:UDF="TallyUDF"><VOUCHER VCHTYPE="Purchase" ACTION="Create">
<DATE>{date}</DATE><VOUCHERNUMBER>{escape(p['bill_no'])}</VOUCHERNUMBER><NARRATION>{escape(p['narration'])}</NARRATION>
<PARTYLEDGERNAME>{escape(p['supplier_ledger'])}</PARTYLEDGERNAME>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(p['supplier_ledger'])}</LEDGERNAME><ISDEEMEDPOSITIVE>No</ISDEEMEDPOSITIVE><AMOUNT>{amt}</AMOUNT></ALLLEDGERENTRIES.LIST>
<ALLLEDGERENTRIES.LIST><LEDGERNAME>{escape(PURCHASE_LEDGER)}</LEDGERNAME><ISDEEMEDPOSITIVE>Yes</ISDEEMEDPOSITIVE><AMOUNT>-{amt}</AMOUNT></ALLLEDGERENTRIES.LIST>
</VOUCHER></TALLYMESSAGE></REQUESTDATA></IMPORTDATA></BODY></ENVELOPE>"""


def post_to_tally(xml):
    req = urllib.request.Request(TALLY, data=xml.encode(), headers={"Content-Type": "text/xml"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


def run_once():
    for v in erp("/api/tally/pending/")["vouchers"]:
        try:
            builders = {"Sales": (sales_voucher_xml, "invoice_no"), "Purchase": (purchase_voucher_xml, "bill_no"), "Credit Note": (credit_note_xml, "note_no")}
            if v["type"] not in builders:
                raise ValueError(f"Unsupported voucher type {v['type']}")
            build, ref_key = builders[v["type"]]
            reply = post_to_tally(build(v["payload"]))
            if "<CREATED>1</CREATED>" in reply or "<ALTERED>1</ALTERED>" in reply:
                erp("/api/tally/ack/", {"id": v["id"], "status": "posted", "tally_ref": v["payload"][ref_key]})
            else:
                erp("/api/tally/ack/", {"id": v["id"], "status": "failed", "error": reply[:400]})
        except Exception as e:  # report and continue with the next voucher
            erp("/api/tally/ack/", {"id": v["id"], "status": "failed", "error": str(e)})


if __name__ == "__main__":
    while True:
        try:
            run_once()
        except Exception as e:
            print("poll failed:", e)
        time.sleep(60)
