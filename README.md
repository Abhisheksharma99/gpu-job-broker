# Shared GPU Job Broker

A service that takes GPU jobs from teams, places them on rented nodes, starts and stops nodes to keep
the bill down, and reports cost per team. Python (FastAPI, SQLite) for the service, Angular for the
page. Written for the R&D Engineer 4 (Full-stack) take-home.

## Running it

You need Python 3.10+ and Node 22 (or just Docker).

```sh
make install   # virtualenv + pip install, npm ci
make test      # backend and front-end tests, a few seconds each
make replay    # replays the trace under both policies and prints waits and cost
make demo      # API on :8000 with the trace loaded up to the middle of the burst
make ui        # in a second terminal: the page on http://localhost:4200
```

`make image` builds one container with the page and the API on http://localhost:8000.
`make api` starts an empty broker. The plain commands are in the `Makefile`.

Time is simulated. It only moves when you press the buttons on the page or call
`POST /clock/advance`, so nothing sleeps and a week replays in about half a second.

## How it works

- **State.** Everything is in one SQLite file: jobs, nodes, the clock, retry timers, and the fake
  provider's own nodes. Each API call is one transaction. Restarting is opening the file again.
- **Control loop.** After every change the broker runs `reconcile()`: read provider events, give
  up on launches that never came up, schedule, give back idle nodes. Scheduling is a pure function,
  `plan(jobs, fleet)` in `scheduler.py`, that returns "start these, launch these". It keeps nothing
  between calls, so after a failure it just plans again from what is true now.
- **Simulation.** `simulation.py` jumps the clock from one due event to the next. The fake provider
  (`provider.py`) and the real job durations live in tables the scheduler never reads; it only sees
  estimates. Provider randomness is derived from a seed, so runs repeat exactly.

## Choices

**Teams never share a node.** A node belongs to one team from launch to termination, even while it
is empty. Of the four opinions in the brief, Security's is the one where a mistake cannot be undone,
so I made it a rule. It costs money (one team's empty GPUs cannot be lent out) and it is checked both
in the planner and again in the SQL that starts a job.

**Fairness.** Each team has its own queue. Between teams, the one holding the fewest GPUs goes
first, and no team may hold more than 8 of the 10 node slots. If the fleet is full and a team holds
nothing at all, it is given a slot from the team holding the most: that team's emptiest node is
handed over once nothing is running on it. Running jobs are never stopped for this.

**Priority** orders a team's own jobs and nothing else. It does not preempt (nothing is
checkpointed, so that throws away paid work) and it does not pass other teams: `nlp` marks 71% of
its jobs high, and a global priority queue would reward that. A waiting job moves up one level per
hour so a team's low-priority work cannot be starved by its own high-priority work.

**Node size.** For a job that fits nowhere, launch the largest type that the team's other small
jobs in flight could fill beside it, otherwise the smallest that fits. Node slots are scarce, not
GPUs. My first rule (always the smallest that fits) let the first few jobs of the burst take all of
a team's slots as 1-GPU nodes, and the median `vision` job waited five hours. The price of the
current rule is half-empty nodes when more work does not arrive.

**Interruptible nodes** are used for low-priority jobs. They cost 35% and can be taken back. On the
two-minute notice the node stops taking jobs. When it goes, its jobs return to the queue in their
original position and from then on run only on normal nodes, so no job is hit twice. That matters:
the longest low-priority job in the trace runs 46 hours. To stop the second pool wasting slots, a
low-priority job first uses spare room on its team's normal nodes, and any job that cannot get a
node otherwise may use spare room on an interruptible one.

**Idle nodes** are given back after 5 minutes (`BROKER_IDLE_MINUTES`), about one boot time, but
never inside the 10-minute minimum charge, which is paid for anyway.

**Provider failures.** A refused launch puts that node type on backoff (1, 2, 4, 8, 15 minutes) and
the plan is redone without it; a smaller type or the other market may be used, never a larger node.
A launch that is not ready after 9 minutes is given up and replaced. At start-up the broker compares
its nodes with the provider's: unknown ones are terminated, missing ones are treated as lost.

**Cost.** A node's whole bill goes to its team, split into "used" (GPU time its jobs ran, at the
node's price per GPU) and "idle" (boot, empty GPUs, waiting to be given back, the minimum charge,
failed launches). GPU-hours are requested GPUs times hours run, including time on a node that was
later taken away. A test checks that the report always adds up to the provider's invoice.

**Submit is idempotent** through an `Idempotency-Key` header: same key and same values returns the
first job (200), same key with different values is a 409.

## The trace

`data/01a_trace.csv` has 494 rows. What needed handling:

- 15 timestamps have a `+01:00` or `-07:00` offset. I convert everything to UTC and sort.
- 14 rows repeat another row (one of them only after its time is converted). I treat them as client
  retries: the replay sends each row with a key built from its contents, so the normal idempotency
  path merges them. Eight are inside the burst and might be real twins; six are clearly retries.
- One row asks for 3 GPUs and one for 16. Both are rejected, as the API would reject them.
- Estimates are poor: only half the jobs finish within 20% of theirs, and `speech` always says 60
  minutes. The scheduler does not use the estimate for anything.
- One burst: 158 one-GPU `vision` jobs in eight minutes, 198 GPUs of demand against a ceiling of 80.

That leaves 478 jobs and 2,092 GPU-hours of work.

## Results

`make replay`, provider seed 7. Waits are minutes from submission to first start (nearest-rank
percentiles); "in 10" is the share started within ten minutes.

My policy:

| team | jobs | p50 | p90 | p95 | max | in 10 | GPU-h | used $ | idle $ | total $ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| forecast | 63 | 3.5 | 7.9 | 16.0 | 47.5 | 92% | 168.1 | 148.58 | 111.34 | 259.92 |
| nlp | 80 | 4.5 | 7.9 | 8.9 | 19.4 | 95% | 365.6 | 385.78 | 253.51 | 639.29 |
| platform | 24 | 0.0 | 7.6 | 8.0 | 14.7 | 96% | 205.5 | 213.14 | 196.74 | 409.89 |
| speech | 56 | 5.5 | 7.8 | 12.7 | 38.1 | 93% | 985.6 | 963.80 | 76.99 | 1040.79 |
| vision | 255 | 8.0 | 70.2 | 79.5 | 89.9 | 50% | 385.2 | 373.32 | 203.32 | 576.64 |
| all | 478 | 5.8 | 63.5 | 70.2 | 89.9 | 71% | 2110.0 | 2084.62 | 841.90 | 2926.53 |

The alternative, one global queue ordered by priority then age, with no per-team limit:

| team | jobs | p50 | p90 | p95 | max | in 10 | GPU-h | used $ | idle $ | total $ |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| forecast | 63 | 2.0 | 8.0 | 16.0 | 21.9 | 90% | 168.1 | 148.69 | 118.80 | 267.49 |
| nlp | 80 | 4.2 | 7.9 | 9.3 | 25.0 | 95% | 365.6 | 386.81 | 260.99 | 647.80 |
| platform | 24 | 0.0 | 42.1 | 68.1 | 69.1 | 79% | 192.8 | 201.88 | 164.73 | 366.60 |
| speech | 56 | 6.0 | 8.0 | 13.5 | 38.9 | 91% | 985.6 | 964.00 | 75.75 | 1039.75 |
| vision | 255 | 9.0 | 64.1 | 65.5 | 68.6 | 50% | 385.2 | 372.32 | 238.84 | 611.16 |
| all | 478 | 6.0 | 60.2 | 64.7 | 69.1 | 69% | 2097.4 | 2073.71 | 859.10 | 2932.80 |

What I read from it:

- The two cost the same. They differ in who waits. With the global queue the burst takes every slot
  and `platform`, which did nothing unusual, has a p95 of 68 minutes. With mine it is 8, and
  `vision`, which caused the burst, goes from 66 to 80.
- Half of `vision`'s jobs are the burst. No policy can start 158 GPUs of work within ten minutes on
  80 GPUs. Outside the burst the usual wait is one boot or nothing.
- Interruptible nodes save about 8.5%: $2,927 against $3,200 with `--on-demand-only`, and 5 to 12%
  on four other seeds. Four jobs lost a node and started again (17.7 GPU-hours repeated). The cost
  is in waits: with two kinds of node per team the ten slots fill sooner, and `forecast`'s p95 goes
  from 8 to 16 minutes.
- Idle is 29% of the bill, but little of it is idle nodes: boot is 3% and waiting to be given back
  is 2%. The rest is empty GPUs on nodes that are running something. A 2-GPU job has to sit on a
  4-GPU node. (Those two percentages are from a one-off query, not from the CLI.)

Why the defaults are what they are (`--team-cap`, `--idle-minutes`):

- Nodes per team: a limit of 5 gives an all-jobs p95 of 142 minutes and 6 gives 109, because the
  burst drains more slowly and `speech`, the heaviest real user, is held back too. 8 gives 70. With
  no limit it is 66, but `platform`'s p95 goes from 8 to 43.
- Idle timeout: 2 min $2,938, 5 min $2,927, 10 min $3,084, 20 min $3,180 with the p95 rising to
  108. A long timeout is worse both ways, because an idle node holds a slot someone is waiting for.

I also tried sizing nodes up only when slots were getting scarce. It came out within 1% on cost
with mixed effects on waits, so I left it out.

## API

Docs are at `/docs` while the service runs. Times are ISO 8601, UTC.

| Call | What it does |
| --- | --- |
| `POST /jobs` | Submit `{team, gpus, estimated_minutes, priority}`. Optional `Idempotency-Key` header. 201, or 200 for a repeated key, 409 for a key reused with other values, 422 if invalid. |
| `GET /jobs/{id}` | One job. |
| `GET /jobs` | List. `status` (repeatable; `status=queued` is the queue), `team`, `order=oldest\|newest`, `limit`, `offset`. Returns `{items, total}`. |
| `POST /jobs/{id}/cancel` | Cancel a queued or running job. Safe to repeat. 409 if it already finished. |
| `POST /jobs/{id}/complete` | Report `{outcome: "succeeded" \| "failed"}` for a running job. Otherwise the clock ends it at its estimate. |
| `GET /nodes` | Live nodes. `include_terminated=true` for all of them. |
| `GET /costs` | GPU-hours and cost per team. `from` and `to` bound the window. |
| `GET /stats`, `GET /metrics` | Jobs by status, longest wait, node types in backoff; the same in Prometheus text format. |
| `GET /clock`, `POST /clock/advance` | Read simulated time; move it forward by `{seconds}`. |
| `GET /healthz` | Liveness. |

```sh
curl -X POST localhost:8000/jobs -H 'Content-Type: application/json' \
     -H 'Idempotency-Key: 6f1c' -d '{"team":"vision","gpus":4,"estimated_minutes":90,"priority":"high"}'
curl -X POST localhost:8000/clock/advance -H 'Content-Type: application/json' -d '{"seconds":600}'
curl 'localhost:8000/costs?from=2025-03-03T00:00:00Z&to=2025-03-04T00:00:00Z'
```

Job states are `queued → running → succeeded | failed | cancelled`, plus `running → queued` when a
job loses its node.

## Front end

One Angular 22 page: summary tiles, jobs (queued, running, finished), nodes with a square per GPU,
cost per team for a chosen window, a submit form, and buttons that move the clock.

![The page during the burst in the trace: 120 jobs queued and all ten nodes busy](docs/dashboard.png)

That is `make demo`: Wednesday 06:20, the middle of the burst.

`DashboardStore` merges a 2-second poll, manual refreshes and view changes into one RxJS stream and
exposes it as signals. `switchMap` drops a reload that has been overtaken. A failed reload keeps the
last data on screen and shows an error while polling continues. The job list is paged by the server.
The form keeps one idempotency key per job the user means to create, so a double click or a retry
cannot create two. In development `/api` is proxied to port 8000.

## Assumptions

- A job runs on one node, cannot be moved, and restarts from zero if its node is lost.
- A team is the name in the request. There is no authentication.
- The 10-node limit counts nodes that are still booting. A failed launch is billed until the
  provider reports it or we terminate it.
- Capacity outages are per node type and market: a 5% chance per hour of a 10 to 30 minute outage.
- An interruptible node has a constant 5% chance per hour of being taken back, and is billed until
  that moment, with the same minimum charge.
- Cost in a window is accrued over the time a node is billed.
- One process owns the database.

## Not done

- Reservations on booting nodes are recomputed on every pass, not stored. A job earlier in the
  queue can therefore take room on a node launched for another. Ten of 191 nodes booted and were
  never used, 0.4% of the bill. Storing them would fix that at the cost of state to repair.
- Running more than one instance (Postgres, one scheduler at a time) and real authentication, with
  the team taken from the caller's token.

## Time and AI use

About two and a half hours of working time. On 2026-12-09 from about 17:25 to 19:35 IST I covered
the brief, and from 22:08 to 22:30 IST I added interruptible nodes, the slot hand-over, aging,
start-up reconciliation, metrics, the container image and CI. The next day I spent about ten
minutes checking the published repository from a fresh clone.

AI tools: Claude Code (Anthropic) was used throughout, for the code, the tests, the policy
experiments and the first draft of this README.
