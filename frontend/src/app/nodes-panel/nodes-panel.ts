import { CurrencyPipe } from '@angular/common';
import { Component, computed, input } from '@angular/core';

import { FleetNode } from '../api/models';
import { formatDuration, secondsBetween, teamColour } from '../format';

@Component({
  imports: [CurrencyPipe],
  selector: 'app-nodes-panel',
  styleUrl: './nodes-panel.css',
  templateUrl: './nodes-panel.html',
})
export class NodesPanel {
  readonly nodes = input.required<FleetNode[]>();
  readonly maxNodes = input.required<number>();
  readonly now = input.required<string>();

  protected readonly teamColour = teamColour;
  protected readonly anyInterruptible = computed(() =>
    this.nodes().some((node) => node.interruptible),
  );
  protected readonly hourlyRate = computed(() =>
    this.nodes().reduce((sum, node) => sum + node.price_per_hour, 0),
  );

  /** One entry per GPU: true where a job is running. */
  protected slots(node: FleetNode): boolean[] {
    return Array.from({ length: node.gpus }, (_, index) => index < node.used_gpus);
  }

  protected state(node: FleetNode): string {
    if (node.draining) {
      return 'being taken back';
    }
    if (node.status === 'launching') {
      return `booting for ${this.since(node.launched_at)}`;
    }
    if (node.idle_since) {
      return `idle for ${this.since(node.idle_since)}`;
    }
    return `${node.used_gpus} of ${node.gpus} busy`;
  }

  private since(start: string): string {
    return formatDuration(secondsBetween(start, null, this.now()));
  }
}
