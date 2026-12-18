"""Demo data for walking through the AP Control flow in the browser.

	bench --site <site> execute ap_control.ap_control.sample_data.setup
	bench --site <site> execute ap_control.ap_control.sample_data.bank_csv --kwargs '{"batch": "APB-00001"}'

Uses the same builders as the tests (ap_control.tests.utils). Demo users get the password
DEMO_PASSWORD: for a local demo site only.
"""

import csv
import io

import frappe
from frappe.utils import flt
from frappe.utils.password import update_password

from ap_control.tests import utils as t

DEMO_PASSWORD = "ApControl@2026"


def setup():
	frappe.set_user("Administrator")
	t.setup_masters()
	for user in (t.MAKER, t.APPROVER_1, t.APPROVER_2):
		update_password(user, DEMO_PASSWORD)

	# PO for 10 units + 2 service units, goods partly received (6 of 10)
	po = t.make_purchase_order(stock_qty=10, stock_rate=100, service_qty=2, service_rate=500)
	pr = t.make_receipt(po, 6)

	# a large PO that needs two approval levels
	big_po = t.make_purchase_order(stock_qty=600, stock_rate=100, service_qty=0)
	big_pr = t.make_receipt(big_po, 600)

	frappe.set_user(t.MAKER)
	draft = t.make_review(
		po, pr, rows=[(t.STOCK_ITEM, 6, 100), (t.SERVICE_ITEM, 1, 500)], invoice_no="INV-DEMO-001"
	)
	exception = t.make_review(po, pr, rows=[(t.STOCK_ITEM, 6, 110)], invoice_no="INV-DEMO-002")
	two_level = t.make_review(big_po, big_pr, invoice_no="INV-DEMO-003")
	frappe.set_user("Administrator")

	frappe.db.commit()
	result = {
		"company": t.COMPANY,
		"users": [t.MAKER, t.APPROVER_1, t.APPROVER_2],
		"password": DEMO_PASSWORD,
		"reviews": {
			"ready (one level)": draft.name,
			"exception (rate)": exception.name,
			"ready (two levels)": two_level.name,
		},
	}
	print(frappe.as_json(result))
	return result


def bank_csv(batch):
	"""CSV text for the Payment Entries of a processed batch, plus a duplicate and an unmatched row."""
	pes = frappe.get_all(
		"Payment Entry",
		filters={"reference_no": batch, "docstatus": 1},
		fields=["posting_date", "paid_amount", "reference_no", "party"],
	)
	out = io.StringIO()
	writer = csv.writer(out)
	writer.writerow(["Date", "Description", "Reference", "Debit", "Credit"])
	for pe in pes:
		writer.writerow([pe.posting_date, f"Payment to {pe.party}", pe.reference_no, flt(pe.paid_amount), ""])
	if pes:
		pe = pes[0]
		writer.writerow([pe.posting_date, f"Payment to {pe.party}", pe.reference_no, flt(pe.paid_amount), ""])
		writer.writerow([pe.posting_date, "Bank charges", "CHG-0001", 25, ""])
	print(out.getvalue())
	return out.getvalue()
