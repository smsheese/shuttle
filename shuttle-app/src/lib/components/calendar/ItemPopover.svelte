<script lang="ts">
  import { openExternal } from '$lib/api';
  import { calendarEntry, calendarEvent, deleteCalendarEntry, markCalendarEntryDone } from '$lib/calendar/api';
  import { itemColor, mapsUrl, whenLabel } from '$lib/calendar/dates';
  import type { CalendarItem, Entry, EventDetail, TaggedPerson } from '$lib/calendar/types';
  import NetworkIcon from '$lib/components/NetworkIcon.svelte';
  import { datePrefs } from '$lib/dateFormatPref.svelte';
  import Popover from './Popover.svelte';

  interface Props {
    anchor: HTMLElement;
    item: CalendarItem;
    onclose: () => void;
    onopenchat: (conversationId: string, messageId: string | null) => void;
    onperson: (person: TaggedPerson) => void;
    onedit: (entryId: string) => void;
    onchanged: () => void;
  }

  let { anchor, item, onclose, onopenchat, onperson, onedit, onchanged }: Props = $props();

  let detail = $state<EventDetail | null>(null);
  let entry = $state<Entry | null>(null);
  let error = $state<string | null>(null);
  let deleting = $state(false);

  $effect(() => {
    const failed = (e: unknown) => (error = String(e));
    if (item.source === 'event') calendarEvent(item.id).then((d) => (detail = d), failed);
    else if (item.source === 'entry') calendarEntry(item.entry_id!).then((e) => (entry = e), failed);
  });

  const KINDS = { event: 'Event', task: 'Task', reminder: 'Reminder' } as const;
  const LOCAL = { reminder: 'Chat reminder', scheduled: 'Scheduled message', todo: 'Todo' } as const;
  const REPEATS = { none: '', daily: 'Repeats daily', weekly: 'Repeats weekly', monthly: 'Repeats monthly' } as const;
  const RESPONSES: Record<string, string> = {
    accepted: 'Going',
    declined: 'Declined',
    tentative: 'Maybe',
    needsAction: 'No reply',
  };

  const summary = $derived.by(() => {
    const parts: (string | null | false | undefined)[] =
      item.source === 'event'
        ? [item.calendar_name, detail?.account_name, detail?.repeats && 'Repeats', item.tentative && 'Tentative']
        : item.source === 'entry'
          ? [KINDS[item.kind ?? 'event'], 'Local', entry && REPEATS[entry.repeat.freq], item.done && 'Done']
          : [LOCAL[item.source], item.chat_title, item.done && 'Done', item.failed && 'Could not be sent'];
    return parts.filter(Boolean).join(' · ');
  });

  const people = $derived(entry?.people ?? detail?.people ?? []);
  const description = $derived(entry?.description || detail?.description || '');
  const otherLink = $derived(entry?.link && entry.link !== item.join_url ? entry.link : null);

  async function act(action: () => Promise<void>) {
    error = null;
    try {
      await action();
      onchanged();
      onclose();
    } catch (e) {
      error = String(e);
    }
  }
</script>

<Popover {anchor} label={item.title || 'Event'} width={360} {onclose}>
  <div class="head">
    <span class="dot" style="background:{itemColor(item)}"></span>
    <strong class:struck={item.done && item.kind === 'task'}>{item.title || '(No title)'}</strong>
  </div>
  <div>{whenLabel(item, datePrefs.hour12)}</div>
  <div class="muted">{summary}</div>
  {#if item.location}
    <div class="wrap">{item.location}</div>
  {/if}

  <div class="actions">
    {#if item.join_url}
      <button type="button" class="primary" onclick={() => openExternal(item.join_url!)}>Join</button>
    {/if}
    {#if otherLink}
      <button type="button" title={otherLink} onclick={() => openExternal(otherLink!)}>Open link</button>
    {/if}
    {#if item.location}
      <button type="button" onclick={() => openExternal(mapsUrl(item.location!))}>Open in Maps</button>
    {/if}
    {#if detail?.web_url}
      <button type="button" onclick={() => openExternal(detail!.web_url!)}>Open in Google Calendar</button>
    {/if}
    {#if item.conversation_id}
      <button
        type="button"
        class="primary"
        onclick={() => {
          onclose();
          onopenchat(item.conversation_id!, item.message_id);
        }}
      >Open chat</button>
    {/if}
  </div>

  {#if people.length}
    <div class="people">
      {#each people as person, i (i)}
        <button
          type="button"
          class="person"
          title="Open chat with {person.name}"
          onclick={() => {
            onclose();
            onperson(person);
          }}
        >
          <NetworkIcon connectorId={person.connector_id} size={12} />
          <span>{person.name}</span>
        </button>
      {/each}
    </div>
  {/if}

  {#if detail?.attendees.length}
    <ul>
      {#each detail.attendees as person, i (i)}
        <li>
          <span class="wrap">{person.name ?? person.email ?? 'Guest'}{person.is_self ? ' (you)' : ''}</span>
          <span class="muted">{RESPONSES[person.response ?? ''] ?? ''}</span>
        </li>
      {/each}
    </ul>
  {:else if detail?.organizer?.email}
    <div class="muted wrap">Organised by {detail.organizer.name ?? detail.organizer.email}</div>
  {/if}
  {#if description}
    <div class="description">{description}</div>
  {/if}

  {#if item.source === 'entry'}
    <div class="actions manage">
      {#if deleting}
        {#if item.repeats}
          <button type="button" class="danger" onclick={() => act(() => deleteCalendarEntry(item.entry_id!, item.occurrence!))}>Delete this one</button>
          <button type="button" class="danger" onclick={() => act(() => deleteCalendarEntry(item.entry_id!))}>Delete all</button>
        {:else}
          <button type="button" class="danger" onclick={() => act(() => deleteCalendarEntry(item.entry_id!))}>Confirm delete</button>
        {/if}
        <button type="button" onclick={() => (deleting = false)}>Keep</button>
      {:else}
        {#if item.kind !== 'event'}
          <button type="button" class="primary" onclick={() => act(() => markCalendarEntryDone(item.entry_id!, item.occurrence!, !item.done))}>
            {item.done ? 'Not done' : 'Mark done'}
          </button>
        {/if}
        <button type="button" onclick={() => onedit(item.entry_id!)}>{item.repeats ? 'Edit all' : 'Edit'}</button>
        <button type="button" onclick={() => (deleting = true)}>Delete</button>
      {/if}
    </div>
  {/if}
  {#if error}
    <div class="muted" role="alert">{error}</div>
  {/if}
</Popover>

<style>
  .head { display: flex; align-items: baseline; gap: 8px; font-size: 15px; overflow-wrap: anywhere; }
  .struck { text-decoration: line-through; }
  .dot { flex: none; width: 10px; height: 10px; border-radius: 3px; }
  .muted { color: var(--text-muted); font-size: 12px; }
  .wrap { overflow-wrap: anywhere; }
  .actions { display: flex; flex-wrap: wrap; gap: 8px; }
  .actions:empty { display: none; }
  .manage { border-top: 1px solid var(--border-subtle); padding-top: 10px; }
  button {
    border: 1px solid var(--border);
    background: var(--bg-input);
    color: var(--text);
    border-radius: var(--radius-sm);
    padding: 6px 12px;
    font: inherit;
    cursor: pointer;
  }
  button.primary { background: var(--accent); border-color: var(--accent); color: var(--text-on-accent); }
  button.danger { color: var(--destructive); }
  .people { display: flex; flex-wrap: wrap; gap: 6px; }
  .person { display: flex; align-items: center; gap: 5px; padding: 3px 9px; border-radius: var(--radius-full); font-size: 12px; max-width: 100%; }
  .person span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  ul { list-style: none; margin: 0; padding: 0; max-height: 140px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px; flex: none; }
  li { display: flex; justify-content: space-between; gap: 10px; }
  .description {
    white-space: pre-wrap;
    overflow-wrap: anywhere;
    user-select: text;
    max-height: 180px;
    overflow-y: auto;
    flex: none;
    border-top: 1px solid var(--border-subtle);
    padding-top: 8px;
  }
</style>
