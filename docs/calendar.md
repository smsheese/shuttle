# Calendar

Your own events, tasks and reminders, and Google calendars from any number of accounts, in one view with the chat reminders, scheduled messages and dated todos. The calendar opens on Week; Month and Agenda are beside it. No account is needed for local entries. What comes next is in [calendar-plan.md](calendar-plan.md).

## Adding entries

**+ Add**, a click on an empty half hour (Week), the `+` above a day, or a click on an empty part of a day (Month) opens the form next to where you clicked.

| Field | Notes |
| --- | --- |
| Type | Event, task or reminder. Tasks and reminders can be marked done |
| Calendar | **Local (this computer)** by default, or any connected calendar you may write to |
| Date, time | All day, or one to twelve times a day, with an optional length |
| Repeat | One time; daily on chosen weekdays; every n weeks on chosen weekdays; every n months on chosen days of the month (or the last day). Optional end date. A month without the chosen day is skipped |
| Notification | None, at the time, or 5 minutes to 1 day before. All-day entries count from 9:00 |
| People | Chats and contacts from every linked network, attached to the entry. Click one later to open the chat |
| Link | Google Meet, Teams, Zoom or any web address; meeting links get a Join button |
| Location | An address or a Google Maps link, with "Open in Maps" |
| Description | Free text |

**Local entries** are kept in `app.sqlite`, so backups include them. They can be edited (a repeating one as a whole) and deleted (one occurrence or all). Times are wall-clock: 09:00 stays 09:00 across daylight-saving changes.

**Saving to a Google calendar** creates the events there (one per time of day), as a Google event even for a task or reminder, marked free. The link goes into the description and the chosen notification becomes the Google popup reminder. Tagged people are **not** sent or invited; the tags and Shuttle's own desktop notification are kept on this computer. It needs a connection, and later changes are made in Google.

**Notifications** come from the core, window open or not, while Shuttle is running. Event notifications keep quiet during quiet hours; tasks and reminders do not. One missed by more than 12 hours is dropped.

## Setting up Google sign-in

Shuttle needs a Google OAuth client. Release builds can carry one; otherwise each person enters their own.

1. In the [Google Cloud console](https://console.cloud.google.com/), create a project and enable the **Google Calendar API**.
2. Configure the OAuth consent screen (External) and add yourself as a test user.
3. Create an OAuth client of type **Desktop app**.
4. Either set `SHUTTLE_GOOGLE_CLIENT_ID` and `SHUTTLE_GOOGLE_CLIENT_SECRET` in `.env` (CI: repository variable `GOOGLE_CLIENT_ID`, secret `GOOGLE_CLIENT_SECRET`), or paste both into **Calendar → Add Google calendar**.

While the consent screen is in **Testing**, Google expires the sign-in after 7 days and the account shows "Sign in again". Publishing the app requires Google's verification.

## How it works

Code: `shuttle-app/src-tauri/src/calendar/` (core) and `shuttle-app/src/lib/calendar/`, `src/lib/components/calendar/` (view).

- **Sign-in** opens the system browser and receives the answer on a one-shot `127.0.0.1` listener, with PKCE and a `state` check. It gives up after 5 minutes.
- **Scopes:** `calendar.events` and `calendar.calendarlist.readonly`, or `calendar.readonly` when "Read-only access" is ticked.
- **Tokens:** the refresh token and client are kept in the OS keyring under `cal-<uuid>`. Access tokens stay in memory.
- **Sync:** each visible calendar is read from 180 days back to 400 days ahead, with repeating events expanded by Google (`singleEvents`). Later reads send the `syncToken`. A `410`, or a window more than 30 days behind, reads the calendar again from scratch.
- **Cadence:** every 2 minutes with the calendar open, 5 with the window shown, 10 when hidden. Turns are measured in wall-clock time, so everything syncs right after sleep. Errors back off from 30 seconds to 30 minutes. A revoked sign-in stops the account until it is signed in again; its local copy stays.
- **Hidden calendars** are not synced. Calendars unticked in Google start hidden.
- **Writing:** only creating events, described above.
- **Chat layer:** reminders (fired ones for 7 days), unsent scheduled messages and open todos with a due date are read from the local databases. Nothing about them is sent anywhere.

## Not there yet

Microsoft, CalDAV and ICS calendars; editing, deleting or replying to Google events from Shuttle; saving to Google while offline; a Day view; notifications for events made outside Shuttle; merging the same meeting across accounts; conflict marks; moving a chat reminder into a calendar.
