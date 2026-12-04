<script lang="ts">
  import ReloginButton from '$lib/components/ReloginButton.svelte';
  import { onMount } from 'svelte';
  import { mediaSocial, type SocialCollection, type SocialOp } from '$lib/api';
  import AnchoredPopover from '$lib/components/AnchoredPopover.svelte';

  /** Where to save a shared post: "Saved" by default, or one of the account's collections. */
  let {
    anchor,
    accountId,
    conversationId,
    messageId,
    saved,
    inCollections,
    onclose,
    ondone,
  }: {
    anchor: HTMLElement;
    accountId: string;
    conversationId: string;
    messageId: string;
    saved: boolean;
    inCollections: string[];
    onclose: () => void;
    ondone: (notice: string) => void;
  } = $props();

  let collections = $state<SocialCollection[]>([]);
  let choice = $state('');
  let loading = $state(true);
  let busy = $state(false);
  let error = $state('');

  const ask = (op: SocialOp) => mediaSocial(accountId, conversationId, messageId, op);
  const reason = (e: unknown) => (e instanceof Error ? e.message : String(e));

  onMount(async () => {
    try {
      collections = (await ask({ kind: 'collections' })).collections ?? [];
    } catch (e) {
      error = reason(e);
    } finally {
      loading = false;
    }
  });

  async function apply(on: boolean) {
    if (busy) return;
    busy = true;
    error = '';
    const name = collections.find((c) => c.id === choice)?.name ?? 'Saved';
    try {
      await ask(on ? { kind: 'save', on, collection: choice || undefined } : { kind: 'save', on });
      ondone(on ? `Saved to ${name}` : 'Removed from saved');
    } catch (e) {
      error = reason(e);
      busy = false;
    }
  }
</script>

<AnchoredPopover {anchor} title="Save to" width={260} {onclose}>
  <div class="list" role="radiogroup" aria-label="Collection">
    <label>
      <input type="radio" name="collection" value="" bind:group={choice} />
      <span>Saved</span>
      {#if saved}<small>✓</small>{/if}
    </label>
    {#each collections as collection (collection.id)}
      <label>
        <input type="radio" name="collection" value={collection.id} bind:group={choice} />
        <span>{collection.name}</span>
        {#if inCollections.includes(collection.id)}<small>✓</small>{/if}
      </label>
    {/each}
    {#if loading}
      <p>Loading your collections…</p>
    {:else if !collections.length && !error}
      <p>You have no collections on this account.</p>
    {/if}
  </div>
  {#if error}<p class="error" role="alert">{error}</p>{/if}
  <ReloginButton {accountId} {error} />
  <footer>
    {#if saved}
      <button type="button" disabled={busy} onclick={() => void apply(false)}>Remove</button>
    {/if}
    <button type="button" class="primary" disabled={busy} onclick={() => void apply(true)}>
      {busy ? 'Saving…' : 'Save'}
    </button>
  </footer>
</AnchoredPopover>

<style>
  .list {
    overflow-y: auto;
    min-height: 0;
    padding: 4px;
  }
  label {
    display: flex;
    align-items: center;
    gap: 8px;
    padding: 6px 8px;
    border-radius: var(--radius-sm);
    cursor: pointer;
  }
  label:hover {
    background: var(--bg-hover);
  }
  label span {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  p {
    margin: 0;
    padding: 6px 8px;
    opacity: 0.75;
  }
  .error {
    opacity: 1;
    font-weight: 600;
  }
  footer {
    display: flex;
    justify-content: flex-end;
    gap: 6px;
    padding: 8px;
    border-top: 1px solid var(--border-subtle);
  }
  button {
    padding: 5px 12px;
    border: 1px solid var(--border);
    border-radius: var(--radius-sm);
    background: transparent;
    color: inherit;
    font: inherit;
    cursor: pointer;
  }
  .primary {
    background: var(--accent-muted);
    font-weight: 600;
  }
  button:disabled {
    cursor: default;
    opacity: 0.6;
  }
</style>
