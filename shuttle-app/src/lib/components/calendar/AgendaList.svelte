<script lang="ts">
  import { agendaTime, dayKey, dayLabel, itemColor, itemsOn } from '$lib/calendar/dates';
  import type { CalendarItem } from '$lib/calendar/types';
  import { datePrefs } from '$lib/dateFormatPref.svelte';

  interface Props {
    days: Date[];
    items: CalendarItem[];
    onpick: (item: CalendarItem, anchor: HTMLElement) => void;
  }

  let { days, items, onpick }: Props = $props();

  const filled = $derived(
    days.map((day) => ({ day, items: itemsOn(items, day) })).filter((d) => d.items.length > 0)
  );
</script>

<div class="agenda">
  {#each filled as { day, items: rows } (dayKey(day))}
    <section>
      <h3>{dayLabel(day)}</h3>
      {#each rows as item (item.id)}
        <button
          type="button"
          class="row"
          class:faded={item.done || item.response === 'declined'}
          style="--item-color:{itemColor(item)}"
          onclick={(e) => onpick(item, e.currentTarget)}
        >
          <span class="time">{agendaTime(item, day, datePrefs.hour12)}</span>
          <span class="bar"></span>
          <span class="text">
            <span class="title" class:declined={item.response === 'declined'}>{item.title || '(No title)'}</span>
            <span class="sub">{item.source === 'event' ? [item.location, item.calendar_name].filter(Boolean).join(' · ') : (item.chat_title ?? '')}</span>
          </span>
        </button>
      {/each}
    </section>
  {:else}
    <p class="empty">Nothing in these {days.length} days.</p>
  {/each}
</div>

<style>
  .agenda { flex: 1; min-height: 0; overflow-y: auto; padding: 8px 16px 24px; }
  section { content-visibility: auto; contain-intrinsic-size: auto 160px; }
  h3 { margin: 16px 0 6px; font-size: 13px; font-weight: 600; color: var(--text-secondary); }
  .row {
    display: flex;
    align-items: stretch;
    gap: 10px;
    width: 100%;
    max-width: 760px;
    padding: 7px 8px;
    border: none;
    border-radius: var(--radius-sm);
    background: none;
    color: var(--text);
    font: inherit;
    font-size: 13px;
    text-align: left;
    cursor: pointer;
  }
  .row:hover { background: var(--bg-hover); }
  .faded { opacity: 0.55; }
  .declined { text-decoration: line-through; }
  .time { flex: none; width: 132px; color: var(--text-muted); font-variant-numeric: tabular-nums; }
  .bar { flex: none; width: 3px; border-radius: 2px; background: var(--item-color); }
  .text { display: flex; flex-direction: column; min-width: 0; }
  .title, .sub { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .sub { font-size: 12px; color: var(--text-muted); }
  .sub:empty { display: none; }
  .empty { color: var(--text-muted); font-size: 13px; }
  @media (max-width: 639px) {
    .time { width: 86px; font-size: 11px; }
  }
</style>
