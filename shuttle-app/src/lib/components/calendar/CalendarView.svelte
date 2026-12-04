<script lang="ts">
  import { onMount } from 'svelte';
  import { onShuttleEvent, startConversation } from '$lib/api';
  import { calendarAccounts, calendarItems, setCalendarViewOpen, syncCalendarsNow } from '$lib/calendar/api';
  import { dayKey, rangeOf, startOfDay, stepAnchor, viewDays, type CalendarMode } from '$lib/calendar/dates';
  import type { CalendarAccount, CalendarItem, CalendarLayers, TaggedPerson } from '$lib/calendar/types';
  import AgendaList from './AgendaList.svelte';
  import EntryEditor from './EntryEditor.svelte';
  import ItemPopover from './ItemPopover.svelte';
  import MonthGrid from './MonthGrid.svelte';
  import SourcesPane from './SourcesPane.svelte';
  import WeekGrid from './WeekGrid.svelte';

  interface Props {
    onopenchat: (conversationId: string, messageId: string | null) => void;
  }

  let { onopenchat }: Props = $props();

  const PREFS_KEY = 'shuttle.calendar';

  function loadLayers(): CalendarLayers {
    const all = { entries: true, reminders: true, scheduled: true, todos: true };
    try {
      return { ...all, ...JSON.parse(localStorage.getItem(PREFS_KEY) ?? '{}').layers };
    } catch {
      return all;
    }
  }

  // The calendar always opens on the week.
  let mode = $state<CalendarMode>('week');
  let layers = $state<CalendarLayers>(loadLayers());
  let anchorDay = $state(startOfDay(new Date()));
  let accounts = $state<CalendarAccount[]>([]);
  let items = $state<CalendarItem[]>([]);
  let picked = $state<{ item: CalendarItem; anchor: HTMLElement } | null>(null);
  let sourcesShown = $state(false);
  let editor = $state<{ anchor: HTMLElement; date: string; time?: string; entryId?: string } | null>(null);
  let error = $state<string | null>(null);
  let now = $state(Date.now());
  let request = 0;

  const days = $derived(viewDays(mode, anchorDay));
  const title = $derived.by(() => {
    if (mode === 'month') return anchorDay.toLocaleDateString(undefined, { month: 'long', year: 'numeric' });
    const first = days[0];
    const last = days[days.length - 1];
    const short = (d: Date) => d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
    return `${short(first)} – ${short(last)} ${last.getFullYear()}`;
  });

  async function load() {
    const mine = ++request;
    try {
      const [nextAccounts, nextItems] = await Promise.all([
        calendarAccounts(),
        calendarItems(rangeOf(days), layers),
      ]);
      if (mine !== request) return;
      accounts = nextAccounts;
      items = nextItems;
      error = null;
    } catch (e) {
      if (mine === request) error = String(e);
    }
  }

  $effect(() => {
    void days;
    void layers;
    picked = null;
    void load();
  });

  $effect(() => {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify({ layers }));
    } catch {
      // A convenience only.
    }
  });

  onMount(() => {
    void setCalendarViewOpen(true);
    let timer: ReturnType<typeof setTimeout> | undefined;
    const unlisten = onShuttleEvent((event) => {
      if (!['calendar.changed', 'reminder.fired', 'scheduled_message.sent', 'scheduled_message.failed'].includes(event.kind)) return;
      // A first sync reports once per account; read them together.
      clearTimeout(timer);
      timer = setTimeout(() => void load(), 250);
    });
    const clock = setInterval(() => (now = Date.now()), 60_000);
    return () => {
      void setCalendarViewOpen(false);
      clearTimeout(timer);
      clearInterval(clock);
      void unlisten.then((stop) => stop());
    };
  });

  function step(direction: number) {
    anchorDay = stepAnchor(mode, anchorDay, direction);
  }

  function add(date: string, time: string | undefined, anchor: HTMLElement) {
    // One form at a time: a stray click must not replace what is being typed.
    if (editor) return;
    picked = null;
    editor = { anchor, date, time };
  }

  /** Today when it is on screen, else the first day shown. */
  function defaultDate(): string {
    const today = dayKey(new Date());
    if (mode === 'month') {
      return today.slice(0, 7) === dayKey(anchorDay).slice(0, 7) ? today : dayKey(new Date(anchorDay.getFullYear(), anchorDay.getMonth(), 1));
    }
    return days.some((d) => dayKey(d) === today) ? today : dayKey(days[0]);
  }

  async function openPerson(person: TaggedPerson) {
    try {
      let id = person.conversation_id;
      if (!id && person.remote_id) {
        id = (await startConversation(person.account_id, person.remote_id, person.name)).id;
      }
      if (id) onopenchat(id, null);
    } catch (e) {
      error = String(e);
    }
  }

  function pick(item: CalendarItem, anchor: HTMLElement) {
    if (!editor) picked = { item, anchor };
  }
</script>

<div class="calendar">
  <aside class:shown={sourcesShown} aria-label="Calendars">
    <SourcesPane {accounts} {layers} onlayers={(next) => (layers = next)} onchanged={load} />
  </aside>

  <div class="body">
    <div class="toolbar">
      <button type="button" class="sources-toggle" aria-pressed={sourcesShown} onclick={() => (sourcesShown = !sourcesShown)}>Calendars</button>
      <button type="button" aria-label="Earlier" onclick={() => step(-1)}>‹</button>
      <button type="button" onclick={() => (anchorDay = startOfDay(new Date()))}>Today</button>
      <button type="button" aria-label="Later" onclick={() => step(1)}>›</button>
      <strong>{title}</strong>
      <span class="spacer"></span>
      <button type="button" class="add" onclick={(e) => add(defaultDate(), undefined, e.currentTarget)}>+ Add</button>
      <div class="modes" role="group" aria-label="View">
        <button type="button" class:active={mode === 'agenda'} aria-pressed={mode === 'agenda'} onclick={() => (mode = 'agenda')}>Agenda</button>
        <button type="button" class:active={mode === 'week'} aria-pressed={mode === 'week'} onclick={() => (mode = 'week')}>Week</button>
        <button type="button" class:active={mode === 'month'} aria-pressed={mode === 'month'} onclick={() => (mode = 'month')}>Month</button>
      </div>
      <button type="button" title="Sync now" aria-label="Sync now" onclick={() => syncCalendarsNow()}>⟳</button>
    </div>

    {#if error}
      <p class="error" role="alert">{error}</p>
    {/if}

    {#if mode === 'week'}
      <WeekGrid {days} {items} {now} onpick={pick} onadd={add} adding={!!editor} />
    {:else if mode === 'month'}
      <MonthGrid
        {days}
        month={anchorDay}
        {items}
        {now}
        onpick={pick}
        onadd={add}
        onweek={(day) => {
          anchorDay = day;
          mode = 'week';
        }}
      />
    {:else}
      <AgendaList {days} {items} onpick={pick} />
    {/if}
  </div>
</div>

{#if picked}
  {#key picked.item.id}
    <ItemPopover
      anchor={picked.anchor}
      item={picked.item}
      onclose={() => (picked = null)}
      {onopenchat}
      onperson={openPerson}
      onchanged={load}
      onedit={(entryId) => {
        const from = picked!;
        picked = null;
        editor = { anchor: from.anchor, date: dayKey(anchorDay), entryId };
      }}
    />
  {/key}
{/if}

{#if editor}
  <EntryEditor
    anchor={editor.anchor}
    date={editor.date}
    time={editor.time}
    entryId={editor.entryId}
    {accounts}
    onclose={() => (editor = null)}
    onsaved={() => {
      editor = null;
      // A saved entry must not be hidden by its own switch.
      if (!layers.entries) layers = { ...layers, entries: true };
      else void load();
    }}
  />
{/if}

<style>
  .calendar { flex: 1; display: flex; min-width: 0; min-height: 0; background: var(--bg-panel); color: var(--text); }
  aside { flex: none; width: 240px; overflow-y: auto; border-right: 1px solid var(--border-subtle); background: var(--bg-sidebar); }
  .body { flex: 1; display: flex; flex-direction: column; min-width: 0; min-height: 0; }
  .toolbar { display: flex; align-items: center; flex-wrap: wrap; gap: 6px; padding: 10px 12px; border-bottom: 1px solid var(--border-subtle); font-size: 13px; }
  .toolbar strong { margin-left: 6px; }
  .spacer { flex: 1; }
  button {
    border: 1px solid var(--border);
    background: var(--bg-input);
    color: var(--text);
    border-radius: var(--radius-sm);
    padding: 5px 10px;
    font: inherit;
    cursor: pointer;
  }
  .add { background: var(--accent); border-color: var(--accent); color: var(--text-on-accent); }
  .modes { display: flex; gap: 2px; }
  .modes button.active { background: var(--accent-muted); border-color: var(--accent); }
  .sources-toggle { display: none; }
  .error { margin: 8px 16px; color: var(--destructive); font-size: 13px; }
  @media (max-width: 899px) {
    .calendar { position: relative; }
    .sources-toggle { display: inline-block; }
    aside { display: none; }
    aside.shown { display: block; position: absolute; z-index: 5; top: 52px; bottom: 0; left: 0; box-shadow: var(--shadow-md); }
  }
</style>
