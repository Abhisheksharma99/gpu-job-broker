import { CurrencyPipe, DatePipe, PercentPipe } from '@angular/common';
import { Component, computed, inject } from '@angular/core';

import { CostsPanel } from './costs-panel/costs-panel';
import { DashboardStore, JobTab } from './dashboard-store';
import { DurationPipe } from './format';
import { JobsPanel } from './jobs-panel/jobs-panel';
import { NodesPanel } from './nodes-panel/nodes-panel';
import { SubmitForm } from './submit-form/submit-form';

const START_TARGET_SECONDS = 10 * 60; // what the ML engineers asked for

@Component({
  imports: [
    CurrencyPipe,
    DatePipe,
    PercentPipe,
    DurationPipe,
    JobsPanel,
    NodesPanel,
    CostsPanel,
    SubmitForm,
  ],
  selector: 'app-root',
  styleUrl: './app.css',
  templateUrl: './app.html',
})
export class App {
  protected readonly store = inject(DashboardStore);
  protected readonly snapshot = this.store.snapshot;

  protected readonly steps = [
    { label: '+1 min', seconds: 60 },
    { label: '+10 min', seconds: 600 },
    { label: '+1 h', seconds: 3600 },
  ];

  protected readonly counts = computed<Record<JobTab, number>>(() => {
    const jobs = this.snapshot()?.stats.jobs;
    return {
      queued: jobs?.queued ?? 0,
      running: jobs?.running ?? 0,
      finished: (jobs?.succeeded ?? 0) + (jobs?.failed ?? 0) + (jobs?.cancelled ?? 0),
    };
  });

  protected readonly gpus = computed(() => {
    const nodes = this.snapshot()?.nodes ?? [];
    return {
      busy: nodes.reduce((sum, node) => sum + node.used_gpus, 0),
      total: nodes.reduce((sum, node) => sum + node.gpus, 0),
    };
  });

  protected readonly waitingTooLong = computed(
    () => (this.snapshot()?.stats.longest_wait_seconds ?? 0) > START_TARGET_SECONDS,
  );

  protected readonly backoff = computed(() =>
    Object.entries(this.snapshot()?.stats.launch_backoff ?? {}).map(([type, retryAt]) => ({
      type,
      retryAt,
    })),
  );

  protected readonly idleShare = computed(() => {
    const total = this.snapshot()?.costs.total;
    return total && total.total_cost > 0 ? total.idle_cost / total.total_cost : 0;
  });
}
