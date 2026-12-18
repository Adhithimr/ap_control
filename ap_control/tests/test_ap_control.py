"""End-to-end tests for the AP Control flow (the minimum test cases of the assessment).

Run: bench --site <site> run-tests --module ap_control.tests.test_ap_control
"""

import frappe
from frappe.tests.utils import FrappeTestCase
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe.utils import add_days, flt, nowdate

from ap_control.ap_control.approval import decide, submit_for_approval
from ap_control.ap_control.bank_statement import confirm_match, import_statement, suggest_matches
from ap_control.ap_control.payment import process_batch, remove_from_draft_batches
from ap_control.ap_control.report.ap_outstanding_summary.ap_outstanding_summary import (
	execute as execute_report,
)
from ap_control.tests import utils as t


class TestAPControl(FrappeTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		frappe.set_user("Administrator")
		t.setup_masters()

	def setUp(self):
		frappe.set_user(t.MAKER)

	def tearDown(self):
		frappe.set_user("Administrator")

	def as_admin(self, fn, *args, **kwargs):
		frappe.set_user("Administrator")
		try:
			return fn(*args, **kwargs)
		finally:
			frappe.set_user(t.MAKER)

	def failures(self):
		return frappe.get_all(
			"AP Processing Log",
			filters={"status": "Failed"},
			pluck="message",
			order_by="creation desc",
			limit=3,
		)

	def approve_all(self, review):
		"""Submit for approval as the maker and approve every level as the right approver."""
		submit_for_approval(review.name)
		review.reload()
		self.assertEqual(review.status, "Pending Approval")
		for user in (t.APPROVER_1, t.APPROVER_2):
			if frappe.db.get_value("AP Invoice Review", review.name, "status") != "Pending Approval":
				break
			frappe.set_user(user)
			decide(review.name, "Approved")
		frappe.set_user(t.MAKER)
		review.reload()
		return review

	def approved_invoice(self, stock_qty=10):
		po = self.as_admin(t.make_purchase_order, stock_qty=stock_qty, service_qty=0)
		pr = self.as_admin(t.make_receipt, po, stock_qty)
		review = t.make_review(po, pr)
		review = self.approve_all(review)
		self.assertEqual(review.status, "Purchase Invoice Created", review.match_result)
		return review

	def test_duplicate_supplier_invoice_is_blocked(self):
		po = self.as_admin(t.make_purchase_order)
		invoice_no = frappe.generate_hash(length=10)
		t.make_review(po, invoice_no=invoice_no)
		with self.assertRaises(frappe.ValidationError):
			t.make_review(po, invoice_no=invoice_no)

	def test_partial_receipt_and_partial_invoice(self):
		po = self.as_admin(t.make_purchase_order, stock_qty=10, service_qty=2)
		pr1 = self.as_admin(t.make_receipt, po, 6)

		# invoice the 6 received units and one of the two service units: not an exception
		first = t.make_review(po, pr1, rows=[(t.STOCK_ITEM, 6, 100), (t.SERVICE_ITEM, 1, 500)])
		self.assertEqual(first.status, "Draft", first.match_result)

		# more than received on that receipt is flagged
		too_much = t.make_review(po, pr1, rows=[(t.STOCK_ITEM, 7, 100)])
		self.assertEqual(too_much.status, "Exception")

		first = self.approve_all(first)
		self.assertEqual(first.status, "Purchase Invoice Created", self.failures())

		# the remaining 4 units on a second receipt, and the rest of the service, match cleanly
		pr2 = self.as_admin(t.make_receipt, po, 4)
		second = t.make_review(po, pr2, rows=[(t.STOCK_ITEM, 4, 100), (t.SERVICE_ITEM, 1, 500)])
		self.assertEqual(second.status, "Draft", second.match_result)

	def test_mismatch_is_exception_and_blocks_approval(self):
		po = self.as_admin(t.make_purchase_order, service_qty=0)
		pr = self.as_admin(t.make_receipt, po, 10)
		review = t.make_review(po, pr, rows=[(t.STOCK_ITEM, 10, 110)])
		self.assertEqual(review.status, "Exception")
		self.assertIn("rate", review.match_result)

		submit_for_approval(review.name)
		self.assertEqual(frappe.db.get_value("AP Invoice Review", review.name, "status"), "Exception")
		self.assertFalse(frappe.db.exists("AP Invoice Approval", {"ap_invoice_review": review.name}))

		# resolving the difference makes it eligible again
		review.reload()
		review.items[0].rate = 100
		review.invoice_amount = 1000
		review.save()
		self.assertEqual(review.status, "Draft", review.match_result)

	def test_cannot_approve_own_invoice_and_amount_change_restarts(self):
		po = self.as_admin(t.make_purchase_order, stock_qty=600, service_qty=0)
		pr = self.as_admin(t.make_receipt, po, 600)
		review = t.make_review(po, pr)  # 60,000: needs level 1 and level 2
		submit_for_approval(review.name)
		self.assertEqual(frappe.db.count("AP Invoice Approval", {"ap_invoice_review": review.name}), 2)

		# the maker has the level 1 role but created the invoice
		with self.assertRaises(frappe.PermissionError):
			decide(review.name, "Approved")

		# level 2 role cannot decide level 1
		frappe.set_user(t.APPROVER_2)
		with self.assertRaises(frappe.PermissionError):
			decide(review.name, "Approved")

		frappe.set_user(t.APPROVER_1)
		self.assertEqual(decide(review.name, "Approved"), "Pending Approval")

		# the maker changes quantity and amount: approvals are cancelled, the flow restarts
		frappe.set_user(t.MAKER)
		review.reload()
		review.items[0].qty = 500
		review.invoice_amount = 50000
		review.save()
		self.assertEqual(review.status, "Draft", review.match_result)
		decisions = frappe.get_all(
			"AP Invoice Approval", filters={"ap_invoice_review": review.name}, pluck="decision"
		)
		self.assertEqual(set(decisions), {"Cancelled"})

		review = self.approve_all(review)
		self.assertEqual(review.status, "Purchase Invoice Created", review.match_result)

	def test_purchase_invoice_accounting_entries(self):
		po = self.as_admin(t.make_purchase_order, stock_qty=10, service_qty=1)
		pr = self.as_admin(t.make_receipt, po, 10)
		review = t.make_review(po, pr, rows=[(t.STOCK_ITEM, 10, 100), (t.SERVICE_ITEM, 1, 500)])
		review = self.approve_all(review)
		self.assertEqual(review.status, "Purchase Invoice Created", review.match_result)

		pi = frappe.get_doc("Purchase Invoice", review.purchase_invoice)
		self.assertEqual(pi.docstatus, 1)
		self.assertEqual(pi.bill_no, review.supplier_invoice_no)
		self.assertEqual(flt(pi.grand_total), 1500)

		gl = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": "Purchase Invoice", "voucher_no": pi.name, "is_cancelled": 0},
			fields=["account", "debit", "credit"],
		)
		by_account = {}
		for d in gl:
			by_account.setdefault(d.account, [0, 0])
			by_account[d.account][0] += flt(d.debit)
			by_account[d.account][1] += flt(d.credit)

		self.assertEqual(by_account[pi.credit_to], [0, 1500])  # supplier payable
		srbnb = frappe.get_cached_value("Company", t.COMPANY, "stock_received_but_not_billed")
		self.assertEqual(by_account[srbnb][0], 1000)  # received goods clear SRBNB
		service_account = next(d.expense_account for d in pi.items if d.item_code == t.SERVICE_ITEM)
		self.assertEqual(by_account[service_account][0], 500)
		self.assertEqual(sum(v[0] for v in by_account.values()), sum(v[1] for v in by_account.values()))

	def test_rerunning_payment_batch_does_not_pay_twice(self):
		review = self.approved_invoice()
		batch = self.make_batch(review.purchase_invoice, 400)

		first = self.as_admin(process_batch, batch.name)
		second = self.as_admin(process_batch, batch.name)

		self.assertEqual(first["Success"], 1, self.failures())
		self.assertEqual(second, {"Success": 0, "Failed": 0, "Skipped": 1})
		self.assertEqual(len(self.payments_for(review.purchase_invoice)), 1)
		self.assertEqual(
			flt(frappe.db.get_value("Purchase Invoice", review.purchase_invoice, "outstanding_amount")), 600
		)
		self.assertTrue(
			frappe.db.exists(
				"AP Processing Log",
				{"reference_name": review.purchase_invoice, "status": "Skipped"},
			)
		)

		# the AP Outstanding Summary report shows ERPNext's paid / outstanding figures
		rows = self.as_admin(
			execute_report, {"company": t.COMPANY, "supplier": t.SUPPLIER, "status": "Partly Paid"}
		)[1]
		row = next(r for r in rows if r.purchase_invoice == review.purchase_invoice)
		self.assertEqual((row.invoice_amount, row.paid_amount, row.outstanding_amount), (1000, 400, 600))
		self.assertEqual(row.approval_status, "Approved")

	def make_batch(self, purchase_invoice, amount):
		"""A batch of its own for this invoice: take it out of the auto-created Draft batch first."""
		self.as_admin(remove_from_draft_batches, purchase_invoice)
		return self.as_admin(
			lambda: frappe.get_doc(
				{
					"doctype": "AP Payment Batch",
					"company": t.COMPANY,
					"bank_account": t.bank_account(),
					"payment_date": nowdate(),
					"invoices": [{"purchase_invoice": purchase_invoice, "payment_amount": amount}],
				}
			).insert()
		)

	def payments_for(self, purchase_invoice):
		return frappe.get_all(
			"Payment Entry Reference",
			filters={"reference_name": purchase_invoice, "docstatus": 1},
			pluck="parent",
		)

	def approved_invoice_due(self, days):
		"""Approved invoice with its own due date, so its auto-created batch holds only this invoice."""
		po = self.as_admin(t.make_purchase_order, stock_qty=10, service_qty=0)
		pr = self.as_admin(t.make_receipt, po, 10)
		review = t.make_review(po, pr, save=False)
		review.due_date = add_days(nowdate(), days)
		review.insert()
		review = self.approve_all(review)
		self.assertEqual(review.status, "Purchase Invoice Created", review.match_result)
		return review

	def batch_of(self, purchase_invoice):
		return frappe.db.get_value(
			"AP Payment Batch Item",
			{"purchase_invoice": purchase_invoice, "parenttype": "AP Payment Batch"},
			["parent", "payment_amount", "payment_entry"],
			as_dict=True,
		)

	def test_approved_invoice_is_added_to_draft_batch(self):
		review = self.approved_invoice_due(77)
		row = self.batch_of(review.purchase_invoice)
		self.assertTrue(row, self.failures())

		batch = frappe.get_doc("AP Payment Batch", row.parent)
		self.assertEqual(batch.status, "Draft")  # collected only: nobody has paid it yet
		self.assertEqual(str(batch.payment_date), str(review.due_date))
		self.assertEqual(batch.bank_account, t.bank_account())
		self.assertEqual(flt(row.payment_amount), 1000)
		self.assertEqual(flt(batch.total_amount), 1000)
		self.assertFalse(row.payment_entry)
		self.assertFalse(self.payments_for(review.purchase_invoice))

		# paid by hand before the batch runs: the batch skips it instead of failing
		def pay_by_hand():
			gl_account = frappe.db.get_value("Bank Account", t.bank_account(), "account")
			pe = get_payment_entry("Purchase Invoice", review.purchase_invoice, bank_account=gl_account)
			pe.reference_no = "MANUAL"
			pe.reference_date = nowdate()
			pe.insert()
			pe.submit()

		self.as_admin(pay_by_hand)
		self.assertEqual(
			self.as_admin(process_batch, batch.name), {"Success": 0, "Failed": 0, "Skipped": 1}
		)
		self.assertEqual(len(self.payments_for(review.purchase_invoice)), 1)

	def test_cancelled_invoice_leaves_draft_batch(self):
		review = self.approved_invoice_due(78)
		batch_name = self.batch_of(review.purchase_invoice).parent

		self.as_admin(lambda: frappe.get_doc("Purchase Invoice", review.purchase_invoice).cancel())

		self.assertFalse(self.batch_of(review.purchase_invoice))
		self.assertFalse(frappe.db.exists("AP Payment Batch", batch_name))  # it held only this invoice
		self.assertEqual(frappe.db.get_value("AP Invoice Review", review.name, "status"), "Approved")

	def test_bank_statement_duplicates_and_confirmation(self):
		review = self.approved_invoice()
		batch = self.make_batch(review.purchase_invoice, 1000)
		self.as_admin(process_batch, batch.name)
		payment_entry = self.payments_for(review.purchase_invoice)[0]

		today = nowdate()
		csv_text = "\n".join(
			[
				"Date,Description,Reference,Debit,Credit",
				f"{today},Supplier payment,{batch.name},1000,",
				f"{today},Supplier payment,{batch.name},1000,",  # duplicate of the row above
				f"{today},Bank charges,CHG-{frappe.generate_hash(length=6)},25,",
			]
		)
		statement = self.as_admin(self.make_statement, csv_text)

		self.as_admin(import_statement, statement.name)
		statement.reload()
		self.assertEqual(
			[d.match_status for d in statement.transactions], ["Unmatched", "Duplicate", "Unmatched"]
		)

		self.as_admin(suggest_matches, statement.name)
		statement.reload()
		payment_row, _duplicate, charge_row = statement.transactions
		self.assertEqual(payment_row.match_status, "Suggested")
		self.assertEqual(payment_row.suggested_voucher, payment_entry)
		self.assertFalse(payment_row.matched_voucher)  # needs user confirmation
		self.assertEqual(charge_row.match_status, "Unmatched")

		self.as_admin(confirm_match, statement.name, payment_row.name)
		statement.reload()
		self.assertEqual(statement.transactions[0].match_status, "Matched")
		self.assertEqual(statement.transactions[0].matched_voucher, payment_entry)
		self.assertEqual(statement.transactions[2].match_status, "Unmatched")  # still open for review
		self.assertEqual(statement.status, "Imported")
		self.assertTrue(frappe.db.get_value("Payment Entry", payment_entry, "clearance_date"))

		# importing the same file again flags every row as a duplicate
		again = self.as_admin(self.make_statement, csv_text)
		self.as_admin(import_statement, again.name)
		again.reload()
		self.assertEqual({d.match_status for d in again.transactions}, {"Duplicate"})

	def make_statement(self, csv_text):
		file_doc = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"statement-{frappe.generate_hash(length=6)}.csv",
				"content": csv_text,
				"is_private": 1,
			}
		).insert()
		return frappe.get_doc(
			{
				"doctype": "AP Bank Statement",
				"company": t.COMPANY,
				"bank_account": t.bank_account(),
				"upload_file": file_doc.file_url,
			}
		).insert()
