//! Desktop notifications for entries the person added: local ones, and ones they saved to a
//! connected calendar from Shuttle. Runs in the core, so a hidden window changes nothing.

use super::planner::{self, local_instant, parse_date, MARK_ALERTED};
use super::store::{CalendarStore, StoredEvent};
use crate::config::ConfigStore;
use crate::connectors::AppEvent;
use crate::db::{Database, DbError};
use crate::notifications;
use chrono::{DateTime, Local, TimeZone, Utc};
use std::sync::Arc;
use std::time::Duration;
use tauri::{AppHandle, Emitter};

const TICK: Duration = Duration::from_secs(20);

#[derive(Debug, Clone, PartialEq)]
pub struct Alert {
    /// With `occurrence`, what marks it as announced.
    pub id: String,
    pub occurrence: String,
    /// Events keep quiet during quiet hours; tasks and reminders were asked for by the minute.
    pub is_event: bool,
    pub title: String,
    pub body: String,
}

fn body<Z: TimeZone>(kind: &str, start: DateTime<Utc>, all_day: bool, zone: &Z) -> String
where
    Z::Offset: std::fmt::Display,
{
    let kind = match kind {
        "task" => "Task",
        "reminder" => "Reminder",
        _ => "Event",
    };
    let when = start.with_timezone(zone);
    if all_day {
        format!("{kind} · {} · all day", when.format("%a %-d %b"))
    } else {
        format!("{kind} · {}", when.format("%a %-d %b, %H:%M"))
    }
}

fn event_start<Z: TimeZone>(stored: &StoredEvent, zone: &Z) -> Option<DateTime<Utc>> {
    let e = &stored.event;
    match &e.start_date {
        Some(date) if e.all_day => {
            Some(local_instant(zone, parse_date(date)?.and_hms_opt(9, 0, 0)?))
        }
        _ => e.start_utc.as_deref().and_then(super::model::parse_instant),
    }
}

pub fn due<Z: TimeZone>(
    db: &Database,
    store: &CalendarStore,
    zone: &Z,
    now: DateTime<Utc>,
) -> Result<Vec<Alert>, DbError>
where
    Z::Offset: std::fmt::Display,
{
    let marks = db.planner_marks()?;
    let mut out = Vec::new();
    for entry in db.planner_entries()? {
        for occurrence in planner::due_alerts(&entry, &marks, zone, now) {
            out.push(Alert {
                id: entry.id.clone(),
                occurrence: occurrence.key(),
                is_event: entry.draft.kind == "event",
                title: entry.draft.title.clone(),
                body: body(
                    &entry.draft.kind,
                    occurrence.instant(zone, 9),
                    entry.draft.all_day,
                    zone,
                ),
            });
        }
    }
    for link in db.planner_links()? {
        let Some(before) = link.remind_before_min else {
            continue;
        };
        // The synced copy decides the time, so a change made in the other app is followed.
        let events = store.events_for_remote(&link.calendar_id, &link.remote_id)?;
        for stored in events {
            let Some(start) = event_start(&stored, zone) else {
                continue;
            };
            let key = super::model::fmt_instant(start);
            if marks.contains(&(link.id.clone(), key.clone(), MARK_ALERTED.to_string()))
                || !planner::alert_due(start, before, &link.created_at, now)
            {
                continue;
            }
            out.push(Alert {
                id: link.id.clone(),
                occurrence: key,
                is_event: link.kind == "event",
                body: body(&link.kind, start, stored.event.all_day, zone),
                title: stored.event.title,
            });
        }
    }
    Ok(out)
}

pub async fn run(
    app: AppHandle,
    db: Arc<Database>,
    config: Arc<ConfigStore>,
    store: Arc<super::CalendarService>,
) {
    let mut interval = tokio::time::interval(TICK);
    loop {
        interval.tick().await;
        let alerts = match due(&db, &store.store, &Local, Utc::now()) {
            Ok(a) => a,
            Err(e) => {
                tracing::warn!("calendar alerts: {e}");
                continue;
            }
        };
        let cfg = config.get().notifications;
        let quiet = !cfg.enabled || notifications::in_quiet_hours(&cfg);
        for alert in alerts {
            // Marked first: a notification repeated every tick is worse than one lost.
            if db
                .set_planner_mark(&alert.id, &alert.occurrence, MARK_ALERTED, true)
                .is_err()
            {
                continue;
            }
            if !(alert.is_event && quiet) {
                notifications::notify(&alert.title, &alert.body);
            }
            let _ = app.emit(
                "shuttle-event",
                AppEvent {
                    kind: "calendar.alert".into(),
                    payload: serde_json::json!({ "id": alert.id }),
                },
            );
        }
    }
}
