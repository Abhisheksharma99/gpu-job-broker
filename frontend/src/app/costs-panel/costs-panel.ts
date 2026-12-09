import { CurrencyPipe, DecimalPipe, PercentPipe } from '@angular/common';
import { Component, computed, input, output } from '@angular/core';

import { CostReport, TeamCost } from '../api/models';
import { CostWindow } from '../dashboard-store';
import { teamColour } from '../format';

@Component({
  imports: [CurrencyPipe, DecimalPipe, PercentPipe],
  selector: 'app-costs-panel',
  styleUrl: './costs-panel.css',
  templateUrl: './costs-panel.html',
})
export class CostsPanel {
  readonly report = input.required<CostReport>();
  readonly window = input.required<CostWindow>();
  readonly windowChange = output<CostWindow>();

  protected readonly teamColour = teamColour;
  protected readonly windows: { value: CostWindow; label: string }[] = [
    { value: 'all', label: 'All time' },
    { value: 'day', label: 'Last 24 hours' },
    { value: 'hour', label: 'Last hour' },
  ];

  /** Bars are drawn relative to the most expensive team. */
  private readonly largest = computed(() =>
    Math.max(0, ...this.report().teams.map((team) => team.total_cost)),
  );

  protected idleShare(cost: TeamCost): number {
    return cost.total_cost > 0 ? cost.idle_cost / cost.total_cost : 0;
  }

  protected width(amount: number): string {
    return this.largest() > 0 ? `${(amount / this.largest()) * 100}%` : '0%';
  }

  protected choose(event: Event): void {
    this.windowChange.emit((event.target as HTMLSelectElement).value as CostWindow);
  }
}
