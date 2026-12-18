"""Multi-level approval of an AP Invoice Review, driven by AP Approval Rule records."""

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from ap_control.ap_control.purchase_invoice import create_purchase_invoice

REVIEW = "AP Invoice Review"
APPROVAL = "AP Invoice Approval"


def _lock(review_name):
	"""Row lock on the review, so two approvers cannot act on it at the same moment."""
	frappe.db.get_value(REVIEW, review_name, "name", for_update=True)
	return frappe.get_doc(REVIEW, review_name)


def get_required_levels(company, amount):
	"""Active rules whose amount range covers the invoice amount: one approval per level."""
	rules = frappe.get_all(
		"AP Approval Rule",
		filters={
			"company": company,
			"active": 1,
			"from_amount": ["<=", flt(amount)],
			"to_amount": [">=", flt(amount)],
		},
		fields=["approval_level", "approver_role"],
		order_by="approval_level asc",
	)
	levels = {}
	for rule in rules:
		levels.setdefault(rule.approval_level, rule.approver_role)
	return levels


@frappe.whitelist()
def submit_for_approval(review_name):
	review = _lock(review_name)
	review.check_permission("write")

	if review.status not in ("Draft", "Exception"):
		frappe.throw(_("Only a Draft review can be submitted for approval"))

	# match again against the latest PO / PR / other reviews before asking for approval
	review.save()
	if review.status != "Draft":
		frappe.msgprint(
			_("The review has matching exceptions. Resolve them before approval:<br>{0}").format(
				review.match_result.replace("\n", "<br>")
			),
			title=_("Matching Exception"),
			indicator="orange",
		)
		return

	levels = get_required_levels(review.company, review.invoice_amount)
	if not levels:
		frappe.throw(
			_("No active AP Approval Rule covers {0} for company {1}").format(
				frappe.format(review.invoice_amount, {"fieldtype": "Currency"}), review.company
			)
		)

	for level, role in levels.items():
		frappe.get_doc(
			{
				"doctype": APPROVAL,
				"ap_invoice_review": review.name,
				"approval_level": level,
				"approver_role": role,
				"decision": "Pending",
			}
		).insert(ignore_permissions=True)

	review.db_set("status", "Pending Approval")
	review.add_comment("Info", _("Submitted for approval: {0} level(s)").format(len(levels)))


@frappe.whitelist()
def decide(review_name, decision, comments=None):
	if decision not in ("Approved", "Rejected"):
		frappe.throw(_("Decision must be Approved or Rejected"))

	review = _lock(review_name)
	if review.status != "Pending Approval":
		frappe.throw(_("This review is not pending approval"))

	user = frappe.session.user
	if user == review.owner:
		frappe.throw(_("You cannot approve or reject an invoice you created"), frappe.PermissionError)

	approvals = frappe.get_all(
		APPROVAL,
		filters={"ap_invoice_review": review.name, "decision": ["in", ["Pending", "Approved"]]},
		fields=["name", "approval_level", "approver_role", "approver", "decision"],
		order_by="approval_level asc",
	)
	pending = [d for d in approvals if d.decision == "Pending"]
	if not pending:
		frappe.throw(_("No pending approval level found"))

	current = pending[0]
	if current.approver_role not in frappe.get_roles(user):
		frappe.throw(
			_("Level {0} must be decided by a user with role {1}").format(
				current.approval_level, current.approver_role
			),
			frappe.PermissionError,
		)
	if any(d.approver == user for d in approvals if d.decision == "Approved"):
		frappe.throw(_("You already approved an earlier level of this invoice"), frappe.PermissionError)

	frappe.db.set_value(
		APPROVAL,
		current.name,
		{"approver": user, "decision": decision, "decision_date": now_datetime(), "comments": comments},
	)
	review.add_comment(
		"Info", _("Level {0} {1} by {2}").format(current.approval_level, decision.lower(), user)
	)

	if decision == "Rejected":
		review.db_set("status", "Rejected")
		return "Rejected"

	if len(pending) > 1:
		return "Pending Approval"

	review.db_set("status", "Approved")
	create_purchase_invoice(review.name)
	return frappe.db.get_value(REVIEW, review.name, "status")


@frappe.whitelist()
def get_approval_state(review_name):
	"""Data for the form: approval rows and whether the current user may decide the next level."""
	frappe.get_doc(REVIEW, review_name).check_permission("read")
	approvals = frappe.get_all(
		APPROVAL,
		filters={"ap_invoice_review": review_name, "decision": ["!=", "Cancelled"]},
		fields=["name", "approval_level", "approver_role", "approver", "decision", "decision_date"],
		order_by="approval_level asc",
	)
	pending = next((d for d in approvals if d.decision == "Pending"), None)
	return {
		"approvals": approvals,
		"can_decide": bool(pending and pending.approver_role in frappe.get_roles()),
	}
