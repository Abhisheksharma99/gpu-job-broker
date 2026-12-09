import { Pipe, PipeTransform } from '@angular/core';

/** Seconds as "45s", "12m" or "3h 05m". */
export function formatDuration(seconds: number): string {
  if (seconds < 60) {
    return `${Math.max(0, Math.floor(seconds))}s`;
  }
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) {
    return `${minutes}m`;
  }
  return `${Math.floor(minutes / 60)}h ${String(minutes % 60).padStart(2, '0')}m`;
}

/** Seconds between two ISO times. A missing end means "until `fallback`". */
export function secondsBetween(start: string, end: string | null, fallback: string): number {
  return (Date.parse(end ?? fallback) - Date.parse(start)) / 1000;
}

@Pipe({ name: 'duration' })
export class DurationPipe implements PipeTransform {
  transform(seconds: number): string {
    return formatDuration(seconds);
  }
}

const TEAM_COLOURS = ['#2f6fbf', '#b5541a', '#2a8a5c', '#8a4fb5', '#b03a5b', '#5a6b1e', '#1c7f8c'];

/** A stable colour per team name, so a team looks the same in every panel. */
export function teamColour(team: string): string {
  let hash = 0;
  for (const char of team) {
    hash = (hash * 31 + char.charCodeAt(0)) % 65521;
  }
  return TEAM_COLOURS[hash % TEAM_COLOURS.length];
}
