# Shared GPU Job Broker

Take-home exercise for the R&D Engineer 4 (Full-stack) position. Work in progress.

## Notes before writing code

Things I found in `data/01a_trace.csv` (494 rows) that the design has to cope with:

- 15 timestamps carry a `+01:00` or `-07:00` offset instead of `Z`, and rows are not in time order.
  Converted to UTC they line up with their neighbours, so I normalise and sort.
- 13 rows are exact duplicates of another row. I treat them as client retries.
- Two rows ask for GPU counts the provider cannot serve (3 and 16).
- One burst: 158 one-GPU `vision` jobs arrive between 06:07 and 06:15 on Wednesday. Demand peaks at
  198 GPUs against a ceiling of 80 (10 nodes of 8).
- `nlp` marks 58 of its 82 jobs `high`; the other teams use `high` for 2-11% of theirs.
- Estimates are weak: `speech` always says 60 minutes, and one of those jobs runs for 2,880.

Plan: a deterministic simulation core (simulated clock, fake provider, scheduler) that keeps all state
in SQLite, a trace replay built on it, then an HTTP API and an Angular page on top.
