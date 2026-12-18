// Copyright (c) 2026, Adhithi M R and contributors
// For license information, please see license.txt

frappe.query_reports["AP Outstanding Summary"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			reqd: 1,
			default: frappe.defaults.get_user_default("Company"),
		},
		{ fieldname: "supplier", label: __("Supplier"), fieldtype: "Link", options: "Supplier" },
		{ fieldname: "from_date", label: __("Posting Date From"), fieldtype: "Date" },
		{ fieldname: "to_date", label: __("Posting Date To"), fieldtype: "Date" },
		{
			fieldname: "cost_center",
			label: __("Cost Center"),
			fieldtype: "Link",
			options: "Cost Center",
			get_query: () => ({ filters: { company: frappe.query_report.get_filter_value("company") } }),
		},
		{
			fieldname: "status",
			label: __("Status"),
			fieldtype: "Select",
			options: ["", "Paid", "Partly Paid", "Unpaid", "Overdue"],
		},
	],
};
