# Changelog

## 0.1.1

README only: new opening lines at the top say what the repository is for, who would use it and its headline result, using only figures the README already gives. The code, the data, the results and the version string inside the package are unchanged.

## 0.1.0

First release.

- A made-up outdoor-gear retailer: a written returns and refunds policy, an
  in-memory SQLite order database and six tools (`lookup_order`, `check_policy`,
  `issue_refund`, `issue_store_credit`, `create_return_label`,
  `escalate_to_person`). Money-moving calls can be checked in code against the
  policy before they run, and the check can be switched off.
- 90 held-out and 20 development scenarios from a seeded generator, in eight
  types, each with a persona (style, patience, facts known) and a hidden
  entitlement derived two independent ways and cross-checked in the tests.
- A simulated customer that must come from a different model family than the
  agent; the family check fails closed.
- Outcome grading from the final database state (over-refund, wrongful refusal,
  under-service, missed and needless escalation, label error, turns, cost), and a
  separate tone judge.
- One JSONL trace per conversation, replayable with no model
  (`report`, `demo`, `verify-replay`).
- Two measured comparisons: policy check on against off, and a refund-cap edit
  with the list of scenarios whose outcome changed.
