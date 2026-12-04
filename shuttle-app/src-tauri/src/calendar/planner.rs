//! What the person adds themselves: events, tasks and reminders, once or repeating. Local ones
//! live in `app.sqlite` (so backups carry them); ones saved to a connected calendar are written
//! there and only their tags and desktop alert stay here.
//!
//! Dates and times are wall-clock values in the system time zone: "every day at 09:00" stays at
//! 09:00 across daylight-saving changes.

use super::model::{fmt_instant, parse_instant};
use chrono::{DateTime, Datelike, Duration, NaiveDate, NaiveDateTime, NaiveTime, TimeZone, Utc};
use serde::{Deserialize, Serialize};
use std::collections::HashSet;

pub const KINDS: [&str; 3] = ["event", "task", "reminder"];

pub const MARK_DONE: &str = "done";
pub const MARK_SKIPPED: &str = "skipped";
pub const MARK_ALERTED: &str = "alerted";

/// All-day entries are announced as if they began at this hour.
const ALL_DAY_ALERT_HOUR: u32 = 9;
/// An alert missed by more than this (asleep, switched off) is dropped.
const ALERT_STALE_HOURS: i64 = 12;
pub const MAX_REMIND_BEFORE_MIN: i64 = 7 * 24 * 60;
const MAX_TIMES: usize = 12;
const MAX_PEOPLE: usize = 50;
const MAX_INTERVAL: u32 = 52;
const MAX_DURATION_MIN: u32 = 24 * 60;
/// How far ahead a repeat rule is searched for its first date.
const FIRST_SEARCH_DAYS: i64 = 366 * 5;

#[derive(Debug, Clone, Copy, Default, Serialize, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
pub enum Freq {
    #[default]
    None,
    Daily,
    Weekly,
    Monthly,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct Repeat {
    pub freq: Freq,
    /// Every n weeks or months.
    #[serde(default)]
    pub interval: u32,
    /// 0 = Monday. Daily: the days it happens on (none = all). Weekly: likewise (none = the
    /// start date's).
    #[serde(default)]
    pub weekdays: Vec<u8>,
    /// Monthly: days of the month; -1 is the last day. A month without the day is skipped.
    #[serde(default)]
    pub month_days: Vec<i8>,
    /// Last date it may happen on.
    #[serde(default)]
    pub until: Option<String>,
}

/// Someone from a linked network attached to an entry. Kept on this computer only.
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct TaggedPerson {
    pub account_id: String,
    pub conversation_id: Option<String>,
    pub remote_id: Option<String>,
    pub connector_id: String,
    pub name: String,
}

#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq)]
pub struct EntryDraft {
    /// `event`, `task` or `reminder`.
    pub kind: String,
    pub title: String,
    #[serde(default)]
    pub description: String,
    /// A web address: a meeting link or any page.
    #[serde(default)]
    pub link: String,
    /// Where it happens: an address, or a map link.
    #[serde(default)]
    pub place: String,
    #[serde(default)]
    pub all_day: bool,
    /// `YYYY-MM-DD`: the day, or the day repeating starts.
    pub date: String,
    /// `HH:MM`, one or several per day; empty when all-day.
    #[serde(default)]
    pub times: Vec<String>,
    /// 0 is a moment.
    #[serde(default)]
    pub duration_min: u32,
    #[serde(default)]
    pub repeat: Repeat,
    /// Minutes before the start to notify; `None` for no notification.
    #[serde(default)]
    pub remind_before_min: Option<i64>,
    #[serde(default)]
    pub people: Vec<TaggedPerson>,
}

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct Entry {
    pub id: String,
    #[serde(flatten)]
    pub draft: EntryDraft,
    pub created_at: String,
    pub updated_at: String,
}

/// What stays here of an entry saved to a connected calendar.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
pub struct ExternalLink {
    pub id: String,
    pub calendar_id: String,
    /// The provider's event id, or series id when it repeats.
    pub remote_id: String,
    pub kind: String,
    pub remind_before_min: Option<i64>,
    pub people: Vec<TaggedPerson>,
    pub created_at: String,
}

/// One dated happening of an entry.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Occurrence {
    pub date: NaiveDate,
    pub time: Option<NaiveTime>,
}

impl Occurrence {
    pub fn key(&self) -> String {
        match self.time {
            Some(t) => format!("{}T{}", self.date, t.format("%H:%M")),
            None => self.date.to_string(),
        }
    }

    /// The instant it starts; all-day ones are taken at `all_day_hour`.
    pub fn instant<Z: TimeZone>(&self, zone: &Z, all_day_hour: u32) -> DateTime<Utc> {
        let time = self
            .time
            .unwrap_or_else(|| NaiveTime::from_hms_opt(all_day_hour, 0, 0).unwrap_or_default());
        local_instant(zone, self.date.and_time(time))
    }
}

/// A wall-clock time that a clock change skipped happens an hour later; a repeated one, first.
pub fn local_instant<Z: TimeZone>(zone: &Z, wall: NaiveDateTime) -> DateTime<Utc> {
    zone.from_local_datetime(&wall)
        .earliest()
        .or_else(|| {
            zone.from_local_datetime(&(wall + Duration::hours(1)))
                .earliest()
        })
        .map(|t| t.with_timezone(&Utc))
        .unwrap_or_else(|| wall.and_utc())
}

pub fn parse_date(s: &str) -> Option<NaiveDate> {
    NaiveDate::parse_from_str(s, "%Y-%m-%d").ok()
}

fn parse_time(s: &str) -> Option<NaiveTime> {
    NaiveTime::parse_from_str(s, "%H:%M").ok()
}

fn monday(date: NaiveDate) -> NaiveDate {
    date - Duration::days(date.weekday().num_days_from_monday().into())
}

fn happens_on(repeat: &Repeat, start: NaiveDate, date: NaiveDate) -> bool {
    if date < start {
        return false;
    }
    if repeat
        .until
        .as_deref()
        .and_then(parse_date)
        .is_some_and(|until| date > until)
    {
        return false;
    }
    let every = i64::from(repeat.interval.max(1));
    let weekday = date.weekday().num_days_from_monday() as u8;
    match repeat.freq {
        Freq::None => date == start,
        Freq::Daily => repeat.weekdays.is_empty() || repeat.weekdays.contains(&weekday),
        Freq::Weekly => {
            let weeks = (monday(date) - monday(start)).num_days() / 7;
            let chosen = if repeat.weekdays.is_empty() {
                weekday == start.weekday().num_days_from_monday() as u8
            } else {
                repeat.weekdays.contains(&weekday)
            };
            weeks % every == 0 && chosen
        }
        Freq::Monthly => {
            let months = i64::from(date.year() - start.year()) * 12 + i64::from(date.month())
                - i64::from(start.month());
            let last = date.succ_opt().is_none_or(|next| next.day() == 1);
            let day = date.day() as i8;
            let chosen = if repeat.month_days.is_empty() {
                date.day() == start.day()
            } else {
                repeat.month_days.contains(&day) || (last && repeat.month_days.contains(&-1))
            };
            months % every == 0 && chosen
        }
    }
}

/// Occurrences on the dates `from..to` (end exclusive), in order.
pub fn occurrences(draft: &EntryDraft, from: NaiveDate, to: NaiveDate) -> Vec<Occurrence> {
    let Some(start) = parse_date(&draft.date) else {
        return Vec::new();
    };
    let times: Vec<Option<NaiveTime>> = if draft.all_day {
        vec![None]
    } else {
        draft
            .times
            .iter()
            .filter_map(|t| parse_time(t))
            .map(Some)
            .collect()
    };
    let to = match draft.repeat.freq {
        Freq::None => to.min(start.succ_opt().unwrap_or(start)),
        _ => to,
    };
    let mut date = from.max(start);
    let mut out = Vec::new();
    while date < to {
        if happens_on(&draft.repeat, start, date) {
            out.extend(times.iter().map(|&time| Occurrence { date, time }));
        }
        let Some(next) = date.succ_opt() else { break };
        date = next;
    }
    out
}

/// The first date the entry really happens on.
pub fn first_date(draft: &EntryDraft) -> Option<NaiveDate> {
    let start = parse_date(&draft.date)?;
    (0..FIRST_SEARCH_DAYS)
        .map(|n| start + Duration::days(n))
        .find(|&date| happens_on(&draft.repeat, start, date))
}

fn web_link(raw: &str) -> Result<String, String> {
    let raw = raw.trim();
    if raw.is_empty() {
        return Ok(String::new());
    }
    let full = if raw.contains("://") {
        raw.to_string()
    } else {
        format!("https://{raw}")
    };
    let url = reqwest::Url::parse(&full).map_err(|_| "The link is not a web address")?;
    let web =
        matches!(url.scheme(), "http" | "https") && url.host_str().is_some_and(|h| h.contains('.'));
    if !web {
        return Err("The link is not a web address".into());
    }
    Ok(full)
}

/// Checks and tidies what the form sent.
pub fn validate(mut draft: EntryDraft) -> Result<EntryDraft, String> {
    if !KINDS.contains(&draft.kind.as_str()) {
        return Err("Choose event, task or reminder".into());
    }
    draft.title = draft.title.trim().chars().take(300).collect();
    if draft.title.is_empty() {
        return Err("Give it a title".into());
    }
    draft.description = draft.description.trim().chars().take(8000).collect();
    draft.place = draft.place.trim().chars().take(1000).collect();
    draft.link = web_link(&draft.link)?;
    let start = parse_date(&draft.date).ok_or("Pick a date")?;
    if draft.all_day {
        draft.times.clear();
        draft.duration_min = 0;
    } else {
        let mut times = Vec::new();
        for t in &draft.times {
            times.push(parse_time(t).ok_or("A time is incomplete")?);
        }
        times.sort();
        times.dedup();
        if times.is_empty() {
            return Err("Pick a time".into());
        }
        if times.len() > MAX_TIMES {
            return Err(format!("At most {MAX_TIMES} times a day"));
        }
        draft.times = times
            .iter()
            .map(|t| t.format("%H:%M").to_string())
            .collect();
        draft.duration_min = draft.duration_min.min(MAX_DURATION_MIN);
    }
    let repeat = &mut draft.repeat;
    repeat.interval = repeat.interval.clamp(1, MAX_INTERVAL);
    repeat.weekdays.retain(|&d| d < 7);
    repeat.weekdays.sort_unstable();
    repeat.weekdays.dedup();
    repeat
        .month_days
        .retain(|&d| d == -1 || (1..=31).contains(&d));
    repeat.month_days.sort_unstable();
    repeat.month_days.dedup();
    if !matches!(repeat.freq, Freq::Daily | Freq::Weekly) {
        repeat.weekdays.clear();
    }
    if repeat.freq != Freq::Monthly {
        repeat.month_days.clear();
    }
    if !matches!(repeat.freq, Freq::Weekly | Freq::Monthly) {
        repeat.interval = 1;
    }
    repeat.until = repeat.until.take().filter(|u| !u.is_empty());
    if repeat.freq == Freq::None {
        repeat.until = None;
    } else if let Some(until) = &repeat.until {
        if parse_date(until).ok_or("The end date is incomplete")? < start {
            return Err("It ends before it starts".into());
        }
    }
    if first_date(&draft).is_none() {
        return Err("That repeat never happens before its end date".into());
    }
    if draft
        .remind_before_min
        .is_some_and(|m| !(0..=MAX_REMIND_BEFORE_MIN).contains(&m))
    {
        return Err("The notification is too far ahead".into());
    }
    draft.people.truncate(MAX_PEOPLE);
    Ok(draft)
}

/// Whether an alert for something starting at `start` is due now. Nothing is announced for a
/// start that had already passed when it was saved.
pub fn alert_due(
    start: DateTime<Utc>,
    before_min: i64,
    saved_at: &str,
    now: DateTime<Utc>,
) -> bool {
    let fire = start - Duration::minutes(before_min);
    let saved = parse_instant(saved_at).unwrap_or(now);
    fire <= now
        && now - fire <= Duration::hours(ALERT_STALE_HOURS)
        && start >= saved - Duration::seconds(90)
}

/// The occurrences of `entry` whose notification should go out now.
pub fn due_alerts<Z: TimeZone>(
    entry: &Entry,
    marks: &HashSet<(String, String, String)>,
    zone: &Z,
    now: DateTime<Utc>,
) -> Vec<Occurrence> {
    let Some(before) = entry.draft.remind_before_min else {
        return Vec::new();
    };
    let today = now.with_timezone(zone).date_naive();
    let from = today - Duration::days(2);
    let to = today + Duration::days(MAX_REMIND_BEFORE_MIN / 1440 + 2);
    occurrences(&entry.draft, from, to)
        .into_iter()
        .filter(|o| {
            let key = o.key();
            ![MARK_DONE, MARK_SKIPPED, MARK_ALERTED]
                .iter()
                .any(|state| marks.contains(&(entry.id.clone(), key.clone(), state.to_string())))
                && alert_due(
                    o.instant(zone, ALL_DAY_ALERT_HOUR),
                    before,
                    &entry.updated_at,
                    now,
                )
        })
        .collect()
}

/// An `RRULE` line for the repeat, or `None` for a single date.
pub fn rrule<Z: TimeZone>(draft: &EntryDraft, zone: &Z) -> Option<String> {
    const DAYS: [&str; 7] = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"];
    let repeat = &draft.repeat;
    let days = |list: &[u8]| {
        list.iter()
            .filter_map(|&d| DAYS.get(usize::from(d)).copied())
            .collect::<Vec<_>>()
            .join(",")
    };
    let start_day = parse_date(&draft.date)?.weekday().num_days_from_monday() as u8;
    let mut rule = match repeat.freq {
        Freq::None => return None,
        Freq::Daily if repeat.weekdays.is_empty() || repeat.weekdays.len() == 7 => {
            "FREQ=DAILY".to_string()
        }
        Freq::Daily => format!("FREQ=WEEKLY;BYDAY={}", days(&repeat.weekdays)),
        Freq::Weekly => {
            let chosen = if repeat.weekdays.is_empty() {
                vec![start_day]
            } else {
                repeat.weekdays.clone()
            };
            format!(
                "FREQ=WEEKLY;INTERVAL={};WKST=MO;BYDAY={}",
                repeat.interval.max(1),
                days(&chosen)
            )
        }
        Freq::Monthly => {
            let chosen = if repeat.month_days.is_empty() {
                vec![parse_date(&draft.date)?.day() as i8]
            } else {
                repeat.month_days.clone()
            };
            let list: Vec<String> = chosen.iter().map(i8::to_string).collect();
            format!(
                "FREQ=MONTHLY;INTERVAL={};BYMONTHDAY={}",
                repeat.interval.max(1),
                list.join(",")
            )
        }
    };
    if let Some(until) = repeat.until.as_deref().and_then(parse_date) {
        if draft.all_day {
            rule.push_str(&format!(";UNTIL={}", until.format("%Y%m%d")));
        } else {
            let end = local_instant(zone, until.and_hms_opt(23, 59, 59)?);
            rule.push_str(&format!(";UNTIL={}", end.format("%Y%m%dT%H%M%SZ")));
        }
    }
    Some(format!("RRULE:{rule}"))
}

pub fn stamp() -> String {
    fmt_instant(Utc::now())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn draft(date: &str, repeat: Repeat) -> EntryDraft {
        EntryDraft {
            kind: "task".into(),
            title: "Water the plants".into(),
            date: date.into(),
            times: vec!["18:00".into(), "09:00".into(), "09:00".into()],
            repeat,
            ..Default::default()
        }
    }

    fn dates(draft: &EntryDraft, from: &str, to: &str) -> Vec<String> {
        let mut out: Vec<String> =
            occurrences(draft, parse_date(from).unwrap(), parse_date(to).unwrap())
                .iter()
                .map(|o| o.date.to_string())
                .collect();
        out.dedup();
        out
    }

    fn repeat(freq: Freq) -> Repeat {
        Repeat {
            freq,
            interval: 1,
            ..Default::default()
        }
    }

    #[test]
    fn several_times_a_day_are_sorted_and_not_doubled() {
        let d = validate(draft("2026-12-07", Repeat::default())).unwrap();
        assert_eq!(d.times, ["09:00", "18:00"]);
        let all = occurrences(
            &d,
            parse_date("2026-12-01").unwrap(),
            parse_date("2027-01-01").unwrap(),
        );
        let keys: Vec<String> = all.iter().map(Occurrence::key).collect();
        assert_eq!(keys, ["2026-12-07T09:00", "2026-12-07T18:00"]);
    }

    #[test]
    fn daily_on_chosen_weekdays_until_a_date() {
        // 2026-12-07 is a Monday.
        let d = draft(
            "2026-12-07",
            Repeat {
                weekdays: vec![0, 4],
                until: Some("2026-12-18".into()),
                ..repeat(Freq::Daily)
            },
        );
        assert_eq!(
            dates(&d, "2026-12-01", "2027-01-01"),
            ["2026-12-07", "2026-12-11", "2026-12-14", "2026-12-18"]
        );
    }

    #[test]
    fn every_second_week_on_two_days() {
        let d = draft(
            "2026-12-09",
            Repeat {
                interval: 2,
                weekdays: vec![1, 3],
                ..repeat(Freq::Weekly)
            },
        );
        // Tuesday the 8th is before the start; the week of the 14th is off.
        assert_eq!(
            dates(&d, "2026-12-01", "2027-01-01"),
            ["2026-12-10", "2026-12-22", "2026-12-24"]
        );
        assert_eq!(first_date(&d), parse_date("2026-12-10"));
    }

    #[test]
    fn monthly_by_day_skips_short_months_and_knows_the_last_day() {
        let thirty_first = draft("2027-01-31", repeat(Freq::Monthly));
        assert_eq!(
            dates(&thirty_first, "2027-01-01", "2027-05-01"),
            ["2027-01-31", "2027-03-31"]
        );
        let ends = draft(
            "2027-01-01",
            Repeat {
                month_days: vec![-1, 15],
                ..repeat(Freq::Monthly)
            },
        );
        assert_eq!(
            dates(&ends, "2027-02-01", "2027-03-01"),
            ["2027-02-15", "2027-02-28"]
        );
    }

    #[test]
    fn bad_drafts_are_refused() {
        let ok = draft("2026-12-07", Repeat::default());
        let with = |f: &dyn Fn(&mut EntryDraft)| {
            let mut d = ok.clone();
            f(&mut d);
            validate(d)
        };
        assert!(with(&|d| d.title = "  ".into()).is_err());
        assert!(with(&|d| d.times.clear()).is_err());
        assert!(with(&|d| d.link = "javascript://alert(1)".into()).is_err());
        assert!(with(&|d| d.date = "soon".into()).is_err());
        assert_eq!(
            with(&|d| d.link = "meet.google.com/abc".into())
                .unwrap()
                .link,
            "https://meet.google.com/abc"
        );
    }

    #[test]
    fn an_alert_goes_out_once_and_not_for_the_past() {
        let mut entry = Entry {
            id: "e".into(),
            draft: EntryDraft {
                times: vec!["09:00".into()],
                remind_before_min: Some(10),
                ..draft("2026-12-07", repeat(Freq::Daily))
            },
            created_at: "2026-12-07T08:00:00Z".into(),
            updated_at: "2026-12-07T08:00:00Z".into(),
        };
        let mut marks = HashSet::new();
        let at = |s: &str| parse_instant(s).unwrap();
        let due = |entry: &Entry, marks: &HashSet<_>, now| {
            due_alerts(entry, marks, &Utc, at(now))
                .iter()
                .map(Occurrence::key)
                .collect::<Vec<_>>()
        };
        assert!(due(&entry, &marks, "2026-12-07T08:49:00Z").is_empty());
        assert_eq!(
            due(&entry, &marks, "2026-12-07T08:50:00Z"),
            ["2026-12-07T09:00"]
        );
        marks.insert((
            "e".to_string(),
            "2026-12-07T09:00".to_string(),
            MARK_ALERTED.to_string(),
        ));
        assert!(due(&entry, &marks, "2026-12-07T08:51:00Z").is_empty());
        // Saved after nine: today's has passed, tomorrow's will come.
        entry.updated_at = "2026-12-07T10:00:00Z".into();
        marks.clear();
        assert!(due(&entry, &marks, "2026-12-07T10:01:00Z").is_empty());
        assert_eq!(
            due(&entry, &marks, "2026-12-08T08:55:00Z"),
            ["2026-12-08T09:00"]
        );
    }

    #[test]
    fn repeat_rules_for_a_connected_calendar() {
        let weekdays = draft(
            "2026-12-07",
            Repeat {
                weekdays: vec![0, 2],
                ..repeat(Freq::Daily)
            },
        );
        assert_eq!(
            rrule(&weekdays, &Utc).unwrap(),
            "RRULE:FREQ=WEEKLY;BYDAY=MO,WE"
        );
        let monthly = draft(
            "2026-12-07",
            Repeat {
                interval: 3,
                until: Some("2027-12-31".into()),
                ..repeat(Freq::Monthly)
            },
        );
        assert_eq!(
            rrule(&monthly, &Utc).unwrap(),
            "RRULE:FREQ=MONTHLY;INTERVAL=3;BYMONTHDAY=7;UNTIL=20271231T235959Z"
        );
        assert_eq!(rrule(&draft("2026-12-07", Repeat::default()), &Utc), None);
    }
}
