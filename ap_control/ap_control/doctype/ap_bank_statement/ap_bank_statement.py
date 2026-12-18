# Copyright (c) 2026, Adhithi M R and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class APBankStatement(Document):
	def validate(self):
		if self.is_new():
			self.status = "Draft"

		if not (self.upload_file or "").lower().endswith(".csv"):
			frappe.throw(_("Upload File must be a .csv file"))

		account = frappe.db.get_value(
			"Bank Account", self.bank_account, ["company", "is_company_account", "account"], as_dict=True
		)
		if account.company != self.company or not account.is_company_account or not account.account:
			frappe.throw(
				_("Bank Account must be a company account of {0} linked to a ledger").format(self.company)
			)

		old = self.get_doc_before_save()
		if old and old.status != "Draft":
			for fieldname in ("company", "bank_account", "upload_file"):
				if self.get(fieldname) != old.get(fieldname):
					frappe.throw(
						_("{0} cannot be changed after import").format(self.meta.get_label(fieldname))
					)
