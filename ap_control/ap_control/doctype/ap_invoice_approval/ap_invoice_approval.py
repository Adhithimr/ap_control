# Copyright (c) 2026, Adhithi M R and contributors
# For license information, please see license.txt

from frappe.model.document import Document


class APInvoiceApproval(Document):
	"""One approval level of an AP Invoice Review.

	Rows are created and decided only through ap_control.ap_control.approval
	(submit_for_approval / decide); users have read access only.
	"""
