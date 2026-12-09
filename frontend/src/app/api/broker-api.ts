import { HttpClient, HttpErrorResponse } from '@angular/common/http';
import { Service, inject } from '@angular/core';
import { Observable } from 'rxjs';

import { Clock, CostReport, FleetNode, Job, JobPage, JobStatus, NewJob, Stats } from './models';

// The dev server forwards /api to the broker (see proxy.conf.json).
const API = '/api';

@Service()
export class BrokerApi {
  private readonly http = inject(HttpClient);

  stats(): Observable<Stats> {
    return this.http.get<Stats>(`${API}/stats`);
  }

  nodes(): Observable<FleetNode[]> {
    return this.http.get<FleetNode[]>(`${API}/nodes`);
  }

  jobs(
    status: JobStatus[],
    page: { limit: number; offset: number; order: 'oldest' | 'newest' },
  ): Observable<JobPage> {
    return this.http.get<JobPage>(`${API}/jobs`, { params: { status, ...page } });
  }

  /** Cost per team since `from` (an ISO time), or for all time when it is omitted. */
  costs(from?: string): Observable<CostReport> {
    return this.http.get<CostReport>(`${API}/costs`, { params: from ? { from } : {} });
  }

  /** The key makes the call safe to repeat: the broker creates one job per key. */
  submit(job: NewJob, idempotencyKey: string): Observable<Job> {
    return this.http.post<Job>(`${API}/jobs`, job, {
      headers: { 'Idempotency-Key': idempotencyKey },
    });
  }

  cancel(jobId: number): Observable<Job> {
    return this.http.post<Job>(`${API}/jobs/${jobId}/cancel`, null);
  }

  advance(seconds: number): Observable<Clock> {
    return this.http.post<Clock>(`${API}/clock/advance`, { seconds });
  }
}

/** Turn a failed request into one sentence a person can act on. */
export function explain(error: unknown): string {
  if (!(error instanceof HttpErrorResponse)) {
    return 'Something went wrong.';
  }
  if (error.status === 0 || error.status >= 502) {
    return 'Cannot reach the broker API. Is the backend running on port 8000?';
  }
  const detail = error.error?.detail;
  if (typeof detail === 'string') {
    return detail;
  }
  if (Array.isArray(detail) && detail.length > 0) {
    // FastAPI's validation errors: [{ loc: ['body', 'gpus'], msg: '...' }, ...]
    return detail.map((item) => `${item.loc?.at(-1) ?? 'request'}: ${item.msg}`).join('; ');
  }
  return `The broker answered with HTTP ${error.status}.`;
}
