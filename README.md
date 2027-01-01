# BudgetBakers Wallet

A lightweight Home Assistant add-on that polls the BudgetBakers Wallet REST API and publishes Wallet data through MQTT auto-discovery.

## Features

- MQTT auto-discovery for core status entities
- Manual **Sync Now** button entity for on-demand refresh
- Configurable polling interval
- Configurable publish scope
- Raw retained MQTT topics for accounts and recent transactions
- Per-account balance sensors using Wallet's own computed balance
- Optional Gmail import: turns MariBank and BPI alerts and Grab receipts into Wallet records (see DOCS.md)

## Configuration

| Option | Default | Description |
|--------|---------|-------------|
| `wallet_token` | required | BudgetBakers Wallet REST token |
| `poll_interval_minutes` | `15` | Minutes between background refreshes |
| `mqtt_topic_prefix` | `wallet_budgetbakers` | Base MQTT topic prefix |
| `recent_transactions_limit` | `10` | Number of recent transactions to publish |
| `publish` | `accounts,recent_transactions,status` | Select which datasets are published |
| `balance_overrides` | `[]` | Known balance at a point in time, per account (see DOCS.md) |
| `gmail_enabled` | `false` | Turn on the Gmail import |
| `gmail_address` / `gmail_app_password` | | Gmail address and a Google app password |
| `gmail_label` | `wallet-import` | Label the add-on reads |
| `gmail_processed_label` | `wallet-imported` | Label processed emails are moved to |
| `gmail_poll_interval_seconds` | `120` | How often Gmail is checked |
| `gmail_dry_run` | `true` | Log and show what would be recorded without writing to Wallet |
| `maribank_credit_account` / `maribank_debit_account` | `Credit Card` / `Maribank` | Wallet account (name or id) for MariCard Credit and Debit |
| `planned_payment_mode` | `notify` | `notify`: don't record payments that match a planned payment, ask you to confirm it in Wallet instead |
| `ignore_incoming_from` | | Incoming transfers from these senders are skipped |
| `incoming_rules` | | Category and labels for incoming transfers by sender (see DOCS.md) |
| `merchant_rules` | | Category and labels by merchant text or pattern (see DOCS.md) |
| `default_card_category` | `Restaurants & fast food` | Category for card charges no rule matches; empty leaves them uncategorised |
| `bill_payment_notify` | `true` | Notify about bill payments (bills are never recorded automatically) |
| `notify_service` | | Optional extra notify service, e.g. `notify.mobile_app_phone` |
| `log_level` | `info` | Logging level |

## Entities

- `Last Sync`
- `API Status`
- `Accounts Count`
- `Recent Transactions`
- `Sync Now` button
- Per account: `Balance`, `Currency`, `Record Count`, `Last Record Date`, `Archived`
- `Gmail Import` (when enabled): last poll state, recent actions, pending receipts

## Notes

- MQTT connection settings are resolved automatically from Home Assistant Supervisor.
- Balances come from Wallet's `balance.rawCurrentBalance` (negative means owed on a credit card); available credit and credit limit are attributes.
