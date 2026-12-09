import { TestBed } from '@angular/core/testing';
import { Observable, Subject, of, throwError } from 'rxjs';

import { BrokerApi } from '../api/broker-api';
import { Job, NewJob } from '../api/models';
import { job } from '../../testing/fixtures';
import { SubmitForm } from './submit-form';

describe('SubmitForm', () => {
  let calls: { job: NewJob; key: string }[];
  let respond: () => Observable<Job>;

  async function render() {
    calls = [];
    respond = () => of(job({ id: 42 }));
    const api = {
      submit: (newJob: NewJob, key: string) => {
        calls.push({ job: newJob, key });
        return respond();
      },
    };
    TestBed.configureTestingModule({ providers: [{ provide: BrokerApi, useValue: api }] });
    const fixture = TestBed.createComponent(SubmitForm);
    await fixture.whenStable();
    const element: HTMLElement = fixture.nativeElement;
    const type = (selector: string, value: string) => {
      const input = element.querySelector<HTMLInputElement>(selector)!;
      input.value = value;
      input.dispatchEvent(new Event('input'));
    };
    const submit = async () => {
      element.querySelector('form')!.dispatchEvent(new Event('submit'));
      await fixture.whenStable();
    };
    return { fixture, element, type, submit };
  }

  it('does not call the broker while the form is invalid', async () => {
    const { element, type, submit } = await render();

    await submit(); // team is empty
    type('input[formControlName=team]', 'Vision Team');
    await submit();

    expect(calls).toEqual([]);
    expect(element.querySelector('small.invalid')).not.toBeNull();
  });

  it('submits the job, reports it and tells the parent', async () => {
    const { fixture, element, type, submit } = await render();
    const created: number[] = [];
    fixture.componentInstance.created.subscribe((made) => created.push(made.id));

    type('input[formControlName=team]', 'vision');
    await submit();

    expect(calls.map((call) => call.job)).toEqual([
      { team: 'vision', gpus: 1, estimated_minutes: 30, priority: 'normal' },
    ]);
    expect(created).toEqual([42]);
    expect(element.querySelector('[role=status]')?.textContent).toContain('Job 42 is queued.');
  });

  it('reuses the idempotency key when a failed submission is retried', async () => {
    const { element, type, submit } = await render();
    type('input[formControlName=team]', 'vision');

    respond = () => throwError(() => new Error('network'));
    await submit();
    expect(element.querySelector('[role=status]')?.classList).toContain('invalid');

    respond = () => of(job({ id: 42 }));
    await submit();

    expect(calls.length).toBe(2);
    expect(calls[1].key).toBe(calls[0].key);
  });

  it('uses a new key for the next job and when the values change', async () => {
    const { type, submit } = await render();
    type('input[formControlName=team]', 'vision');

    await submit();
    await submit(); // same values again, but the first job exists: this is a second job
    type('input[formControlName=team]', 'nlp');
    await submit();

    expect(new Set(calls.map((call) => call.key)).size).toBe(3);
  });

  it('ignores a second press while the first is still in flight', async () => {
    const { element, type, submit } = await render();
    const pending = new Subject<Job>();
    respond = () => pending;
    type('input[formControlName=team]', 'vision');

    await submit();
    await submit();

    expect(calls.length).toBe(1);
    expect(element.querySelector<HTMLButtonElement>('button[type=submit]')?.disabled).toBe(true);
  });
});
