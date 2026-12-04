<script lang="ts">
  import { cancelCalendarConnect, calendarSetup, connectGoogleCalendar } from '$lib/calendar/api';

  interface Props {
    /** Set when an existing account is signing in again. */
    accountId?: string;
    initialReadOnly?: boolean;
    ondone: () => void;
  }

  let { accountId, initialReadOnly = false, ondone }: Props = $props();

  // svelte-ignore state_referenced_locally
  let readOnly = $state(initialReadOnly);
  let clientId = $state('');
  let clientSecret = $state('');
  let ownClient = $state(false);
  let builtin = $state<boolean | null>(null);
  let waiting = $state(false);
  let error = $state<string | null>(null);

  $effect(() => {
    calendarSetup().then((s) => (builtin = s.google_builtin));
    // Closing the popover abandons a sign-in still waiting for the browser.
    return () => {
      if (waiting) void cancelCalendarConnect();
    };
  });

  const needsClient = $derived(builtin === false && !accountId);

  async function submit(e: SubmitEvent) {
    e.preventDefault();
    error = null;
    waiting = true;
    try {
      await connectGoogleCalendar({ readOnly, clientId, clientSecret, accountId });
      waiting = false;
      ondone();
    } catch (err) {
      waiting = false;
      error = String(err instanceof Error ? err.message : err);
    }
  }
</script>

<form onsubmit={submit}>
  <strong>{accountId ? 'Sign in again' : 'Add a Google calendar'}</strong>
  <p>Your browser opens to sign in. Events are copied to this computer; the sign-in is kept in your system keyring.</p>

  {#if needsClient || ownClient}
    <label>
      Google OAuth client ID
      <input bind:value={clientId} required={needsClient} autocomplete="off" spellcheck="false" />
    </label>
    <label>
      Client secret
      <input type="password" bind:value={clientSecret} autocomplete="off" />
    </label>
    <p>Create a “Desktop app” client in Google Cloud with the Calendar API enabled.</p>
  {:else if builtin !== null}
    <button type="button" class="link" onclick={() => (ownClient = true)}>Use my own OAuth client</button>
  {/if}

  <label class="check">
    <input type="checkbox" bind:checked={readOnly} />
    Read-only access
  </label>
  <p>Leave this off to add new entries to this account's calendars from Shuttle.</p>

  {#if error}
    <p class="error" role="alert">{error}</p>
  {/if}

  <div class="actions">
    {#if waiting}
      <span role="status">Waiting for the browser…</span>
      <button type="button" onclick={() => cancelCalendarConnect()}>Cancel</button>
    {:else}
      <button type="submit" class="primary" disabled={builtin === null}>Sign in with Google</button>
    {/if}
  </div>
</form>

<style>
  form { display: flex; flex-direction: column; gap: 10px; }
  p { margin: 0; color: var(--text-muted); font-size: 12px; line-height: 1.45; }
  label { display: flex; flex-direction: column; gap: 4px; }
  label.check { flex-direction: row; align-items: center; gap: 8px; }
  input:not([type='checkbox']) {
    background: var(--bg-input);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    padding: 7px 9px;
    font: inherit;
  }
  button {
    border: 1px solid var(--border);
    background: var(--bg-input);
    color: var(--text);
    border-radius: var(--radius-sm);
    padding: 7px 12px;
    font: inherit;
    cursor: pointer;
  }
  button.primary { background: var(--accent); border-color: var(--accent); color: var(--text-on-accent); }
  button.link { background: none; border: none; padding: 0; color: var(--accent); align-self: flex-start; font-size: 12px; }
  button:disabled { opacity: 0.6; cursor: default; }
  .actions { display: flex; align-items: center; justify-content: flex-end; gap: 10px; }
  .error { color: var(--destructive); }
</style>
