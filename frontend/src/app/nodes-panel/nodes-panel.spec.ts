import { TestBed } from '@angular/core/testing';

import { FleetNode } from '../api/models';
import { NOW, node } from '../../testing/fixtures';
import { NodesPanel } from './nodes-panel';

async function render(nodes: FleetNode[]): Promise<HTMLElement> {
  const fixture = TestBed.createComponent(NodesPanel);
  fixture.componentRef.setInput('nodes', nodes);
  fixture.componentRef.setInput('maxNodes', 10);
  fixture.componentRef.setInput('now', NOW);
  await fixture.whenStable();
  return fixture.nativeElement;
}

describe('NodesPanel', () => {
  it('draws one square per GPU and fills the busy ones', async () => {
    const element = await render([node({ gpus: 4, used_gpus: 3 })]);

    expect(element.querySelectorAll('.gpu').length).toBe(4);
    expect(element.querySelectorAll('.gpu.busy').length).toBe(3);
    expect(element.querySelector('.gpus')?.getAttribute('aria-label')).toBe('3 of 4 GPUs busy');
  });

  it('says what each node is doing', async () => {
    const element = await render([
      node({ id: 'a', used_gpus: 3 }),
      node({
        id: 'b',
        status: 'launching',
        ready_at: null,
        used_gpus: 0,
        launched_at: '2025-03-05T06:17:00Z',
      }),
      node({ id: 'c', used_gpus: 0, idle_since: '2025-03-05T06:18:30Z' }),
    ]);
    const states = [...element.querySelectorAll('.state')].map((state) =>
      state.textContent?.trim(),
    );

    expect(states).toEqual(['3 of 4 busy', 'booting for 3m', 'idle for 1m']);
  });

  it('marks interruptible nodes and says when one is being taken back', async () => {
    const element = await render([
      node({ id: 'a' }),
      node({ id: 'b', interruptible: true, price_per_hour: 1.575 }),
      node({ id: 'c', interruptible: true, draining: true }),
    ]);
    const rows = [...element.querySelectorAll('li')];

    expect(rows.map((row) => row.querySelector('.tag') !== null)).toEqual([false, true, true]);
    expect(rows[2].querySelector('.state')?.textContent?.trim()).toBe('being taken back');
  });

  it('shows how much of the node limit is used and what the fleet costs per hour', async () => {
    const element = await render([
      node(),
      node({ id: 'node-0002', type: 'gpu-l', price_per_hour: 8.5 }),
    ]);

    expect(element.querySelector('.summary')?.textContent).toContain('2 of 10 alive');
    expect(element.querySelector('.summary')?.textContent).toContain('$13.00/h');
  });

  it('says so when nothing is being billed', async () => {
    const element = await render([]);
    expect(element.textContent).toContain('No nodes are alive');
  });
});
