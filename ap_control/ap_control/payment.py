"""Payment Entry creation for an AP Payment Batch.

Every Purchase Invoice created by AP Control is added to a Draft batch for its due date
(add_to_payment_batch). Nothing is paid until someone clicks Process Payments.

Payment Entries are built with ERPNext's get_payment_entry() and posted with insert() / submit().
Re-running a batch never pays the same invoice twice: a row is skipped when it already has a
submitted Payment Entry, or when a submitted Payment Entry with reference_no = batch name already
pays that invoice (covers a run that crashed after the payment but before the row was updated).
"""

import frappe
from erpnext.accounts.doctype.bank_account.bank_account import get_default_company_bank_account
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry
from frappe import _
from frappe.query_builder.functions import Sum
from frappe.utils import cstr, flt, getdate, nowdate, strip_html

from ap_control.ap_control.utils import failure_count, log_processing

BATCH = "AP Payment Batch"
BATCH_ITEM = "AP Payment Batch Item"
ACTION = "Create Payment Entry"
ADD_ACTION = "Add to Payment Batch"


def add_to_payment_batch(purchase_invoice):
	"""Add a new Purchase Invoice to the Draft batch for its company, bank account and due date.

	The batch is created if there is none. A failure is logged and never undoes the Purchase Invoice.
	"""
	pi = frappe.db.get_value(
		"Purchase Invoice",
		purchase_invoice,
		["company", "supplier", "due_date", "outstanding_amount"],
		as_dict=True,
	)
	bank_account = get_default_company_bank_account(pi.company, "Supplier", pi.supplier)
	if not bank_account:
		log_processing(
			"Purchase Invoice",
			purchase_invoice,
			ADD_ACTION,
			"Skipped",
			_("No default company Bank Account for {0}").format(pi.company),
		)
		return None

	frappe.db.savepoint("ap_add_to_batch")
	try:
		batch = _draft_batch(pi.company, bank_account, max(getdate(pi.due_date), getdate(nowdate())))
		batch.append("invoices", {"purchase_invoice": purchase_invoice, "payment_amount": pi.outstanding_amount})
		batch.flags.ignore_permissions = True  # system step after the completed approval chain
		batch.save()
	except Exception as e:
		frappe.db.rollback(save_point="ap_add_to_batch")
		frappe.clear_messages()
		message = strip_html(cstr(e)) or e.__class__.__name__
		retries = failure_count("Purchase Invoice", purchase_invoice, ADD_ACTION)
		log_processing("Purchase Invoice", purchase_invoice, ADD_ACTION, "Failed", message, retries)
		return None

	log_processing("Purchase Invoice", purchase_invoice, ADD_ACTION, "Success", batch.name)
	return batch.name


def _draft_batch(company, bank_account, payment_date):
	name = frappe.db.get_value(
		BATCH,
		{"company": company, "bank_account": bank_account, "payment_date": payment_date, "status": "Draft"},
		"name",
		order_by="creation asc",
		for_update=True,
	)
	if name:
		return frappe.get_doc(BATCH, name)
	return frappe.get_doc(
		{"doctype": BATCH, "company": company, "bank_account": bank_account, "payment_date": payment_date}
	)


def remove_from_draft_batches(purchase_invoice):
	"""Take an unpaid invoice out of every Draft batch. An emptied batch is deleted unless it has a log."""
	item = frappe.qb.DocType(BATCH_ITEM)
	batch = frappe.qb.DocType(BATCH)
	rows = (
		frappe.qb.from_(item)
		.join(batch)
		.on(item.parent == batch.name)
		.select(item.name, item.parent)
		.where(
			(item.parenttype == BATCH)
			& (item.purchase_invoice == purchase_invoice)
			& (item.payment_entry.isnull() | (item.payment_entry == ""))
			& (batch.status == "Draft")
		)
		.run(as_dict=True)
	)

	for row in rows:
		frappe.db.delete(BATCH_ITEM, row.name)
		remaining = (
			frappe.qb.from_(item)
			.select(Sum(item.payment_amount))
			.where((item.parent == row.parent) & (item.parenttype == BATCH))
			.run()[0][0]
		)
		has_log = frappe.db.exists(
			"AP Processing Log", {"reference_doctype": BATCH, "reference_name": row.parent}
		)
		if remaining is None and not has_log:
			frappe.delete_doc(BATCH, row.parent, ignore_permissions=True)
		else:
			frappe.db.set_value(BATCH, row.parent, "total_amount", flt(remaining))
		log_processing(
			"Purchase Invoice", purchase_invoice, "Remove from Payment Batch", "Success", row.parent
		)


@frappe.whitelist()
def get_payable_invoices(company, supplier=None):
	"""Submitted Purchase Invoices with an outstanding balance, oldest due date first."""
	filters = {"company": company, "docstatus": 1, "is_return": 0, "outstanding_amount": [">", 0]}
	if supplier:
		filters["supplier"] = supplier
	return frappe.get_list(
		"Purchase Invoice",
		filters=filters,
		fields=[
			"name as purchase_invoice",
			"supplier",
			"outstanding_amount",
			"outstanding_amount as payment_amount",
		],
		order_by="due_date asc",
	)


@frappe.whitelist()
def process_batch(batch_name):
	frappe.db.get_value(BATCH, batch_name, "name", for_update=True)  # one run at a time
	batch = frappe.get_doc(BATCH, batch_name)
	batch.check_permission("write")
	if not batch.invoices:
		frappe.throw(_("Add invoices to the batch first"))

	linked = [d.payment_entry for d in batch.invoices if d.payment_entry]
	pe_docstatus = dict(
		frappe.get_all(
			"Payment Entry", filters={"name": ["in", linked]}, fields=["name", "docstatus"], as_list=True
		)
		if linked
		else []
	)
	paid_by_batch = _payments_with_reference(batch.name)
	outstanding = dict(
		frappe.get_all(
			"Purchase Invoice",
			filters={"name": ["in", [d.purchase_invoice for d in batch.invoices]]},
			fields=["name", "outstanding_amount"],
			as_list=True,
		)
	)

	counts = {"Success": 0, "Failed": 0, "Skipped": 0}
	for row in batch.invoices:
		existing = row.payment_entry if pe_docstatus.get(row.payment_entry) == 1 else None
		existing = existing or paid_by_batch.get(row.purchase_invoice)
		if existing:
			row.db_set({"payment_entry": existing, "result": _("Already paid by {0}").format(existing)})
			log_processing(
				"Purchase Invoice",
				row.purchase_invoice,
				ACTION,
				"Skipped",
				_("Already paid by {0}").format(existing),
			)
			counts["Skipped"] += 1
			continue

		if flt(outstanding.get(row.purchase_invoice)) <= 0:
			message = _("Nothing outstanding: already paid outside this batch")
			row.db_set("result", message)
			log_processing("Purchase Invoice", row.purchase_invoice, ACTION, "Skipped", message)
			counts["Skipped"] += 1
			continue

		amount = min(flt(row.payment_amount), flt(outstanding[row.purchase_invoice]))
		frappe.db.savepoint("ap_payment_row")
		try:
			pe = _make_payment_entry(batch, row, amount)
		except Exception as e:
			frappe.db.rollback(save_point="ap_payment_row")
			frappe.clear_messages()
			message = strip_html(cstr(e)) or e.__class__.__name__
			retries = failure_count("Purchase Invoice", row.purchase_invoice, ACTION)
			row.db_set({"payment_entry": None, "result": _("Failed: {0}").format(message)})
			log_processing("Purchase Invoice", row.purchase_invoice, ACTION, "Failed", message, retries)
			counts["Failed"] += 1
			continue

		row.db_set({"payment_entry": pe.name, "result": _("Paid")})
		log_processing("Purchase Invoice", row.purchase_invoice, ACTION, "Success", pe.name)
		counts["Success"] += 1

	if not counts["Failed"]:
		status = "Processed"
	elif counts["Success"] or counts["Skipped"]:
		status = "Partially Failed"
	else:
		status = "Failed"
	batch.db_set("status", status)
	log_processing(
		BATCH, batch.name, "Process Batch", "Failed" if counts["Failed"] else "Success", cstr(counts)
	)

	frappe.msgprint(
		_("Paid: {0}, already paid (skipped): {1}, failed: {2}").format(
			counts["Success"], counts["Skipped"], counts["Failed"]
		),
		title=_("Batch {0}").format(status),
		indicator="green" if status == "Processed" else "orange",
	)
	return counts


def _make_payment_entry(batch, row, amount):
	# ERPNext expects the bank's ledger here; the Bank Account record goes on the Payment Entry
	gl_account = frappe.get_cached_value("Bank Account", batch.bank_account, "account")
	pe = get_payment_entry(
		"Purchase Invoice",
		row.purchase_invoice,
		party_amount=amount,
		bank_account=gl_account,
	)
	pe.bank_account = batch.bank_account
	pe.posting_date = batch.payment_date
	pe.reference_no = batch.name
	pe.reference_date = batch.payment_date
	pe.remarks = _("Paid through AP Payment Batch {0}").format(batch.name)
	pe.insert()
	pe.submit()
	return pe


def _payments_with_reference(batch_name):
	"""{purchase_invoice: payment_entry} for submitted Payment Entries made by this batch."""
	pe = frappe.qb.DocType("Payment Entry")
	ref = frappe.qb.DocType("Payment Entry Reference")
	return dict(
		frappe.qb.from_(ref)
		.join(pe)
		.on(ref.parent == pe.name)
		.select(ref.reference_name, pe.name)
		.where(
			(pe.docstatus == 1)
			& (pe.reference_no == batch_name)
			& (ref.reference_doctype == "Purchase Invoice")
		)
		.run()
	)


def on_payment_entry_cancel(doc, method=None):
	"""doc_event: a cancelled Payment Entry frees its batch row so the batch can be run again."""
	rows = frappe.get_all(
		"AP Payment Batch Item",
		filters={"payment_entry": doc.name, "parenttype": BATCH},
		fields=["name", "parent"],
	)
	for row in rows:
		frappe.db.set_value(
			"AP Payment Batch Item",
			row.name,
			{"payment_entry": None, "result": _("Payment Entry {0} cancelled").format(doc.name)},
		)
		frappe.db.set_value(BATCH, row.parent, "status", "Draft")
		log_processing(BATCH, row.parent, "Payment Entry Cancelled", "Success", doc.name)
