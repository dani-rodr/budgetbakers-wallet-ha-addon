# Agent guide

Home Assistant add-on that publishes BudgetBakers Wallet data over MQTT and imports MariBank and BPI alerts and Grab receipts from Gmail into Wallet.

## Changing how a merchant is tagged: edit the config, not the code

Category and label changes ("tag X as Y") go in the add-on's `merchant_rules` option in Home Assistant. They need no code change, version bump or push. Do not add merchants to `DEFAULT_MERCHANT_RULES`; only GRAB is built in, because its charges are placeholders until the receipt arrives.

1. Read the current options of the installed add-on (slug ends in `_budgetbakers-wallet`).
2. Add the rule and write back the **whole** `merchant_rules` list. Lists are replaced, not merged, so leaving out existing rules deletes them.
3. Restart the add-on and check its log for a clean start.

```yaml
merchant_rules:
  - match: BRUNOS                      # text anywhere in the merchant name
    category: Wellness & beauty
  - pattern: '\b(LRT|MRT)(\b|\d)'      # regex, only when `match` would catch too much
    category: Transportation
```

- Incoming transfers have their own list, `incoming_rules`, in the same format but matched on the sender (e.g. `match: Wise`, `category: Income`).
- Use the merchant name exactly as it appears in the bank alert or the add-on log (`Gmail import: card_charge ...`).
- `category` and `labels` must be names that exist in Wallet.
- Rules are checked in order and the first hit wins. Unmatched card charges get `default_card_category`.
- On restart, rules are applied to new charges and to today's card charges that nobody edited in Wallet. Correct older records in Wallet.
- Never print or commit `wallet_token` or `gmail_app_password`.

Change the code only for new behaviour, such as a new email type or a different way of matching receipts.

## Changing the code

- `src/email_parsers.py` turns emails into events, `src/importer.py` turns events into Wallet records, `src/config.py` reads and checks options.
- A new option goes in `config.yaml` (default and schema), `DEFAULT_CONFIG` and `GMAIL_KEYS` in `src/config.py`, and the docs.
- The importer may only change or delete records in its own ledger.
- Test with `python3 -m unittest`. Use anonymised emails in `tests/fixtures.py`; this repo is public.
- For a release, bump the version in both `config.yaml` and `src/__init__.py`, and add a `CHANGELOG.md` entry.
- Ask the owner before pushing.
