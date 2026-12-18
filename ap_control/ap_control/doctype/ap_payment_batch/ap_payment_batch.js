// Copyright (c) 2026, Adhithi M R and contributors
// For license information, please see license.txt

frappe.ui.form.on("AP Payment Batch", {
	setup(frm) {
		frm.set_query("bank_account", () => ({
			filters: { company: frm.doc.company, is_company_account: 1 },
		}));
		frm.set_query("purchase_invoice", "invoices", () => ({
			filters: { company: frm.doc.company, docstatus: 1, outstanding_amount: [">", 0] },
		}));
	},

	refresh(frm) {
		if (frm.doc.status !== "Processed") {
			frm.add_custom_button(__("Get Invoices"), () => get_invoices(frm));
		}
		if (!frm.is_new() && frm.doc.status !== "Processed") {
			frm.add_custom_button(__("Process Payments"), () => {
				if (frm.is_dirty()) return frappe.msgprint(__("Save your changes first"));
				frappe.call({
					method: "ap_control.ap_control.payment.process_batch",
					args: { batch_name: frm.doc.name },
					freeze: true,
					freeze_message: __("Creating Payment Entries..."),
					callback: () => frm.reload_doc(),
				});
			}).addClass("btn-primary");
		}
	},
});

frappe.ui.form.on("AP Payment Batch Item", {
	payment_amount: (frm) => set_total(frm),
	invoices_remove: (frm) => set_total(frm),
});

function get_invoices(frm) {
	if (!frm.doc.company) return frappe.msgprint(__("Select a Company first"));
	frappe.prompt(
		{ fieldname: "supplier", fieldtype: "Link", options: "Supplier", label: __("Supplier (optional)") },
		({ supplier }) => {
			frappe.call({
				method: "ap_control.ap_control.payment.get_payable_invoices",
				args: { company: frm.doc.company, supplier },
				callback({ message }) {
					const existing = new Set((frm.doc.invoices || []).map((d) => d.purchase_invoice));
					(message || [])
						.filter((d) => !existing.has(d.purchase_invoice))
						.forEach((d) => frm.add_child("invoices", d));
					frm.refresh_field("invoices");
					set_total(frm);
				},
			});
		},
		__("Get Invoices")
	);
}

function set_total(frm) {
	const total = (frm.doc.invoices || []).reduce((sum, d) => sum + flt(d.payment_amount), 0);
	frm.set_value("total_amount", total);
}
