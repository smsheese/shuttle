<script lang="ts">
  import { tick } from 'svelte';
  import { dayKey, fillsDay, itemColor, itemsOn, layoutDay, timeLabel } from '$lib/calendar/dates';
  import type { CalendarItem } from '$lib/calendar/types';
  import { datePrefs } from '$lib/dateFormatPref.svelte';

  interface Props {
    days: Date[];
    items: CalendarItem[];
    now: number;
    onpick: (item: CalendarItem, anchor: HTMLElement) => void;
    onadd: (date: string, time: string | undefined, anchor: HTMLElement) => void;
    /** The new-entry form is open. */
    adding: boolean;
  }

  let { days, items, now, onpick, onadd, adding }: Props = $props();

  const HOUR = 48;
  const HOURS = Array.from({ length: 24 }, (_, h) => h);

  let scroller = $state<HTMLDivElement | null>(null);
  /** The half hour last clicked: it marks the spot and anchors the new-entry form. */
  let slot = $state<{ key: string; minute: number } | null>(null);
  let slotMark = $state<HTMLDivElement | null>(null);

  $effect(() => {
    if (!adding) slot = null;
  });

  async function addAt(e: MouseEvent, key: string) {
    if (e.target !== e.currentTarget) return;
    const minute = Math.min(1410, Math.floor(((e.offsetY / HOUR) * 60) / 30) * 30);
    slot = { key, minute };
    await tick();
    const time = `${String(Math.floor(minute / 60)).padStart(2, '0')}:${String(minute % 60).padStart(2, '0')}`;
    if (slotMark) onadd(key, time, slotMark);
  }

  $effect(() => {
    // Open on the working day, not on midnight.
    if (scroller) scroller.scrollTop = 7 * HOUR;
  });

  const columns = $derived(
    days.map((day) => ({
      day,
      whole: itemsOn(items, day).filter((i) => fillsDay(i, day)),
      blocks: layoutDay(items, day),
    }))
  );

  const nowTop = $derived.by(() => {
    const d = new Date(now);
    return ((d.getHours() * 60 + d.getMinutes()) / 60) * HOUR;
  });

  const hourLabel = (h: number) => timeLabel(new Date(2000, 0, 1, h).getTime(), datePrefs.hour12);
</script>

<div class="week">
  <div class="scroll" bind:this={scroller}>
    <div class="top">
      <div class="gutter"></div>
      {#each columns as column (dayKey(column.day))}
        <div class="head" class:today={dayKey(column.day) === dayKey(new Date(now))}>
          <span>{column.day.toLocaleDateString(undefined, { weekday: 'short', day: 'numeric' })}</span>
          <button type="button" class="add-day" aria-label="Add on {column.day.toLocaleDateString()}" onclick={(e) => onadd(dayKey(column.day), undefined, e.currentTarget)}>+</button>
          {#each column.whole as item (item.id)}
            <button type="button" class="chip" class:faded={item.done || item.response === 'declined'} style="--item-color:{itemColor(item)}" title={item.title} onclick={(e) => onpick(item, e.currentTarget)}>
              {item.title || '(No title)'}
            </button>
          {/each}
        </div>
      {/each}
    </div>
    <div class="grid" style="height:{24 * HOUR}px">
      <div class="gutter">
        {#each HOURS as h (h)}
          <span class="hour" style="top:{h * HOUR}px">{h ? hourLabel(h) : ''}</span>
        {/each}
      </div>
      {#each columns as column (dayKey(column.day))}
        <!-- The + above each day does the same from the keyboard. -->
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="day" style="background-size:100% {HOUR}px" onclick={(e) => addAt(e, dayKey(column.day))}>
          {#if slot?.key === dayKey(column.day)}
            <div class="slot" bind:this={slotMark} style="top:{(slot.minute / 60) * HOUR}px;height:{HOUR / 2}px"></div>
          {/if}
          {#each column.blocks as block (block.item.id)}
            <button
              type="button"
              class="block"
              class:faded={block.item.done || block.item.response === 'declined'}
              style="--item-color:{itemColor(block.item)};top:{(block.top / 60) * HOUR}px;height:{(block.height / 60) * HOUR - 2}px;left:{(block.column / block.columns) * 100}%;width:calc({100 / block.columns}% - 2px)"
              title={block.item.title}
              onclick={(e) => onpick(block.item, e.currentTarget)}
            >
              <span class="title">{block.item.title || '(No title)'}</span>
              <span class="sub">{timeLabel(new Date(block.item.start!).getTime(), datePrefs.hour12)}</span>
            </button>
          {/each}
          {#if dayKey(column.day) === dayKey(new Date(now))}
            <div class="now" style="top:{nowTop}px"></div>
          {/if}
        </div>
      {/each}
    </div>
  </div>
</div>

<style>
  .week { flex: 1; min-height: 0; min-width: 0; overflow-x: auto; display: flex; flex-direction: column; }
  .scroll { flex: 1; min-height: 0; min-width: 620px; overflow-y: auto; }
  .top, .grid { display: grid; grid-template-columns: 60px repeat(7, minmax(0, 1fr)); }
  .top { position: sticky; top: 0; z-index: 2; background: var(--bg-panel); border-bottom: 1px solid var(--border); }
  .head { display: flex; flex-direction: column; gap: 2px; padding: 6px 2px; font-size: 12px; color: var(--text-secondary); min-width: 0; max-height: 120px; overflow-y: auto; }
  .head > span { text-align: center; }
  .add-day { flex: none; border: none; background: none; color: var(--text-muted); cursor: pointer; font: inherit; line-height: 1; padding: 0; opacity: 0.6; }
  .add-day:hover { color: var(--accent); opacity: 1; }
  .slot { position: absolute; left: 0; right: 0; border-radius: 4px; background: var(--accent-muted); pointer-events: none; }
  .head.today > span { color: var(--accent); font-weight: 700; }
  .grid { position: relative; }
  .gutter { position: relative; }
  .hour { position: absolute; right: 6px; transform: translateY(-50%); font-size: 10px; color: var(--text-muted); white-space: nowrap; }
  .day {
    position: relative;
    border-left: 1px solid var(--border-subtle);
    background-image: linear-gradient(var(--border-subtle) 1px, transparent 1px);
    cursor: pointer;
  }
  .block, .chip {
    border: none;
    border-left: 3px solid var(--item-color);
    border-radius: 4px;
    background: color-mix(in srgb, var(--item-color) 22%, var(--bg-panel));
    color: var(--text);
    font: inherit;
    font-size: 11px;
    text-align: left;
    cursor: pointer;
  }
  .block { position: absolute; display: flex; flex-direction: column; overflow: hidden; padding: 2px 4px; line-height: 1.3; }
  .block .title { overflow: hidden; overflow-wrap: anywhere; font-weight: 600; flex: 0 1 auto; }
  .block .sub { color: var(--text-muted); white-space: nowrap; }
  .chip { flex: none; padding: 2px 4px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .faded { opacity: 0.55; }
  .now { position: absolute; z-index: 1; left: 0; right: 0; height: 2px; background: var(--destructive); pointer-events: none; }
</style>
