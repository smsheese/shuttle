<script lang="ts">
  import { removeCalendarAccount, setCalendarPrefs, updateCalendarAccount } from '$lib/calendar/api';
  import type { CalendarAccount, CalendarGroup, CalendarLayers } from '$lib/calendar/types';
  import ConnectForm from './ConnectForm.svelte';
  import Popover from './Popover.svelte';

  interface Props {
    accounts: CalendarAccount[];
    layers: CalendarLayers;
    onlayers: (layers: CalendarLayers) => void;
    onchanged: () => void;
  }

  let { accounts, layers, onlayers, onchanged }: Props = $props();

  type Open =
    | { kind: 'add'; anchor: HTMLElement }
    | { kind: 'reauth'; anchor: HTMLElement; account: CalendarAccount }
    | { kind: 'account'; anchor: HTMLElement; accountId: string };

  let open = $state<Open | null>(null);
  let confirmRemove = $state(false);
  let error = $state<string | null>(null);

  const GROUPS: { id: CalendarGroup; title: string }[] = [
    { id: 'personal', title: 'Personal' },
    { id: 'work', title: 'Work' },
    { id: '', title: 'Calendars' },
  ];

  const grouped = $derived(
    GROUPS.map((g) => ({ ...g, accounts: accounts.filter((a) => a.group_label === g.id) })).filter(
      (g) => g.accounts.length > 0
    )
  );

  const LAYERS: { id: keyof CalendarLayers; title: string; color: string }[] = [
    { id: 'entries', title: 'My entries', color: '#38bdf8' },
    { id: 'reminders', title: 'Chat reminders', color: 'var(--warning)' },
    { id: 'scheduled', title: 'Scheduled messages', color: 'var(--accent)' },
    { id: 'todos', title: 'Todos with a date', color: 'var(--success)' },
  ];

  const edited = $derived(
    open?.kind === 'account' ? accounts.find((a) => a.id === (open as { accountId: string }).accountId) : undefined
  );

  async function run(action: () => Promise<void>) {
    error = null;
    try {
      await action();
    } catch (e) {
      error = String(e);
    }
    onchanged();
  }

  function close() {
    open = null;
    confirmRemove = false;
  }

  function statusLine(a: CalendarAccount): string {
    if (a.status === 'needs_reauth') return 'Signed out';
    if (a.status === 'error') return a.last_error ?? 'Sync failed';
    return a.last_sync_at ? a.identity : 'First sync…';
  }
</script>

<div class="sources">
  {#each grouped as group (group.id)}
    <h3>{group.title}</h3>
    {#each group.accounts as account (account.id)}
      <section>
        <header>
          <div class="who">
            <span class="name" title={account.identity}>{account.name}</span>
            <span class="status" class:bad={account.status !== 'ok'} title={account.last_error ?? account.identity}>
              {statusLine(account)}
            </span>
          </div>
          <button
            type="button"
            class="more"
            aria-label="Account options for {account.name}"
            onclick={(e) => (open = { kind: 'account', anchor: e.currentTarget, accountId: account.id })}
          >⋯</button>
        </header>
        {#if account.status === 'needs_reauth'}
          <button type="button" class="wide" onclick={(e) => (open = { kind: 'reauth', anchor: e.currentTarget, account })}>
            Sign in again
          </button>
        {/if}
        {#each account.calendars as calendar (calendar.id)}
          <div class="row">
            <label title={calendar.last_error ?? calendar.name}>
              <input
                type="checkbox"
                checked={calendar.visible}
                onchange={(e) => {
                  const visible = e.currentTarget.checked;
                  void run(() => setCalendarPrefs(account.id, calendar.id, { visible }));
                }}
              />
              <span class="label" class:bad={!!calendar.last_error}>{calendar.name}</span>
            </label>
            <input
              type="color"
              aria-label="Colour of {calendar.name}"
              value={calendar.color ?? '#8b5cf6'}
              onchange={(e) => {
                const color = e.currentTarget.value;
                void run(() => setCalendarPrefs(account.id, calendar.id, { color }));
              }}
            />
          </div>
        {/each}
      </section>
    {/each}
  {/each}

  <button type="button" class="wide" onclick={(e) => (open = { kind: 'add', anchor: e.currentTarget })}>
    + Add Google calendar
  </button>

  <h3>On this computer</h3>
  {#each LAYERS as layer (layer.id)}
    <div class="row">
      <label>
        <input
          type="checkbox"
          checked={layers[layer.id]}
          onchange={(e) => onlayers({ ...layers, [layer.id]: e.currentTarget.checked })}
        />
        <span class="label">{layer.title}</span>
      </label>
      <span class="swatch" style="background:{layer.color}"></span>
    </div>
  {/each}

  {#if error}
    <p class="note bad" role="alert">{error}</p>
  {/if}
</div>

{#if open?.kind === 'add'}
  <Popover anchor={open.anchor} label="Add a Google calendar" onclose={close}>
    <ConnectForm ondone={() => { close(); onchanged(); }} />
  </Popover>
{:else if open?.kind === 'reauth'}
  <Popover anchor={open.anchor} label="Sign in again" onclose={close}>
    <ConnectForm
      accountId={open.account.id}
      initialReadOnly={open.account.read_only}
      ondone={() => { close(); onchanged(); }}
    />
  </Popover>
{:else if open?.kind === 'account' && edited}
  <Popover anchor={open.anchor} label="Account options" width={260} onclose={close}>
    <span class="note">{edited.identity}{edited.read_only ? ' · read-only' : ''}</span>
    <label class="field">
      Name
      <input
        value={edited.name}
        onchange={(e) => {
          const name = e.currentTarget.value.trim();
          const id = edited.id;
          if (name) void run(() => updateCalendarAccount(id, { name }));
        }}
      />
    </label>
    <label class="field">
      Group
      <select
        value={edited.group_label}
        onchange={(e) => {
          const groupLabel = e.currentTarget.value as CalendarGroup;
          const id = edited.id;
          void run(() => updateCalendarAccount(id, { groupLabel }));
        }}
      >
        <option value="">No group</option>
        <option value="personal">Personal</option>
        <option value="work">Work</option>
      </select>
    </label>
    <button
      type="button"
      class="wide danger"
      onclick={() => {
        if (!confirmRemove) {
          confirmRemove = true;
          return;
        }
        const id = edited.id;
        close();
        void run(() => removeCalendarAccount(id));
      }}
    >
      {confirmRemove ? 'Remove and delete its local copy' : 'Remove account'}
    </button>
  </Popover>
{/if}

<style>
  .sources { display: flex; flex-direction: column; gap: 6px; padding: 12px; font-size: 13px; }
  h3 {
    margin: 10px 0 2px;
    font-size: 11px;
    font-weight: 600;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--text-muted);
  }
  section { display: flex; flex-direction: column; gap: 4px; margin-bottom: 6px; }
  header { display: flex; align-items: center; gap: 6px; }
  .who { display: flex; flex-direction: column; min-width: 0; flex: 1; }
  .name { font-weight: 600; }
  .name, .status, .label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .status { font-size: 11px; color: var(--text-muted); }
  .bad { color: var(--destructive); }
  .row { display: flex; align-items: center; gap: 8px; }
  .row label { display: flex; align-items: center; gap: 8px; flex: 1; min-width: 0; cursor: pointer; }
  input[type='color'] { width: 18px; height: 18px; padding: 0; border: none; background: none; cursor: pointer; }
  .swatch { width: 12px; height: 12px; margin: 0 3px; border-radius: 3px; }
  .more { border: none; background: none; color: var(--text-muted); cursor: pointer; font-size: 16px; padding: 2px 6px; }
  .wide, .field input, .field select {
    border: 1px solid var(--border);
    background: var(--bg-input);
    color: var(--text);
    border-radius: var(--radius-sm);
    padding: 7px 10px;
    font: inherit;
  }
  .wide { cursor: pointer; }
  .danger { color: var(--destructive); }
  .field { display: flex; flex-direction: column; gap: 4px; }
  .note { margin: 0; font-size: 11px; color: var(--text-muted); }
</style>
