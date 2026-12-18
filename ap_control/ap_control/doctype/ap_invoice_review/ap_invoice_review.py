# Copyright (c) 2026, Adhithi M R and contributors
# For license information, please see license.txt

from collections import defaultdict

import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import get_mapped_purchase_invoice
from erpnext.stock.doctype.purchase_receipt.purchase_receipt import (
	get_invoiced_qty_map,
	get_returned_qty_map,
)
from frappe import _
from frappe.model.document import Document
from frappe.query_builder.functions import Sum
from frappe.utils import cstr, flt, getdate

# Matching runs only while the review is still being prepared.
EDITABLE_STATUSES = ("Draft", "Exception")
# Reviews in these statuses hold ("reserve") their quantities against the PO / PR lines.
RESERVING_STATUSES = ("Pending Approval", "Approved")
# Changing any of these after approval has started cancels the approvals and restarts the flow.
APPROVAL_FIELDS = (
	"supplier",
	"company",
	"supplier_invoice_no",
	"invoice_date",
	"due_date",
	"currency",
	"invoice_amount",
	"purchase_order",
	"purchase_receipt",
	"cost_center",
)


class APInvoiceReview(Document):
	def validate(self):
		old = self.get_doc_before_save()

		# status and purchase_invoice are only changed by server code (db_set), never by a save
		self.status = old.status if old else "Draft"
		self.purchase_invoice = old.purchase_invoice if old else None

		if self.purchase_invoice:
			frappe.throw(
				_("Purchase Invoice {0} is already created, this review can no longer be edited").format(
					self.purchase_invoice
				)
			)

		if getdate(self.due_date) < getdate(self.invoice_date):
			frappe.throw(_("Due Date cannot be before Invoice Date"))

		self.check_duplicate()

		if old and self.status not in EDITABLE_STATUSES and self.approval_data_changed(old):
			self.reset_approvals()

		if self.status in EDITABLE_STATUSES:
			self.match_documents()

	def check_duplicate(self):
		filters = {"supplier": self.supplier, "company": self.company}

		in_review = frappe.db.exists(
			self.doctype,
			{
				**filters,
				"supplier_invoice_no": self.supplier_invoice_no,
				"name": ["!=", self.name],
			},
		)
		in_invoice = frappe.db.exists(
			"Purchase Invoice",
			{**filters, "bill_no": self.supplier_invoice_no, "docstatus": ["<", 2]},
		)

		if in_review or in_invoice:
			frappe.throw(
				_("Supplier invoice {0} is already recorded for {1} in {2}").format(
					self.supplier_invoice_no, self.supplier, in_review or in_invoice
				),
				title=_("Duplicate Supplier Invoice"),
			)


	def approval_data_changed(self, old):
		for fieldname in APPROVAL_FIELDS:
			if _normalise(self, fieldname) != _normalise(old, fieldname):
				return True
		return _item_signature(self) != _item_signature(old)

	def reset_approvals(self):
		frappe.db.set_value(
			"AP Invoice Approval",
			{"ap_invoice_review": self.name, "decision": ["!=", "Cancelled"]},
			"decision",
			"Cancelled",
		)
		self.add_comment("Info", _("Invoice data changed after approval started: approvals were reset"))
		frappe.msgprint(
			_("Invoice data changed: previous approvals were cancelled. Submit for approval again.")
		)
		self.status = "Draft"


	def match_documents(self):
		errors = []

		if not self.purchase_order:
			errors.append(_("Purchase Order is required"))
		else:
			po = frappe.get_doc("Purchase Order", self.purchase_order)
			for label, ok in (
				(_("Purchase Order is not submitted"), po.docstatus == 1),
				(_("Supplier differs from the Purchase Order"), po.supplier == self.supplier),
				(_("Company differs from the Purchase Order"), po.company == self.company),
				(_("Currency differs from the Purchase Order"), po.currency == self.currency),
			):
				if not ok:
					errors.append(label)

			if not errors:
				self.match_items(po, errors)

		if not errors:
			self.match_invoice_total(errors)

		if errors:
			self.status = "Exception"
			self.match_result = "\n".join(errors)
		else:
			self.status = "Draft"
			self.match_result = _("Matched with Purchase Order / Purchase Receipt")

	def match_items(self, po, errors):
		if not self.items:
			errors.append(_("Add at least one item"))
			return

		po_items = {d.name: d for d in po.items}
		billed = _billed_qty_by_po_detail(list(po_items))
		reserved = _reserved_qty(self.name, "po_detail", list(po_items))
		stock_items = set(
			frappe.get_all(
				"Item",
				filters={"name": ["in", [d.item_code for d in po.items]], "is_stock_item": 1},
				pluck="name",
			)
		)
		receipt_lines = self.get_receipt_lines(po, errors)
		rate_precision = self.precision("rate", "items") or 2

		claimed_po, claimed_pr = defaultdict(float), defaultdict(float)
		for row in self.items:
			row.amount = flt(row.qty) * flt(row.rate)
			row.pr_detail = None
			po_item = po_items.get(row.po_detail)

			if not po_item or po_item.item_code != row.item_code:
				errors.append(
					_("Row {0}: item {1} is not on this Purchase Order").format(row.idx, row.item_code)
				)
				continue
			if flt(row.qty) <= 0:
				errors.append(_("Row {0}: quantity must be greater than zero").format(row.idx))
				continue
			if po_item.name in claimed_po:
				errors.append(_("Row {0}: Purchase Order line already used in another row").format(row.idx))
				continue

			claimed_po[po_item.name] += flt(row.qty)
			unbilled = flt(po_item.qty) - flt(billed.get(po_item.name)) - flt(reserved.get(po_item.name))
			if claimed_po[po_item.name] > unbilled:
				errors.append(
					_("Row {0}: quantity {1} is more than the unbilled Purchase Order quantity {2}").format(
						row.idx, claimed_po[po_item.name], unbilled
					)
				)
			if flt(row.rate, rate_precision) != flt(po_item.rate, rate_precision):
				errors.append(
					_("Row {0}: rate {1} differs from the Purchase Order rate {2}").format(
						row.idx, row.rate, po_item.rate
					)
				)

			# services (non stock items) need no receipt
			if po_item.item_code not in stock_items:
				continue

			pr_line = receipt_lines.get(po_item.name)
			if not pr_line:
				errors.append(
					_("Row {0}: no Purchase Receipt line for item {1}").format(row.idx, row.item_code)
				)
				continue

			row.pr_detail = pr_line.name
			claimed_pr[pr_line.name] += flt(row.qty)
			if claimed_pr[pr_line.name] > pr_line.available:
				errors.append(
					_("Row {0}: only {1} received on {2} and not yet invoiced").format(
						row.idx, pr_line.available, self.purchase_receipt
					)
				)

	def get_receipt_lines(self, po, errors):
		"""PR lines of this PO, keyed by PO line, with the quantity still available to invoice."""
		if not self.purchase_receipt:
			return {}

		pr = frappe.db.get_value(
			"Purchase Receipt",
			self.purchase_receipt,
			["docstatus", "supplier", "company", "is_return"],
			as_dict=True,
		)
		if pr.docstatus != 1 or pr.is_return or pr.supplier != self.supplier or pr.company != self.company:
			errors.append(
				_("Purchase Receipt must be submitted, not a return, with the same supplier and company")
			)
			return {}

		lines = frappe.get_all(
			"Purchase Receipt Item",
			filters={"parent": self.purchase_receipt, "purchase_order": po.name},
			fields=["name", "purchase_order_item", "qty"],
		)
		# ERPNext's own maps, the same ones its PR -> PI mapper uses
		invoiced = get_invoiced_qty_map(self.purchase_receipt)
		returned = get_returned_qty_map(self.purchase_receipt)
		reserved = _reserved_qty(self.name, "pr_detail", [d.name for d in lines])

		out = {}
		for line in lines:
			line.available = (
				flt(line.qty)
				- flt(invoiced.get(line.name))
				- flt(returned.get(line.name))
				- flt(reserved.get(line.name))
			)
			out.setdefault(line.purchase_order_item, line)
		return out

	def match_invoice_total(self, errors):
		"""Build the Purchase Invoice with ERPNext's mapper (not saved) and compare its total."""
		from ap_control.ap_control.purchase_invoice import build_purchase_invoice

		try:
			pi = build_purchase_invoice(self)
		except frappe.ValidationError as e:
			errors.append(_("Purchase Invoice could not be prepared: {0}").format(cstr(e)))
			return

		self.tax_amount = pi.total_taxes_and_charges
		expected = {flt(pi.grand_total, 2), flt(pi.rounded_total, 2)}
		if flt(self.invoice_amount, 2) not in expected:
			errors.append(
				_("Invoice Amount {0} does not match items + taxes from the Purchase Order: {1}").format(
					self.invoice_amount, pi.grand_total
				)
			)


def _normalise(doc, fieldname):
	value = doc.get(fieldname)
	if doc.meta.get_field(fieldname).fieldtype in ("Currency", "Float", "Int"):
		return flt(value, 6)
	return cstr(value)


def _item_signature(doc):
	return sorted((cstr(d.item_code), cstr(d.po_detail), flt(d.qty, 6), flt(d.rate, 6)) for d in doc.items)


def _billed_qty_by_po_detail(po_details):
	if not po_details:
		return {}
	pii = frappe.qb.DocType("Purchase Invoice Item")
	return dict(
		frappe.qb.from_(pii)
		.select(pii.po_detail, Sum(pii.qty))
		.where((pii.docstatus == 1) & pii.po_detail.isin(po_details))
		.groupby(pii.po_detail)
		.run()
	)


def _reserved_qty(exclude_review, fieldname, details):
	"""Quantity held by other reviews that are in approval, so two reviews cannot bill the same line."""
	if not details:
		return {}
	review = frappe.qb.DocType("AP Invoice Review")
	item = frappe.qb.DocType("AP Invoice Review Item")
	return dict(
		frappe.qb.from_(item)
		.join(review)
		.on(item.parent == review.name)
		.select(item[fieldname], Sum(item.qty))
		.where(
			(item.parenttype == "AP Invoice Review")
			& (review.name != cstr(exclude_review))
			& review.status.isin(RESERVING_STATUSES)
			& item[fieldname].isin(details)
		)
		.groupby(item[fieldname])
		.run()
	)


@frappe.whitelist()
def get_po_items(purchase_order):
	"""Unbilled PO lines, from ERPNext's own PO -> Purchase Invoice mapper."""
	pi = get_mapped_purchase_invoice(purchase_order)
	return [
		{"item_code": d.item_code, "qty": d.qty, "rate": d.rate, "amount": d.amount, "po_detail": d.po_detail}
		for d in pi.items
	]
