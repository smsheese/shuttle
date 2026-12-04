/** Date maths for the calendar views. Everything is in the system time zone. */
import type { CalendarItem, CalendarRange } from './types';

export const AGENDA_DAYS = 30;
/** Shortest block drawn in the week grid, so a reminder stays clickable. */
export const MIN_BLOCK_MINUTES = 30;

export type CalendarMode = 'agenda' | 'week' | 'month';

const pad = (n: number) => String(n).padStart(2, '0');

export function dayKey(d: Date): string {
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export function startOfDay(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

/** Calendar days, not multiples of 24 hours: correct across daylight-saving changes. */
export function addDays(d: Date, n: number): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate() + n);
}

/** Monday. */
export function startOfWeek(d: Date): Date {
  return addDays(d, -((d.getDay() + 6) % 7));
}

/** The days a view shows. A month is the whole weeks that cover it. */
export function viewDays(mode: CalendarMode, anchor: Date): Date[] {
  let first = startOfDay(anchor);
  let count = AGENDA_DAYS;
  if (mode === 'week') {
    first = startOfWeek(anchor);
    count = 7;
  } else if (mode === 'month') {
    const one = new Date(anchor.getFullYear(), anchor.getMonth(), 1);
    first = startOfWeek(one);
    const length = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0).getDate();
    count = Math.ceil((((one.getDay() + 6) % 7) + length) / 7) * 7;
  }
  return Array.from({ length: count }, (_, i) => addDays(first, i));
}

/** The anchor one page earlier (-1) or later (1). */
export function stepAnchor(mode: CalendarMode, anchor: Date, direction: number): Date {
  if (mode === 'month') return new Date(anchor.getFullYear(), anchor.getMonth() + direction, 1);
  return addDays(anchor, direction * (mode === 'week' ? 7 : AGENDA_DAYS));
}

/** 0 = Monday, for a `YYYY-MM-DD` date. */
export function weekdayOf(key: string): number {
  return (localDate(key).getDay() + 6) % 7;
}

/** A map link as typed, anything else looked up on Google Maps. */
export function mapsUrl(place: string): string {
  const text = place.trim();
  if (/^https?:\/\/\S+$/i.test(text)) return text;
  return `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(text)}`;
}

export function rangeOf(days: Date[]): CalendarRange {
  const first = days[0];
  const after = addDays(days[days.length - 1], 1);
  return {
    start: first.toISOString(),
    end: after.toISOString(),
    start_date: dayKey(first),
    end_date: dayKey(after),
  };
}

function localDate(key: string): Date {
  const [y, m, d] = key.split('-').map(Number);
  return new Date(y, m - 1, d);
}

/** `[start, end)` in milliseconds. All-day dates are read as local midnights. */
export function itemBounds(item: CalendarItem): [number, number] {
  if (item.all_day && item.start_date && item.end_date) {
    return [localDate(item.start_date).getTime(), localDate(item.end_date).getTime()];
  }
  const start = new Date(item.start ?? 0).getTime();
  return [start, Math.max(start, new Date(item.end ?? item.start ?? 0).getTime())];
}

export function onDay(item: CalendarItem, day: Date): boolean {
  const [start, end] = itemBounds(item);
  const from = day.getTime();
  const to = addDays(day, 1).getTime();
  // A moment (reminder) belongs to the day it falls in.
  if (start === end) return start >= from && start < to;
  return start < to && end > from;
}

/** Belongs in the strip above the week grid: all-day, or covering this whole day. */
export function fillsDay(item: CalendarItem, day: Date): boolean {
  if (item.all_day) return true;
  const [start, end] = itemBounds(item);
  return start <= day.getTime() && end >= addDays(day, 1).getTime();
}

export function itemsOn(items: CalendarItem[], day: Date): CalendarItem[] {
  return items
    .filter((i) => onDay(i, day))
    .sort(
      (a, b) =>
        Number(fillsDay(b, day)) - Number(fillsDay(a, day)) ||
        itemBounds(a)[0] - itemBounds(b)[0] ||
        itemBounds(a)[1] - itemBounds(b)[1] ||
        a.title.localeCompare(b.title)
    );
}

export interface Block {
  item: CalendarItem;
  /** Minutes after local midnight. */
  top: number;
  height: number;
  column: number;
  columns: number;
}

function minuteOfDay(ms: number): number {
  const d = new Date(ms);
  return d.getHours() * 60 + d.getMinutes();
}

/** Timed items of one day, side by side where they overlap. */
export function layoutDay(items: CalendarItem[], day: Date): Block[] {
  const from = day.getTime();
  const to = addDays(day, 1).getTime();
  const blocks: Block[] = itemsOn(items, day)
    .filter((i) => !fillsDay(i, day))
    .map((item) => {
      const [start, end] = itemBounds(item);
      const top = Math.min(start <= from ? 0 : minuteOfDay(start), 1440 - MIN_BLOCK_MINUTES);
      const bottom = end >= to ? 1440 : minuteOfDay(end);
      return { item, top, height: Math.max(MIN_BLOCK_MINUTES, bottom - top), column: 0, columns: 1 };
    })
    .sort((a, b) => a.top - b.top || b.height - a.height);

  let cluster: Block[] = [];
  let ends: number[] = [];
  const close = () => {
    for (const b of cluster) b.columns = ends.length;
    cluster = [];
    ends = [];
  };
  for (const block of blocks) {
    if (ends.length && block.top >= Math.max(...ends)) close();
    let column = ends.findIndex((end) => end <= block.top);
    if (column < 0) column = ends.length;
    ends[column] = block.top + block.height;
    block.column = column;
    cluster.push(block);
  }
  close();
  return blocks;
}

export function timeLabel(ms: number, hour12: boolean): string {
  return new Date(ms).toLocaleTimeString(undefined, {
    hour: hour12 ? 'numeric' : '2-digit',
    minute: '2-digit',
    hour12,
  });
}

export function dayLabel(d: Date, today = new Date()): string {
  const label = d.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' });
  if (dayKey(d) === dayKey(today)) return `Today · ${label}`;
  if (dayKey(d) === dayKey(addDays(today, 1))) return `Tomorrow · ${label}`;
  return label;
}

/** The time shown beside an item on one day of the agenda. */
export function agendaTime(item: CalendarItem, day: Date, hour12: boolean): string {
  if (fillsDay(item, day)) return 'All day';
  const [start, end] = itemBounds(item);
  const startsToday = start >= day.getTime();
  const endsToday = end <= addDays(day, 1).getTime();
  if (start === end) return timeLabel(start, hour12);
  if (!startsToday) return `until ${timeLabel(end, hour12)}`;
  if (!endsToday) return `from ${timeLabel(start, hour12)}`;
  return `${timeLabel(start, hour12)} – ${timeLabel(end, hour12)}`;
}

/** The full "when" line of the detail popover. */
export function whenLabel(item: CalendarItem, hour12: boolean): string {
  const [start, end] = itemBounds(item);
  const date = (ms: number) =>
    new Date(ms).toLocaleDateString(undefined, {
      weekday: 'short',
      day: 'numeric',
      month: 'short',
      year: 'numeric',
    });
  if (item.all_day) {
    const last = addDays(new Date(end), -1).getTime();
    return last > start ? `${date(start)} – ${date(last)}` : `${date(start)} · All day`;
  }
  if (start === end) return `${date(start)} · ${timeLabel(start, hour12)}`;
  const sameDay = dayKey(new Date(start)) === dayKey(new Date(end));
  return sameDay
    ? `${date(start)} · ${timeLabel(start, hour12)} – ${timeLabel(end, hour12)}`
    : `${date(start)} ${timeLabel(start, hour12)} – ${date(end)} ${timeLabel(end, hour12)}`;
}

const LOCAL_COLORS: Record<string, string> = {
  event: '#38bdf8',
  task: 'var(--success)',
  reminder: 'var(--warning)',
  scheduled: 'var(--accent)',
  todo: 'var(--success)',
};

export function itemColor(item: CalendarItem): string {
  if (item.failed) return 'var(--destructive)';
  if (item.source === 'entry') return LOCAL_COLORS[item.kind ?? 'event'];
  if (item.source !== 'event') return LOCAL_COLORS[item.source];
  // Only a plain hex colour may reach a style attribute.
  return item.color && /^#[0-9a-f]{6}$/i.test(item.color) ? item.color : 'var(--accent)';
}
