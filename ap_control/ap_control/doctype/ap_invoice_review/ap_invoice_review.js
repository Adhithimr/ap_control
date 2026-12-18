// Copyright (c) 2026, Adhithi M R and contributors
// For license information, please see license.txt

const AP = "ap_control.ap_control.";
const STATUS_COLORS = {
	Draft: "gray",
	Exception: "red",
	"Pending Approval": "orange",
	Approved: "blue",
	Rejected: "red",
	"Purchase Invoice Created": "green",
};

frappe.ui.form.on("AP Invoice Review", {
	setup(frm) {
		frm.set_query("purchase_order", () => ({
			filters: { supplier: frm.doc.supplier, company: frm.doc.company, docstatus: 1 },
		}));
		frm.set_query("purchase_receipt", () => ({
			filters: { supplier: frm.doc.supplier, company: frm.doc.company, docstatus: 1, is_return: 0 },
		}));
		frm.set_query("cost_center", () => ({ filters: { company: frm.doc.company, is_group: 0 } }));
	},

	refresh(frm) {
		if (frm.is_new()) return;

		frm.page.set_indicator(__(frm.doc.status), STATUS_COLORS[frm.doc.status] || "gray");
		frm.dashboard.clear_headline(); // a save refreshes twice and show_message appends
		if (frm.doc.status === "Exception" && frm.doc.match_result) {
			frm.dashboard.set_headline_alert(
				frm.doc.match_result.split("\n").map(frappe.utils.escape_html).join("<br>"),
				"red"
			);
		}

		const call = (method, args = {}) =>
			frappe.call({
				method: AP + method,
				args: { review_name: frm.doc.name, ...args },
				freeze: true,
				callback: () => frm.reload_doc(),
			});

		if (frm.doc.status === "Draft") {
			frm.add_custom_button(__("Submit for Approval"), () => {
				if (frm.is_dirty()) return frappe.msgprint(__("Save your changes first"));
				call("approval.submit_for_approval");
			}).addClass("btn-primary");
		}

		if (frm.doc.status === "Pending Approval") {
			frappe.call(AP + "approval.get_approval_state", { review_name: frm.doc.name }).then(({ message }) => {
				if (!message || !message.can_decide) return;
				["Approved", "Rejected"].forEach((decision) => {
					const label = decision === "Approved" ? __("Approve") : __("Reject");
					frm.add_custom_button(label, () => {
						frappe.prompt(
							{ fieldname: "comments", fieldtype: "Small Text", label: __("Comments"), reqd: decision === "Rejected" },
							({ comments }) => call("approval.decide", { decision, comments }),
							label
						);
					}, __("Decision"));
				});
			});
		}

		if (frm.doc.status === "Approved" && !frm.doc.purchase_invoice) {
			frm.add_custom_button(__("Create Purchase Invoice"), () =>
				call("purchase_invoice.retry_purchase_invoice")
			);
		}
	},

	purchase_order(frm) {
		frm.clear_table("items");
		frm.refresh_field("items");
		if (!frm.doc.purchase_order) return;

		frappe.call({
			method: AP + "doctype.ap_invoice_review.ap_invoice_review.get_po_items",
			args: { purchase_order: frm.doc.purchase_order },
			callback({ message }) {
				(message || []).forEach((row) => frm.add_child("items", row));
				frm.refresh_field("items");
			},
		});
	},
});

frappe.ui.form.on("AP Invoice Review Item", {
	qty: (frm, cdt, cdn) => set_amount(frm, cdt, cdn),
	rate: (frm, cdt, cdn) => set_amount(frm, cdt, cdn),
});

function set_amount(frm, cdt, cdn) {
	const row = locals[cdt][cdn];
	frappe.model.set_value(cdt, cdn, "amount", flt(row.qty) * flt(row.rate));
}
