# Copyright (c) 2026, Adhithi M R and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt


class APApprovalRule(Document):
	def validate(self):
		if cint(self.approval_level) < 1:
			frappe.throw(_("Approval Level must be 1 or more"))
		if flt(self.from_amount) < 0 or flt(self.to_amount) < flt(self.from_amount):
			frappe.throw(_("To Amount must be greater than or equal to From Amount"))
		if self.active:
			self.check_overlap()

	def check_overlap(self):
		"""Two active rules for the same company and level must not cover the same amount."""
		overlap = frappe.db.exists(
			self.doctype,
			{
				"name": ["!=", self.name],
				"company": self.company,
				"approval_level": self.approval_level,
				"active": 1,
				"from_amount": ["<=", self.to_amount],
				"to_amount": [">=", self.from_amount],
			},
		)
		if overlap:
			frappe.throw(
				_("Rule {0} already covers this amount range for level {1}").format(
					overlap, self.approval_level
				)
			)
