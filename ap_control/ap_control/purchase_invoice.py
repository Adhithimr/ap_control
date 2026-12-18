"""Purchase Invoice creation for an approved AP Invoice Review.

All accounting is done by ERPNext: the invoice is built by its PO -> Purchase Invoice mapper and
posted by the normal insert() / submit(), which creates the GL entries. Nothing here touches GL Entry.
The new invoice is then added to a Draft AP Payment Batch for its due date.
"""

import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import get_mapped_purchase_invoice
from frappe import _
from frappe.utils import cstr, flt

from ap_control.ap_control.payment import add_to_payment_batch, remove_from_draft_batches
from ap_control.ap_control.utils import failure_count, log_processing

ACTION = "Create Purchase Invoice"


def build_purchase_invoice(review):
	"""Return an unsaved Purchase Invoice for the review, with totals calculated."""
	rows = {d.po_detail: d for d in review.items}
	pi = get_mapped_purchase_invoice(
		review.purchase_order, ignore_permissions=True, args={"filtered_children": list(rows)}
	)

	for item in pi.items:
		row = rows[item.po_detail]
		item.qty = flt(row.qty)
		if row.pr_detail:
			item.purchase_receipt = review.purchase_receipt
			item.pr_detail = row.pr_detail
		if review.cost_center:
			item.cost_center = review.cost_center

	pi.bill_no = review.supplier_invoice_no
	pi.bill_date = review.invoice_date
	pi.set_posting_time = 1
	pi.posting_date = review.invoice_date
	pi.due_date = review.due_date
	pi.payment_schedule = []  # rebuilt by ERPNext from posting / due date on validate
	if review.cost_center:
		pi.cost_center = review.cost_center
	pi.remarks = _("Created from AP Invoice Review {0}").format(review.name)

	pi.run_method("calculate_taxes_and_totals")
	return pi


def create_purchase_invoice(review_name):
	"""Create and submit the Purchase Invoice. Safe to call again: returns the existing one.

	Runs inside a savepoint: on failure the partial work is undone, the error is logged in
	AP Processing Log and shown to the user, and the review stays Approved so it can be retried.
	"""
	review = frappe.get_doc("AP Invoice Review", review_name)
	if review.purchase_invoice:
		return review.purchase_invoice
	if review.status != "Approved":
		frappe.throw(_("Only an approved review can create a Purchase Invoice"))

	frappe.db.savepoint("ap_create_pi")
	try:
		pi = build_purchase_invoice(review)
		pi.flags.ignore_permissions = True  # authorised by the completed approval chain
		pi.insert()
		pi.submit()
	except Exception as e:
		frappe.db.rollback(save_point="ap_create_pi")
		message = cstr(e) or e.__class__.__name__
		log_processing(
			review.doctype,
			review.name,
			ACTION,
			"Failed",
			message,
			failure_count(review.doctype, review.name, ACTION),
		)
		frappe.msgprint(
			_("Purchase Invoice could not be created: {0}").format(message),
			title=_("Purchase Invoice Failed"),
			indicator="red",
		)
		return None

	review.db_set({"purchase_invoice": pi.name, "status": "Purchase Invoice Created"})
	review.add_comment("Info", _("Purchase Invoice {0} created and submitted").format(pi.name))
	log_processing(review.doctype, review.name, ACTION, "Success", pi.name)
	add_to_payment_batch(pi.name)
	return pi.name


@frappe.whitelist()
def retry_purchase_invoice(review_name):
	"""Button on an Approved review whose Purchase Invoice creation failed earlier."""
	frappe.get_doc("AP Invoice Review", review_name).check_permission("write")
	frappe.db.get_value("AP Invoice Review", review_name, "name", for_update=True)
	return create_purchase_invoice(review_name)


def on_purchase_invoice_cancel(doc, method=None):
	"""doc_event: a cancelled Purchase Invoice leaves its Draft batches and sends its review back to Approved."""
	remove_from_draft_batches(doc.name)
	review = frappe.db.get_value("AP Invoice Review", {"purchase_invoice": doc.name})
	if not review:
		return
	frappe.db.set_value("AP Invoice Review", review, {"purchase_invoice": None, "status": "Approved"})
	log_processing("AP Invoice Review", review, "Purchase Invoice Cancelled", "Success", doc.name)
