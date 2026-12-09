import { TestBed } from '@angular/core/testing';

import { COSTS } from '../../testing/fixtures';
import { CostsPanel } from './costs-panel';

describe('CostsPanel', () => {
  async function render() {
    const fixture = TestBed.createComponent(CostsPanel);
    fixture.componentRef.setInput('report', COSTS);
    fixture.componentRef.setInput('window', 'all');
    await fixture.whenStable();
    return fixture;
  }

  it('lists each team with its idle share, then the total', async () => {
    const element: HTMLElement = (await render()).nativeElement;
    const rows = [...element.querySelectorAll('tbody tr, tfoot tr')].map((row) =>
      [...row.querySelectorAll('th, td')].slice(0, 6).map((cell) => cell.textContent?.trim()),
    );

    expect(rows).toEqual([
      ['speech', '80.0', '$85.00', '$15.00', '$100.00', '15%'],
      ['vision', '20.0', '$30.00', '$20.00', '$50.00', '40%'],
      ['All teams', '100.0', '$115.00', '$35.00', '$150.00', '23%'],
    ]);
  });

  it('scales the bars to the most expensive team', async () => {
    const element: HTMLElement = (await render()).nativeElement;
    const widths = [...element.querySelectorAll<HTMLElement>('.bar span')].map(
      (bar) => bar.style.width,
    );

    expect(widths).toEqual(['85%', '15%', '30%', '20%']);
  });

  it('reports a change of time window', async () => {
    const fixture = await render();
    const chosen: string[] = [];
    fixture.componentInstance.windowChange.subscribe((value) => chosen.push(value));
    const select: HTMLSelectElement = fixture.nativeElement.querySelector('select');

    select.value = 'day';
    select.dispatchEvent(new Event('change'));

    expect(chosen).toEqual(['day']);
  });
});
