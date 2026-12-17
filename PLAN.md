# PLAN

Goal: an AI agent that recovers unpaid B2B invoices for an Indian business. One command to run, nothing sent without a human.

## Shape
```
recovery/
  config.py     .env settings (model, key, caps)
  db.py         SQLite schema, sim clock, audit log, RBI bank-rate table
  importer.py   Excel/CSV -> debtors, invoices, receipts, credit notes (idempotent, cleans text)
  engine.py     DETERMINISTIC: allocation, due dates (s.15), eligibility, interest (s.16)
  memory.py     payment history + what was tried / what worked
  llm.py        LLM interface: AnthropicLLM, MockLLM (offline)
  tools.py      the 10 agent tools, with the hard rules enforced in code
  agent.py      plain Python loop: investigate -> decide -> validate -> record
  replies.py    classify debtor replies, apply deterministic effects
  scheduler.py  daily tick: promises, due cases, closing; fast-forward
  approvals.py / mailer.py   the only path from draft to sent; mock sender behind an interface
  legal.py      legal notice + MSME Facilitation Council case file (drafts)
  sample_data.py  15 debtors / 50 invoices incl. edge cases
app.py          Streamlit dashboard (5 pages)
tests/          unit + end-to-end + guardrail tests
```

## Decisions
- Money = integer paise. Interest uses Decimal. The LLM never calculates; tools return formatted figures.
- LLM drafts bodies with placeholders ({{overdue_total}}, {{invoice_table}}); Python fills them and rejects literal amounts/dates.
- Agent ends with a JSON decision; code checks it (e.g. a reminder decision needs a reminder draft; legal needs prior contact or a broken promise).
- Any open dispute freezes the case. Debtor text is fenced as untrusted, injection phrases are ignored and routed to a human, and classification can only create a promise, task, dispute or review. Balances change only through imported receipts.
- Caps: steps per run, steps per case, USD per case (from token usage).
- Mock LLM = fixed rules, so everything (and the tests) run without a key.

## Order of work
1 plan -> 2 DB + importer -> 3 engines + tests -> 4 agent + tools -> 5 scheduler + replies -> 6 dashboard -> 7 run/test/fix -> 8 README
