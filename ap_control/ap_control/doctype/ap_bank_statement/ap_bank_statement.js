// Copyright (c) 2026, Adhithi M R and contributors
// For license information, please see license.txt

const BANK = "ap_control.ap_control.bank_statement.";

frappe.ui.form.on("AP Bank Statement", {
	setup(frm) {
		frm.set_query("bank_account", () => ({
			filters: { company: frm.doc.company, is_company_account: 1 },
		}));
	},

	refresh(frm) {
		if (frm.is_new()) return;
		// Block body on purpose: returning frappe.call's jQuery Deferred to a custom
		// button makes Frappe call .finally() on it, which Deferreds don't have.
		const call = (method, args = {}) => {
			frappe.call({
				method: BANK + method,
				args: { statement_name: frm.doc.name, ...args },
				freeze: true,
				callback: () => frm.reload_doc(),
			});
		};

		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Import Transactions"), () => {
				if (frm.is_dirty()) return frappe.msgprint(__("Save your changes first"));
				call("import_statement");
			}).addClass("btn-primary");
		}

		if (frm.doc.status === "Imported") {
			frm.add_custom_button(__("Suggest Matches"), () => call("suggest_matches"));
			frm.add_custom_button(__("Confirm Match"), () => confirm_dialog(frm, call));
		}
	},
});

function confirm_dialog(frm, call) {
	const open_rows = (frm.doc.transactions || []).filter((d) =>
		["Unmatched", "Suggested"].includes(d.match_status)
	);
	if (!open_rows.length) return frappe.msgprint(__("No open rows to match"));

	const label = (d) =>
		`#${d.idx} ${d.transaction_date} ${d.reference || ""} ${format_currency(d.debit || d.credit)}`;
	const dialog = new frappe.ui.Dialog({
		title: __("Confirm Match"),
		fields: [
			{
				fieldname: "row",
				fieldtype: "Select",
				label: __("Statement Row"),
				reqd: 1,
				options: open_rows.map((d) => ({ value: d.name, label: label(d) })),
				default: open_rows[0].name,
				onchange() {
					const row = open_rows.find((d) => d.name === dialog.get_value("row"));
					dialog.set_value("payment_entry", (row && row.suggested_voucher) || "");
				},
			},
			{
				fieldname: "payment_entry",
				fieldtype: "Link",
				options: "Payment Entry",
				label: __("Payment Entry"),
				reqd: 1,
				default: open_rows[0].suggested_voucher,
				get_query: () => ({ filters: { docstatus: 1, company: frm.doc.company } }),
			},
		],
		primary_action_label: __("Confirm"),
		primary_action({ row, payment_entry }) {
			dialog.hide();
			call("confirm_match", { row_name: row, payment_entry });
		},
	});
	dialog.show();
}
