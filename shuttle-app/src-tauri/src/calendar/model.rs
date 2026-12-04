//! Provider-neutral calendar records.

use chrono::{DateTime, SecondsFormat, Utc};
use serde::{Deserialize, Serialize};

pub const PROVIDER_GOOGLE: &str = "google";

pub const STATUS_OK: &str = "ok";
pub const STATUS_ERROR: &str = "error";
pub const STATUS_NEEDS_REAUTH: &str = "needs_reauth";

/// One fixed UTC format, so SQL string comparison orders instants correctly.
pub fn fmt_instant(t: DateTime<Utc>) -> String {
    t.to_rfc3339_opts(SecondsFormat::Millis, true)
}

pub fn parse_instant(s: &str) -> Option<DateTime<Utc>> {
    DateTime::parse_from_rfc3339(s)
        .ok()
        .map(|t| t.with_timezone(&Utc))
}

#[derive(Debug, Clone, Serialize)]
pub struct CalendarAccount {
    pub id: String,
    pub provider: String,
    /// The signed-in address.
    pub identity: String,
    pub name: String,
    /// `personal`, `work` or empty.
    pub group_label: String,
    pub status: String,
    pub read_only: bool,
    pub last_sync_at: Option<String>,
    pub last_error: Option<String>,
    pub calendars: Vec<CalendarInfo>,
}

#[derive(Debug, Clone, Serialize)]
pub struct CalendarInfo {
    pub id: String,
    pub account_id: String,
    pub remote_id: String,
    pub name: String,
    /// The person's colour, else the provider's.
    pub color: Option<String>,
    pub access_role: String,
    pub is_primary: bool,
    pub visible: bool,
    pub last_error: Option<String>,
    #[serde(skip)]
    pub sync_cursor: Option<String>,
    #[serde(skip)]
    pub window_start: Option<String>,
    #[serde(skip)]
    pub window_end: Option<String>,
}

impl CalendarInfo {
    pub fn writable(&self, account_read_only: bool) -> bool {
        !account_read_only && matches!(self.access_role.as_str(), "owner" | "writer")
    }
}

/// A calendar as the provider lists it.
#[derive(Debug, Clone, Default)]
pub struct RemoteCalendar {
    pub remote_id: String,
    pub name: String,
    pub color: Option<String>,
    pub access_role: String,
    pub is_primary: bool,
    /// Shown in the provider's own app: the starting visibility here.
    pub selected: bool,
    pub timezone: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct Person {
    pub email: Option<String>,
    pub name: Option<String>,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct Attendee {
    pub email: Option<String>,
    pub name: Option<String>,
    /// `accepted`, `declined`, `tentative` or `needsAction`.
    pub response: Option<String>,
    #[serde(default)]
    pub is_self: bool,
    #[serde(default)]
    pub optional: bool,
}

/// One dated event. Providers hand over repeating events already expanded.
#[derive(Debug, Clone, Default, Serialize, PartialEq)]
pub struct EventRecord {
    pub remote_id: String,
    pub ical_uid: Option<String>,
    /// The repeating series this instance belongs to.
    pub series_id: Option<String>,
    pub status: String,
    pub title: String,
    pub location: Option<String>,
    /// Plain text; provider HTML is stripped on the way in.
    pub description: Option<String>,
    /// Timed events: UTC instants in `fmt_instant` form.
    pub start_utc: Option<String>,
    pub end_utc: Option<String>,
    /// All-day events: floating dates, end exclusive. Never converted between zones.
    pub start_date: Option<String>,
    pub end_date: Option<String>,
    pub all_day: bool,
    pub tzid: Option<String>,
    pub organizer: Option<Person>,
    pub attendees: Vec<Attendee>,
    pub self_response: Option<String>,
    pub join_url: Option<String>,
    pub web_url: Option<String>,
    pub busy: bool,
}

#[derive(Debug, Clone)]
pub enum Change {
    Upsert(Box<EventRecord>),
    /// An event id, or a series id whose instances all go.
    Remove(String),
}

/// The span of time a calendar is kept for locally.
#[derive(Debug, Clone, Copy)]
pub struct Window {
    pub start: DateTime<Utc>,
    pub end: DateTime<Utc>,
}

pub const WINDOW_PAST_DAYS: i64 = 180;
pub const WINDOW_FUTURE_DAYS: i64 = 400;
/// How far the window may lag before a calendar is read again from scratch.
const WINDOW_SLACK_DAYS: i64 = 30;

impl Window {
    pub fn around(now: DateTime<Utc>) -> Self {
        Self {
            start: now - chrono::Duration::days(WINDOW_PAST_DAYS),
            end: now + chrono::Duration::days(WINDOW_FUTURE_DAYS),
        }
    }

    pub fn is_stale(stored_end: Option<&str>, now: DateTime<Utc>) -> bool {
        match stored_end.and_then(parse_instant) {
            Some(end) => end < now + chrono::Duration::days(WINDOW_FUTURE_DAYS - WINDOW_SLACK_DAYS),
            None => true,
        }
    }

    pub fn overlaps(&self, event: &EventRecord) -> bool {
        if event.all_day {
            let first = self.start.date_naive().to_string();
            let last = self.end.date_naive().to_string();
            return event
                .end_date
                .as_deref()
                .is_some_and(|d| d > first.as_str())
                && event
                    .start_date
                    .as_deref()
                    .is_some_and(|d| d <= last.as_str());
        }
        event
            .end_utc
            .as_deref()
            .is_some_and(|t| t >= fmt_instant(self.start).as_str())
            && event
                .start_utc
                .as_deref()
                .is_some_and(|t| t <= fmt_instant(self.end).as_str())
    }
}
