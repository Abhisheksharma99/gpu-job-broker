import { formatDuration, secondsBetween, teamColour } from './format';

describe('formatDuration', () => {
  it('uses the largest unit that fits', () => {
    expect(formatDuration(0)).toBe('0s');
    expect(formatDuration(59)).toBe('59s');
    expect(formatDuration(60)).toBe('1m');
    expect(formatDuration(59 * 60 + 59)).toBe('59m');
    expect(formatDuration(3600)).toBe('1h 00m');
    expect(formatDuration(48 * 3600 + 5 * 60)).toBe('48h 05m');
  });
});

describe('secondsBetween', () => {
  it('measures to the end time, or to the fallback while there is none', () => {
    const start = '2025-03-03T06:00:00Z';
    expect(secondsBetween(start, '2025-03-03T06:10:00Z', '2025-03-03T09:00:00Z')).toBe(600);
    expect(secondsBetween(start, null, '2025-03-03T06:00:30Z')).toBe(30);
  });
});

describe('teamColour', () => {
  it('always gives a team the same colour', () => {
    expect(teamColour('vision')).toBe(teamColour('vision'));
    expect(teamColour('vision')).toMatch(/^#[0-9a-f]{6}$/);
  });
});
