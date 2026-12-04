<script lang="ts">
  import { needsLogin, requestRelogin } from '$lib/relogin';

  /** Shown under an error that a new login would fix. */
  let { accountId, error }: { accountId: string; error: string } = $props();
</script>

{#if needsLogin(error)}
  <button type="button" onclick={() => requestRelogin(accountId)}>Log in again</button>
{/if}

<style>
  button {
    align-self: flex-start;
    flex: none;
    margin: 2px 0 4px;
    padding: 5px 12px;
    border: 1px solid color-mix(in srgb, currentColor 35%, transparent);
    border-radius: 6px;
    background: color-mix(in srgb, currentColor 14%, transparent);
    color: inherit;
    font: inherit;
    font-weight: 600;
    cursor: pointer;
  }
</style>
