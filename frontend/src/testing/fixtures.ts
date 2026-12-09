// Sample API responses and a fake API for tests. Not part of the application build.
import { Observable, of } from 'rxjs';

import { Clock, CostReport, FleetNode, Job, JobPage, Stats } from '../app/api/models';

export const NOW = '2025-03-05T06:20:00Z';

export function job(overrides: Partial<Job> = {}): Job {
  return {
    id: 1,
    team: 'vision',
    gpus: 1,
    estimated_minutes: 30,
    priority: 'normal',
    status: 'queued',
    node_id: null,
    submitted_at: '2025-03-05T06:08:00Z',
    started_at: null,
    finished_at: null,
    interruptions: 0,
    ...overrides,
  };
}

export function node(overrides: Partial<FleetNode> = {}): FleetNode {
  return {
    id: 'node-0001',
    type: 'gpu-m',
    team: 'vision',
    gpus: 4,
    used_gpus: 3,
    price_per_hour: 4.5,
    interruptible: false,
    status: 'ready',
    draining: false,
    launched_at: '2025-03-05T06:00:00Z',
    ready_at: '2025-03-05T06:05:00Z',
    idle_since: null,
    terminated_at: null,
    end_reason: null,
    ...overrides,
  };
}

export function page(items: Job[], total = items.length): JobPage {
  return { items, total };
}

export const STATS: Stats = {
  now: NOW,
  max_nodes: 10,
  jobs: { queued: 2, running: 3, succeeded: 40, failed: 1, cancelled: 1 },
  longest_wait_seconds: 720,
  launch_backoff: {},
};

export const COSTS: CostReport = {
  from: null,
  to: null,
  teams: [
    { team: 'speech', gpu_hours: 80, usage_cost: 85, idle_cost: 15, total_cost: 100 },
    { team: 'vision', gpu_hours: 20, usage_cost: 30, idle_cost: 20, total_cost: 50 },
  ],
  total: { team: 'all', gpu_hours: 100, usage_cost: 115, idle_cost: 35, total_cost: 150 },
};

/** A stand-in for BrokerApi that answers at once with the sample data. */
export function fakeApi() {
  return {
    stats: vi.fn(() => of(STATS)),
    nodes: vi.fn(() => of([node()])),
    jobs: vi.fn((..._args: unknown[]) => of(page([job()]))),
    costs: vi.fn((..._args: unknown[]) => of(COSTS)),
    advance: vi.fn((..._args: unknown[]): Observable<Clock> => of({ now: NOW })),
    cancel: vi.fn((..._args: unknown[]): Observable<Job> => of(job({ status: 'cancelled' }))),
  };
}
