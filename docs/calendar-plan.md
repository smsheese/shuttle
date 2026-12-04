# Unified calendar: implementation plan

Status: written 2026-12-04 against 0.8.0. **In progress:** the `secrets.rs` fix and phase 1 are built (see [calendar.md](calendar.md)); phases 2–6 are not started.

What changed while building phase 1:

- Added early, on request: Month view, local events, tasks and reminders with repeats, tagged people and desktop notifications, and creating (only creating) Google events. Editing Google events, the offline outbox, and notifications for events made elsewhere stay in phases 3 and 4.
- Google expands repeating events itself (`singleEvents=true`), so there is no `recur.rs`, no occurrence table and no new crate. Local expansion arrives with CalDAV and ICS in phase 6. The sync table and data model below describe the earlier idea for Google.
- The provider trait waits for the second provider (phase 2).
- Account management sits in the calendar view's side pane, not in Settings.
- Sleep needs no detection for syncing, because turns are measured in wall-clock time. Alerts (phase 3) will still need it.
- Calendar telemetry is not added yet.

## Goal

One calendar in Shuttle across several Google and Microsoft accounts, personal and work, with Shuttle's chat reminders, todos and scheduled messages in the same view. Google and Microsoft come first, then CalDAV (iCloud, Fastmail, Nextcloud) and ICS subscriptions.

## Summary of the design

- Calendar sync lives in the **Rust core**, not in a Python connector.
- Calendar accounts get their **own tables in their own file**, `calendar/calendar.sqlite`.
- Sign-in opens the **system browser** (OAuth with PKCE and a loopback redirect). There is no Shuttle server.
- Sync **polls for changes**. A desktop app has no public endpoint for webhooks.
- Chat items appear as a **local layer** that never leaves the device. Sending a reminder to Google or Outlook is opt-in per reminder.

## 1. Where the code lives

New module `shuttle-app/src-tauri/src/calendar/`:

| File | Job |
| --- | --- |
| `mod.rs` | Sync scheduler |
| `oauth.rs` | Loopback + PKCE sign-in, reusable later for email OAuth |
| `google.rs`, `graph.rs` | Providers (`caldav.rs`, `ics.rs` later) |
| `recur.rs` | Recurrence expansion |
| `store.rs` | Database |

Why Rust: sync is periodic HTTPS and JSON, so it costs one async task instead of another Python process; it keeps running when the WebView is unloaded; and the connector protocol is built around chats and messages.

Why not rows in `accounts`: that table implies a connector process, a per-account inbox, unread counts and messaging telemetry.

Each provider implements four methods:

```rust
trait CalendarProvider {
    async fn list_calendars(&self, auth: &AuthCtx) -> Result<Vec<RemoteCalendar>>;
    async fn sync(&self, auth: &AuthCtx, cal: &CalState) -> Result<SyncBatch>; // upserts, deletes, cursor, full_resync
    async fn write(&self, auth: &AuthCtx, op: &OutboxOp) -> Result<RemoteEvent>; // create, update, delete, RSVP
    fn capabilities(&self) -> Caps; // write, rsvp, free/busy, expands recurrence
}
```

The WebView never calls a provider, so the content security policy does not change.

## 2. Sign-in

Flow: bind `127.0.0.1:0`, create a PKCE verifier and `state`, open the browser with `open_external`, accept one callback, exchange the code, close the listener (or after 5 minutes). Every connect adds one calendar account, so any number of Google and Microsoft accounts can be added. Connecting the same identity twice offers "Reconnect".

### Google

- "Desktop app" OAuth client, loopback redirect, PKCE. The client secret is optional in the token exchange.
- Scopes: `openid email`, `calendar.events`, `calendar.calendarlist.readonly`. Offer a read-only connect with `calendar.readonly`.
- Read the returned `scope`: a person can untick permissions, and the account must then fall back to read-only.
- While the consent screen is External and in **Testing**, refresh tokens expire after **7 days**, with at most 100 test users. Publishing needs verification: privacy policy, home page on a verified domain, scope justification, demo video.
- Limit of 100 refresh tokens per Google account per client ID. Tokens unused for six months can stop working.

### Microsoft

- One Entra app registration for "any organisational directory and personal Microsoft accounts", authority `/common`, public client, redirect `http://localhost`.
- Delegated scopes: `openid profile email offline_access User.Read Calendars.ReadWrite`. `Calendars.ReadWrite.Shared` later.
- Refresh tokens rotate, so every refresh saves the new one.
- Many work tenants block consent for unverified publishers, or block user consent entirely. Do publisher verification, and show a clear "needs admin approval" screen with the admin consent link.

### Client IDs and token storage

- Ship Shuttle's client IDs, embedded at build time like the Telegram key (`env.rs`, `build.rs`): `SHUTTLE_GOOGLE_CLIENT_ID`, `SHUTTLE_GOOGLE_CLIENT_SECRET`, `SHUTTLE_MS_CLIENT_ID`. Allow bring-your-own under Settings → Calendars → Advanced.
- Store only the refresh token and its client ID, through `secrets.rs`, under `cal-<uuid>`. Access tokens stay in memory.

**Fixed in `secrets.rs`.** Windows Credential Manager caps a secret at 2560 bytes, which as UTF-16 is about 1280 characters, and Microsoft refresh tokens can be longer. A failed keyring write fell back to a file but left the older keyring entry in place, which `load` read first, so a rotated token would have been lost. Long values are now split over several entries and the newer value always wins. On Windows the fallback file is protected only by the access list of the user's profile folder.

## 3. Sync

One scheduler task. For each account: refresh the calendar list (start, every 6 h, opening Settings), sync each enabled calendar, rebuild changed occurrences, re-plan alerts, emit `calendar.changed`.

| Provider | Method |
| --- | --- |
| Google | `events.list` with `singleEvents=false`. The first full sync may use `timeMin`; later calls send `syncToken` without time filters and keep the other parameters the same. `410` clears that calendar and resyncs. |
| Microsoft, primary calendar | `calendarView/delta` over a date window. Restart when the window moves (about monthly) or the token expires. |
| Microsoft, other calendars | v1.0 documents delta only for the primary calendar. Fetch `/me/calendars/{id}/calendarView` for the window and compare `changeKey`. Test whether per-calendar delta works before settling this. |

- **Recurrence.** Google, CalDAV and ICS: store the master with its `RRULE`/`EXDATE`/`RDATE` and time zone, expand locally for −180 to +400 days, apply moved and cancelled instances. Microsoft returns occurrences already expanded.
- **Time zones.** Timed events are UTC text in the `fmt_instant` format; keep the original zone. All-day events are floating dates with an exclusive end and are never converted to UTC. Map Windows zone names from Outlook ICS files with the CLDR table.
- **Cadence.** 2 min with the calendar open, 5 min with the window visible, 10 min hidden, 30 min for calendars that are hidden with alerts off. Immediately after wake or Refresh. Detect wake by wall-clock time jumping well past monotonic time.
- **Errors.** Exponential backoff per account, honouring `Retry-After`. `invalid_grant` marks the account "sign in again" and keeps local data.
- **Offline.** The UI reads only SQLite. Writes queue in an outbox with retries. An ETag conflict re-fetches and asks.

## 4. Other calendar systems

| System | Approach |
| --- | --- |
| iCloud, Fastmail, Nextcloud, generic CalDAV | Discovery, `sync-collection` with a `ctag`/ETag fallback, `PUT` with `If-Match`, app password in the keyring. Self-hosted servers on a LAN address must be allowed. |
| Yahoo | CalDAV with an app password. Test before promising it. |
| Any published calendar (holidays, sports, booking tools) | Read-only ICS / `webcal` subscription, refreshed every 3 h with ETag, 10 MB cap |
| Exchange Server on-premises | Deferred. Needs EWS, probably as an optional sidecar. Microsoft 365 goes through Graph only: EWS blocking in Exchange Online began in October 2026. |

## 5. Data model

New file `calendar/calendar.sqlite`, so a large sync never holds the lock that every chat operation takes on `app.sqlite`. Migrations follow `db/schema.rs`.

| Table | Key columns |
| --- | --- |
| `calendar_accounts` | `id` (`cal-<uuid>`), `provider`, `identity`, `name`, `group_label` (personal/work), `color`, `status`, `read_only`, `granted_scopes`, `last_sync_at`, `last_error`, `backoff_until` |
| `calendars` | `account_id`, `remote_id`, `name`, `remote_color`, `user_color`, `access_role`, `visible`, `alerts`, `sync_cursor`, `window_start`, `window_end` |
| `calendar_events` | `calendar_id`, `remote_id`, `ical_uid`, `master_remote_id`, `original_start`, `status`, `title`, `location`, `description`, `start_utc`/`end_utc`, `start_date`/`end_date`, `all_day`, `tzid`, `recurrence`, `organizer`, `attendees`, `self_rsvp`, `join_url`, `busy`, `reminders`, `etag` |
| `calendar_occurrences` | `event_id`, `occ_key`, start and end, `dedupe_key`; indexed by time range |
| `calendar_alerts` | `event_id`, `occ_key`, `fire_at`, `fired` |
| `calendar_links` | `local_kind` (note/todo/message), `local_id`, `account_id`, `conversation_id`, `message_id`, `calendar_id`, `event_remote_id`, `link_token` |
| `calendar_outbox` | `calendar_id`, `op`, `payload`, `attempts`, `last_error`, `failed` |

Deleting a calendar account removes its rows, outbox entries and keyring item. Deleting a chat account clears its links. Before comparing times across layers, normalise `scheduled_messages.send_at` and validate `chat_todos.due_at`, which are stored as received today.

## 6. Unified view

- **Entry:** a Calendar button in the sidebar and a third mobile tab.
- **Views:** Agenda (default), Day, Week (with work week), Month. A small "Today" strip in the chat side panel.
- **Sources pane:** accounts grouped Personal / Work / Ungrouped, a checkbox and colour per calendar, and local layers for chat reminders, scheduled messages and todos.
- **Event detail:** time and zone, repeat rule, location, Join button, organiser and attendees with RSVP, description (sanitised), "Open in Google/Outlook", "Share to chat", "Open chat", edit and delete when writable.
- **Popovers** open next to the clicked chip, button or message, as `AGENTS.md` requires. `RemindModal.svelte` is centred today; move it to its trigger when it gains the calendar picker.
- **Same meeting in several accounts:** show one chip striped in each calendar's colour, listing each copy and RSVP. Match on iCal UID plus occurrence time. Graph's `iCalUId` differs for every occurrence of a series, so also match on normalised title, start, end and organiser or own address.
- **Conflicts:** computed locally over busy, not declined, timed events after merging.
- **Join links:** provider fields first, then Meet, Teams, Zoom and Webex links found in location or description.
- **No calendar library.** Hand-built Svelte, rendering only the visible range. Date maths, overlap layout, merging and free time go in `src/lib/calendar/` with node tests.

## 7. Connecting chat and calendar

1. **Local layer (no network).** Note reminders, unsent scheduled messages and dated todos show in the calendar. Clicking opens the chat at the message. Dragging a reminder re-arms it.
2. **"Add to calendar" on a reminder.** Off by default, with a calendar picker. The event gets the note text only. The chat name and quoted message are sent only if ticked. A random token on the event links it back; the chat mapping stays on the device.
3. **Two-way rules.** The calendar owns the time: moving the event moves and re-arms the reminder. Shuttle owns the text: edits in Shuttle update the event, edits to text elsewhere are not copied back. Deleting the event keeps the note, marked as unlinked. Deleting the note asks whether to delete the event.
4. **No double desktop alert.** A linked reminder keeps Shuttle's alarm, and Shuttle skips the calendar alert for that event.
5. **"Create event…" on a message.** The editor opens at the message with title and time filled in by a local parser (no AI).
6. **Share into a chat.** Send an event as text with time zone and join link. "Share availability" works out free slots locally and puts them in the draft; it never sends by itself.
7. **Scheduled messages and todos** are never pushed to an external calendar.

## 8. Alerts and tray

- Alerts follow each event's own reminders. One alert per merged meeting. Global and per-calendar switches; quiet hours apply.
- Phones will also ring. Offer "all / only events without a phone reminder / off" for desktop alerts.
- After sleep, summarise missed alerts in one notification.
- Consider replacing the two 20-second loops in `commands.rs` with one scheduler that sleeps until the next due item.
- The reminder loop ignores quiet hours today. Make that a setting.
- Tray menu: "Next: 10:30 Standup" and "Open calendar".

## 9. Privacy, platforms, docs, tests

- **Privacy policy:** list Google, Microsoft, CalDAV and ICS destinations, what each receives, and Google's Limited Use wording. Publish it on the verified domain.
- **Telemetry:** only provider, outcome, duration and count buckets, error category. Never titles, addresses, names or IDs.
- **Platforms:** test sign-in, keyring storage and wake handling on Windows, macOS and Linux. Linux without a Secret Service uses the file fallback; say so in the account row. Tokens are not in backups, so a restore needs sign-in again.
- **Docs:** `calendar.md`, `core.md`, `storage.md`, `roadmap.md`, `README.md`, `PRIVACY.md`, `.env.example`, `CHANGELOG.md`, `ATTRIBUTION.md`.
- **Tests:** recurrence (DST, exceptions, all-day), provider JSON fixtures including `410`, OAuth against a fake loopback server, alert planning, merging, link re-arming; node tests for layout and free time.
- **Licences:** check new crates (recurrence, iCalendar, time zones) against `licensing.md` before adding them.

## 10. Phases

Estimates assume one developer who knows the code.

| Phase | Content | Effort | Done when |
| --- | --- | --- | --- |
| **0. Setup** | Cloud registrations, privacy page, `secrets.rs` fix | days of work, weeks of waiting | Test clients sign in; verification submitted |
| **1. Google read-only** | Module, database, OAuth, sync, recurrence, Settings, Agenda and Week, colours, groups, local chat layer | 3–3.5 weeks | Two Google accounts show correctly; phone changes appear within 5 min; hidden-window RSS grows under 5 MB |
| **2. Microsoft and unified view** | Graph, Day and Month, event detail, merging, join links, conflicts | 2 weeks | A personal and a work account sync; a shared meeting shows once |
| **3. Alerts and tray** | Alerts, quiet hours, wake handling, tray | 1 week | Alerts fire on time with the window unloaded; no burst after wake |
| **4. Writing** | Create, edit, delete, RSVP, outbox | 1.5–2 weeks | Offline edits apply on reconnect; conflicts ask |
| **5. Chat linking** | Add to calendar, two-way time sync, create from message, share event and availability | 2 weeks | Moving a reminder's event in Google re-arms it in Shuttle |
| **6. CalDAV and ICS** | Providers and app-password forms | 2 weeks | iCloud, Fastmail and Nextcloud read and write; an ICS feed updates |

Total: about 12–13 weeks of work.

## What the owner has to do (phase 0)

1. **Google Cloud:** create a project, enable the Calendar API, configure the External consent screen, verify the domain, create a Desktop client, submit verification. Check there how each scope is classified.
2. **Microsoft Entra:** register the app as above, allow public client flows, set the publisher domain, join the Microsoft AI Cloud Partner Program and complete publisher verification.
3. Publish the privacy policy and terms pages.
4. Add the client IDs to CI secrets.

## Decisions to confirm

| Question | Proposed default |
| --- | --- |
| Rust core or Python connector | Rust |
| Ship client IDs or require your own | Ship, with override |
| Request write access from the first connect | Yes, with a read-only option, so verification happens once |
| Reminders to external calendars | Opt-in per reminder, note text only |
| Desktop event alerts | On, merged, respecting quiet hours |
| ICS subscriptions earlier than phase 6 | No; cheap to move to phase 2 if wanted |
| Exchange Server on-premises | Defer |

## Risks and open checks

- Google verification can take weeks and block public release; testing works meanwhile with weekly sign-in.
- Some employers will not allow the Microsoft app without an administrator.
- Not yet verified: Google's sensitivity tier for each scope (a restricted tier would add a paid security assessment), per-calendar Graph delta on v1.0, how Graph reports all-day events with a UTC preference, merge matching across Google and Microsoft, Yahoo CalDAV, provider quotas.

## References

- [Google: events.list](https://developers.google.com/workspace/calendar/api/v3/reference/events/list), [sync guide](https://developers.google.com/workspace/calendar/api/guides/sync), [scopes](https://developers.google.com/workspace/calendar/api/auth)
- [Google: OAuth](https://developers.google.com/identity/protocols/oauth2), [desktop apps](https://developers.google.com/identity/protocols/oauth2/native-app)
- [Graph: event delta](https://learn.microsoft.com/en-us/graph/api/event-delta?view=graph-rest-1.0), [calendar view sync](https://learn.microsoft.com/en-us/graph/delta-query-events), [event resource](https://learn.microsoft.com/en-us/graph/api/resources/event?view=graph-rest-1.0)
- [EWS retirement in Exchange Online](https://techcommunity.microsoft.com/blog/exchange/exchange-online-ews-your-time-is-almost-up/4492361)
