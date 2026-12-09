import { TestBed } from '@angular/core/testing';
import { of } from 'rxjs';

import { BrokerApi } from './api/broker-api';
import { App } from './app';
import { STATS, fakeApi } from '../testing/fixtures';

describe('App', () => {
  let api: ReturnType<typeof fakeApi>;

  async function render(): Promise<HTMLElement> {
    TestBed.configureTestingModule({ providers: [{ provide: BrokerApi, useValue: api }] });
    const fixture = TestBed.createComponent(App);
    await fixture.whenStable();
    return fixture.nativeElement;
  }

  beforeEach(() => (api = fakeApi()));

  it('shows the simulated time, the summary and all four panels', async () => {
    const element = await render();
    const tiles = [...element.querySelectorAll('.tile')].map((tile) =>
      [...tile.children].map((part) => part.textContent?.replace(/\s+/g, ' ').trim()),
    );

    expect(element.querySelector('time')?.textContent).toContain('Wed 5 Mar 2025, 06:20:00 UTC');
    expect(tiles).toEqual([
      ['Queued', '2', 'longest wait 12m'],
      ['Running', '3', '42 finished'],
      ['Nodes alive', '1 / 10', 'provider limit'],
      ['GPUs busy', '3 / 4', 'on live nodes'],
      ['Cost', '$150.00', '23% of it idle'],
    ]);
    expect(element.querySelector('.tile.bad dt')?.textContent).toBe('Queued'); // 12 minutes is over the target
    expect([...element.querySelectorAll('h2')].map((heading) => heading.textContent)).toEqual([
      'Jobs',
      'Nodes',
      'Cost by team',
      'Submit a job',
    ]);
  });

  it('warns when the provider is refusing launches', async () => {
    api.stats.mockImplementation(() =>
      of({ ...STATS, launch_backoff: { 'gpu-l': '2025-03-05T06:24:00Z' } }),
    );
    const element = await render();

    expect(element.querySelector('.notice')?.textContent).toContain('no gpu-l capacity');
    expect(element.querySelector('.notice')?.textContent).toContain('06:24:00 UTC');
  });

  it('advances the clock from the header buttons', async () => {
    const element = await render();
    const tenMinutes = [...element.querySelectorAll('button')].find((button) =>
      button.textContent?.includes('+10 min'),
    );

    tenMinutes?.click();

    expect(api.advance).toHaveBeenCalledWith(600);
  });
});
