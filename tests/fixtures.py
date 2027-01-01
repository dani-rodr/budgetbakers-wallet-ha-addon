"""Email bodies modelled on real MariBank / Grab emails (names and numbers anonymised)."""

MARIBANK = "alerts@maribank.com.ph"
GRAB = "no-reply@grab.com"

CREDIT_CHARGE = (
    "| Hi JUAN DELA CRUZ, Your MariCard Credit transaction was successful: Transaction Amount: PHP 645.00 "
    "Merchant: GRAB Please save this email as reference of your transaction. If unauthorized, please chat with us. |"
)
DEBIT_CHARGE = (
    "Hi JUAN DELA CRUZ, Your MariCard Debit transaction was successful: Transaction Amount: PHP 1,097.08 "
    "Merchant: GRAB Please save this email as reference of your transaction."
)
DEBIT_FOREIGN = (
    "Hi Valued User, Your MariCard Debit transaction was successful: Transaction Amount: EUR 16.00 "
    "Merchant: REAL-DEBRID*0000000 Please save this email as reference of your transaction."
)
SHOPEE = (
    "Hi Valued User, Your payment was successfully completed. Transaction Time: 18 Dec 2026 00:55 Paid to: Shopee "
    "Amount: PHP 200.00 Payment fee: PHP 0.00 Reference No: 12345678901234567890 Please keep this email as reference."
)
BILL = (
    "We have successfully processed your payment of PHP 363.49 to MERALCO. Biller: MERALCO Bill Amount: PHP 363.49 "
    "Reference No: 710000 Please save this email as reference for your payment."
)
TRANSFER_OUT = (
    "Hi JUAN DELA CRUZ, Your transfer of PHP50,000.00 is successful. Transfer from: JUAN DELA CRUZ - 1111 "
    "Transfer to: MariBank - 2222 Transfer amount: PHP50,000.00 Reference No: BC550000000000000000 Please save this email."
)
INSTAPAY_OUT = (
    "Hi JUAN DELA CRUZ, Your transfer of PHP 363.49 is successful. Transfer from: JUAN DELA CRUZ - 1111 "
    "Transfer to: MERALCO - 0001ABCDEF Transfer amount: PHP 363.49 Reference No: IP123 Please save this email."
)
TRANSFER_REFUND = (
    "Hi JUAN DELA CRUZ, Your transaction to MERALCO has failed. PHP 363.49 has been refunded successfully. "
    "Transfer to: MERALCO - 0001ABCDEF Transfer amount: PHP 363.49 Please save this email as reference."
)
TRANSFER_IN_WISE = (
    "Dear JUAN DELA CRUZ, You have received a funds transfer to your account. Transaction time: 16 Dec 2026 01:12 "
    "Transfer from: Wise Pilipinas, Inc. - 3333 Transfer to: JUAN DELA CRUZ - 1111 Transfer amount: PHP 50,000.00 "
    "Reference No: 651000 Please save this email."
)
TRANSFER_IN_FRIEND = TRANSFER_IN_WISE.replace("Wise Pilipinas, Inc. - 3333", "PEDRO SANTOS - 4444").replace("50,000.00", "1,500.00")
BPI = "BPI InstaPay <bpiinstapay@bpi.com.ph>"
BPI_IN_SUBJECT = "Incoming Interbank Funds Transfer Confirmation"
BPI_IN_WISE = """
Dear JUAN, You have an incoming interbank funds transfer sent via Instapay with the following details.
| Interbank Funds Transfer Transaction Details |
| Reference Number | 20270101TESTREF0001 |
| Transaction Date and Time | Friday, Jan 01 2027; 05:55:55 PM(GMT + 8) |
| Transfer From | XXXXXX3333 |
| Transfer To | XXXXXX5555 |
| Bank Name | Wise Pilipinas, Inc. |
| Transfer Amount | PHP 50,000.00 |
| Transfer Service | INSTAPAY |
"""
BPI_IN_MARIBANK = BPI_IN_WISE.replace("XXXXXX3333", "XXXXXXX1111").replace("Wise Pilipinas, Inc.", "MariBank, Philippines")
REPAYMENT = (
    "Dear JUAN DELA CRUZ, You have fully repaid your MariCard Credit Bill in full, amounting to PHP 39,689.94. "
    "Keep paying your MariCard Credit bill on time."
)

GRABFOOD_RECEIPT = """
| Hope you enjoyed your food! |
| TOTAL ₱ 645.00 | DATE | TIME Pick-up time: 20 Dec 26 20:52 +0800 |
| Order Details |
| Vehicle type: GrabFood |
| Issued to Juan |
| Booking code A-TESTFOOD0001AV |
| Pick up location: Yabu: House of Katsu - Sample Mall |
| Drop off location: Home |
| | Payment Method: MasterCard 1234 | |
| | TOTAL (INCL. TAX) | ₱ 645.00 | |
"""
GRABMART_PHARMACY_RECEIPT = """
| Thanks for shopping with us! |
| TOTAL ₱ 671.00 | Delivered on 17 Dec 26 13:24 +0800 |
| Ordered with: GrabMart |
| Ordered by Juan |
| Order ID A-TESTMART0001AV |
| Ordered from: Southstar Drug - Sample Branch |
| Delivered to: Home |
| | Payment Method: MasterCard 1234 | |
"""
GRAB_RIDE_RECEIPT = """
Grab E-Receipt | Standard | Hope you enjoyed your ride! Picked up on 13 December 2026 Booking ID: A-TESTRIDE0001AV |
| Total Paid | ₱1,099.00 |
| Passenger Juan Profile PERSONAL | Paid by |
| | 1234 | 1,099.00 |
"""
GRAB_CANCELLED = """
| GrabMart | | Sorry, your order was cancelled Booking ID: A-TESTCANCEL01AV |
| Hi Juan We're sorry, the merchant has cancelled this order. You won't be charged for this order. |
| Merchant iMed Pharmacy - Sample Branch | Status Cancelled |
| Total | 852.00 |
Not charged
"""

GRABFOOD_RECEIPT_HTML = """<html><head><style>.x{color:red}</style></head><body>
<table><tr><td>TOTAL &#8369; 645.00</td><td>DATE | TIME</td></tr>
<tr><td>Vehicle type: GrabFood</td></tr><tr><td>Booking code A-TESTFOOD0001AV</td></tr>
<tr><td>Pick up location: Yabu: House of Katsu&nbsp;- Sample Mall</td></tr><tr><td>Drop off location: Home</td></tr>
<tr><td>Payment Method: MasterCard 1234</td></tr></table></body></html>"""
