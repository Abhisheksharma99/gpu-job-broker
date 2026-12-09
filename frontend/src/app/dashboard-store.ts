import { Service, computed, inject, signal } from '@angular/core';
import { takeUntilDestroyed, toObservable, toSignal } from '@angular/core/rxjs-interop';
import {
  EMPTY,
  Observable,
  Subject,
  catchError,
  exhaustMap,
  forkJoin,
  map,
  merge,
  of,
  scan,
  switchMap,
  timer,
} from 'rxjs';

import { BrokerApi, explain } from './api/broker-api';
import { CostReport, FleetNode, JobPage, JobStatus, Stats } from './api/models';

export type JobTab = 'queued' | 'running' | 'finished';
export type CostWindow = 'all' | 'day' | 'hour';

export const PAGE_SIZE = 15;
export const POLL_MS = 2000;
export const RUN_TICK_MS = 1000;
export const RUN_STEP_SECONDS = 5 * 60;

const TAB_STATUSES: Record<JobTab, JobStatus[]> = {
  queued: ['queued'],
  running: ['running'],
  finished: ['succeeded', 'failed', 'cancelled'],
};
const WINDOW_SECONDS: Record<CostWindow, number | null> = { all: null, day: 86_400, hour: 3_600 };

export interface Snapshot {
  stats: Stats;
  nodes: FleetNode[];
  jobs: JobPage;
  costs: CostReport;
}

interface State {
  snapshot: Snapshot | null;
  error: string | null;
}

/**
 * Everything the page shows, kept fresh by polling.
 *
 * One stream drives it: a poll timer, a manual refresh, and any change of what the user is
 * looking at all trigger a reload. switchMap drops a reload that is still in flight when a
 * newer trigger arrives, so a slow response can never overwrite a newer one. A failed
 * reload is caught inside the stream: the page keeps the last good data and shows the error,
 * and polling carries on.
 */
@Service()
export class DashboardStore {
  private readonly api = inject(BrokerApi);
  private readonly refresh$ = new Subject<void>();

  readonly tab = signal<JobTab>('queued');
  readonly page = signal(0);
  readonly costWindow = signal<CostWindow>('all');
  /** While true, simulated time moves forward by itself. */
  readonly running = signal(false);
  /** The outcome of the last button press that failed, if any. */
  readonly actionError = signal<string | null>(null);

  private readonly view = computed(() => ({
    tab: this.tab(),
    page: this.page(),
    costWindow: this.costWindow(),
  }));

  private readonly state = toSignal(
    merge(toObservable(this.view), timer(POLL_MS, POLL_MS), this.refresh$).pipe(
      switchMap(() =>
        this.load().pipe(
          map((snapshot): State => ({ snapshot, error: null })),
          catchError((error) => of<State>({ snapshot: null, error: explain(error) })),
        ),
      ),
      scan((last, next): State => ({
        snapshot: next.snapshot ?? last.snapshot,
        error: next.error,
      })),
    ),
    { initialValue: { snapshot: null, error: null } satisfies State },
  );

  readonly snapshot = computed(() => this.state().snapshot);
  readonly loadError = computed(() => this.state().error);

  constructor() {
    // The service itself never sleeps, so "run" means the page asks for time to move.
    // exhaustMap skips a tick while the previous advance is still being processed.
    toObservable(this.running)
      .pipe(
        switchMap((on) => (on ? timer(0, RUN_TICK_MS) : EMPTY)),
        exhaustMap(() =>
          this.api.advance(RUN_STEP_SECONDS).pipe(catchError(() => this.stopRunning())),
        ),
        takeUntilDestroyed(),
      )
      .subscribe(() => this.refresh$.next());
  }

  selectTab(tab: JobTab): void {
    this.tab.set(tab);
    this.page.set(0);
  }

  refresh(): void {
    this.refresh$.next();
  }

  advance(seconds: number): void {
    this.act(this.api.advance(seconds));
  }

  cancel(jobId: number): void {
    this.act(this.api.cancel(jobId));
  }

  private act(request: Observable<unknown>): void {
    request.subscribe({
      next: () => {
        this.actionError.set(null);
        this.refresh$.next();
      },
      error: (error) => this.actionError.set(explain(error)),
    });
  }

  private stopRunning(): Observable<never> {
    this.running.set(false);
    return EMPTY;
  }

  private load(): Observable<Snapshot> {
    const { tab, page, costWindow } = this.view();
    // The cost window is relative to simulated time, so the clock is read first.
    return this.api.stats().pipe(
      switchMap((stats) =>
        forkJoin({
          nodes: this.api.nodes(),
          jobs: this.api.jobs(TAB_STATUSES[tab], {
            limit: PAGE_SIZE,
            offset: page * PAGE_SIZE,
            order: tab === 'finished' ? 'newest' : 'oldest',
          }),
          costs: this.api.costs(windowStart(stats.now, WINDOW_SECONDS[costWindow])),
        }).pipe(map((rest) => ({ stats, ...rest }))),
      ),
    );
  }
}

function windowStart(now: string, seconds: number | null): string | undefined {
  return seconds === null ? undefined : new Date(Date.parse(now) - seconds * 1000).toISOString();
}
