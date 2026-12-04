<script lang="ts">
  import { dayKey, dayLabel, fillsDay, itemBounds, itemColor, itemsOn, timeLabel } from '$lib/calendar/dates';
  import type { CalendarItem } from '$lib/calendar/types';
  import { datePrefs } from '$lib/dateFormatPref.svelte';
  import Popover from './Popover.svelte';

  interface Props {
    days: Date[];
    /** A day in the month shown; the others are dimmed. */
    month: Date;
    items: CalendarItem[];
    now: number;
    onpick: (item: CalendarItem, anchor: HTMLElement) => void;
    onadd: (date: string, time: string | undefined, anchor: HTMLElement) => void;
    onweek: (day: Date) => void;
  }

  let { days, month, items, now, onpick, onadd, onweek }: Props = $props();

  const CHIPS = 3;

  let more = $state<{ day: Date; anchor: HTMLElement } | null>(null);

  const cells = $derived(days.map((day) => ({ day, key: dayKey(day), items: itemsOn(items, day) })));

  const time = (item: CalendarItem, day: Date) =>
    fillsDay(item, day) ? '' : timeLabel(itemBounds(item)[0], datePrefs.hour12);
</script>

{#snippet chip(item: CalendarItem, day: Date, anchor: HTMLElement | null)}
  <button
    type="button"
    class="chip"
    class:solid={fillsDay(item, day)}
    class:faded={item.done || item.response === 'declined'}
    style="--item-color:{itemColor(item)}"
    title={item.title}
    onclick={(e) => {
      const from = anchor ?? e.currentTarget;
      more = null;
      onpick(item, from);
    }}
  >
    <span class="dot"></span>
    {#if time(item, day)}<span class="time">{time(item, day)}</span>{/if}
    <span class="name">{item.title || '(No title)'}</span>
  </button>
{/snippet}

<div class="month">
  <div class="names">
    {#each days.slice(0, 7) as day (day.getDay())}
      <span>{day.toLocaleDateString(undefined, { weekday: 'short' })}</span>
    {/each}
  </div>
  <div class="grid" style="grid-template-rows: repeat({days.length / 7}, minmax(92px, 1fr))">
    {#each cells as cell (cell.key)}
      <!-- The toolbar's Add button does the same from the keyboard. -->
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <div
        class="cell"
        class:outside={cell.day.getMonth() !== month.getMonth()}
        onclick={(e) => {
          if (e.target === e.currentTarget) onadd(cell.key, undefined, e.currentTarget);
        }}
      >
        <button type="button" class="number" class:today={cell.key === dayKey(new Date(now))} title="Show this week" onclick={() => onweek(cell.day)}>
          {cell.day.getDate()}
        </button>
        {#each cell.items.slice(0, cell.items.length > CHIPS ? CHIPS - 1 : CHIPS) as item (item.id)}
          {@render chip(item, cell.day, null)}
        {/each}
        {#if cell.items.length > CHIPS}
          <button type="button" class="more" onclick={(e) => (more = { day: cell.day, anchor: e.currentTarget })}>
            +{cell.items.length - CHIPS + 1} more
          </button>
        {/if}
      </div>
    {/each}
  </div>
</div>

{#if more}
  {@const open = more}
  <Popover anchor={open.anchor} label={dayLabel(open.day)} width={280} onclose={() => (more = null)}>
    <strong>{dayLabel(open.day)}</strong>
    <div class="list">
      {#each itemsOn(items, open.day) as item (item.id)}
        {@render chip(item, open.day, open.anchor)}
      {/each}
    </div>
  </Popover>
{/if}

<style>
  .month { flex: 1; min-height: 0; min-width: 0; display: flex; flex-direction: column; overflow-x: auto; }
  .names, .grid { display: grid; grid-template-columns: repeat(7, minmax(0, 1fr)); min-width: 560px; }
  .names { border-bottom: 1px solid var(--border); font-size: 12px; color: var(--text-secondary); }
  .names span { padding: 6px; text-align: center; }
  .grid { flex: 1; min-height: 0; overflow-y: auto; }
  .cell { display: flex; flex-direction: column; gap: 2px; min-width: 0; overflow: hidden; padding: 3px; border-right: 1px solid var(--border-subtle); border-bottom: 1px solid var(--border-subtle); cursor: pointer; }
  .outside { background: var(--bg-sidebar); }
  .outside .number { color: var(--text-muted); }
  .number { align-self: flex-start; min-width: 22px; height: 22px; border: none; border-radius: var(--radius-full); background: none; color: var(--text); font: inherit; font-size: 12px; cursor: pointer; flex: none; }
  .number.today { background: var(--accent); color: var(--text-on-accent); font-weight: 700; }
  .chip { display: flex; align-items: center; gap: 4px; flex: none; width: 100%; min-width: 0; padding: 1px 4px; border: none; border-radius: 4px; background: none; color: var(--text); font: inherit; font-size: 11px; text-align: left; cursor: pointer; }
  .chip:hover { background: var(--bg-hover); }
  .chip.solid { background: color-mix(in srgb, var(--item-color) 24%, var(--bg-panel)); }
  .dot { flex: none; width: 6px; height: 6px; border-radius: 50%; background: var(--item-color); }
  .time { flex: none; color: var(--text-muted); }
  .name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .faded { opacity: 0.55; }
  .more { align-self: flex-start; border: none; background: none; color: var(--accent); font: inherit; font-size: 11px; cursor: pointer; padding: 0 4px; flex: none; }
  .list { display: flex; flex-direction: column; gap: 3px; }
</style>
