import { HttpErrorResponse, provideHttpClient } from '@angular/common/http';
import { HttpTestingController, provideHttpClientTesting } from '@angular/common/http/testing';
import { TestBed } from '@angular/core/testing';

import { BrokerApi, explain } from './broker-api';

describe('BrokerApi', () => {
  let api: BrokerApi;
  let http: HttpTestingController;

  beforeEach(() => {
    TestBed.configureTestingModule({
      providers: [provideHttpClient(), provideHttpClientTesting()],
    });
    api = TestBed.inject(BrokerApi);
    http = TestBed.inject(HttpTestingController);
  });

  afterEach(() => http.verify());

  it('sends the idempotency key as a header when submitting', () => {
    const job = { team: 'vision', gpus: 4, estimated_minutes: 30, priority: 'normal' as const };
    api.submit(job, 'key-1').subscribe();

    const request = http.expectOne('/api/jobs').request;
    expect(request.method).toBe('POST');
    expect(request.headers.get('Idempotency-Key')).toBe('key-1');
    expect(request.body).toEqual(job);
  });

  it('asks for one page of jobs in the given statuses', () => {
    api.jobs(['succeeded', 'failed'], { limit: 15, offset: 30, order: 'newest' }).subscribe();

    const request = http.expectOne((candidate) => candidate.url === '/api/jobs').request;
    expect(request.params.getAll('status')).toEqual(['succeeded', 'failed']);
    expect(request.params.get('limit')).toBe('15');
    expect(request.params.get('offset')).toBe('30');
    expect(request.params.get('order')).toBe('newest');
  });

  it('asks for costs from a start time only when one is given', () => {
    api.costs().subscribe();
    api.costs('2025-03-03T00:00:00.000Z').subscribe();

    const [all, windowed] = http.match((candidate) => candidate.url === '/api/costs');
    expect(all.request.params.has('from')).toBe(false);
    expect(windowed.request.params.get('from')).toBe('2025-03-03T00:00:00.000Z');
  });
});

describe('explain', () => {
  it('says the backend is unreachable when there is no response', () => {
    expect(explain(new HttpErrorResponse({ status: 0 }))).toContain('Cannot reach the broker');
  });

  it("passes on the broker's own message", () => {
    const conflict = new HttpErrorResponse({
      status: 409,
      error: { detail: 'job 3 is succeeded' },
    });
    expect(explain(conflict)).toBe('job 3 is succeeded');
  });

  it('names the field in a validation error', () => {
    const invalid = new HttpErrorResponse({
      status: 422,
      error: { detail: [{ loc: ['body', 'team'], msg: 'String should match pattern' }] },
    });
    expect(explain(invalid)).toBe('team: String should match pattern');
  });
});
