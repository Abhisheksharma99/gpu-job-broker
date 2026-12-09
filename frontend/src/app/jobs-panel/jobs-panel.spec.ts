import { ComponentFixture, TestBed } from '@angular/core/testing';

import { JobPage } from '../api/models';
import { JobTab } from '../dashboard-store';
import { NOW, job, page } from '../../testing/fixtures';
import { JobsPanel } from './jobs-panel';

async function render(
  jobs: JobPage,
  tab: JobTab = 'queued',
  pageIndex = 0,
): Promise<ComponentFixture<JobsPanel>> {
  const fixture = TestBed.createComponent(JobsPanel);
  fixture.componentRef.setInput('jobs', jobs);
  fixture.componentRef.setInput('counts', { queued: jobs.total, running: 0, finished: 0 });
  fixture.componentRef.setInput('tab', tab);
  fixture.componentRef.setInput('page', pageIndex);
  fixture.componentRef.setInput('now', NOW);
  await fixture.whenStable();
  return fixture;
}

function cells(fixture: ComponentFixture<JobsPanel>, row = 0): string[] {
  const tr = fixture.nativeElement.querySelectorAll('tbody tr')[row] as HTMLElement;
  return [...tr.querySelectorAll('td')].map((cell) => cell.textContent?.trim() ?? '');
}

describe('JobsPanel', () => {
  it('shows how long a queued job has been waiting and flags waits over ten minutes', async () => {
    const fixture = await render(page([job({ id: 7, submitted_at: '2025-03-05T06:08:00Z' })]));

    expect(cells(fixture)).toEqual([
      '7',
      'vision',
      '1',
      'normal',
      'Wed 06:08:00',
      '12m',
      '30m',
      'Cancel job 7',
    ]);
    expect(fixture.nativeElement.querySelector('td.late')).not.toBeNull();
  });

  it('marks a job that lost its node and had to start again', async () => {
    const fixture = await render(page([job({ id: 1 }), job({ id: 2, interruptions: 1 })]));
    const tags = [...fixture.nativeElement.querySelectorAll('tbody tr')].map(
      (row) => (row as HTMLElement).querySelector('.tag')?.textContent ?? null,
    );

    expect(tags).toEqual([null, 're-run']);
  });

  it('shows wait, run time and result for a finished job', async () => {
    const finished = job({
      status: 'failed',
      node_id: 'node-0003',
      started_at: '2025-03-05T06:14:00Z',
      finished_at: '2025-03-05T06:17:00Z',
    });
    const fixture = await render(page([finished]), 'finished');

    expect(cells(fixture)).toEqual([
      '1',
      'vision',
      '1',
      'normal',
      'failed',
      'Wed 06:08:00',
      '6m',
      '3m',
      'node-0003',
      '30m',
    ]);
  });

  it('asks the parent to cancel, change tab and change page', async () => {
    const fixture = await render(page([job({ id: 7 })], 40), 'queued', 1);
    const emitted: unknown[] = [];
    fixture.componentInstance.cancel.subscribe((id) => emitted.push(['cancel', id]));
    fixture.componentInstance.tabChange.subscribe((tab) => emitted.push(['tab', tab]));
    fixture.componentInstance.pageChange.subscribe((index) => emitted.push(['page', index]));
    const buttons = [...fixture.nativeElement.querySelectorAll('button')] as HTMLButtonElement[];
    const press = (label: string) =>
      buttons.find((button) => button.textContent?.includes(label))?.click();

    press('Cancel');
    press('running');
    press('Previous');
    press('Next');

    expect(emitted).toEqual([
      ['cancel', 7],
      ['tab', 'running'],
      ['page', 0],
      ['page', 2],
    ]);
  });

  it('disables paging at the ends and says which rows are shown', async () => {
    const fixture = await render(page([job()], 16), 'queued', 1);
    const [previous, next] = [
      ...fixture.nativeElement.querySelectorAll('.pager button'),
    ] as HTMLButtonElement[];

    expect(fixture.nativeElement.querySelector('.pager span').textContent).toBe('16–16 of 16');
    expect(previous.disabled).toBe(false);
    expect(next.disabled).toBe(true);
  });

  it('says so when the list is empty', async () => {
    const fixture = await render(page([]), 'running');
    expect(fixture.nativeElement.textContent).toContain('No running jobs.');
  });
});
