# BudgetBakers Wallet

## Published MQTT topics

- `<prefix>/status/state`
- `<prefix>/status/attributes`
- `<prefix>/last_sync`
- `<prefix>/accounts/raw`
- `<prefix>/accounts/summary`
- `<prefix>/transactions/recent/raw`
- `<prefix>/transactions/recent/summary`
- `<prefix>/accounts/<account-id>/summary`
- `<prefix>/gmail/status`
- `<prefix>/command/sync`

Publishing `now` to `<prefix>/command/sync` triggers an immediate refresh.

## Suggested publish config

```yaml
publish:
  - accounts
  - recent_transactions
  - status
```

## Balance overrides

If Wallet's public API does not reconcile an account's current balance correctly, you can provide a known balance and timestamp in the add-on config.

```yaml
balance_overrides:
  - account_name: BPI
    starting_balance: 285000
    as_of: "2026-03-26T02:56:47Z"
  - account_name: Metrobank
    starting_balance: 200000
    as_of: "2026-02-13T16:08:57Z"
  - account_name: Cash
    starting_balance: 0
    as_of: "2026-02-26T13:40:25Z"
```

The add-on treats each override as the correct balance after all transactions up to `as_of`, then applies only records after that timestamp. `as_of` may be a date or an ISO date/time; a time without an offset is treated as UTC. Without an override, the balance is Wallet's own computed balance.

## Gmail import (MariBank, BPI and Grab)

The add-on can read MariBank alerts, BPI incoming-transfer emails and Grab receipts from Gmail and create Wallet records for you.

### Setup

1. Turn on 2-Step Verification for your Google account, then create an app password at <https://myaccount.google.com/apppasswords>.
2. In Gmail, create a filter for `from:(alerts@maribank.com.ph OR bpiinstapay@bpi.com.ph OR no-reply@grab.com)` that applies the label `wallet-import` (optionally "Skip the Inbox").
3. Configure the add-on:

```yaml
gmail_enabled: true
gmail_address: you@gmail.com
gmail_app_password: "abcd efgh ijkl mnop"
gmail_dry_run: true
maribank_credit_account: Credit Card
maribank_debit_account: Maribank
```

4. Watch the **Gmail Import** sensor and the add-on log. In dry run, nothing is written to Wallet; the sensor's `recentActions` shows what would happen.
5. When it looks right, turn off any other automatic recording for the same accounts (for example Wallet's Google Pay or notification tracking), then set `gmail_dry_run: false`. Emails received before that moment are skipped, so records you already have are not duplicated.

The add-on checks the label every `gmail_poll_interval_seconds` and moves each processed email to `wallet-imported`, so you can delete those whenever you like.

### What gets recorded

| Email | Result |
|-------|--------|
| MariCard Credit / Debit transaction | Expense on the credit / debit account. Merchant rules set the category; `GRAB` defaults to Restaurants & fast food with label Grabfood |
| Grab e-receipt | Updates the matching card record (same amount, up to 12 h later): GrabFood → Restaurants & fast food, GrabMart pharmacy → Health care & doctor, other GrabMart → Groceries, rides → Transportation (label Grabcar). Adds the merchant and booking code. If Grab charged one booking in parts within 2 minutes (e.g. ₱558 + ₱9), they are merged into one record with the receipt total. If the receipt says the order total was adjusted (e.g. items out of stock), the one open Grab charge above it from the last 3 h is changed to the receipt total. For rides the receipt fare always wins, even if it is up to 20% below or above what was charged at booking (up to 3 h earlier); a fare top-up is merged too, and a top-up charged within 30 seconds of the booking is removed if the receipt shows it was not used. If more than one booking could match, you get a notification and nothing is changed |
| Grab order cancelled | Deletes the matching card record, or all parts of a split charge, if created |
| Shopee payment | Expense (Shopping, label Shopee); skipped if a card alert for the same amount already recorded it |
| Bill payment (MERALCO, PLDT, …) | Not recorded: bills are tracked with planned payments in Wallet. A notification reminds you of each payment (`bill_payment_notify: false` turns it off) |
| MariBank / InstaPay transfer sent | Expense on the debit account (label Instapay for InstaPay); a transfer to one of your own Wallet accounts becomes a paired transfer |
| Transfer refunded | Deletes the matching transfer record, or notifies you if none was imported |
| Transfer received (MariBank, or InstaPay to BPI) | Income on the account that received it; `incoming_rules` set the category. BPI is matched by the last 4 digits of its bank account number in Wallet. Skipped if the sender matches `ignore_incoming_from`. From one of your own Wallet accounts (matched by the last 4 digits of its bank account number, e.g. `BPI - 1234`) it becomes a paired transfer; BPI's email about a transfer from your own MariBank is skipped because MariBank's alert already recorded it |
| MariCard Credit bill repayment | Transfer from the debit account to the credit account |
| Foreign-currency charge | Not recorded; you get a notification to add it with the final PHP amount |

Transfers and credit repayments that look like one of your Wallet **planned payments** (due within 10 days, matching name or amount; plans on any account count, so an envelope account such as a Meralco cash account is found too) are not recorded when `planned_payment_mode: notify`. You get a notification to confirm the planned payment in Wallet instead, so it is not counted twice.

The add-on only updates or deletes records it created itself. Its state is kept in `/data/gmail_state.json` (`/data/gmail_state_dry_run.json` in dry run).

### Rules

```yaml
merchant_rules:
  - match: REAL-DEBRID
    category: Software, apps, games
  - match: BRUNOS
    category: Wellness & beauty
  - pattern: '\b(LRT|MRT)(\b|\d)'
    category: Transportation
  - match: STARBUCKS
    category: Bar, cafe
    labels: Coffee, Treats
```

Each rule needs `match` or `pattern`; both ignore upper and lower case. `match` is text found anywhere in the merchant name. `pattern` is a regular expression for when plain text matches too much: the one above finds LRT2, LRT-1 and MRT3 but not HYPERMRT. Put patterns in single quotes. `labels` is a comma-separated list of Wallet label names. Your rules are checked first; the built-in GRAB rule still applies to anything they don't match. Any other card charge gets `default_card_category` (Restaurants & fast food); leave it empty to keep those uncategorised. Restart the add-on after changing rules: today's card charges are then re-tagged, unless you edited them in Wallet or a Grab receipt already set them. Older records stay as they are.

`incoming_rules` work the same way for money you receive, using the sender's name. Anything they don't match is recorded as Unknown income:

```yaml
incoming_rules:
  - match: Wise
    category: Income
```

### Not covered by email

MariBank sends no email for successful InstaPay transfers (only for refunded ones), mobile load purchases or interest earned, so those still need to be recorded in Wallet yourself.
