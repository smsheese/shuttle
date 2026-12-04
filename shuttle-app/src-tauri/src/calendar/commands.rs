//! Tauri commands for the calendar view.

use super::items::{self, CalendarItem, EventDetail, Layers, Range};
use super::model::{fmt_instant, parse_instant, CalendarAccount};
use super::planner::{self, Entry, EntryDraft, ExternalLink};
use super::OAuthClient;
use crate::commands::AppState;
use crate::models::Conversation;
use chrono::Utc;
use serde::Serialize;
use tauri::{AppHandle, State};
use tauri_plugin_opener::OpenerExt;

fn text<E: ToString>(e: E) -> String {
    e.to_string()
}

#[derive(Serialize)]
pub struct CalendarSetup {
    /// This build carries its own Google client, so nobody has to type one in.
    pub google_builtin: bool,
}

#[tauri::command]
pub fn calendar_setup() -> CalendarSetup {
    CalendarSetup {
        google_builtin: crate::env::google_oauth_client().is_some(),
    }
}

#[tauri::command]
pub fn calendar_accounts(state: State<'_, AppState>) -> Result<Vec<CalendarAccount>, String> {
    state.calendar.store.accounts().map_err(text)
}

fn filled(value: Option<String>) -> Option<String> {
    value
        .map(|v| v.trim().to_string())
        .filter(|v| !v.is_empty())
}

/// Opens Google's sign-in in the system browser and waits for it. The client is the one typed
/// in, else the one `account_id` signed in with before, else this build's own.
#[tauri::command]
pub async fn calendar_connect_google(
    app: AppHandle,
    state: State<'_, AppState>,
    read_only: bool,
    client_id: Option<String>,
    client_secret: Option<String>,
    account_id: Option<String>,
) -> Result<String, String> {
    let typed = filled(client_id).map(|id| OAuthClient {
        id,
        secret: filled(client_secret),
    });
    let previous = account_id.and_then(|account| {
        let saved = crate::secrets::load(state.connectors.data_dir(), &account);
        Some(OAuthClient {
            id: saved["client_id"].as_str()?.to_string(),
            secret: saved["client_secret"].as_str().map(str::to_string),
        })
    });
    let client = typed
        .or(previous)
        .or_else(|| {
            crate::env::google_oauth_client().map(|(id, secret)| OAuthClient { id, secret })
        })
        .ok_or("Enter a Google OAuth client ID first.")?;
    let calendar = state.calendar.clone();
    calendar
        .connect_google(client, read_only, |url| {
            app.opener()
                .open_url(url, None::<&str>)
                .map_err(|e| format!("Could not open the browser: {e}"))
        })
        .await
}

#[tauri::command]
pub fn calendar_cancel_connect(state: State<'_, AppState>) {
    state.calendar.cancel_connect();
}

#[tauri::command]
pub fn calendar_update_account(
    state: State<'_, AppState>,
    account_id: String,
    name: Option<String>,
    group_label: Option<String>,
) -> Result<(), String> {
    if group_label
        .as_deref()
        .is_some_and(|g| !["", "personal", "work"].contains(&g))
    {
        return Err("Unknown calendar group".into());
    }
    state
        .calendar
        .store
        .update_account(&account_id, filled(name).as_deref(), group_label.as_deref())
        .map_err(text)
}

#[tauri::command]
pub async fn calendar_remove_account(
    state: State<'_, AppState>,
    account_id: String,
) -> Result<(), String> {
    let calendar = state.calendar.clone();
    calendar.remove_account(&account_id).await
}

#[tauri::command]
pub fn calendar_set_prefs(
    state: State<'_, AppState>,
    account_id: String,
    calendar_id: String,
    visible: Option<bool>,
    color: Option<String>,
) -> Result<(), String> {
    state
        .calendar
        .store
        .set_calendar_prefs(&calendar_id, visible, color.as_deref())
        .map_err(text)?;
    if visible == Some(true) {
        state.calendar.sync_soon(&account_id);
    }
    Ok(())
}

#[tauri::command]
pub fn calendar_sync_now(state: State<'_, AppState>) {
    state.calendar.request_sync(true);
}

#[tauri::command]
pub fn calendar_set_view_open(state: State<'_, AppState>, open: bool) {
    state.calendar.set_view_open(open);
}

#[tauri::command]
pub fn calendar_items(
    state: State<'_, AppState>,
    range: Range,
    layers: Layers,
) -> Result<Vec<CalendarItem>, String> {
    let instant = |s: &str| {
        parse_instant(s)
            .map(fmt_instant)
            .ok_or_else(|| "calendar range is not a date-time".to_string())
    };
    let events = state
        .calendar
        .store
        .events_between(
            &instant(&range.start)?,
            &instant(&range.end)?,
            &range.start_date,
            &range.end_date,
        )
        .map_err(text)?;
    let mut out: Vec<CalendarItem> = events.iter().map(items::event_item).collect();
    out.extend(items::local_items(&state.db, &range, layers, Utc::now()).map_err(text)?);
    Ok(out)
}

#[tauri::command]
pub fn calendar_event(state: State<'_, AppState>, event_id: String) -> Result<EventDetail, String> {
    state
        .calendar
        .store
        .event(&event_id)
        .map_err(text)?
        .map(|stored| {
            let links = state.db.planner_links().unwrap_or_default();
            items::event_detail(stored, &links)
        })
        .ok_or_else(|| "That event is gone".into())
}

#[tauri::command]
pub fn calendar_entry(state: State<'_, AppState>, entry_id: String) -> Result<Entry, String> {
    state.db.planner_entry(&entry_id).map_err(text)
}

/// Saves what the form holds: here (new, or replacing `entry_id`), or as new events in a
/// connected calendar.
#[tauri::command]
pub async fn calendar_save_entry(
    state: State<'_, AppState>,
    draft: EntryDraft,
    entry_id: Option<String>,
    calendar_id: Option<String>,
    time_zone: String,
) -> Result<(), String> {
    let draft = planner::validate(draft)?;
    let Some(calendar_id) = calendar_id else {
        state
            .db
            .save_planner_entry(entry_id.as_deref(), &draft)
            .map_err(text)?;
        return Ok(());
    };
    if entry_id.is_some() {
        return Err("A saved entry cannot be moved to another calendar".into());
    }
    let calendar = state.calendar.clone();
    let (created, error) = match calendar
        .create_events(&calendar_id, &draft, &time_zone)
        .await
    {
        Ok(created) => (created, None),
        Err((created, error)) => (created, Some(error)),
    };
    if draft.remind_before_min.is_some() || !draft.people.is_empty() {
        for remote_id in &created {
            state
                .db
                .add_planner_link(&ExternalLink {
                    id: format!("link-{}", uuid::Uuid::new_v4()),
                    calendar_id: calendar_id.clone(),
                    remote_id: remote_id.clone(),
                    kind: draft.kind.clone(),
                    remind_before_min: draft.remind_before_min,
                    people: draft.people.clone(),
                    created_at: planner::stamp(),
                })
                .map_err(text)?;
        }
    }
    match error {
        None => Ok(()),
        Some(e) if created.is_empty() => Err(e),
        Some(e) => Err(format!(
            "Only {} of {} times were saved. {e}",
            created.len(),
            draft.times.len()
        )),
    }
}

/// Deletes one occurrence, or with none the whole entry.
#[tauri::command]
pub fn calendar_delete_entry(
    state: State<'_, AppState>,
    entry_id: String,
    occurrence: Option<String>,
) -> Result<(), String> {
    match occurrence {
        Some(o) => state
            .db
            .set_planner_mark(&entry_id, &o, planner::MARK_SKIPPED, true),
        None => state.db.delete_planner_entry(&entry_id),
    }
    .map_err(text)
}

#[tauri::command]
pub fn calendar_mark_done(
    state: State<'_, AppState>,
    entry_id: String,
    occurrence: String,
    done: bool,
) -> Result<(), String> {
    state
        .db
        .set_planner_mark(&entry_id, &occurrence, planner::MARK_DONE, done)
        .map_err(text)
}

/// The chat a local item belongs to; the loaded page of the chat list may not hold it.
#[tauri::command]
pub fn calendar_conversation(
    state: State<'_, AppState>,
    conversation_id: String,
) -> Result<Conversation, String> {
    state.db.get_conversation(&conversation_id).map_err(text)
}
