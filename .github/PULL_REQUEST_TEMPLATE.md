## What changed

<!-- One or two sentences. Link the issue if there is one. -->

## Why

<!-- The problem this solves. -->

## How it was tested

- [ ] `python3 -m unittest discover -s tests -v`
- [ ] `python3 -m py_compile *.py google-bridge/*.py`
- [ ] `node google-bridge/test_code_gs.cjs`
- [ ] `python3 google-bridge/test_bridge.py`
- [ ] every self-test: monitor, watchdog, healthcheck, contacts, reminders,
      gateway_policy and doctor
- [ ] Email changes: sent a demo quote and checked colours + PDF on Gmail web/mobile
- [ ] Manual test (describe):

## Checklist

- [ ] No secrets, tokens, phone numbers or customer data in the diff.
- [ ] Security model preserved (loopback dashboard, narrow tool profile).
- [ ] Documentation updated (`README.md`, `README.it.md`, `CHANGELOG.md`).
- [ ] New behaviour has a test, or the PR explains why it cannot be automated.
- [ ] Dashboard/site changes checked at 375 px and 1280 px.

## Screenshots

<!-- For UI changes only. Use demo data, never real conversations. -->
