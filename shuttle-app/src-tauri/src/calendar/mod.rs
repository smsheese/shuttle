//! Calendar accounts and their sync. Everything here runs in the core, so it keeps working while
//! the window is hidden and its WebView unloaded. See `docs/calendar.md`.

pub mod alerts;
pub mod commands;
mod google;
mod items;
mod model;
mod oauth;
pub mod planner;
mod store;

use chrono::{DateTime, Utc};
pub use google::OAuthClient;
use google::{ApiError, GoogleApi};
use model::*;
use parking_lot::Mutex;
use serde_json::{json, Value};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;
pub use store::CalendarStore;
use tokio::sync::{oneshot, Notify};

/// How often the scheduler looks for accounts that are due.
const TICK: Duration = Duration::from_secs(30);
const EVERY_VIEWING_SECS: i64 = 120;
const EVERY_SHOWN_SECS: i64 = 300;
const EVERY_HIDDEN_SECS: i64 = 600;
const CALENDAR_LIST_SECS: i64 = 6 * 3600;
const BACKOFF_FIRST_SECS: i64 = 30;
const BACKOFF_MAX_SECS: i64 = 1800;

/// Where refresh tokens live: the OS keyring in the app.
pub trait CredentialStore: Send + Sync {
    fn load(&self, id: &str) -> Value;
    fn save(&self, id: &str, value: &Value) -> Result<(), String>;
    fn delete(&self, id: &str);
}

pub struct KeyringCredentials {
    pub data_dir: PathBuf,
}

impl CredentialStore for KeyringCredentials {
    fn load(&self, id: &str) -> Value {
        crate::secrets::load(&self.data_dir, id)
    }
    fn save(&self, id: &str, value: &Value) -> Result<(), String> {
        crate::secrets::save(&self.data_dir, id, value)
    }
    fn delete(&self, id: &str) {
        crate::secrets::delete(&self.data_dir, id)
    }
}

#[derive(Default, Clone)]
struct Schedule {
    attempted: Option<DateTime<Utc>>,
    not_before: Option<DateTime<Utc>>,
    failures: u32,
    list_read: Option<DateTime<Utc>>,
}

type Notifier = Box<dyn Fn(&str) + Send + Sync>;

pub struct CalendarService {
    pub store: CalendarStore,
    credentials: Box<dyn CredentialStore>,
    google: GoogleApi,
    /// Called with an account id whenever what the calendar shows may have changed.
    changed: Notifier,
    /// Access tokens are only ever held in memory.
    access: Mutex<HashMap<String, (String, DateTime<Utc>)>>,
    schedules: Mutex<HashMap<String, Schedule>>,
    /// One sync at a time; account removal waits for it too.
    syncing: tokio::sync::Mutex<()>,
    wake: Notify,
    forced: AtomicBool,
    view_open: AtomicBool,
    cancel_sign_in: Mutex<Option<oneshot::Sender<()>>>,
}

impl CalendarService {
    pub fn new(
        store: CalendarStore,
        credentials: Box<dyn CredentialStore>,
        changed: Notifier,
    ) -> Self {
        Self::with_google(store, credentials, changed, GoogleApi::new())
    }

    fn with_google(
        store: CalendarStore,
        credentials: Box<dyn CredentialStore>,
        changed: Notifier,
        google: GoogleApi,
    ) -> Self {
        Self {
            store,
            credentials,
            google,
            changed,
            access: Mutex::default(),
            schedules: Mutex::default(),
            syncing: tokio::sync::Mutex::new(()),
            wake: Notify::new(),
            forced: AtomicBool::new(false),
            view_open: AtomicBool::new(false),
            cancel_sign_in: Mutex::default(),
        }
    }

    /// Signs in through the system browser (`open_url`) and returns the account id.
    pub async fn connect_google(
        &self,
        client: OAuthClient,
        read_only: bool,
        open_url: impl FnOnce(&str) -> Result<(), String>,
    ) -> Result<String, String> {
        let (cancel, cancelled) = oneshot::channel();
        // Starting again abandons a sign-in that is still waiting for its browser tab.
        *self.cancel_sign_in.lock() = Some(cancel);

        let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0))
            .await
            .map_err(|e| format!("Could not listen for the sign-in: {e}"))?;
        let port = listener.local_addr().map_err(|e| e.to_string())?.port();
        let redirect = format!("http://127.0.0.1:{port}");
        let pkce = oauth::Pkce::new();
        let state = oauth::random_token();
        let url =
            self.google
                .authorize_url(&client, &redirect, &pkce.challenge, &state, read_only)?;
        open_url(&url)?;
        let code = tokio::select! {
            code = oauth::wait_for_code(listener, &state) => code?,
            _ = cancelled => return Err("Sign-in cancelled.".into()),
        };
        let tokens = self
            .google
            .exchange_code(&client, &code, &pkce.verifier, &redirect)
            .await
            .map_err(|e| e.to_string())?;
        let read_only = google::granted_access(&tokens.scope)
            .ok_or("Calendar permission was not granted. Sign in again and keep both calendar boxes ticked.")?;
        let identity = tokens
            .id_token
            .as_deref()
            .and_then(google::email_from_id_token)
            .ok_or("Google did not say which account signed in.")?;
        let refresh = tokens
            .refresh_token
            .clone()
            .ok_or("Google did not allow background access. Try signing in again.")?;

        let _guard = self.syncing.lock().await;
        let id = self
            .store
            .save_account(PROVIDER_GOOGLE, &identity, read_only)
            .map_err(|e| e.to_string())?;
        // Start clean, so a secret from an earlier client cannot linger beside a new client id.
        self.credentials.delete(&id);
        let saved = self.credentials.save(
            &id,
            &json!({
                "refresh_token": refresh,
                "client_id": client.id,
                "client_secret": client.secret,
            }),
        );
        if let Err(e) = saved {
            let _ = self.store.delete_account(&id);
            return Err(format!("Could not store the sign-in: {e}"));
        }
        self.remember_access(&id, &tokens);
        self.schedules.lock().remove(&id);
        (self.changed)(&id);
        self.request_sync(false);
        Ok(id)
    }

    /// Writes new events into a connected calendar, one per time of day, and reads the account
    /// again so they show. Returns the calendar's account and the new event ids; on failure,
    /// also the ids that were already created.
    pub async fn create_events(
        &self,
        calendar_id: &str,
        draft: &planner::EntryDraft,
        time_zone: &str,
    ) -> Result<Vec<String>, (Vec<String>, String)> {
        let fail = |e: String| (Vec::new(), e);
        let account = self
            .store
            .accounts()
            .map_err(|e| fail(e.to_string()))?
            .into_iter()
            .find(|a| a.calendars.iter().any(|c| c.id == calendar_id))
            .ok_or_else(|| fail("That calendar is gone".into()))?;
        let calendar = account
            .calendars
            .iter()
            .find(|c| c.id == calendar_id)
            .ok_or_else(|| fail("That calendar is gone".into()))?;
        if !calendar.writable(account.read_only) {
            return Err(fail("That calendar cannot be written to".into()));
        }
        let bodies = google::event_bodies(draft, time_zone, &chrono::Local)
            .ok_or_else(|| fail("Pick a date".into()))?;
        let token = self
            .access_token(&account.id)
            .await
            .map_err(|e| fail(e.to_string()))?;
        let mut created = Vec::new();
        let mut error = None;
        for body in &bodies {
            match self
                .google
                .insert_event(&token, &calendar.remote_id, body)
                .await
            {
                Ok(id) => created.push(id),
                Err(e) => {
                    if matches!(e, ApiError::Unauthorized) {
                        self.access.lock().remove(&account.id);
                    }
                    error = Some(e.to_string());
                    break;
                }
            }
        }
        if !created.is_empty() {
            // A calendar the person writes into is one they want to see.
            let _ = self.store.set_calendar_prefs(calendar_id, Some(true), None);
            self.sync_account(&account.id, false).await;
            (self.changed)(&account.id);
        }
        match error {
            None => Ok(created),
            Some(e) => Err((created, e)),
        }
    }

    pub fn cancel_connect(&self) {
        if let Some(cancel) = self.cancel_sign_in.lock().take() {
            let _ = cancel.send(());
        }
    }

    pub async fn remove_account(&self, id: &str) -> Result<(), String> {
        let _guard = self.syncing.lock().await;
        self.store.delete_account(id).map_err(|e| e.to_string())?;
        self.credentials.delete(id);
        self.access.lock().remove(id);
        self.schedules.lock().remove(id);
        (self.changed)(id);
        Ok(())
    }

    /// Wakes the scheduler. `all` syncs every account now, whatever its turn.
    pub fn request_sync(&self, all: bool) {
        if all {
            self.forced.store(true, Ordering::SeqCst);
        }
        self.wake.notify_one();
    }

    /// Reads this account on the next pass (a calendar was just switched on).
    pub fn sync_soon(&self, account_id: &str) {
        if let Some(s) = self.schedules.lock().get_mut(account_id) {
            s.attempted = None;
        }
        self.wake.notify_one();
    }

    pub fn set_view_open(&self, open: bool) {
        self.view_open.store(open, Ordering::SeqCst);
        if open {
            self.wake.notify_one();
        }
    }

    /// The scheduler. Turns are measured in wall-clock time, so after sleep every account is
    /// overdue and syncs on the first tick.
    pub async fn run(self: Arc<Self>, window_shown: impl Fn() -> bool + Send) {
        loop {
            let forced = self.forced.swap(false, Ordering::SeqCst);
            let shown = window_shown();
            let every = if !shown {
                EVERY_HIDDEN_SECS
            } else if self.view_open.load(Ordering::SeqCst) {
                EVERY_VIEWING_SECS
            } else {
                EVERY_SHOWN_SECS
            };
            self.sync_due(Utc::now(), every, forced).await;
            tokio::select! {
                _ = tokio::time::sleep(TICK) => {}
                _ = self.wake.notified() => {}
            }
        }
    }

    async fn sync_due(&self, now: DateTime<Utc>, every_secs: i64, forced: bool) {
        let accounts = match self.store.accounts() {
            Ok(a) => a,
            Err(e) => return tracing::warn!("read calendar accounts: {e}"),
        };
        for account in accounts {
            if account.status == STATUS_NEEDS_REAUTH {
                continue;
            }
            let schedule = self
                .schedules
                .lock()
                .get(&account.id)
                .cloned()
                .unwrap_or_default();
            let waiting = schedule.not_before.is_some_and(|t| t > now);
            let due = schedule
                .attempted
                .is_none_or(|t| (now - t).num_seconds() >= every_secs);
            if forced || (due && !waiting) {
                self.sync_account(&account.id, forced).await;
            }
        }
    }

    pub async fn sync_account(&self, id: &str, refresh_list: bool) {
        let _guard = self.syncing.lock().await;
        let now = Utc::now();
        let Ok(Some(account)) = self.store.account(id) else {
            return;
        };
        let mut schedule = self.schedules.lock().get(id).cloned().unwrap_or_default();
        schedule.attempted = Some(now);
        let list_due = refresh_list
            || schedule
                .list_read
                .is_none_or(|t| (now - t).num_seconds() >= CALENDAR_LIST_SECS);

        let mut changed = false;
        let mut outcome = self.pass(id, list_due, &mut changed).await;
        if matches!(outcome, Err(ApiError::Unauthorized)) {
            self.access.lock().remove(id);
            outcome = self.pass(id, list_due, &mut changed).await;
        }
        let (status, error) = match &outcome {
            Ok(first_error) => {
                schedule.failures = 0;
                schedule.not_before = None;
                if list_due {
                    schedule.list_read = Some(now);
                }
                match first_error {
                    None => (STATUS_OK, None),
                    Some(e) => (STATUS_ERROR, Some(e.clone())),
                }
            }
            Err(ApiError::Reauth) => (STATUS_NEEDS_REAUTH, Some(ApiError::Reauth.to_string())),
            Err(e) => {
                schedule.failures += 1;
                let mut wait =
                    (BACKOFF_FIRST_SECS << (schedule.failures - 1).min(10)).min(BACKOFF_MAX_SECS);
                if let ApiError::RateLimited(Some(after)) = e {
                    wait = wait.max(after.as_secs() as i64);
                }
                schedule.not_before = Some(now + chrono::Duration::seconds(wait));
                (STATUS_ERROR, Some(e.to_string()))
            }
        };
        self.schedules.lock().insert(id.to_string(), schedule);
        if let Err(e) = self.store.set_sync_state(id, status, error.as_deref()) {
            tracing::warn!("store calendar sync state: {e}");
        }
        if changed || status != account.status || error != account.last_error {
            (self.changed)(id);
        }
    }

    /// One read of an account. `Ok(Some(_))` means some calendars failed while others synced.
    async fn pass(
        &self,
        id: &str,
        refresh_list: bool,
        changed: &mut bool,
    ) -> Result<Option<String>, ApiError> {
        let token = self.access_token(id).await?;
        if refresh_list {
            let remote = self.google.list_calendars(&token).await?;
            self.store
                .replace_calendars(id, &remote)
                .map_err(db_error)?;
            *changed = true;
        }
        let calendars = self
            .store
            .account(id)
            .map_err(db_error)?
            .map(|a| a.calendars)
            .unwrap_or_default();
        let mut first_error = None;
        for calendar in calendars.iter().filter(|c| c.visible) {
            match self.sync_calendar(&token, calendar, changed).await {
                Ok(()) => {}
                // One calendar can be broken (revoked share) while the rest are fine.
                Err(ApiError::Other(e)) => {
                    let _ = self.store.set_calendar_error(&calendar.id, Some(&e));
                    first_error.get_or_insert(format!("{}: {e}", calendar.name));
                }
                Err(e) => return Err(e),
            }
        }
        Ok(first_error)
    }

    async fn sync_calendar(
        &self,
        token: &str,
        calendar: &CalendarInfo,
        changed: &mut bool,
    ) -> Result<(), ApiError> {
        let now = Utc::now();
        let stored = calendar
            .window_start
            .as_deref()
            .and_then(parse_instant)
            .zip(calendar.window_end.as_deref().and_then(parse_instant))
            .map(|(start, end)| Window { start, end });
        let cursor = calendar
            .sync_cursor
            .as_deref()
            .filter(|_| !Window::is_stale(calendar.window_end.as_deref(), now));
        if let (Some(cursor), Some(window)) = (cursor, stored) {
            match self
                .google
                .events(token, &calendar.remote_id, Some(cursor), window)
                .await
            {
                Ok((changes, next)) => {
                    *changed |= !changes.is_empty();
                    return self
                        .store
                        .apply_sync(
                            &calendar.id,
                            &changes,
                            false,
                            next.as_deref().or(Some(cursor)),
                            window,
                        )
                        .map_err(db_error);
                }
                Err(ApiError::Gone) => {}
                Err(e) => return Err(e),
            }
        }
        let window = Window::around(now);
        let (changes, next) = self
            .google
            .events(token, &calendar.remote_id, None, window)
            .await?;
        *changed = true;
        self.store
            .apply_sync(&calendar.id, &changes, true, next.as_deref(), window)
            .map_err(db_error)
    }

    async fn access_token(&self, id: &str) -> Result<String, ApiError> {
        if let Some((token, expires)) = self.access.lock().get(id) {
            if *expires > Utc::now() + chrono::Duration::seconds(90) {
                return Ok(token.clone());
            }
        }
        let saved = self.credentials.load(id);
        let field = |k: &str| saved[k].as_str().map(str::to_string);
        // Nothing stored (a restored backup, a wiped keyring) needs a new sign-in too.
        let (Some(refresh), Some(client_id)) = (field("refresh_token"), field("client_id")) else {
            return Err(ApiError::Reauth);
        };
        let client = OAuthClient {
            id: client_id,
            secret: field("client_secret"),
        };
        let tokens = self.google.refresh(&client, &refresh).await?;
        if let Some(rotated) = tokens.refresh_token.as_ref().filter(|t| **t != refresh) {
            self.credentials
                .save(id, &json!({ "refresh_token": rotated }))
                .map_err(ApiError::Other)?;
        }
        self.remember_access(id, &tokens);
        Ok(tokens.access_token)
    }

    fn remember_access(&self, id: &str, tokens: &google::Tokens) {
        let expires = Utc::now() + chrono::Duration::seconds(tokens.expires_in);
        self.access
            .lock()
            .insert(id.to_string(), (tokens.access_token.clone(), expires));
    }
}

fn db_error(e: rusqlite::Error) -> ApiError {
    ApiError::Other(format!("Calendar database: {e}"))
}

#[cfg(test)]
mod tests;
