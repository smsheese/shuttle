export interface CalendarInfo {
  id: string;
  account_id: string;
  remote_id: string;
  name: string;
  color: string | null;
  access_role: string;
  is_primary: boolean;
  visible: boolean;
  last_error: string | null;
}

export type CalendarGroup = '' | 'personal' | 'work';

export interface CalendarAccount {
  id: string;
  provider: 'google';
  identity: string;
  name: string;
  group_label: CalendarGroup;
  status: 'ok' | 'error' | 'needs_reauth';
  read_only: boolean;
  last_sync_at: string | null;
  last_error: string | null;
  calendars: CalendarInfo[];
}

export type ItemSource = 'event' | 'entry' | 'reminder' | 'scheduled' | 'todo';

export type EntryKind = 'event' | 'task' | 'reminder';

export type Frequency = 'none' | 'daily' | 'weekly' | 'monthly';

export interface Repeat {
  freq: Frequency;
  /** Every n weeks or months. */
  interval: number;
  /** 0 = Monday. */
  weekdays: number[];
  /** Days of the month; -1 is the last. */
  month_days: number[];
  until: string | null;
}

/** Someone from a linked network attached to an entry. Stays on this computer. */
export interface TaggedPerson {
  account_id: string;
  conversation_id: string | null;
  remote_id: string | null;
  connector_id: string;
  name: string;
}

export interface EntryDraft {
  kind: EntryKind;
  title: string;
  description: string;
  link: string;
  place: string;
  all_day: boolean;
  /** `YYYY-MM-DD`. */
  date: string;
  /** `HH:MM`, one or several per day. */
  times: string[];
  duration_min: number;
  repeat: Repeat;
  remind_before_min: number | null;
  people: TaggedPerson[];
}

export interface Entry extends EntryDraft {
  id: string;
}

export interface CalendarItem {
  id: string;
  source: ItemSource;
  title: string;
  /** Timed items: instants. A reminder starts and ends at the same moment. */
  start: string | null;
  end: string | null;
  all_day: boolean;
  /** All-day items: local dates, end exclusive. */
  start_date: string | null;
  end_date: string | null;
  color: string | null;
  calendar_id: string | null;
  calendar_name: string | null;
  location: string | null;
  join_url: string | null;
  busy: boolean;
  response: string | null;
  tentative: boolean;
  done: boolean;
  failed: boolean;
  conversation_id: string | null;
  chat_title: string | null;
  message_id: string | null;
  kind: EntryKind | null;
  entry_id: string | null;
  occurrence: string | null;
  repeats: boolean;
}

export interface CalendarPerson {
  email: string | null;
  name: string | null;
}

export interface CalendarAttendee extends CalendarPerson {
  response: string | null;
  is_self: boolean;
  optional: boolean;
}

export interface EventDetail {
  item: CalendarItem;
  account_id: string;
  account_name: string;
  description: string | null;
  organizer: CalendarPerson | null;
  attendees: CalendarAttendee[];
  web_url: string | null;
  timezone: string | null;
  repeats: boolean;
  people: TaggedPerson[];
}

export interface CalendarRange {
  start: string;
  end: string;
  start_date: string;
  end_date: string;
}

export interface CalendarLayers {
  entries: boolean;
  reminders: boolean;
  scheduled: boolean;
  todos: boolean;
}
