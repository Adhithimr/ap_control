app_name = "ap_control"
app_title = "AP Control"
app_publisher = "Adhithi M R"
app_description = "Accounts Payable Control System for ERPNext"
app_email = "adhitimr@gmail.com"
app_license = "mit"

fixtures = [
	{"dt": "Role", "filters": [["name", "in", ["AP Approver L1", "AP Approver L2"]]]},
]

doc_events = {
	"Purchase Invoice": {
		"on_cancel": "ap_control.ap_control.purchase_invoice.on_purchase_invoice_cancel",
	},
	"Payment Entry": {
		"on_cancel": "ap_control.ap_control.payment.on_payment_entry_cancel",
	},
}
