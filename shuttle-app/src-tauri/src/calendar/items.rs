//! The unified view: provider events together with the chat items that carry a time. The chat
//! items are read from the local databases and go nowhere.

use super::google::meeting_link;
use super::model::*;
use super::planner::{self, Entry, ExternalLink, TaggedPerson, MARK_DONE, MARK_SKIPPED};
use super::store::StoredEvent;
use crate::db::{Database, DbError};
use crate::models::{ChatNote, ChatTodo, ScheduledMessage};
use chrono::{DateTime, Duration, Local, NaiveDate, TimeZone, Utc};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;

/// Fired reminders stay in view, dimmed, for this long.
const FIRED_KEPT_DAYS: i64 = 7;

#[derive(Debug, Clone, Deserialize)]
pub struct Range {
    pub start: String,
    pub end: String,
    /// The same span as the viewer's local dates, end exclusive, for all-day items.
    pub start_date: String,
    pub end_date: String,
}

#[derive(Debug, Clone, Copy, Default, Deserialize)]
pub struct Layers {
    /// Entries added in Shuttle.
    #[serde(default)]
    pub entries: bool,
    pub reminders: bool,
    pub scheduled: bool,
    pub todos: bool,
}

#[derive(Debug, Clone, Default, Serialize)]
pub struct CalendarItem {
    pub id: String,
    /// `event`, `entry`, `reminder`, `scheduled` or `todo`.
    pub source: &'static str,
    pub title: String,
    pub start: Option<String>,
    pub end: Option<String>,
    pub all_day: bool,
    pub start_date: Option<String>,
    pub end_date: Option<String>,
    pub color: Option<String>,
    pub calendar_id: Option<String>,
    pub calendar_name: Option<String>,
    pub location: Option<String>,
    pub join_url: Option<String>,
    pub busy: bool,
    pub response: Option<String>,
    pub tentative: bool,
    /// Already fired.
    pub done: bool,
    /// A scheduled message that could not be sent.
    pub failed: bool,
    pub conversation_id: Option<String>,
    pub chat_title: Option<String>,
    pub message_id: Option<String>,
    /// Entries only: `event`, `task` or `reminder`.
    pub kind: Option<String>,
    pub entry_id: Option<String>,
    pub occurrence: Option<String>,
    pub repeats: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct EventDetail {
    pub item: CalendarItem,
    pub account_id: String,
    pub account_name: String,
    pub description: Option<String>,
    pub organizer: Option<Person>,
    pub attendees: Vec<Attendee>,
    pub web_url: Option<String>,
    pub timezone: Option<String>,
    pub repeats: bool,
    /// Tagged in Shuttle when the event was created here.
    pub people: Vec<TaggedPerson>,
}

pub fn event_item(stored: &StoredEvent) -> CalendarItem {
    let e = &stored.event;
    CalendarItem {
        id: stored.id.clone(),
        source: "event",
        title: e.title.clone(),
        start: e.start_utc.clone(),
        end: e.end_utc.clone(),
        all_day: e.all_day,
        start_date: e.start_date.clone(),
        end_date: e.end_date.clone(),
        color: stored.color.clone(),
        calendar_id: Some(stored.calendar_id.clone()),
        calendar_name: Some(stored.calendar_name.clone()),
        location: e.location.clone(),
        join_url: e.join_url.clone(),
        busy: e.busy,
        response: e.self_response.clone(),
        tentative: e.status == "tentative",
        ..Default::default()
    }
}

pub fn event_detail(stored: StoredEvent, links: &[ExternalLink]) -> EventDetail {
    let people = links
        .iter()
        .find(|l| {
            l.calendar_id == stored.calendar_id
                && (l.remote_id == stored.event.remote_id
                    || Some(&l.remote_id) == stored.event.series_id.as_ref())
        })
        .map(|l| l.people.clone())
        .unwrap_or_default();
    EventDetail {
        people,
        item: event_item(&stored),
        account_id: stored.account_id,
        account_name: stored.account_name,
        description: stored.event.description,
        organizer: stored.event.organizer,
        attendees: stored.event.attendees,
        web_url: stored.event.web_url,
        timezone: stored.event.tzid,
        repeats: stored.event.series_id.is_some(),
    }
}

struct Span {
    start: DateTime<Utc>,
    end: DateTime<Utc>,
}

impl Span {
    fn has(&self, t: DateTime<Utc>) -> bool {
        t >= self.start && t < self.end
    }
}

fn point(source: &'static str, id: &str, title: String, at: DateTime<Utc>) -> CalendarItem {
    CalendarItem {
        id: format!("{source}:{id}"),
        source,
        title,
        start: Some(fmt_instant(at)),
        end: Some(fmt_instant(at)),
        ..Default::default()
    }
}

fn first_line(s: &str) -> Option<String> {
    s.lines()
        .map(str::trim)
        .find(|l| !l.is_empty())
        .map(|l| l.chars().take(140).collect())
}

fn reminder_item(note: ChatNote, span: &Span, now: DateTime<Utc>) -> Option<CalendarItem> {
    let at = note.fire_at.as_deref().and_then(parse_instant)?;
    if !span.has(at) || (note.fired && at < now - Duration::days(FIRED_KEPT_DAYS)) {
        return None;
    }
    let title = first_line(&note.body)
        .or_else(|| note.message_snippet.as_deref().and_then(first_line))
        .unwrap_or_else(|| "Reminder".into());
    Some(CalendarItem {
        done: note.fired,
        conversation_id: Some(note.conversation_id),
        message_id: note.message_id,
        ..point("reminder", &note.id, title, at)
    })
}

fn scheduled_item(msg: ScheduledMessage, span: &Span) -> Option<CalendarItem> {
    let at = parse_instant(&msg.send_at)?;
    if msg.sent || !span.has(at) {
        return None;
    }
    let title = first_line(&msg.body).unwrap_or_else(|| "Scheduled message".into());
    Some(CalendarItem {
        failed: msg.failed,
        conversation_id: Some(msg.dest_conversation_id),
        ..point("scheduled", &msg.id, title, at)
    })
}

/// A todo is due at an instant, or on a plain date.
fn todo_item(todo: ChatTodo, span: &Span, range: &Range) -> Option<CalendarItem> {
    let due = todo.due_at.as_deref()?;
    let title = first_line(&todo.body).unwrap_or_else(|| "Todo".into());
    let item = match parse_instant(due) {
        Some(at) => span.has(at).then(|| point("todo", &todo.id, title, at))?,
        None => {
            let date = NaiveDate::parse_from_str(due, "%Y-%m-%d").ok()?;
            let day = date.to_string();
            if day < range.start_date || day >= range.end_date {
                return None;
            }
            CalendarItem {
                id: format!("todo:{}", todo.id),
                source: "todo",
                title,
                all_day: true,
                end_date: Some(date.succ_opt()?.to_string()),
                start_date: Some(day),
                ..Default::default()
            }
        }
    };
    Some(CalendarItem {
        conversation_id: Some(todo.conversation_id),
        message_id: todo.message_id,
        ..item
    })
}

/// The occurrences of one entry that fall in the range.
fn entry_items<Z: TimeZone>(
    entry: &Entry,
    marks: &HashSet<(String, String, String)>,
    span: &Span,
    range: &Range,
    zone: &Z,
) -> Vec<CalendarItem> {
    let (Some(first), Some(after)) = (
        planner::parse_date(&range.start_date),
        planner::parse_date(&range.end_date),
    ) else {
        return Vec::new();
    };
    let d = &entry.draft;
    // A day earlier, for something that runs past midnight.
    planner::occurrences(d, first - Duration::days(1), after)
        .into_iter()
        .filter_map(|o| {
            let key = o.key();
            let marked =
                |state: &str| marks.contains(&(entry.id.clone(), key.clone(), state.to_string()));
            if marked(MARK_SKIPPED) {
                return None;
            }
            let mut item = CalendarItem {
                id: format!("entry:{}@{key}", entry.id),
                source: "entry",
                title: d.title.clone(),
                kind: Some(d.kind.clone()),
                entry_id: Some(entry.id.clone()),
                occurrence: Some(key.clone()),
                repeats: d.repeat.freq != planner::Freq::None,
                location: Some(d.place.clone()).filter(|p| !p.is_empty()),
                join_url: meeting_link(&d.link),
                busy: d.kind == "event",
                done: marked(MARK_DONE),
                ..Default::default()
            };
            if d.all_day {
                let day = o.date.to_string();
                if day < range.start_date || day >= range.end_date {
                    return None;
                }
                item.all_day = true;
                item.end_date = o.date.succ_opt().map(|n| n.to_string());
                item.start_date = Some(day);
            } else {
                let start = o.instant(zone, 0);
                let end = start + Duration::minutes(d.duration_min.into());
                if start >= span.end || (end <= span.start && start < span.start) {
                    return None;
                }
                item.start = Some(fmt_instant(start));
                item.end = Some(fmt_instant(end));
            }
            Some(item)
        })
        .collect()
}

pub fn local_items(
    db: &Database,
    range: &Range,
    layers: Layers,
    now: DateTime<Utc>,
) -> Result<Vec<CalendarItem>, DbError> {
    let (Some(start), Some(end)) = (parse_instant(&range.start), parse_instant(&range.end)) else {
        return Err(DbError::InvalidInput(
            "calendar range is not a date-time".into(),
        ));
    };
    let span = Span { start, end };
    let mut items = Vec::new();
    if layers.entries {
        let marks = db.planner_marks()?;
        for entry in db.planner_entries()? {
            items.extend(entry_items(&entry, &marks, &span, range, &Local));
        }
    }
    if layers.reminders {
        items.extend(
            db.timed_notes()?
                .into_iter()
                .filter_map(|n| reminder_item(n, &span, now)),
        );
    }
    if layers.scheduled {
        items.extend(
            db.list_scheduled_messages(false)?
                .into_iter()
                .filter_map(|m| scheduled_item(m, &span)),
        );
    }
    if layers.todos {
        items.extend(
            db.dated_todos()?
                .into_iter()
                .filter_map(|t| todo_item(t, &span, range)),
        );
    }
    for item in &mut items {
        item.chat_title = item
            .conversation_id
            .as_deref()
            .and_then(|id| db.get_conversation(id).ok())
            .map(|c| c.title);
    }
    Ok(items)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn span() -> (Span, Range) {
        let range = Range {
            start: "2026-12-07T00:00:00Z".into(),
            end: "2026-12-14T00:00:00Z".into(),
            start_date: "2026-12-07".into(),
            end_date: "2026-12-14".into(),
        };
        let span = Span {
            start: parse_instant(&range.start).unwrap(),
            end: parse_instant(&range.end).unwrap(),
        };
        (span, range)
    }

    fn note(fire_at: &str, fired: bool) -> ChatNote {
        ChatNote {
            id: "n".into(),
            conversation_id: "c".into(),
            account_id: "a".into(),
            body: "\nCall back\nabout the quote".into(),
            message_id: Some("m".into()),
            message_snippet: None,
            fire_at: Some(fire_at.into()),
            kind: Some("alarm".into()),
            fired,
            created_at: String::new(),
        }
    }

    #[test]
    fn reminders_in_range_link_back_to_their_chat() {
        let (span, _) = span();
        let now = parse_instant("2026-12-30T00:00:00Z").unwrap();
        let item = reminder_item(note("2026-12-08T10:00:00.000Z", false), &span, now).unwrap();
        assert_eq!(item.title, "Call back");
        assert_eq!(item.conversation_id.as_deref(), Some("c"));
        assert_eq!(item.message_id.as_deref(), Some("m"));
        assert!(reminder_item(note("2026-12-20T10:00:00.000Z", false), &span, now).is_none());
        assert!(reminder_item(note("2026-12-08T10:00:00.000Z", true), &span, now).is_none());
    }

    #[test]
    fn a_repeating_entry_fills_the_range_without_skipped_days() {
        let (span, range) = span();
        let entry = Entry {
            id: "e".into(),
            draft: planner::EntryDraft {
                kind: "task".into(),
                title: "Pills".into(),
                date: "2026-12-01".into(),
                times: vec!["08:00".into(), "20:00".into()],
                link: "https://meet.google.com/abc".into(),
                repeat: planner::Repeat {
                    freq: planner::Freq::Daily,
                    ..Default::default()
                },
                ..Default::default()
            },
            created_at: String::new(),
            updated_at: String::new(),
        };
        let mark = |key: &str, state: &str| ("e".to_string(), key.to_string(), state.to_string());
        let marks = HashSet::from([
            mark("2026-12-07T08:00", MARK_SKIPPED),
            mark("2026-12-07T20:00", MARK_DONE),
        ]);
        let items = entry_items(&entry, &marks, &span, &range, &Utc);
        assert_eq!(items.len(), 7 * 2 - 1);
        assert_eq!(items[0].id, "entry:e@2026-12-07T20:00");
        assert!(items[0].done && items[0].join_url.is_some());
    }

    #[test]
    fn a_dated_todo_is_an_all_day_item() {
        let (span, range) = span();
        let todo = |due: &str| ChatTodo {
            id: "t".into(),
            conversation_id: "c".into(),
            account_id: "a".into(),
            body: "Pay".into(),
            due_at: Some(due.into()),
            done: false,
            created_at: String::new(),
            message_id: None,
            message_snippet: None,
        };
        let item = todo_item(todo("2026-12-13"), &span, &range).unwrap();
        assert!(item.all_day);
        assert_eq!(item.end_date.as_deref(), Some("2026-12-14"));
        assert!(todo_item(todo("2026-12-14"), &span, &range).is_none());
        assert!(todo_item(todo("soon"), &span, &range).is_none());
    }
}
