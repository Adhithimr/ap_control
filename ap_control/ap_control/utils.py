import frappe
from frappe.utils import cint, now_datetime


def log_processing(reference_doctype, reference_name, action, status, message="", retry_count=0):
	"""Write one AP Processing Log row. Called from approval, payment and bank import code."""
	return frappe.get_doc(
		{
			"doctype": "AP Processing Log",
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"action": action,
			"status": status,
			"message": message,
			"processed_on": now_datetime(),
			"retry_count": cint(retry_count),
		}
	).insert(ignore_permissions=True)


def failure_count(reference_doctype, reference_name, action):
	"""How many times this action already failed: used as the retry count of the next attempt."""
	return frappe.db.count(
		"AP Processing Log",
		{
			"reference_doctype": reference_doctype,
			"reference_name": reference_name,
			"action": action,
			"status": "Failed",
		},
	)
