import { test } from 'node:test';
import assert from 'node:assert/strict';
import { build } from 'esbuild';

const result = await build({ entryPoints: ['src/lib/calendar/dates.ts'], bundle: true, platform: 'node', format: 'esm', write: false });
const { viewDays, stepAnchor, weekdayOf, mapsUrl, rangeOf, dayKey, onDay, fillsDay, itemsOn, layoutDay, itemColor } = await import(
  `data:text/javascript;base64,${Buffer.from(result.outputFiles[0].text).toString('base64')}`
);

const local = (d, h = 0, m = 0) => new Date(2026, 11, d, h, m).toISOString();
const timed = (id, start, end) => ({ id, source: 'event', title: id, all_day: false, start, end });
const allDay = (id, start_date, end_date) => ({ id, source: 'event', title: id, all_day: true, start_date, end_date });
const day = (d) => new Date(2026, 11, d);

test('a week runs Monday to Sunday and its range ends on the next Monday', () => {
  const days = viewDays('week', new Date(2026, 11, 13, 15)); // a Sunday
  assert.equal(dayKey(days[0]), '2026-12-07');
  assert.equal(days.length, 7);
  const range = rangeOf(days);
  assert.equal(range.start_date, '2026-12-07');
  assert.equal(range.end_date, '2026-12-14');
});

test('days stay whole calendar days across a daylight-saving change', () => {
  const days = viewDays('agenda', new Date(2026, 9, 20));
  assert.equal(new Set(days.map(dayKey)).size, days.length);
  assert.ok(days.every((d) => d.getHours() === 0));
});

test('all-day events use local dates with an exclusive end', () => {
  const trip = allDay('trip', '2026-12-08', '2026-12-10');
  assert.deepEqual([7, 8, 9, 10].map((d) => onDay(trip, day(d))), [false, true, true, false]);
});

test('an event ending at midnight does not spill into the next day, a reminder at midnight belongs to it', () => {
  assert.equal(onDay(timed('late', local(8, 22), local(9)), day(9)), false);
  assert.equal(onDay(timed('ping', local(9), local(9)), day(9)), true);
  assert.equal(onDay(timed('ping', local(9), local(9)), day(8)), false);
});

test('a long event fills the days it covers completely', () => {
  const conf = timed('conf', local(8, 14), local(10, 11));
  assert.deepEqual([8, 9, 10].map((d) => fillsDay(conf, day(d))), [false, true, false]);
  assert.deepEqual(itemsOn([timed('a', local(9, 8), local(9, 9)), conf], day(9)).map((i) => i.id), ['conf', 'a']);
});

test('overlapping blocks share the width and later ones start over', () => {
  const blocks = layoutDay(
    [
      timed('a', local(8, 9), local(8, 11)),
      timed('b', local(8, 9, 30), local(8, 10)),
      timed('c', local(8, 10), local(8, 10, 30)),
      timed('d', local(8, 13), local(8, 14)),
    ],
    day(8)
  );
  const by = Object.fromEntries(blocks.map((b) => [b.item.id, [b.column, b.columns]]));
  assert.deepEqual(by, { a: [0, 2], b: [1, 2], c: [1, 2], d: [0, 1] });
});

test('a moment gets a clickable block, even just before midnight', () => {
  const [block] = layoutDay([timed('ping', local(8, 23, 55), local(8, 23, 55))], day(8));
  assert.equal(block.height, 30);
  assert.equal(block.top + block.height, 1440);
});

test('only a plain hex colour from a provider reaches the page', () => {
  assert.equal(itemColor({ source: 'event', color: '#aabbcc' }), '#aabbcc');
  assert.equal(itemColor({ source: 'event', color: 'red;background:url(x)' }), 'var(--accent)');
  assert.equal(itemColor({ source: 'reminder', color: null }), 'var(--warning)');
});

test('a month is the whole weeks around it, and paging moves by month', () => {
  const days = viewDays('month', new Date(2027, 1, 14)); // February 2027 starts on a Monday
  assert.equal(days.length, 28);
  assert.equal(viewDays('month', new Date(2026, 11, 9)).length, 35);
  assert.equal(dayKey(viewDays('month', new Date(2026, 11, 9))[0]), '2026-11-30');
  assert.equal(dayKey(stepAnchor('month', new Date(2027, 0, 31), 1)), '2027-02-01');
  assert.equal(weekdayOf('2026-12-07'), 0);
});

test('a map link is opened as typed, an address is looked up', () => {
  assert.equal(mapsUrl(' https://maps.app.goo.gl/abc '), 'https://maps.app.goo.gl/abc');
  assert.equal(mapsUrl('1 Main St & Co'), 'https://www.google.com/maps/search/?api=1&query=1%20Main%20St%20%26%20Co');
  assert.ok(mapsUrl('javascript:alert(1)').startsWith('https://www.google.com/maps/'));
});
