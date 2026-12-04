<script lang="ts">
  import NetworkIcon from '$lib/components/NetworkIcon.svelte';
  import { accountAvatar, openDevtools } from '$lib/api';
  import { CONNECTOR_COLORS, type Account } from '$lib/types';

  interface Props {
    accounts: Account[];
    selected: string | null;
    onselect: (id: string | null) => void;
    onadd: () => void;
    unreadTotal: number;
    unreadCounts?: Record<string, number>;
    mobileTab?: 'inbox' | 'calendar' | 'settings';
    settingsActive?: boolean;
    /** A newer release exists: show a dot with an up arrow on the settings button. */
    updateAvailable?: boolean;
    ontabchange?: (tab: 'inbox' | 'calendar' | 'settings') => void;
    onsettings?: () => void;
    onaccountmenu?: (account: Account, x: number, y: number) => void;
  }

  let {
    accounts,
    selected,
    onselect,
    onadd,
    unreadTotal,
    unreadCounts = {},
    mobileTab = 'inbox',
    settingsActive = false,
    updateAvailable = false,
    ontabchange,
    onsettings,
    onaccountmenu,
  }: Props = $props();

  let brandClicks = 0;
  let brandTimer: ReturnType<typeof setTimeout> | undefined;

  async function onBrandClick() {
    brandClicks += 1;
    clearTimeout(brandTimer);
    brandTimer = setTimeout(() => (brandClicks = 0), 2500);
    if (brandClicks >= 8) {
      brandClicks = 0;
      openDevtools();
    }
  }

  function accountTitle(account: Account): string {
    let title = account.name;
    if (account.muted) title += ' (muted)';
    if (account.disabled) title += ' (disabled)';
    if (account.status === 'sleeping') title += ' (asleep)';
    return title;
  }

</script>

<nav class="sidebar" aria-label="Main navigation">
  <!-- Desktop: network rail -->
  <div class="desktop-rail">
    <button
      type="button"
      class="brand"
      title="Shuttle"
      aria-label="Shuttle"
      onclick={onBrandClick}
    >
      <img class="brand-logo" src="/shuttle-logo.svg" width="56" height="56" alt="" />
    </button>

    <button
      class="nav-item all-chats"
      class:active={selected === null && mobileTab !== 'calendar'}
      onclick={() => onselect(null)}
      title="All Chats"
      aria-label="All Chats"
      aria-current={selected === null ? 'page' : undefined}
    >
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true">
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
      </svg>
      {#if unreadTotal > 0}
        <span class="badge">{unreadTotal > 99 ? '99+' : unreadTotal}</span>
      {/if}
    </button>

    <button
      type="button"
      class="nav-item calendar"
      class:active={mobileTab === 'calendar'}
      onclick={() => ontabchange?.('calendar')}
      title="Calendar"
      aria-label="Calendar"
      aria-current={mobileTab === 'calendar' ? 'page' : undefined}
    >
      <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true">
        <rect x="3" y="4.5" width="18" height="16.5" rx="2"/><path d="M3 10h18M8 2.5v4M16 2.5v4"/>
      </svg>
    </button>

    <div class="divider" role="separator"></div>

    <div class="networks">
      {#each accounts as account (account.id)}
        {@const photo = accountAvatar(account)}
        <button
          class="nav-item network"
          class:active={selected === account.id}
          class:disabled={account.disabled}
          class:sleeping={account.status === 'sleeping'}
          style="--network-color: {typeof account.metadata?.accent_color === 'string' ? account.metadata.accent_color : CONNECTOR_COLORS[account.connector_id] ?? '#888888'}; --brand-color: {CONNECTOR_COLORS[account.connector_id] ?? '#888888'}"
          onclick={() => onselect(account.id)}
          oncontextmenu={(e) => {
            e.preventDefault();
            onaccountmenu?.(account, e.clientX, e.clientY);
          }}
          title={accountTitle(account)}
          aria-label={accountTitle(account)}
          aria-current={selected === account.id ? 'page' : undefined}
        >
          <span
            class="network-avatar"
            class:photo={!!photo}
            style={photo ? undefined : `background: color-mix(in srgb, var(--brand-color) 18%, transparent); color: var(--brand-color)`}
          >
            {#if photo}
              <img class="network-photo" src={photo} alt="" />
            {:else}
              <NetworkIcon connectorId={account.connector_id} size={16} />
            {/if}
            {#if photo}
              <span class="network-badge-inset" aria-hidden="true">
                <NetworkIcon connectorId={account.connector_id} size={10} />
              </span>
            {/if}
          </span>
          {#if (unreadCounts[account.id] ?? 0) > 0}
            <span class="badge" aria-label="{unreadCounts[account.id]} unread messages">{unreadCounts[account.id] > 99 ? '99+' : unreadCounts[account.id]}</span>
          {/if}
          {#if account.status !== 'connected'}
            <span
              class="status-dot"
              class:connecting={account.status === 'connecting'}
              class:sleeping={account.status === 'sleeping'}
            ></span>
          {/if}
        </button>
      {/each}
    </div>

    <div class="rail-footer">
      <button class="nav-item add" onclick={onadd} title="Add account" aria-label="Add account">
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>
        </svg>
      </button>
      <button
        class="nav-item settings"
        class:active={settingsActive}
        onclick={() => onsettings?.()}
        title={updateAvailable ? 'Settings — update available' : 'Settings'}
        aria-label={updateAvailable ? 'Settings, update available' : 'Settings'}
        aria-current={settingsActive ? 'page' : undefined}
      >
        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true">
          <circle cx="12" cy="12" r="3"/>
          <path d="M12 1v2M12 21v2M4.22 4.22l1.42 1.42M18.36 18.36l1.42 1.42M1 12h2M21 12h2M4.22 19.78l1.42-1.42M18.36 5.64l1.42-1.42"/>
        </svg>
        {#if updateAvailable}
          <span class="update-dot" aria-hidden="true">
            <svg width="8" height="8" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20V5M5 12l7-7 7 7"/></svg>
          </span>
        {/if}
      </button>
    </div>
  </div>

  <!-- Mobile: Inbox | Settings tab bar -->
  <div class="mobile-tabs">
    <button
      class="tab-item"
      class:active={mobileTab === 'inbox'}
      onclick={() => ontabchange?.('inbox')}
      aria-label="Inbox"
      aria-current={mobileTab === 'inbox' ? 'page' : undefined}
    >
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true">
        <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>
      </svg>
      <span class="tab-label">Inbox</span>
    </button>
    <button
      class="tab-item"
      class:active={mobileTab === 'calendar'}
      onclick={() => ontabchange?.('calendar')}
      aria-label="Calendar"
      aria-current={mobileTab === 'calendar' ? 'page' : undefined}
    >
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true">
        <rect x="3" y="4.5" width="18" height="16.5" rx="2"/><path d="M3 10h18M8 2.5v4M16 2.5v4"/>
      </svg>
      <span class="tab-label">Calendar</span>
    </button>
    <button
      class="tab-item"
      class:active={mobileTab === 'settings'}
      onclick={() => ontabchange?.('settings')}
      aria-label="Settings"
      aria-current={mobileTab === 'settings' ? 'page' : undefined}
    >
      <svg width="22" height="22" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" aria-hidden="true">
        <path d="M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8Z"/><path d="M19.4 15a1.7 1.7 0 0 0 .34 1.87l.06.06-1.73 3-.08-.02a1.7 1.7 0 0 0-1.79.65l-.05.07h-3.46l-.03-.08A1.7 1.7 0 0 0 11 19.4a1.7 1.7 0 0 0-1.65 1.15l-.03.08H5.86l-.05-.07a1.7 1.7 0 0 0-1.79-.65l-.08.02-1.73-3 .06-.06A1.7 1.7 0 0 0 2.6 15l-.03-.08v-3.46l.03-.08a1.7 1.7 0 0 0-.34-1.87L2.2 9.45l1.73-3 .08.02a1.7 1.7 0 0 0 1.79-.65l.05-.07h3.46l.03.08A1.7 1.7 0 0 0 11 6.98a1.7 1.7 0 0 0 1.65-1.15l.03-.08h3.46l.05.07a1.7 1.7 0 0 0 1.79.65l.08-.02 1.73 3-.06.06a1.7 1.7 0 0 0-.34 1.87l.03.08v3.46Z" transform="translate(1 -1.2) scale(.92)"/>
      </svg>
      <span class="tab-label">Settings</span>
    </button>
  </div>
</nav>

<style>
  .sidebar {
    width: 100%;
    min-width: var(--rail-width);
    min-height: 0;
    height: 100%;
    flex: 1 1 auto;
    background: var(--bg-sidebar);
    border-right: 1px solid var(--border-subtle);
    display: flex;
    flex-direction: column;
    align-items: center;
    padding: 14px 0 16px;
    gap: 6px;
    overflow: hidden;
  }

  .desktop-rail {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
    width: 100%;
    flex: 1;
    min-height: 0;
  }

  .mobile-tabs {
    display: none;
  }

  .brand {
    width: 100%;
    height: 56px;
    display: flex;
    align-items: center;
    justify-content: center;
    margin-bottom: 8px;
    border: none;
    padding: 0;
    background: transparent;
    cursor: pointer;
    color: inherit;
  }

  .brand-logo {
    display: block;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }

  .networks {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 4px;
    flex: 1;
    overflow-y: auto;
    width: 100%;
    padding: 0 8px;
  }

  .nav-item {
    position: relative;
    width: 44px;
    height: 44px;
    border: none;
    border-radius: var(--radius-md);
    background: transparent;
    color: var(--text-muted);
    cursor: pointer;
    display: flex;
    align-items: center;
    justify-content: center;
    transition: background 0.15s ease, color 0.15s ease, transform 0.1s ease;
    flex-shrink: 0;
  }

  .nav-item:hover {
    background: var(--bg-hover);
    color: var(--text-secondary);
  }

  .nav-item:active {
    transform: scale(0.96);
  }

  .nav-item.active {
    background: var(--bg-active);
    color: var(--text);
  }

  .nav-item.active::before {
    content: '';
    position: absolute;
    left: -8px;
    top: 50%;
    transform: translateY(-50%);
    width: 3px;
    height: 22px;
    border-radius: 0 2px 2px 0;
    background: var(--accent);
  }

  .network::before { content: ""; position: absolute; left: -8px; top: 6px; bottom: 6px; width: 3px; border-radius: 2px; background: var(--network-color); }
  .network.active::before { top: 6px; height: auto; transform: none; background: var(--network-color); }
  .network.active { background: color-mix(in srgb, var(--network-color) 20%, var(--bg-sidebar)); }

  .network-avatar {
    position: relative;
    width: 36px;
    height: 36px;
    border-radius: 50%;
    flex-shrink: 0;
    display: grid;
    place-items: center;
    overflow: visible;
  }

  .network-avatar:not(.photo) {
    border-radius: var(--radius-sm);
    width: 28px;
    height: 28px;
  }

  .network-photo {
    width: 36px;
    height: 36px;
    border-radius: 50%;
    object-fit: cover;
    display: block;
  }

  .network-badge-inset {
    position: absolute;
    left: -1px;
    bottom: -1px;
    width: 16px;
    height: 16px;
    border-radius: 50%;
    background: color-mix(in srgb, var(--brand-color) 22%, var(--bg-sidebar));
    color: var(--brand-color);
    display: grid;
    place-items: center;
    box-shadow: 0 0 0 1.5px var(--bg-sidebar);
    z-index: 1;
  }

  .network:not(.active) .network-avatar {
    transform: scale(0.9);
  }

  .network.active .network-avatar::after,
  .all-chats.active::after {
    content: '';
    position: absolute;
    pointer-events: none;
    padding: 2px;
    background: conic-gradient(var(--ring-a), var(--ring-b), var(--ring-a));
    -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    -webkit-mask-composite: xor;
    mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    mask-composite: exclude;
  }

  .network.active .network-avatar::after {
    --ring-a: var(--network-color);
    --ring-b: color-mix(in srgb, var(--network-color) 20%, white);
    inset: -4px;
    border-radius: 50%;
  }

  .all-chats.active::after {
    --ring-a: var(--accent);
    --ring-b: color-mix(in srgb, var(--accent) 20%, white);
    inset: -2px;
    border-radius: calc(var(--radius-md) + 2px);
  }

  .network.active .network-avatar:not(.photo) {
    background: color-mix(in srgb, var(--brand-color) 28%, transparent);
    box-shadow: 0 0 0 1px color-mix(in srgb, var(--network-color) 40%, transparent);
  }

  .network:hover .network-avatar.photo {
    filter: brightness(1.06);
  }

  .network:hover .network-avatar:not(.photo) {
    background: color-mix(in srgb, var(--brand-color) 24%, transparent);
  }

  .divider {
    width: 24px;
    height: 1px;
    background: var(--border);
    margin: 4px 0 6px;
    flex-shrink: 0;
  }

  .badge {
    position: absolute;
    top: 2px;
    right: 2px;
    min-width: 17px;
    height: 17px;
    padding: 0 4px;
    background: var(--accent);
    color: white;
    font-size: 10px;
    font-weight: 700;
    letter-spacing: -0.02em;
    border-radius: var(--radius-full);
    display: flex;
    align-items: center;
    justify-content: center;
    box-shadow: 0 0 0 2px var(--bg-sidebar);
  }

  .status-dot {
    position: absolute;
    bottom: 2px;
    right: 2px;
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: var(--warning);
    border: 2px solid var(--bg-sidebar);
    z-index: 2;
  }

  .status-dot.connecting {
    background: var(--accent);
    animation: pulse 1.5s infinite;
  }

  .status-dot.sleeping {
    background: var(--text-muted);
    opacity: 0.65;
  }

  @keyframes pulse {
    0%, 100% { opacity: 1; }
    50% { opacity: 0.35; }
  }

  @media (prefers-reduced-motion: reduce) {
    .status-dot.connecting {
      animation: none;
    }
  }

  .rail-footer {
    margin-top: auto;
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 6px;
    width: 100%;
    padding-top: 6px;
  }

  .add {
    opacity: 0.55;
    border: 1px dashed var(--border);
    width: 40px;
    height: 40px;
  }

  .settings {
    width: 44px;
    height: 44px;
    opacity: 0.72;
  }

  .update-dot {
    position: absolute;
    top: 3px;
    right: 3px;
    width: 14px;
    height: 14px;
    border-radius: 50%;
    background: var(--accent);
    color: #fff;
    display: flex;
    align-items: center;
    justify-content: center;
  }

  .settings.active {
    opacity: 1;
    background: var(--bg-active);
    color: var(--text);
  }

  .settings.active::before {
    content: '';
    position: absolute;
    left: -8px;
    top: 50%;
    transform: translateY(-50%);
    width: 3px;
    height: 22px;
    border-radius: 0 2px 2px 0;
    background: var(--accent);
  }

  .add:hover,
  .settings:hover {
    opacity: 1;
    border-color: var(--text-muted);
    color: var(--text);
  }

  .network.disabled {
    opacity: 0.45;
  }

  .network.sleeping {
    opacity: 0.7;
  }

  @media (max-width: 639px) {
    .sidebar {
      position: relative;
      width: 100%;
      min-width: unset;
      height: calc(var(--mobile-nav-height) + var(--safe-bottom));
      flex-direction: row;
      align-items: stretch;
      justify-content: center;
      padding: 0 0 var(--safe-bottom);
      gap: 0;
      border-right: none;
      border-top: 1px solid var(--border-subtle);
      flex-shrink: 0;
    }

    .desktop-rail {
      display: none;
    }

    .mobile-tabs {
      display: flex;
      width: 100%;
      align-items: stretch;
      justify-content: space-around;
    }

    .tab-item {
      flex: 1;
      display: flex;
      flex-direction: column;
      align-items: center;
      justify-content: center;
      gap: 3px;
      min-height: 48px;
      min-width: 48px;
      padding: 6px 12px;
      border: none;
      background: transparent;
      color: var(--text-muted);
      cursor: pointer;
      touch-action: manipulation;
      -webkit-tap-highlight-color: transparent;
      transition: color 0.15s ease;
    }

    .tab-item:active {
      background: var(--bg-hover);
    }

    .tab-item.active {
      color: var(--accent);
    }

    .tab-label {
      font-size: 11px;
      font-weight: 600;
      letter-spacing: 0.01em;
      line-height: 1;
    }
  }
</style>
