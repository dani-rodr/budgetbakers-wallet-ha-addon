# Changelog

## 0.3.1

- GrabFood and GrabMart orders whose total was lowered after payment (e.g. items out of stock: charged ₱1,788.75, receipt ₱639) now update the original charge to the receipt total. If more than one charge could match, a notification is sent instead.

## 0.3.0

- Incoming InstaPay transfers to BPI are imported from BPI's emails, into the Wallet account with that bank account number. Add `bpiinstapay@bpi.com.ph` to your Gmail filter.
- New `incoming_rules` set the category and labels of incoming transfers by sender, e.g. Wise → Income.
- `ignore_incoming_from` no longer contains Wise by default. If you already saved that option, remove Wise from it to import those transfers.

## 0.2.9

- Grab rides booked with several car types: when the receipt matches the cheaper car, the unused top-up charge made seconds later (e.g. ₱491 + ₱257, receipt ₱491) is removed instead of staying as food.

## 0.2.8

- After a restart, today's card charges are re-tagged with the current `merchant_rules`. Records you edited in Wallet and Grab charges already matched to a receipt are left alone.

## 0.2.7

- `merchant_rules` accept a `pattern` (regular expression) as well as `match`.
- The built-in LRT/MRT and Bruno's rules from 0.2.6 are removed; add them to `merchant_rules` instead (see DOCS.md). Only GRAB stays built in.

## 0.2.6

- Card charges from unknown merchants default to Restaurants & fast food (`default_card_category`).
- Any Grab receipt is matched to charges that add up to it exactly within 3 hours, e.g. ₱632 + ₱230 for one ₱862 order.
- LRT and MRT fares are recorded as Transportation, and Bruno's barbershop as Wellness & beauty.

## 0.2.5

- Grab rides: the receipt fare replaces the amount charged at booking when the final fare is lower or higher (within 20%). Fare top-ups are merged, and one that arrives after the receipt is not recorded twice. If more than one booking could match, a notification is sent instead.

## 0.2.4

- Grab bookings charged in parts (e.g. ₱558 + ₱9 seconds apart) are now matched to their receipt and merged into one record with the full amount, category, label and booking code. Cancelling such an order deletes every part.

## 0.2.3

- Bill payments (MERALCO, PLDT) are no longer recorded: they are tracked with planned payments in Wallet. Each one sends a notification instead (`bill_payment_notify`, on by default) so an extra payment is not missed. The `biller_rules` option is removed.

## 0.2.2

- Recognise MariBank bill payment emails whose subject is misspelled ("Successful BiIl Payment to PLDT").
- Transfers to or from your own Wallet accounts (matched by the last 4 digits of the bank account number) become paired transfers instead of income or expense.
- Grab rides default to Transportation, matching how they are recorded in Wallet.
- Planned-payment matching looks at plans on every account and picks the best match by amount and name.
- Custom merchant and biller rules no longer switch off the built-in GRAB and MERALCO rules.

## 0.2.1

- Remove stale account entities automatically: retained MQTT discovery and state topics for accounts that no longer exist, or that older versions named differently, are cleared after each fully successful sync. No need to delete them by hand.

## 0.2.0

- Add Gmail import: MariBank card alerts, Shopee and bill payments, transfers, credit repayments and Grab receipts become Wallet records, with dry-run mode, Grab enrichment and cancellation handling, and planned-payment awareness.
- Use Wallet's own account balance instead of rebuilding it from full history on every poll (far fewer API calls; balance sensors now have currency units for statistics).
- Account entities are now keyed by account id, so renaming an account no longer creates duplicates. Existing account entities are replaced once.
- Re-announce availability after an MQTT reconnect so entities don't stay unavailable.
- One bad account or record no longer fails the whole sync; `balance_overrides[].as_of` is validated at startup and compared as a real timestamp.

## 0.1.3

- Add configurable per-account balance overrides based on a known balance at a specific timestamp.

## 0.1.2

- Fix account balance derivation to fetch full account history with exact account filters.

## 0.1.1

- Fix add-on startup import path so the service no longer crashes in a restart loop.

## 0.1.0

- Initial Python add-on with Wallet REST polling, MQTT auto-discovery, and manual sync support.
