"""Bank statement import and matching for AP Bank Statement.

Each new CSV row becomes a standard ERPNext Bank Transaction. Suggestions come from ERPNext's
Bank Reconciliation Tool query (get_linked_payments) and a confirmed match is booked with its
reconcile_vouchers(), so the result is also visible in ERPNext's Bank Reconciliation Tool.
"""

import csv
import hashlib
import io
import json

import frappe
from erpnext.accounts.doctype.bank_reconciliation_tool.bank_reconciliation_tool import (
	get_linked_payments,
	reconcile_vouchers,
)
from frappe import _
from frappe.utils import add_days, cstr, flt, getdate, nowdate

from ap_control.ap_control.utils import log_processing

STATEMENT = "AP Bank Statement"
REQUIRED_COLUMNS = ("date", "description", "reference", "debit", "credit")
MATCH_WINDOW_DAYS = 7


def row_hash(bank_account, date, reference, debit, credit):
	key = "|".join(
		[
			bank_account,
			cstr(getdate(date)),
			cstr(reference).strip().lower(),
			f"{flt(debit):.2f}",
			f"{flt(credit):.2f}",
		]
	)
	return hashlib.sha1(key.encode()).hexdigest()


def parse_csv(content):
	"""Rows of the statement file as dicts with lower-case keys. Raises on a bad file."""
	if isinstance(content, bytes):
		content = content.decode("utf-8-sig")
	reader = csv.DictReader(io.StringIO(content))
	columns = [cstr(c).strip().lower() for c in (reader.fieldnames or [])]
	missing = [c for c in REQUIRED_COLUMNS if c not in columns]
	if missing:
		frappe.throw(_("Missing column(s) in CSV: {0}").format(", ".join(missing)))

	rows = []
	for line_no, raw in enumerate(reader, start=2):
		raw = {cstr(k).strip().lower(): cstr(v).strip() for k, v in raw.items() if k}
		if not any(raw.values()):
			continue
		try:
			date = getdate(raw["date"])
		except Exception:
			frappe.throw(_("Line {0}: invalid date {1} (use YYYY-MM-DD)").format(line_no, raw["date"]))
		debit, credit = flt(raw["debit"]), flt(raw["credit"])
		if (debit > 0) == (credit > 0):
			frappe.throw(_("Line {0}: fill exactly one of Debit or Credit").format(line_no))
		rows.append(
			frappe._dict(
				transaction_date=date,
				description=raw["description"],
				reference=raw["reference"],
				debit=debit,
				credit=credit,
			)
		)
	return rows


@frappe.whitelist()
def import_statement(statement_name):
	doc = frappe.get_doc(STATEMENT, statement_name)
	doc.check_permission("write")
	if doc.status != "Draft" or doc.transactions:
		frappe.throw(_("This statement is already imported"))

	frappe.db.savepoint("ap_bank_import")
	try:
		counts = _import(doc)
	except Exception as e:
		frappe.db.rollback(save_point="ap_bank_import")
		log_processing(STATEMENT, doc.name, "Import Statement", "Failed", cstr(e))
		frappe.msgprint(_("Import failed: {0}").format(cstr(e)), title=_("Import Failed"), indicator="red")
		return None

	log_processing(STATEMENT, doc.name, "Import Statement", "Success", cstr(counts))
	frappe.msgprint(
		_("Imported {0} row(s), {1} duplicate(s) flagged").format(counts["imported"], counts["duplicates"]),
		indicator="green",
	)
	return counts


def _import(doc):
	file_doc = frappe.get_doc("File", {"file_url": doc.upload_file})
	rows = parse_csv(file_doc.get_content())
	if not rows:
		frappe.throw(_("The file has no transactions"))

	bank = frappe.db.get_value("Bank Account", doc.bank_account, ["account", "company"], as_dict=True)
	currency = frappe.db.get_value("Account", bank.account, "account_currency")

	for row in rows:
		row.row_hash = row_hash(doc.bank_account, row.transaction_date, row.reference, row.debit, row.credit)
	already_imported = set(
		frappe.get_all(
			"AP Bank Statement Transaction",
			filters={"parenttype": STATEMENT, "row_hash": ["in", [r.row_hash for r in rows]]},
			pluck="row_hash",
		)
	)

	seen, duplicates = set(), 0
	for row in rows:
		if row.row_hash in seen or row.row_hash in already_imported:
			row.match_status = "Duplicate"
			duplicates += 1
		else:
			row.match_status = "Unmatched"
			row.bank_transaction = _create_bank_transaction(doc, row, currency)
		seen.add(row.row_hash)
		doc.append("transactions", row)

	doc.import_date = nowdate()
	doc.status = "Imported"
	doc.save()
	return {"imported": len(rows) - duplicates, "duplicates": duplicates}


def _create_bank_transaction(doc, row, currency):
	bt = frappe.get_doc(
		{
			"doctype": "Bank Transaction",
			"date": row.transaction_date,
			"bank_account": doc.bank_account,
			"company": doc.company,
			"currency": currency,
			"withdrawal": row.debit,
			"deposit": row.credit,
			"description": row.description,
			"reference_number": row.reference,
			"transaction_id": row.row_hash,
		}
	)
	bt.insert()
	bt.submit()
	return bt.name


@frappe.whitelist()
def suggest_matches(statement_name):
	"""Suggest a Payment Entry for every open row. Nothing is marked Matched here."""
	doc = frappe.get_doc(STATEMENT, statement_name)
	doc.check_permission("write")

	taken = set(
		frappe.get_all(
			"AP Bank Statement Transaction",
			filters={"parenttype": STATEMENT, "matched_voucher": ["is", "set"]},
			pluck="matched_voucher",
		)
	)
	suggested = 0
	for row in doc.transactions:
		if row.match_status not in ("Unmatched", "Suggested") or not row.bank_transaction:
			continue
		date = getdate(row.transaction_date)
		candidates = get_linked_payments(
			row.bank_transaction,
			["payment_entry", "exact_match"],
			from_date=add_days(date, -MATCH_WINDOW_DAYS),
			to_date=add_days(date, MATCH_WINDOW_DAYS),
		)
		best = next(
			(c for c in candidates if c.get("doctype") == "Payment Entry" and c.name not in taken), None
		)
		if best:
			taken.add(best.name)
			row.suggested_voucher = best.name
			row.match_status = "Suggested"
			suggested += 1
		else:
			row.suggested_voucher = None
			row.match_status = "Unmatched"

	doc.save()
	log_processing(
		STATEMENT, doc.name, "Suggest Matches", "Success", _("{0} suggestion(s)").format(suggested)
	)
	return suggested


@frappe.whitelist()
def confirm_match(statement_name, row_name, payment_entry=None):
	"""User confirmation: book the match through ERPNext's reconcile_vouchers()."""
	doc = frappe.get_doc(STATEMENT, statement_name)
	doc.check_permission("write")
	row = next((d for d in doc.transactions if d.name == row_name), None)
	if not row or row.match_status in ("Matched", "Duplicate") or not row.bank_transaction:
		frappe.throw(_("This row cannot be matched"))

	payment_entry = payment_entry or row.suggested_voucher
	if not payment_entry:
		frappe.throw(_("Select a Payment Entry to match"))

	frappe.db.savepoint("ap_bank_match")
	try:
		reconcile_vouchers(
			row.bank_transaction,
			json.dumps(
				[
					{
						"payment_doctype": "Payment Entry",
						"payment_name": payment_entry,
						"amount": flt(row.debit) or flt(row.credit),
					}
				]
			),
		)
	except Exception as e:
		frappe.db.rollback(save_point="ap_bank_match")
		log_processing(STATEMENT, doc.name, "Confirm Match", "Failed", f"{row.reference}: {cstr(e)}")
		frappe.msgprint(_("Match failed: {0}").format(cstr(e)), indicator="red")
		return None

	row.matched_voucher = payment_entry
	row.match_status = "Matched"
	if all(d.match_status in ("Matched", "Duplicate") for d in doc.transactions):
		doc.status = "Reconciled"
	doc.save()
	log_processing(STATEMENT, doc.name, "Confirm Match", "Success", f"{row.reference} -> {payment_entry}")
	return payment_entry
