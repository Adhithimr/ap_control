"""Master data and document builders shared by the tests and by ap_control.sample_data.

Every builder is idempotent (get-or-create), so it can be called from several tests and re-runs.
Transactions are made with ERPNext's own mappers (PO -> Purchase Receipt) and normal submit().
"""

import frappe
from erpnext.buying.doctype.purchase_order.purchase_order import make_purchase_receipt
from frappe.utils import add_days, flt, nowdate

COMPANY = "_Test AP Company"
ABBR = "TAPC"
SUPPLIER = "_Test AP Supplier"
STOCK_ITEM = "_Test AP Stock Item"
SERVICE_ITEM = "_Test AP Service Item"
BANK = "_Test AP Bank"
WAREHOUSE = f"Stores - {ABBR}"

MAKER = "ap.maker@example.com"
APPROVER_1 = "ap.approver1@example.com"
APPROVER_2 = "ap.approver2@example.com"
LEVEL_2_FROM = 50000


def _get_or_insert(doctype, name, values):
	if frappe.db.exists(doctype, name):
		return frappe.get_doc(doctype, name)
	return frappe.get_doc({"doctype": doctype, **values}).insert(ignore_permissions=True)


def setup_masters():
	"""Company, supplier, items, bank account, users and approval rules."""
	_get_or_insert(
		"Company",
		COMPANY,
		{"company_name": COMPANY, "abbr": ABBR, "default_currency": "INR", "country": "India"},
	)
	_get_or_insert(
		"Supplier",
		SUPPLIER,
		{"supplier_name": SUPPLIER, "supplier_group": "All Supplier Groups", "supplier_type": "Company"},
	)
	for item_code, is_stock in ((STOCK_ITEM, 1), (SERVICE_ITEM, 0)):
		_get_or_insert(
			"Item",
			item_code,
			{
				"item_code": item_code,
				"item_name": item_code,
				"item_group": "All Item Groups",
				"stock_uom": "Nos",
				"is_stock_item": is_stock,
			},
		)
	setup_bank_account()
	setup_users()
	setup_approval_rules()


def setup_bank_account():
	_get_or_insert("Bank", BANK, {"bank_name": BANK})
	gl_account = f"{BANK} - {ABBR}"
	_get_or_insert(
		"Account",
		gl_account,
		{
			"account_name": BANK,
			"parent_account": f"Bank Accounts - {ABBR}",
			"company": COMPANY,
			"account_type": "Bank",
			"account_currency": "INR",
		},
	)
	account = _get_or_insert(
		"Bank Account",
		f"Current - {BANK}",
		{
			"account_name": "Current",
			"bank": BANK,
			"account": gl_account,
			"company": COMPANY,
			"is_company_account": 1,
			"is_default": 1,
		},
	)
	if not account.is_default:
		account.is_default = 1
		account.save(ignore_permissions=True)
	return account.name


def setup_users():
	roles = {
		MAKER: ["Accounts User", "Purchase User", "AP Approver L1"],
		APPROVER_1: ["Accounts User", "Purchase User", "AP Approver L1"],
		APPROVER_2: ["Accounts User", "Purchase User", "AP Approver L2"],
	}
	for email, user_roles in roles.items():
		if frappe.db.exists("User", email):
			continue
		user = frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
			}
		)
		user.add_roles(*user_roles)


def setup_approval_rules():
	for level, role, from_amount in ((1, "AP Approver L1", 0), (2, "AP Approver L2", LEVEL_2_FROM)):
		if frappe.db.exists("AP Approval Rule", {"company": COMPANY, "approval_level": level, "active": 1}):
			continue
		frappe.get_doc(
			{
				"doctype": "AP Approval Rule",
				"company": COMPANY,
				"from_amount": from_amount,
				"to_amount": 999999999,
				"approval_level": level,
				"approver_role": role,
				"active": 1,
			}
		).insert(ignore_permissions=True)


def bank_account():
	return f"Current - {BANK}"


def make_purchase_order(stock_qty=10, stock_rate=100, service_qty=1, service_rate=500):
	today = nowdate()
	items = [
		{
			"item_code": STOCK_ITEM,
			"qty": stock_qty,
			"rate": stock_rate,
			"warehouse": WAREHOUSE,
			"schedule_date": today,
		}
	]
	if service_qty:
		items.append(
			{"item_code": SERVICE_ITEM, "qty": service_qty, "rate": service_rate, "schedule_date": today}
		)
	po = frappe.get_doc(
		{
			"doctype": "Purchase Order",
			"supplier": SUPPLIER,
			"company": COMPANY,
			"transaction_date": today,
			"schedule_date": today,
			"set_warehouse": WAREHOUSE,
			"items": items,
		}
	)
	po.insert(ignore_permissions=True)
	po.submit()
	return po


def make_receipt(po, stock_qty):
	"""Submitted Purchase Receipt for part of the PO's stock line, via ERPNext's mapper."""
	pr = make_purchase_receipt(po.name)
	pr.items = [d for d in pr.items if d.item_code == STOCK_ITEM]
	pr.items[0].qty = stock_qty
	pr.items[0].received_qty = stock_qty
	pr.insert(ignore_permissions=True)
	pr.submit()
	return pr


def po_line(po, item_code):
	return next(d for d in po.items if d.item_code == item_code)


def make_review(po, pr=None, rows=None, invoice_no=None, amount=None, save=True):
	"""AP Invoice Review for the given rows [(item_code, qty, rate)], amount defaults to the row total."""
	rows = rows or [(STOCK_ITEM, po_line(po, STOCK_ITEM).qty, po_line(po, STOCK_ITEM).rate)]
	items = [
		{"item_code": item_code, "qty": qty, "rate": rate, "po_detail": po_line(po, item_code).name}
		for item_code, qty, rate in rows
	]
	review = frappe.get_doc(
		{
			"doctype": "AP Invoice Review",
			"supplier": SUPPLIER,
			"company": COMPANY,
			"supplier_invoice_no": invoice_no or frappe.generate_hash(length=10),
			"invoice_date": nowdate(),
			"due_date": add_days(nowdate(), 30),
			"currency": "INR",
			"invoice_amount": amount if amount is not None else sum(flt(q) * flt(r) for _i, q, r in rows),
			"purchase_order": po.name,
			"purchase_receipt": pr.name if pr else None,
			"items": items,
		}
	)
	if save:
		review.insert()
	return review
