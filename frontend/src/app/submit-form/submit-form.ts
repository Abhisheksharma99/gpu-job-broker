import { Component, inject, output, signal } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { FormControl, FormGroup, ReactiveFormsModule, Validators } from '@angular/forms';

import { BrokerApi, explain } from '../api/broker-api';
import { Job, Priority } from '../api/models';

@Component({
  imports: [ReactiveFormsModule],
  selector: 'app-submit-form',
  styleUrl: './submit-form.css',
  templateUrl: './submit-form.html',
})
export class SubmitForm {
  private readonly api = inject(BrokerApi);

  readonly created = output<Job>();

  protected readonly sizes = [1, 2, 4, 8];
  protected readonly priorities: Priority[] = ['high', 'normal', 'low'];
  protected readonly form = new FormGroup({
    team: new FormControl('', {
      nonNullable: true,
      validators: [Validators.required, Validators.pattern(/^[a-z0-9][a-z0-9_-]*$/)],
    }),
    gpus: new FormControl(1, { nonNullable: true }),
    estimated_minutes: new FormControl(30, {
      nonNullable: true,
      validators: [Validators.required, Validators.min(1)],
    }),
    priority: new FormControl<Priority>('normal', { nonNullable: true }),
  });

  protected readonly sending = signal(false);
  protected readonly result = signal<{ ok: boolean; text: string } | null>(null);

  // The key names the job the user means to create. Pressing Submit again for the same
  // values (a double click, or a retry after a network error) reuses it, so the broker
  // creates one job. A new key is drawn once the job exists or the values change.
  private idempotencyKey = crypto.randomUUID();

  constructor() {
    this.form.valueChanges.pipe(takeUntilDestroyed()).subscribe(() => {
      this.idempotencyKey = crypto.randomUUID();
    });
  }

  protected submit(): void {
    if (this.form.invalid) {
      this.form.markAllAsTouched();
      return;
    }
    if (this.sending()) {
      return;
    }
    this.sending.set(true);
    this.api.submit(this.form.getRawValue(), this.idempotencyKey).subscribe({
      next: (job) => {
        this.idempotencyKey = crypto.randomUUID();
        this.sending.set(false);
        this.result.set({ ok: true, text: `Job ${job.id} is queued.` });
        this.created.emit(job);
      },
      error: (error) => {
        this.sending.set(false);
        this.result.set({ ok: false, text: explain(error) });
      },
    });
  }
}
