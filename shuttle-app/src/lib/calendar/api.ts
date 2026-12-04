/** Calendar commands. In a plain browser (no Tauri) there is nothing to read. */
import { invoke } from '@tauri-apps/api/core';
import { isTauri } from '$lib/mock';
import type { Conversation } from '$lib/types';
import type {
  CalendarAccount,
  CalendarGroup,
  CalendarItem,
  CalendarLayers,
  CalendarRange,
  Entry,
  EntryDraft,
  EventDetail,
} from './types';

export async function calendarSetup(): Promise<{ google_builtin: boolean }> {
  return isTauri() ? invoke('calendar_setup') : { google_builtin: false };
}

export async function calendarAccounts(): Promise<CalendarAccount[]> {
  return isTauri() ? invoke('calendar_accounts') : [];
}

export async function connectGoogleCalendar(options: {
  readOnly: boolean;
  clientId?: string;
  clientSecret?: string;
  /** Signing an existing account in again. */
  accountId?: string;
}): Promise<string> {
  if (!isTauri()) throw new Error('Calendar sign-in needs the desktop app.');
  return invoke('calendar_connect_google', {
    readOnly: options.readOnly,
    clientId: options.clientId,
    clientSecret: options.clientSecret,
    accountId: options.accountId,
  });
}

export async function cancelCalendarConnect(): Promise<void> {
  if (isTauri()) await invoke('calendar_cancel_connect');
}

export async function updateCalendarAccount(
  accountId: string,
  patch: { name?: string; groupLabel?: CalendarGroup }
): Promise<void> {
  if (isTauri()) await invoke('calendar_update_account', { accountId, ...patch });
}

export async function removeCalendarAccount(accountId: string): Promise<void> {
  if (isTauri()) await invoke('calendar_remove_account', { accountId });
}

export async function setCalendarPrefs(
  accountId: string,
  calendarId: string,
  patch: { visible?: boolean; color?: string }
): Promise<void> {
  if (isTauri()) await invoke('calendar_set_prefs', { accountId, calendarId, ...patch });
}

export async function syncCalendarsNow(): Promise<void> {
  if (isTauri()) await invoke('calendar_sync_now');
}

export async function setCalendarViewOpen(open: boolean): Promise<void> {
  if (isTauri()) await invoke('calendar_set_view_open', { open });
}

export async function calendarItems(
  range: CalendarRange,
  layers: CalendarLayers
): Promise<CalendarItem[]> {
  return isTauri() ? invoke('calendar_items', { range, layers }) : [];
}

export async function calendarEvent(eventId: string): Promise<EventDetail> {
  return invoke('calendar_event', { eventId });
}

export async function calendarConversation(conversationId: string): Promise<Conversation> {
  return invoke('calendar_conversation', { conversationId });
}

export async function calendarEntry(entryId: string): Promise<Entry> {
  return invoke('calendar_entry', { entryId });
}

/** Saves here (new, or replacing `entryId`), or as new events in the calendar `calendarId`. */
export async function saveCalendarEntry(
  draft: EntryDraft,
  target: { entryId?: string; calendarId?: string } = {}
): Promise<void> {
  if (!isTauri()) throw new Error('Saving needs the desktop app.');
  await invoke('calendar_save_entry', {
    draft,
    entryId: target.entryId,
    calendarId: target.calendarId,
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  });
}

/** One occurrence, or without it the whole entry. */
export async function deleteCalendarEntry(entryId: string, occurrence?: string): Promise<void> {
  if (isTauri()) await invoke('calendar_delete_entry', { entryId, occurrence });
}

export async function markCalendarEntryDone(
  entryId: string,
  occurrence: string,
  done: boolean
): Promise<void> {
  if (isTauri()) await invoke('calendar_mark_done', { entryId, occurrence, done });
}
