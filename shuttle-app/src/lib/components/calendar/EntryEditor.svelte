<script lang="ts">
  import { openExternal } from '$lib/api';
  import { calendarEntry, saveCalendarEntry } from '$lib/calendar/api';
  import { mapsUrl, weekdayOf } from '$lib/calendar/dates';
  import type { CalendarAccount, EntryDraft, EntryKind, Frequency, TaggedPerson } from '$lib/calendar/types';
  import PeoplePicker from './PeoplePicker.svelte';
  import Popover from './Popover.svelte';

  interface Props {
    anchor: HTMLElement;
    accounts: CalendarAccount[];
    /** Where the form was opened from: the day, and the time if a slot was clicked. */
    date: string;
    time?: string;
    /** Set when changing a local entry. */
    entryId?: string;
    onclose: () => void;
    onsaved: () => void;
  }

  let { anchor, accounts, date: initialDate, time: initialTime, entryId, onclose, onsaved }: Props = $props();

  const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];
  const MONTH_DAYS = Array.from({ length: 31 }, (_, i) => i + 1);
  const KINDS: { id: EntryKind; title: string }[] = [
    { id: 'event', title: 'Event' },
    { id: 'task', title: 'Task' },
    { id: 'reminder', title: 'Reminder' },
  ];
  const NOTIFY = [
    { value: '', title: 'No notification' },
    { value: '0', title: 'At the time' },
    { value: '5', title: '5 minutes before' },
    { value: '10', title: '10 minutes before' },
    { value: '30', title: '30 minutes before' },
    { value: '60', title: '1 hour before' },
    { value: '1440', title: '1 day before' },
  ];
  const DURATIONS = [0, 15, 30, 45, 60, 90, 120, 180, 240, 480];

  function nextHour(): string {
    return `${String((new Date().getHours() + 1) % 24).padStart(2, '0')}:00`;
  }

  // svelte-ignore state_referenced_locally
  const start = { date: initialDate, time: initialTime ?? nextHour() };

  let kind = $state<EntryKind>('event');
  let title = $state('');
  let target = $state('');
  let allDay = $state(false);
  let date = $state(start.date);
  let times = $state<string[]>([start.time]);
  let duration = $state(60);
  let freq = $state<Frequency>('none');
  let interval = $state(1);
  let weekdays = $state<number[]>([]);
  let monthDays = $state<number[]>([]);
  let until = $state('');
  let notify = $state('10');
  let people = $state<TaggedPerson[]>([]);
  let link = $state('');
  let place = $state('');
  let description = $state('');
  let notifyChosen = false;
  let durationChosen = false;
  let ready = $state(false);
  let saving = $state(false);
  let error = $state<string | null>(null);

  $effect(() => {
    if (!entryId) {
      ready = true;
      return;
    }
    calendarEntry(entryId).then(
      (e) => {
        ({ kind, title, date, link, place, description, people } = e);
        allDay = e.all_day;
        times = e.times.length ? e.times : [start.time];
        duration = e.duration_min;
        freq = e.repeat.freq;
        interval = e.repeat.interval || 1;
        weekdays = e.repeat.weekdays;
        monthDays = e.repeat.month_days;
        until = e.repeat.until ?? '';
        notify = e.remind_before_min === null ? '' : String(e.remind_before_min);
        notifyChosen = durationChosen = ready = true;
      },
      (e) => (error = String(e))
    );
  });

  const writable = $derived(
    accounts
      .filter((a) => !a.read_only && a.status !== 'needs_reauth')
      .map((a) => ({
        account: a,
        calendars: a.calendars.filter((c) => c.access_role === 'owner' || c.access_role === 'writer'),
      }))
      .filter((a) => a.calendars.length > 0)
  );

  function pickKind(next: EntryKind) {
    kind = next;
    if (!notifyChosen) notify = next === 'event' ? '10' : '0';
    if (!durationChosen) duration = next === 'event' ? 60 : 0;
  }

  function pickFrequency(next: Frequency) {
    freq = next;
    if (next === 'daily') weekdays = [0, 1, 2, 3, 4, 5, 6];
    else if (next === 'weekly') weekdays = date ? [weekdayOf(date)] : [];
    else if (next === 'monthly') monthDays = date ? [Number(date.slice(8, 10))] : [];
  }

  const toggled = (list: number[], value: number) =>
    list.includes(value) ? list.filter((v) => v !== value) : [...list, value];

  async function save(e: SubmitEvent) {
    e.preventDefault();
    error = null;
    if ((freq === 'daily' || freq === 'weekly') && weekdays.length === 0) {
      error = 'Pick at least one day of the week.';
      return;
    }
    if (freq === 'monthly' && monthDays.length === 0) {
      error = 'Pick at least one day of the month.';
      return;
    }
    const draft: EntryDraft = {
      kind,
      title,
      description,
      link,
      place,
      all_day: allDay,
      date,
      times: allDay ? [] : times.filter(Boolean),
      duration_min: allDay ? 0 : duration,
      repeat: { freq, interval, weekdays, month_days: monthDays, until: until || null },
      remind_before_min: notify === '' ? null : Number(notify),
      people,
    };
    saving = true;
    try {
      await saveCalendarEntry(draft, { entryId, calendarId: target || undefined });
      onsaved();
    } catch (err) {
      saving = false;
      error = String(err instanceof Error ? err.message : err);
    }
  }

  function focusOnShow(node: HTMLInputElement) {
    node.focus();
  }
</script>

<Popover {anchor} label={entryId ? 'Edit entry' : 'New entry'} width={440} sticky {onclose}>
  {#if ready}
    <form onsubmit={save}>
      <div class="segmented" role="group" aria-label="Type">
        {#each KINDS as k (k.id)}
          <button type="button" class:on={kind === k.id} aria-pressed={kind === k.id} onclick={() => pickKind(k.id)}>{k.title}</button>
        {/each}
      </div>

      <input class="title" placeholder="Title" aria-label="Title" bind:value={title} required maxlength="300" use:focusOnShow />

      {#if !entryId}
        <label class="field">
          Calendar
          <select bind:value={target}>
            <option value="">Local (this computer)</option>
            {#each writable as group (group.account.id)}
              <optgroup label={group.account.name}>
                {#each group.calendars as calendar (calendar.id)}
                  <option value={calendar.id}>{calendar.name}</option>
                {/each}
              </optgroup>
            {/each}
          </select>
        </label>
        {#if target}
          <p>Saved in Google Calendar{kind === 'event' ? '' : ' as an event'}; change or delete it there. Tagged people stay on this computer and are not invited.</p>
        {:else if accounts.some((a) => a.read_only)}
          <p>Read-only Google accounts are not listed.</p>
        {/if}
      {/if}

      <div class="row">
        <label class="field">
          {freq === 'none' ? 'Date' : 'Starts'}
          <input type="date" bind:value={date} required />
        </label>
        <label class="check"><input type="checkbox" bind:checked={allDay} /> All day</label>
      </div>

      {#if !allDay}
        <div class="field">
          <span>{times.length > 1 ? `${times.length} times a day` : 'Time'}</span>
          <div class="row wrap">
            {#each times as _, i (i)}
              <span class="time">
                <input type="time" aria-label="Time {i + 1}" bind:value={times[i]} required />
                {#if times.length > 1}
                  <button type="button" class="icon" aria-label="Remove time {i + 1}" onclick={() => (times = times.filter((_, j) => j !== i))}>×</button>
                {/if}
              </span>
            {/each}
            {#if times.length < 12}
              <button type="button" class="link" onclick={() => (times = [...times, ''])}>+ Another time</button>
            {/if}
          </div>
        </div>
        <label class="field">
          Length
          <select
            value={String(duration)}
            onchange={(e) => {
              duration = Number(e.currentTarget.value);
              durationChosen = true;
            }}
          >
            {#each DURATIONS.includes(duration) ? DURATIONS : [...DURATIONS, duration] as m (m)}
              <option value={String(m)}>{m === 0 ? 'No length' : m < 60 ? `${m} minutes` : `${m / 60} ${m === 60 ? 'hour' : 'hours'}`}</option>
            {/each}
          </select>
        </label>
      {/if}

      <label class="field">
        Repeat
        <select value={freq} onchange={(e) => pickFrequency(e.currentTarget.value as Frequency)}>
          <option value="none">One time</option>
          <option value="daily">Daily</option>
          <option value="weekly">Weekly</option>
          <option value="monthly">Monthly</option>
        </select>
      </label>

      {#if freq === 'weekly' || freq === 'monthly'}
        <label class="row">
          Every
          <input class="count" type="number" min="1" max="52" bind:value={interval} />
          {freq === 'weekly' ? 'week(s)' : 'month(s)'}
        </label>
      {/if}
      {#if freq === 'daily' || freq === 'weekly'}
        <div class="days" role="group" aria-label="Days of the week">
          {#each WEEKDAYS as day, i (day)}
            <button type="button" class:on={weekdays.includes(i)} aria-pressed={weekdays.includes(i)} onclick={() => (weekdays = toggled(weekdays, i))}>{day}</button>
          {/each}
        </div>
      {:else if freq === 'monthly'}
        <div class="days" role="group" aria-label="Days of the month">
          {#each MONTH_DAYS as day (day)}
            <button type="button" class:on={monthDays.includes(day)} aria-pressed={monthDays.includes(day)} onclick={() => (monthDays = toggled(monthDays, day))}>{day}</button>
          {/each}
          <button type="button" class="last" class:on={monthDays.includes(-1)} aria-pressed={monthDays.includes(-1)} onclick={() => (monthDays = toggled(monthDays, -1))}>Last day</button>
        </div>
        {#if monthDays.some((d) => d > 28)}
          <p>Months without that day are skipped.</p>
        {/if}
      {/if}
      {#if freq !== 'none'}
        <label class="field">
          Ends on (optional)
          <input type="date" bind:value={until} min={date} />
        </label>
      {/if}

      <label class="field">
        Notification
        <select bind:value={notify} onchange={() => (notifyChosen = true)}>
          {#each NOTIFY as option (option.value)}
            <option value={option.value}>{option.title}</option>
          {/each}
          {#if !NOTIFY.some((o) => o.value === notify)}
            <option value={notify}>{notify} minutes before</option>
          {/if}
        </select>
      </label>
      {#if notify !== '' && allDay}
        <p>All-day entries are announced from 9:00.</p>
      {/if}

      <div class="field">
        <span>People</span>
        <PeoplePicker {people} onchange={(next) => (people = next)} />
      </div>

      <label class="field">
        Meeting or web link
        <input bind:value={link} placeholder="Google Meet, Teams, Zoom…" inputmode="url" autocomplete="off" />
      </label>

      <div class="field">
        <span>Location</span>
        <div class="row">
          <input class="grow" aria-label="Location" bind:value={place} placeholder="Address or Google Maps link" />
          <button type="button" onclick={() => openExternal(place.trim() ? mapsUrl(place) : 'https://www.google.com/maps')}>
            {place.trim() ? 'Check on Maps' : 'Open Maps'}
          </button>
        </div>
      </div>

      <label class="field">
        Description
        <textarea rows="3" bind:value={description} maxlength="8000"></textarea>
      </label>

      {#if error}
        <p class="error" role="alert">{error}</p>
      {/if}

      <div class="actions">
        <button type="button" onclick={onclose} disabled={saving}>Cancel</button>
        <button type="submit" class="primary" disabled={saving}>{saving ? 'Saving…' : 'Save'}</button>
      </div>
    </form>
  {:else}
    <p>{error ?? 'Loading…'}</p>
    <div class="actions"><button type="button" onclick={onclose}>Close</button></div>
  {/if}
</Popover>

<style>
  form { display: flex; flex-direction: column; gap: 10px; }
  p { margin: 0; color: var(--text-muted); font-size: 12px; line-height: 1.45; }
  .field { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
  .row { display: flex; align-items: center; gap: 8px; }
  .row .field, .grow { flex: 1; min-width: 0; }
  .wrap { flex-wrap: wrap; }
  .check { display: flex; align-items: center; gap: 6px; align-self: flex-end; padding-bottom: 8px; }
  input:not([type='checkbox']), select, textarea, button {
    background: var(--bg-input);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 7px 9px;
    font: inherit;
  }
  textarea { resize: vertical; }
  .title { font-size: 15px; }
  .count { width: 70px; }
  .time { display: flex; align-items: center; gap: 2px; }
  button { cursor: pointer; }
  button:disabled { opacity: 0.6; cursor: default; }
  button.on { background: var(--accent); border-color: var(--accent); color: var(--text-on-accent); }
  button.primary { background: var(--accent); border-color: var(--accent); color: var(--text-on-accent); }
  button.link { background: none; border: none; color: var(--accent); padding: 4px; }
  button.icon { background: none; border: none; padding: 4px 6px; }
  .segmented { display: grid; grid-template-columns: repeat(3, 1fr); gap: 4px; }
  .days { display: grid; grid-template-columns: repeat(7, 1fr); gap: 4px; }
  .days button { padding: 5px 0; font-size: 12px; }
  .days .last { grid-column: span 3; }
  .actions { display: flex; justify-content: flex-end; gap: 8px; }
  .error { color: var(--destructive); }
</style>
