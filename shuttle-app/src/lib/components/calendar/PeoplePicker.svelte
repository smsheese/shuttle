<script lang="ts">
  import { listAccounts, listContacts, searchConversations } from '$lib/api';
  import type { TaggedPerson } from '$lib/calendar/types';
  import NetworkIcon from '$lib/components/NetworkIcon.svelte';
  import { contactTitle, isRealContact } from '$lib/contactPicker';
  import type { Account } from '$lib/types';

  /** Finds people and chats across every linked network and tags them on an entry. */
  interface Props {
    people: TaggedPerson[];
    onchange: (people: TaggedPerson[]) => void;
  }

  let { people, onchange }: Props = $props();

  const SHOWN = 8;

  let query = $state('');
  let accounts: Account[] = [];
  let contacts = $state<TaggedPerson[]>([]);
  let chats = $state<TaggedPerson[]>([]);
  let loading: Promise<void> | null = null;
  let search = 0;

  /** Contacts are read once, when the field is first used. */
  function load() {
    loading ??= (async () => {
      accounts = await listAccounts();
      const lists = await Promise.all(
        accounts.map(async (account) => {
          const rows = await listContacts(account.id).catch(() => []);
          return rows.filter(isRealContact).map((c) => ({
            account_id: account.id,
            conversation_id: null,
            remote_id: c.remote_id,
            connector_id: account.connector_id,
            name: contactTitle(c),
          }));
        })
      );
      contacts = lists.flat();
    })();
    return loading;
  }

  async function onQuery() {
    const mine = ++search;
    const q = query.trim().toLowerCase();
    if (q.length < 2) {
      chats = [];
      return;
    }
    await load();
    const found = await searchConversations(q).catch(() => []);
    if (mine !== search) return;
    chats = found
      .filter((c) => c.title.toLowerCase().includes(q))
      .map((c) => ({
        account_id: c.account_id,
        conversation_id: c.id,
        remote_id: c.remote_id,
        connector_id: accounts.find((a) => a.id === c.account_id)?.connector_id ?? '',
        name: c.title,
      }));
  }

  const keyOf = (p: TaggedPerson) => `${p.account_id}\u0000${p.remote_id ?? p.conversation_id}`;

  const matches = $derived.by(() => {
    const q = query.trim().toLowerCase();
    if (q.length < 2) return [];
    const taken = new Set(people.map(keyOf));
    const out: TaggedPerson[] = [];
    // Chats first: tagging one links straight back to it.
    for (const p of [...chats, ...contacts.filter((c) => c.name.toLowerCase().includes(q))]) {
      if (taken.has(keyOf(p))) continue;
      taken.add(keyOf(p));
      out.push(p);
      if (out.length === SHOWN) break;
    }
    return out;
  });

  function add(person: TaggedPerson) {
    onchange([...people, person]);
    query = '';
    chats = [];
  }

  const accountName = (id: string) => accounts.find((a) => a.id === id)?.name ?? '';
</script>

{#if people.length}
  <ul class="tags">
    {#each people as person (keyOf(person))}
      <li>
        <NetworkIcon connectorId={person.connector_id} size={12} />
        <span>{person.name}</span>
        <button type="button" aria-label="Remove {person.name}" onclick={() => onchange(people.filter((p) => p !== person))}>×</button>
      </li>
    {/each}
  </ul>
{/if}

<input
  type="text"
  placeholder="Search your chats and contacts"
  aria-label="Tag people"
  autocomplete="off"
  bind:value={query}
  onfocus={() => void load()}
  oninput={() => void onQuery()}
  onkeydown={(e) => {
    if (e.key !== 'Enter') return;
    e.preventDefault();
    if (matches.length) add(matches[0]);
  }}
/>

{#if matches.length}
  <ul class="matches">
    {#each matches as person (keyOf(person))}
      <li>
        <button type="button" onclick={() => add(person)}>
          <NetworkIcon connectorId={person.connector_id} size={14} />
          <span class="name">{person.name}</span>
          <span class="muted">{accountName(person.account_id)}</span>
        </button>
      </li>
    {/each}
  </ul>
{/if}

<style>
  ul { list-style: none; margin: 0; padding: 0; }
  .tags { display: flex; flex-wrap: wrap; gap: 6px; }
  .tags li { display: flex; align-items: center; gap: 5px; padding: 3px 4px 3px 8px; border-radius: var(--radius-full); background: var(--accent-muted); font-size: 12px; max-width: 100%; }
  .tags span { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .tags button { border: none; background: none; color: inherit; cursor: pointer; padding: 0 4px; font-size: 14px; }
  input { background: var(--bg-input); color: var(--text); border: 1px solid var(--border); border-radius: var(--radius-sm); padding: 7px 9px; font: inherit; }
  .matches { border: 1px solid var(--border); border-radius: var(--radius-sm); max-height: 180px; overflow-y: auto; flex: none; }
  .matches button { display: flex; align-items: center; gap: 8px; width: 100%; padding: 6px 9px; border: none; background: none; color: var(--text); font: inherit; cursor: pointer; text-align: left; }
  .matches button:hover { background: var(--bg-hover); }
  .name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .muted { color: var(--text-muted); font-size: 11px; white-space: nowrap; }
</style>
