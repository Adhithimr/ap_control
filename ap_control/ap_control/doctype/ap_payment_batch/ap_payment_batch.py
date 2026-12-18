# Copyright (c) 2026, Adhithi M R and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import flt


class APPaymentBatch(Document):
	def validate(self):
		if self.is_new():
			self.status = "Draft"
		if self.get_doc_before_save() and self.get_doc_before_save().status == "Processed":
			frappe.throw(_("A processed batch cannot be changed"))

		self.validate_bank_account()
		self.validate_invoices()
		self.total_amount = sum(flt(d.payment_amount) for d in self.invoices)

	def validate_bank_account(self):
		account = frappe.db.get_value(
			"Bank Account", self.bank_account, ["company", "is_company_account", "account"], as_dict=True
		)
		if account.company != self.company or not account.is_company_account or not account.account:
			frappe.throw(
				_("Bank Account must be a company account of {0} linked to a ledger").format(self.company)
			)

	def validate_invoices(self):
		names = [d.purchase_invoice for d in self.invoices]
		if len(names) != len(set(names)):
			frappe.throw(_("A Purchase Invoice can be added only once per batch"))
		if not names:
			return

		invoices = {
			d.name: d
			for d in frappe.get_all(
				"Purchase Invoice",
				filters={"name": ["in", names]},
				fields=["name", "docstatus", "company", "supplier", "outstanding_amount", "is_return"],
			)
		}
		in_other_batches = self.invoices_in_other_open_batches(names)

		for row in self.invoices:
			if row.payment_entry:
				continue  # already paid: the row is final

			pi = invoices[row.purchase_invoice]
			if pi.docstatus != 1 or pi.is_return or pi.company != self.company:
				frappe.throw(
					_("Row {0}: {1} must be a submitted Purchase Invoice of {2}").format(
						row.idx, row.purchase_invoice, self.company
					)
				)
			if flt(pi.outstanding_amount) <= 0:
				frappe.throw(
					_("Row {0}: {1} has no outstanding amount").format(row.idx, row.purchase_invoice)
				)
			if row.purchase_invoice in in_other_batches:
				frappe.throw(
					_("Row {0}: {1} is already waiting for payment in batch {2}").format(
						row.idx, row.purchase_invoice, in_other_batches[row.purchase_invoice]
					)
				)

			row.supplier = pi.supplier
			row.outstanding_amount = pi.outstanding_amount
			if not flt(row.payment_amount):
				row.payment_amount = pi.outstanding_amount
			if flt(row.payment_amount) <= 0 or flt(row.payment_amount) > flt(pi.outstanding_amount):
				frappe.throw(
					_("Row {0}: Payment Amount must be more than 0 and at most the outstanding {1}").format(
						row.idx, pi.outstanding_amount
					)
				)

	def invoices_in_other_open_batches(self, names):
		batch = frappe.qb.DocType("AP Payment Batch")
		item = frappe.qb.DocType("AP Payment Batch Item")
		return dict(
			frappe.qb.from_(item)
			.join(batch)
			.on(item.parent == batch.name)
			.select(item.purchase_invoice, batch.name)
			.where(
				(item.parenttype == "AP Payment Batch")
				& (batch.name != (self.name or ""))
				& (batch.status != "Processed")
				& item.payment_entry.isnull()
				& item.purchase_invoice.isin(names)
			)
			.run()
		)
