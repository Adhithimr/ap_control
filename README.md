## AP Control

Accounts Payable control for ERPNext v15. A supplier invoice goes through review, matching, multi-level approval, Purchase Invoice, payment and bank reconciliation, and every step is logged.

The custom DocTypes **control** the process. Standard ERPNext DocTypes (Purchase Invoice, Payment Entry, Bank Transaction) **do the accounting**. The app does not modify ERPNext or Frappe and never writes GL Entry rows directly.

### Flow

```
AP Invoice Review ──match──> PO / PR (ERPNext data)
      │ Submit for Approval
      ▼
AP Invoice Approval (one per level from AP Approval Rule)
      │ last level approved
      ▼
Purchase Invoice (ERPNext mapper → insert → submit → GL entries)
      │ added automatically to a Draft batch
      ▼
AP Payment Batch ──Process Payments──> Payment Entry (ERPNext get_payment_entry → submit)
      │
AP Bank Statement ──CSV──> Bank Transaction ──suggest / confirm──> Payment Entry cleared
      │
AP Processing Log  (success / failure / skipped of every automated step)
```

Review status: `Draft → Pending Approval → Approved | Rejected → Purchase Invoice Created`, plus `Exception` when matching finds a difference.

### Design

| Area | What the app does | What it reuses from ERPNext |
|---|---|---|
| Duplicate check | Same supplier invoice no. for the same supplier and company is blocked, in reviews and in Purchase Invoices | — |
| Matching | Item, rate and quantity checked against the PO. Stock items are checked against the PR quantity not yet invoiced. Quantities held by other reviews in approval are reserved. The invoice total is compared with the Purchase Invoice ERPNext would build | `get_mapped_purchase_invoice`, `get_invoiced_qty_map`, `get_returned_qty_map` |
| Approval | One AP Invoice Approval per active rule level covering company + amount. Only the level's role can decide. The creator cannot approve, and one user cannot approve two levels. Changing amount, company, items or other invoice data after submission cancels the approvals and restarts the flow | `frappe.get_roles` |
| Purchase Invoice | Created when the last level is approved: supplier, payable account, taxes, expense accounts and cost center come from the PO; `bill_no`, dates and quantities come from the review. Insert and submit use normal ERPNext validation. The invoice is linked back to the review | PO → Purchase Invoice mapper |
| Payment | Each new Purchase Invoice is added to a Draft batch for its company and due date, using the company's default bank account. Payment stays manual: a person reviews the batch and clicks **Process Payments**. A batch accepts only submitted invoices with an outstanding balance, paying at most that balance, and an invoice can't sit in two open batches. Rows already paid outside the batch are skipped. Payments are created and submitted per row, each in its own savepoint | `get_payment_entry`, `get_default_company_bank_account` |
| Idempotency | A re-run skips rows that already have a submitted Payment Entry, or that a Payment Entry with `reference_no = batch` already pays (this covers a crash mid-run). Purchase Invoice creation returns the existing invoice | — |
| Bank statement | CSV rows are hashed (account, date, reference, amounts), so repeats inside the file or from earlier imports are marked `Duplicate`. Each new row becomes a standard Bank Transaction. Suggestions are only proposals; a row becomes `Matched` only when the user confirms it | Bank Reconciliation Tool's `get_linked_payments`, `reconcile_vouchers` |
| Report | AP Outstanding Summary | `ReceivablePayableReport` (the Accounts Payable engine) and Purchase Invoice `outstanding_amount` |
| Logging | `AP Processing Log` records Success / Failed / Skipped with a retry count | — |
| Concurrency | Approval decisions, batch runs and Purchase Invoice retries take a row lock (`SELECT … FOR UPDATE`) on the controlling document | — |

Cancelling a Purchase Invoice removes it from any Draft batch (deleting the batch if nothing is left in it) and sets its review back to `Approved`, and it can be recreated with **Create Purchase Invoice**. Cancelling a Payment Entry frees its batch row for a re-run. Both are handled through `doc_events` in `hooks.py`.

### Code map

| Path | Purpose |
|---|---|
| `ap_control/ap_control/doctype/ap_invoice_review/` | Validation, duplicate check, matching, re-approval |
| `ap_control/ap_control/approval.py` | `submit_for_approval`, `decide` |
| `ap_control/ap_control/purchase_invoice.py` | Build / create / retry the Purchase Invoice, cancel hook |
| `ap_control/ap_control/payment.py` | `add_to_payment_batch`, `get_payable_invoices`, `process_batch`, cancel hooks |
| `ap_control/ap_control/bank_statement.py` | `import_statement`, `suggest_matches`, `confirm_match` |
| `ap_control/ap_control/report/ap_outstanding_summary/` | Script Report |
| `ap_control/ap_control/utils.py` | `log_processing` helper |
| `ap_control/tests/` | Integration tests and shared fixtures |
| `ap_control/fixtures/role.json` | Roles `AP Approver L1`, `AP Approver L2` |

### Installation

Requirements: Frappe / ERPNext v15, with a company already set up (setup wizard done).

```bash
cd $PATH_TO_YOUR_BENCH
bench get-app $URL_OF_THIS_REPO
bench --site <site> install-app ap_control
bench --site <site> migrate          # also imports the approver roles
bench restart                        # or restart `bench start`
```

Setup in the UI:
1. **AP Approval Rule**: for each company, add one rule per level, e.g. level 1 `0 – 999,999,999` with role `AP Approver L1`, and level 2 `50,000 – 999,999,999` with role `AP Approver L2`.
2. Give the users their roles: clerks get `Accounts User`, approvers get `AP Approver L1` / `AP Approver L2`.
3. Create a **Bank Account** (company account, linked to a Bank ledger) and tick **Is Default**. Invoices are added to Draft batches only when the company has a default bank account.
4. Optional: turn on *Accounts Settings → Check Supplier Invoice Number Uniqueness* as a second check in ERPNext.

### Sample data

```bash
bench --site <site> execute ap_control.ap_control.sample_data.setup
```

This creates `_Test AP Company`, a supplier, a stock item and a service item, a bank account, approval rules and three users. The users are `ap.maker@example.com`, `ap.approver1@example.com` and `ap.approver2@example.com`, with password `ApControl@2026` (demo sites only). It also creates two POs with partial receipts and three reviews: one ready for single-level approval, one in `Exception` (rate mismatch), and one that needs two levels.

To get a bank CSV for a processed batch:

```bash
bench --site <site> execute ap_control.ap_control.sample_data.bank_csv --kwargs '{"batch": "APB-00001"}'
```

### Walkthrough

1. Log in as **maker** and open the ready review. The Purchase Order fills the items with the unbilled quantities. Click **Submit for Approval**.
2. Log in as **approver1** and choose **Decision → Approve**. For the two-level review, log in as **approver2** too. The Purchase Invoice is created and submitted, and its link appears on the review.
3. Open the Purchase Invoice and use **View → Accounting Ledger** to see the GL entries ERPNext created.
4. Open the Draft **AP Payment Batch** the invoice was added to (dated on its due date; change the payment date to pay earlier) and click **Process Payments**. Click it again: every row is reported as *already paid*. A batch can also be created by hand with **Get Invoices**.
5. Create an **AP Bank Statement**, attach the CSV, save, then click **Import Transactions**, **Suggest Matches** and **Confirm Match**. The same rows show as reconciled in ERPNext's *Bank Reconciliation Tool*.
6. Open **AP Processing Log** and the **AP Outstanding Summary** report.

### CSV format

```
Date,Description,Reference,Debit,Credit
2026-12-17,Payment to Supplier,APB-00001,6500,
```
- `Date` is `YYYY-MM-DD`.
- `Debit` is money leaving the account (supplier payments) and `Credit` is money coming in. Fill exactly one of them per row.
- `Reference` is matched against the Payment Entry's reference no. (the batch name).

### Tests

```bash
bench --site <site> set-config allow_tests true
bench --site <site> run-tests --module ap_control.tests.test_ap_control
```

The tests create their own company and masters and roll back when they finish. They cover these cases:

| Case | Test |
|---|---|
| Duplicate supplier invoice blocked | `test_duplicate_supplier_invoice_is_blocked` |
| Partial receipt / partial invoice, no false flag | `test_partial_receipt_and_partial_invoice` |
| Rate / qty mismatch → Exception, approval blocked until fixed | `test_mismatch_is_exception_and_blocks_approval` |
| No self approval, amount change restarts approval | `test_cannot_approve_own_invoice_and_amount_change_restarts` |
| Purchase Invoice GL entries | `test_purchase_invoice_accounting_entries` |
| Re-running a batch does not pay twice (and the report figures) | `test_rerunning_payment_batch_does_not_pay_twice` |
| Approved invoice lands in a Draft batch; a hand-paid row is skipped | `test_approved_invoice_is_added_to_draft_batch` |
| Cancelled invoice leaves its Draft batch | `test_cancelled_invoice_leaves_draft_batch` |
| Duplicate bank rows, unmatched rows stay open | `test_bank_statement_duplicates_and_confirmation` |

### License

mit
