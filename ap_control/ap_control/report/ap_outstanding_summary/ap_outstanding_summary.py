# Copyright (c) 2026, Adhithi M R and contributors
# For license information, please see license.txt

"""AP Outstanding Summary.

Paid and outstanding amounts come from ERPNext: open invoices from the same engine as the
Accounts Payable report (Payment Ledger based), fully paid invoices from Purchase Invoice's
own outstanding_amount. This report only filters the rows and adds the AP approval status.
"""

import frappe
from erpnext.accounts.report.accounts_receivable.accounts_receivable import ReceivablePayableReport
from frappe import _
from frappe.utils import flt, getdate, nowdate

STATUSES = ("Paid", "Partly Paid", "Unpaid", "Overdue")


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if not filters.company:
		frappe.throw(_("Company is required"))
	rows = get_open_invoices(filters)
	if filters.status in (None, "", "Paid"):
		rows += get_paid_invoices(filters)

	rows = [r for r in rows if in_date_range(r, filters)]
	set_status(rows)
	if filters.status:
		rows = [r for r in rows if r.status == filters.status]
	set_approval_status(rows)

	rows.sort(key=lambda r: (r.supplier or "", getdate(r.posting_date), r.purchase_invoice))
	return get_columns(), rows


def get_open_invoices(filters):
	"""Invoices with an outstanding balance, from ERPNext's Accounts Payable engine."""
	ap_filters = {"company": filters.company, "report_date": nowdate(), "party_type": "Supplier"}
	if filters.supplier:
		ap_filters["party"] = [filters.supplier]
	if filters.cost_center:
		ap_filters["cost_center"] = filters.cost_center

	_columns, data, *_rest = ReceivablePayableReport(ap_filters).run(
		{"account_type": "Payable", "naming_by": ["Buying Settings", "supp_master_name"]}
	)
	return [
		frappe._dict(
			supplier=d.party,
			purchase_invoice=d.voucher_no,
			posting_date=d.posting_date,
			due_date=d.due_date,
			invoice_amount=flt(d.invoiced),
			paid_amount=flt(d.paid) + flt(d.credit_note),
			outstanding_amount=flt(d.outstanding),
		)
		for d in data
		if d.get("voucher_type") == "Purchase Invoice"
	]


def get_paid_invoices(filters):
	"""Fully paid invoices: they no longer appear in the payable engine."""
	conditions = {"company": filters.company, "docstatus": 1, "is_return": 0, "outstanding_amount": 0}
	if filters.supplier:
		conditions["supplier"] = filters.supplier
	if filters.cost_center:
		conditions["cost_center"] = filters.cost_center
	if filters.from_date and filters.to_date:
		conditions["posting_date"] = ["between", [filters.from_date, filters.to_date]]

	return [
		frappe._dict(
			supplier=d.supplier,
			purchase_invoice=d.name,
			posting_date=d.posting_date,
			due_date=d.due_date,
			invoice_amount=flt(d.grand_total),
			paid_amount=flt(d.grand_total),
			outstanding_amount=0.0,
		)
		for d in frappe.get_all(
			"Purchase Invoice",
			filters=conditions,
			fields=["name", "supplier", "posting_date", "due_date", "grand_total"],
		)
	]


def in_date_range(row, filters):
	date = getdate(row.posting_date)
	if filters.from_date and date < getdate(filters.from_date):
		return False
	if filters.to_date and date > getdate(filters.to_date):
		return False
	return True


def set_status(rows):
	today = getdate()
	for r in rows:
		if r.outstanding_amount <= 0:
			r.status = "Paid"
		elif r.due_date and getdate(r.due_date) < today:
			r.status = "Overdue"
		elif r.paid_amount > 0:
			r.status = "Partly Paid"
		else:
			r.status = "Unpaid"


def set_approval_status(rows):
	invoices = [r.purchase_invoice for r in rows]
	reviews = dict(
		frappe.get_all(
			"AP Invoice Review",
			filters={"purchase_invoice": ["in", invoices]},
			fields=["purchase_invoice", "status"],
			as_list=True,
		)
		if invoices
		else []
	)
	for r in rows:
		r.approval_status = _("Approved") if r.purchase_invoice in reviews else _("Not via AP Control")


def get_columns():
	currency = {"fieldtype": "Currency", "width": 130}
	return [
		{
			"label": _("Supplier"),
			"fieldname": "supplier",
			"fieldtype": "Link",
			"options": "Supplier",
			"width": 180,
		},
		{
			"label": _("Purchase Invoice"),
			"fieldname": "purchase_invoice",
			"fieldtype": "Link",
			"options": "Purchase Invoice",
			"width": 170,
		},
		{"label": _("Invoice Date"), "fieldname": "posting_date", "fieldtype": "Date", "width": 110},
		{"label": _("Due Date"), "fieldname": "due_date", "fieldtype": "Date", "width": 110},
		{"label": _("Invoice Amount"), "fieldname": "invoice_amount", **currency},
		{"label": _("Paid Amount"), "fieldname": "paid_amount", **currency},
		{"label": _("Outstanding Amount"), "fieldname": "outstanding_amount", **currency},
		{"label": _("Status"), "fieldname": "status", "fieldtype": "Data", "width": 100},
		{"label": _("Approval Status"), "fieldname": "approval_status", "fieldtype": "Data", "width": 150},
	]
