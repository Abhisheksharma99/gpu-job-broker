import { DatePipe } from '@angular/common';
import { Component, computed, input, output } from '@angular/core';

import { Job, JobPage } from '../api/models';
import { JobTab, PAGE_SIZE } from '../dashboard-store';
import { DurationPipe, secondsBetween, teamColour } from '../format';

@Component({
  imports: [DatePipe, DurationPipe],
  selector: 'app-jobs-panel',
  styleUrl: './jobs-panel.css',
  templateUrl: './jobs-panel.html',
})
export class JobsPanel {
  readonly jobs = input.required<JobPage>();
  readonly counts = input.required<Record<JobTab, number>>();
  readonly tab = input.required<JobTab>();
  readonly page = input.required<number>();
  readonly now = input.required<string>();

  readonly tabChange = output<JobTab>();
  readonly pageChange = output<number>();
  readonly cancel = output<number>();

  protected readonly tabs: JobTab[] = ['queued', 'running', 'finished'];
  protected readonly teamColour = teamColour;

  protected readonly pageCount = computed(() =>
    Math.max(1, Math.ceil(this.jobs().total / PAGE_SIZE)),
  );
  protected readonly firstRow = computed(() => this.page() * PAGE_SIZE + 1);
  protected readonly lastRow = computed(() => this.page() * PAGE_SIZE + this.jobs().items.length);

  /** How long the job waited for a node: still counting if it has not started. */
  protected waited(job: Job): number {
    return secondsBetween(job.submitted_at, job.started_at ?? job.finished_at, this.now());
  }

  protected ran(job: Job): number | null {
    return job.started_at ? secondsBetween(job.started_at, job.finished_at, this.now()) : null;
  }
}
