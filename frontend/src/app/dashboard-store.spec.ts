import { HttpErrorResponse } from '@angular/common/http';
import { TestBed } from '@angular/core/testing';
import { throwError } from 'rxjs';

import { BrokerApi } from './api/broker-api';
import { DashboardStore, POLL_MS, RUN_STEP_SECONDS, RUN_TICK_MS } from './dashboard-store';
import { COSTS, STATS, fakeApi, job, node, page } from '../testing/fixtures';

const unreachable = () => throwError(() => new HttpErrorResponse({ status: 0 }));

describe('DashboardStore', () => {
  let api: ReturnType<typeof fakeApi>;
  let store: DashboardStore;

  beforeEach(() => {
    vi.useFakeTimers();
    api = fakeApi();
    TestBed.configureTestingModule({ providers: [{ provide: BrokerApi, useValue: api }] });
    store = TestBed.inject(DashboardStore);
    TestBed.tick(); // lets the store notice its initial view and load for the first time
  });

  afterEach(() => vi.useRealTimers());

  it('loads everything the page shows', () => {
    expect(store.snapshot()).toEqual({
      stats: STATS,
      nodes: [node()],
      jobs: page([job()]),
      costs: COSTS,
    });
    expect(store.loadError()).toBeNull();
    expect(api.jobs).toHaveBeenLastCalledWith(['queued'], {
      limit: 15,
      offset: 0,
      order: 'oldest',
    });
    expect(api.costs).toHaveBeenLastCalledWith(undefined);
  });

  it('polls', () => {
    expect(api.stats).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(POLL_MS * 3);
    expect(api.stats).toHaveBeenCalledTimes(4);
  });

  it('reloads from the first page when another tab is chosen, newest first for finished jobs', () => {
    store.page.set(2);
    store.selectTab('finished');
    TestBed.tick();

    expect(api.jobs).toHaveBeenLastCalledWith(['succeeded', 'failed', 'cancelled'], {
      limit: 15,
      offset: 0,
      order: 'newest',
    });
  });

  it('asks for the page the user moved to', () => {
    store.page.set(2);
    TestBed.tick();

    expect(api.jobs).toHaveBeenLastCalledWith(['queued'], {
      limit: 15,
      offset: 30,
      order: 'oldest',
    });
  });

  it('measures the cost window back from simulated time, not from the wall clock', () => {
    store.costWindow.set('hour');
    TestBed.tick();

    expect(api.costs).toHaveBeenLastCalledWith('2025-03-05T05:20:00.000Z');
  });

  it('keeps the last data and reports the problem when a reload fails, then recovers', () => {
    api.stats.mockImplementationOnce(unreachable);
    vi.advanceTimersByTime(POLL_MS);

    expect(store.loadError()).toContain('Cannot reach the broker');
    expect(store.snapshot()?.stats).toEqual(STATS);

    vi.advanceTimersByTime(POLL_MS);
    expect(store.loadError()).toBeNull();
  });

  it('reloads straight after a cancel', () => {
    store.cancel(7);

    expect(api.cancel).toHaveBeenCalledWith(7);
    expect(api.stats).toHaveBeenCalledTimes(2);
    expect(store.actionError()).toBeNull();
  });

  it('reports an action the broker refused', () => {
    const refusal = { detail: 'job 7 is succeeded; it cannot become cancelled' };
    api.cancel.mockImplementationOnce(() =>
      throwError(() => new HttpErrorResponse({ status: 409, error: refusal })),
    );

    store.cancel(7);

    expect(store.actionError()).toBe(refusal.detail);
  });

  it('moves simulated time once a second while running, and stops when paused', () => {
    store.running.set(true);
    TestBed.tick();
    vi.advanceTimersByTime(RUN_TICK_MS * 2);
    expect(api.advance).toHaveBeenCalledTimes(3); // at once, then every second
    expect(api.advance).toHaveBeenLastCalledWith(RUN_STEP_SECONDS);

    store.running.set(false);
    TestBed.tick();
    vi.advanceTimersByTime(RUN_TICK_MS * 5);
    expect(api.advance).toHaveBeenCalledTimes(3);
  });

  it('stops running when the broker cannot be reached', () => {
    api.advance.mockImplementationOnce(unreachable);
    store.running.set(true);
    TestBed.tick();
    vi.advanceTimersByTime(0);

    expect(store.running()).toBe(false);
  });
});
