//! Google Calendar. Repeating events are asked for already expanded (`singleEvents`), and later
//! reads send only the `syncToken` of the previous one.

use super::model::*;
use super::planner::{self, EntryDraft};
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use chrono::{Duration as Span, NaiveTime, TimeZone};
use serde::Deserialize;
use serde_json::Value;
use std::sync::OnceLock;
use std::time::Duration;

const SCOPE_FULL: &str = "https://www.googleapis.com/auth/calendar";
const SCOPE_READONLY: &str = "https://www.googleapis.com/auth/calendar.readonly";
const SCOPE_EVENTS: &str = "https://www.googleapis.com/auth/calendar.events";
const SCOPE_EVENTS_READONLY: &str = "https://www.googleapis.com/auth/calendar.events.readonly";
const SCOPE_LIST_READONLY: &str = "https://www.googleapis.com/auth/calendar.calendarlist.readonly";

#[derive(Debug, thiserror::Error)]
pub enum ApiError {
    /// The grant is gone: only signing in again helps.
    #[error("Sign in again to keep syncing")]
    Reauth,
    /// The access token was refused; a fresh one may work.
    #[error("The access token was refused")]
    Unauthorized,
    /// The sync token has expired.
    #[error("The sync position expired")]
    Gone,
    #[error("Google asked us to slow down")]
    RateLimited(Option<Duration>),
    /// Offline, or Google is failing: the whole account backs off.
    #[error("{0}")]
    Unavailable(String),
    #[error("{0}")]
    Other(String),
}

#[derive(Debug, Clone)]
pub struct OAuthClient {
    pub id: String,
    /// Google issues one to desktop clients but does not treat it as confidential.
    pub secret: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct Tokens {
    pub access_token: String,
    #[serde(default)]
    pub expires_in: i64,
    pub refresh_token: Option<String>,
    #[serde(default)]
    pub scope: String,
    pub id_token: Option<String>,
}

pub struct GoogleApi {
    http: reqwest::Client,
    auth_url: String,
    token_url: String,
    api_base: String,
}

impl GoogleApi {
    pub fn new() -> Self {
        Self::at(
            "https://accounts.google.com/o/oauth2/v2/auth",
            "https://oauth2.googleapis.com/token",
            "https://www.googleapis.com/calendar/v3",
        )
    }

    pub fn at(auth_url: &str, token_url: &str, api_base: &str) -> Self {
        let http = reqwest::Client::builder()
            .timeout(Duration::from_secs(60))
            .build()
            .unwrap_or_default();
        Self {
            http,
            auth_url: auth_url.into(),
            token_url: token_url.into(),
            api_base: api_base.into(),
        }
    }

    pub fn authorize_url(
        &self,
        client: &OAuthClient,
        redirect_uri: &str,
        challenge: &str,
        state: &str,
        read_only: bool,
    ) -> Result<String, String> {
        let scope = if read_only {
            format!("openid email {SCOPE_READONLY}")
        } else {
            format!("openid email {SCOPE_EVENTS} {SCOPE_LIST_READONLY}")
        };
        reqwest::Url::parse_with_params(
            &self.auth_url,
            [
                ("client_id", client.id.as_str()),
                ("redirect_uri", redirect_uri),
                ("response_type", "code"),
                ("scope", scope.as_str()),
                ("code_challenge", challenge),
                ("code_challenge_method", "S256"),
                ("state", state),
                ("access_type", "offline"),
                ("prompt", "consent select_account"),
            ],
        )
        .map(String::from)
        .map_err(|e| e.to_string())
    }

    pub async fn exchange_code(
        &self,
        client: &OAuthClient,
        code: &str,
        verifier: &str,
        redirect_uri: &str,
    ) -> Result<Tokens, ApiError> {
        self.token_request(
            client,
            vec![
                ("grant_type", "authorization_code"),
                ("code", code),
                ("code_verifier", verifier),
                ("redirect_uri", redirect_uri),
            ],
        )
        .await
    }

    pub async fn refresh(
        &self,
        client: &OAuthClient,
        refresh_token: &str,
    ) -> Result<Tokens, ApiError> {
        self.token_request(
            client,
            vec![
                ("grant_type", "refresh_token"),
                ("refresh_token", refresh_token),
            ],
        )
        .await
    }

    async fn token_request(
        &self,
        client: &OAuthClient,
        mut form: Vec<(&str, &str)>,
    ) -> Result<Tokens, ApiError> {
        form.push(("client_id", &client.id));
        if let Some(secret) = &client.secret {
            form.push(("client_secret", secret));
        }
        let response = self
            .http
            .post(&self.token_url)
            .form(&form)
            .send()
            .await
            .map_err(network)?;
        let status = response.status();
        if status.is_success() {
            return response.json().await.map_err(network);
        }
        let body: Value = response.json().await.unwrap_or_default();
        let code = body["error"].as_str().unwrap_or_default();
        if code == "invalid_grant" {
            return Err(ApiError::Reauth);
        }
        let detail = body["error_description"].as_str().unwrap_or(code);
        Err(ApiError::Other(format!(
            "Google sign-in failed ({status}): {detail}"
        )))
    }

    pub async fn list_calendars(&self, token: &str) -> Result<Vec<RemoteCalendar>, ApiError> {
        let url = self.url(&["users", "me", "calendarList"])?;
        let mut out = Vec::new();
        let mut page: Option<String> = None;
        loop {
            let mut query = vec![("maxResults", "250".to_string())];
            if let Some(p) = &page {
                query.push(("pageToken", p.clone()));
            }
            let body = self.get(url.clone(), token, &query).await?;
            for item in body["items"].as_array().into_iter().flatten() {
                if let Some(calendar) = calendar_from(item) {
                    out.push(calendar);
                }
            }
            page = body["nextPageToken"].as_str().map(str::to_string);
            if page.is_none() {
                return Ok(out);
            }
        }
    }

    /// With a `cursor`, what changed since it; without one, everything in the window. Returns the
    /// changes and the cursor for next time.
    pub async fn events(
        &self,
        token: &str,
        calendar_id: &str,
        cursor: Option<&str>,
        window: Window,
    ) -> Result<(Vec<Change>, Option<String>), ApiError> {
        let url = self.url(&["calendars", calendar_id, "events"])?;
        let mut changes = Vec::new();
        let mut page: Option<String> = None;
        loop {
            let mut query = vec![
                ("singleEvents", "true".to_string()),
                ("maxResults", "2500".to_string()),
            ];
            match cursor {
                // Google refuses time filters next to a sync token.
                Some(c) => query.push(("syncToken", c.to_string())),
                None => {
                    query.push(("timeMin", fmt_instant(window.start)));
                    query.push(("timeMax", fmt_instant(window.end)));
                }
            }
            if let Some(p) = &page {
                query.push(("pageToken", p.clone()));
            }
            let body = self.get(url.clone(), token, &query).await?;
            changes.extend(
                body["items"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter_map(change_from),
            );
            page = body["nextPageToken"].as_str().map(str::to_string);
            if page.is_none() {
                return Ok((changes, body["nextSyncToken"].as_str().map(str::to_string)));
            }
        }
    }

    /// Creates an event and returns its id. Nobody is invited or emailed.
    pub async fn insert_event(
        &self,
        token: &str,
        calendar_id: &str,
        body: &Value,
    ) -> Result<String, ApiError> {
        let url = self.url(&["calendars", calendar_id, "events"])?;
        let response = self
            .http
            .post(url)
            .bearer_auth(token)
            .json(body)
            .send()
            .await
            .map_err(network)?;
        let body = answer(response).await?;
        text(&body["id"]).ok_or_else(|| ApiError::Other("Google did not return the event".into()))
    }

    fn url(&self, segments: &[&str]) -> Result<reqwest::Url, ApiError> {
        let mut url =
            reqwest::Url::parse(&self.api_base).map_err(|e| ApiError::Other(e.to_string()))?;
        url.path_segments_mut()
            .map_err(|_| ApiError::Other("bad API address".into()))?
            .extend(segments);
        Ok(url)
    }

    async fn get(
        &self,
        url: reqwest::Url,
        token: &str,
        query: &[(&str, String)],
    ) -> Result<Value, ApiError> {
        let response = self
            .http
            .get(url)
            .bearer_auth(token)
            .query(query)
            .send()
            .await
            .map_err(network)?;
        answer(response).await
    }
}

async fn answer(response: reqwest::Response) -> Result<Value, ApiError> {
    let status = response.status();
    if status.is_success() {
        return response.json().await.map_err(network);
    }
    let retry_after = response
        .headers()
        .get(reqwest::header::RETRY_AFTER)
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.parse().ok())
        .map(Duration::from_secs);
    let body: Value = response.json().await.unwrap_or_default();
    let reason = body["error"]["errors"][0]["reason"]
        .as_str()
        .unwrap_or_default();
    Err(match status.as_u16() {
        401 => ApiError::Unauthorized,
        410 => ApiError::Gone,
        429 => ApiError::RateLimited(retry_after),
        403 if reason.ends_with("ateLimitExceeded") => ApiError::RateLimited(retry_after),
        500.. => ApiError::Unavailable(format!("Google Calendar answered {status}")),
        _ => ApiError::Other(format!(
            "Google Calendar answered {status}: {}",
            body["error"]["message"].as_str().unwrap_or("no details")
        )),
    })
}

/// Request errors name the URL, which holds calendar addresses and sync tokens: drop it.
fn network(e: reqwest::Error) -> ApiError {
    ApiError::Unavailable(format!("Could not reach Google: {}", e.without_url()))
}

/// Whether the granted scopes let us list calendars and read events, and if so whether they are
/// read-only. A person can untick permissions on Google's consent screen.
pub fn granted_access(scope: &str) -> Option<bool> {
    let has = |s: &str| scope.split_whitespace().any(|g| g == s);
    if has(SCOPE_FULL) {
        return Some(false);
    }
    let list = has(SCOPE_READONLY) || has(SCOPE_LIST_READONLY);
    let read = has(SCOPE_READONLY) || has(SCOPE_EVENTS) || has(SCOPE_EVENTS_READONLY);
    (list && read).then(|| !has(SCOPE_EVENTS))
}

/// The address in an ID token. The token comes straight from Google's token endpoint over TLS,
/// so its signature is not checked again here.
pub fn email_from_id_token(id_token: &str) -> Option<String> {
    let payload = id_token.split('.').nth(1)?;
    let bytes = URL_SAFE_NO_PAD.decode(payload.trim_end_matches('=')).ok()?;
    let claims: Value = serde_json::from_slice(&bytes).ok()?;
    text(&claims["email"])
}

fn text(value: &Value) -> Option<String> {
    value
        .as_str()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
}

fn web_address(value: &Value) -> Option<String> {
    text(value).filter(|s| s.starts_with("https://"))
}

fn hex_color(value: &Value) -> Option<String> {
    text(value).filter(|s| {
        s.len() == 7 && s.starts_with('#') && s[1..].chars().all(|c| c.is_ascii_hexdigit())
    })
}

fn calendar_from(item: &Value) -> Option<RemoteCalendar> {
    if item["deleted"].as_bool() == Some(true) {
        return None;
    }
    let remote_id = text(&item["id"])?;
    Some(RemoteCalendar {
        name: text(&item["summaryOverride"])
            .or_else(|| text(&item["summary"]))
            .unwrap_or_else(|| remote_id.clone()),
        color: hex_color(&item["backgroundColor"]),
        access_role: text(&item["accessRole"]).unwrap_or_default(),
        is_primary: item["primary"].as_bool() == Some(true),
        selected: item["selected"].as_bool() == Some(true),
        timezone: text(&item["timeZone"]),
        remote_id,
    })
}

fn change_from(item: &Value) -> Option<Change> {
    let remote_id = text(&item["id"])?;
    // Working locations are a setting, not an appointment.
    if item["status"] == "cancelled" || item["eventType"] == "workingLocation" {
        return Some(Change::Remove(remote_id));
    }
    let (start, end) = (&item["start"], &item["end"]);
    let all_day = start["date"].is_string();
    let instant = |v: &Value| {
        v["dateTime"]
            .as_str()
            .and_then(parse_instant)
            .map(fmt_instant)
    };
    let (start_utc, end_utc) = (instant(start), instant(end));
    let (start_date, end_date) = (text(&start["date"]), text(&end["date"]));
    if all_day {
        start_date.as_ref().zip(end_date.as_ref())?;
    } else {
        start_utc.as_ref().zip(end_utc.as_ref())?;
    }
    let attendees: Vec<Attendee> = item["attendees"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|a| a["resource"].as_bool() != Some(true))
        .map(|a| Attendee {
            email: text(&a["email"]),
            name: text(&a["displayName"]),
            response: text(&a["responseStatus"]),
            is_self: a["self"].as_bool() == Some(true),
            optional: a["optional"].as_bool() == Some(true),
        })
        .collect();
    let location = text(&item["location"]);
    let description = text(&item["description"]).map(|d| plain_text(&d));
    let join_url = web_address(&item["hangoutLink"])
        .or_else(|| {
            item["conferenceData"]["entryPoints"]
                .as_array()?
                .iter()
                .find(|p| p["entryPointType"] == "video")
                .and_then(|p| web_address(&p["uri"]))
        })
        .or_else(|| {
            [location.as_deref(), description.as_deref()]
                .into_iter()
                .flatten()
                .find_map(meeting_link)
        });
    Some(Change::Upsert(Box::new(EventRecord {
        remote_id,
        ical_uid: text(&item["iCalUID"]),
        series_id: text(&item["recurringEventId"]),
        status: text(&item["status"]).unwrap_or_else(|| "confirmed".into()),
        title: text(&item["summary"]).unwrap_or_default(),
        location,
        description,
        start_utc: start_utc.filter(|_| !all_day),
        end_utc: end_utc.filter(|_| !all_day),
        start_date,
        end_date,
        all_day,
        tzid: text(&start["timeZone"]),
        organizer: item["organizer"].is_object().then(|| Person {
            email: text(&item["organizer"]["email"]),
            name: text(&item["organizer"]["displayName"]),
        }),
        self_response: attendees
            .iter()
            .find(|a| a.is_self)
            .and_then(|a| a.response.clone()),
        attendees,
        join_url,
        web_url: web_address(&item["htmlLink"]),
        busy: item["transparency"] != "transparent",
    })))
}

/// The events to create for an entry: Google repeats by day, so each time of day is its own.
pub fn event_bodies<Z: TimeZone>(
    draft: &EntryDraft,
    time_zone: &str,
    zone: &Z,
) -> Option<Vec<Value>> {
    // Google counts the start as the first date even when the rule would not.
    let first = planner::first_date(draft)?;
    let times: Vec<Option<NaiveTime>> = if draft.all_day {
        vec![None]
    } else {
        draft
            .times
            .iter()
            .map(|t| NaiveTime::parse_from_str(t, "%H:%M").ok().map(Some))
            .collect::<Option<_>>()?
    };
    let mut description = draft.description.clone();
    if !draft.link.is_empty() {
        if !description.is_empty() {
            description.push_str("\n\n");
        }
        description.push_str(&draft.link);
    }
    let reminders: Vec<Value> = draft
        .remind_before_min
        .map(|minutes| serde_json::json!({ "method": "popup", "minutes": minutes }))
        .into_iter()
        .collect();
    let rule = planner::rrule(draft, zone);
    let bodies = times
        .into_iter()
        .map(|time| {
            let (start, end) = match time {
                None => (
                    serde_json::json!({ "date": first.to_string() }),
                    serde_json::json!({ "date": (first + Span::days(1)).to_string() }),
                ),
                Some(time) => {
                    let begin = first.and_time(time);
                    // Google needs an end after the start; a moment becomes a short block.
                    let end = begin + Span::minutes(i64::from(draft.duration_min.max(15)));
                    let at = |t: chrono::NaiveDateTime| {
                        serde_json::json!({
                            "dateTime": t.format("%Y-%m-%dT%H:%M:%S").to_string(),
                            "timeZone": time_zone,
                        })
                    };
                    (at(begin), at(end))
                }
            };
            let mut body = serde_json::json!({
                "summary": draft.title,
                "description": description,
                "location": draft.place,
                "start": start,
                "end": end,
                "reminders": { "useDefault": false, "overrides": reminders },
                "transparency": if draft.kind == "event" { "opaque" } else { "transparent" },
            });
            if let Some(rule) = &rule {
                body["recurrence"] = serde_json::json!([rule]);
            }
            body
        })
        .collect();
    Some(bodies)
}

/// A video meeting address written into an event's location or description.
pub fn meeting_link(s: &str) -> Option<String> {
    static LINK: OnceLock<regex::Regex> = OnceLock::new();
    let pattern = LINK.get_or_init(|| {
        regex::Regex::new(
            r#"https://(?:meet\.google\.com/|teams\.microsoft\.com/l/meetup-join/|teams\.live\.com/meet/|(?:[a-z0-9-]+\.)?zoom\.us/j/|[a-z0-9-]+\.webex\.com/)[^\s<>"')\]]+"#,
        )
        .expect("valid pattern")
    });
    pattern.find(s).map(|m| m.as_str().to_string())
}

/// Descriptions may be HTML. Keep the words, the line breaks and the link addresses.
pub fn plain_text(source: &str) -> String {
    static LINK: OnceLock<regex::Regex> = OnceLock::new();
    static BREAK: OnceLock<regex::Regex> = OnceLock::new();
    static TAG: OnceLock<regex::Regex> = OnceLock::new();
    let link = LINK.get_or_init(|| {
        regex::Regex::new(r#"(?is)<a\s[^>]*href="(https?://[^"]+)"[^>]*>(.*?)</a>"#).expect("valid")
    });
    let line = BREAK.get_or_init(|| {
        regex::Regex::new(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6]|tr)>").expect("valid")
    });
    let tag = TAG.get_or_init(|| regex::Regex::new(r"(?s)</?[a-zA-Z!][^>]*>").expect("valid"));
    let out = link.replace_all(source, |c: &regex::Captures<'_>| {
        let (href, label) = (&c[1], c[2].trim());
        if label.is_empty() || label == href {
            href.to_string()
        } else {
            format!("{label} ({href})")
        }
    });
    let out = line.replace_all(&out, "\n");
    let out = tag.replace_all(&out, "");
    out.replace("&nbsp;", " ")
        .replace("&lt;", "<")
        .replace("&gt;", ">")
        .replace("&quot;", "\"")
        .replace("&#39;", "'")
        .replace("&amp;", "&")
        .trim()
        .to_string()
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn upsert(item: Value) -> EventRecord {
        match change_from(&item) {
            Some(Change::Upsert(e)) => *e,
            other => panic!("expected an event, got {other:?}"),
        }
    }

    #[test]
    fn timed_events_are_stored_in_utc() {
        let e = upsert(json!({
            "id": "a_1", "recurringEventId": "a", "iCalUID": "a@google.com",
            "summary": "Standup", "status": "confirmed",
            "start": {"dateTime": "2026-12-07T09:30:00+01:00", "timeZone": "Europe/Berlin"},
            "end": {"dateTime": "2026-12-07T09:45:00+01:00"},
            "attendees": [
                {"email": "me@x.com", "self": true, "responseStatus": "tentative"},
                {"email": "room@x.com", "resource": true}
            ],
            "hangoutLink": "https://meet.google.com/abc-defg-hij"
        }));
        assert_eq!(e.start_utc.as_deref(), Some("2026-12-07T08:30:00.000Z"));
        assert_eq!(e.series_id.as_deref(), Some("a"));
        assert_eq!(e.self_response.as_deref(), Some("tentative"));
        assert_eq!(e.attendees.len(), 1);
        assert!(e.busy && !e.all_day);
    }

    #[test]
    fn all_day_events_keep_their_dates() {
        let e = upsert(json!({
            "id": "b", "transparency": "transparent",
            "start": {"date": "2026-12-24"}, "end": {"date": "2026-12-27"}
        }));
        assert!(e.all_day && !e.busy);
        assert_eq!(e.start_date.as_deref(), Some("2026-12-24"));
        assert_eq!(e.end_date.as_deref(), Some("2026-12-27"));
        assert_eq!(e.start_utc, None);
    }

    #[test]
    fn cancelled_and_working_location_events_are_removals() {
        for item in [
            json!({"id": "c", "status": "cancelled"}),
            json!({"id": "c", "eventType": "workingLocation"}),
        ] {
            assert!(matches!(change_from(&item), Some(Change::Remove(id)) if id == "c"));
        }
    }

    #[test]
    fn meeting_links_are_found_and_unsafe_addresses_dropped() {
        let e = upsert(json!({
            "id": "d",
            "start": {"date": "2026-12-24"}, "end": {"date": "2026-12-25"},
            "htmlLink": "javascript:alert(1)",
            "description": "<p>Join <a href=\"https://acme.zoom.us/j/123?pwd=x\">here</a></p><p>Tom &amp; co</p>"
        }));
        assert_eq!(
            e.join_url.as_deref(),
            Some("https://acme.zoom.us/j/123?pwd=x")
        );
        assert_eq!(e.web_url, None);
        assert_eq!(
            e.description.as_deref(),
            Some("Join here (https://acme.zoom.us/j/123?pwd=x)\nTom & co")
        );
        assert_eq!(meeting_link("https://example.com/j/1"), None);
    }

    #[test]
    fn a_repeating_entry_becomes_one_event_per_time_of_day() {
        use crate::calendar::planner::{Freq, Repeat};
        let draft = EntryDraft {
            kind: "task".into(),
            title: "Stretch".into(),
            link: "https://example.com/x".into(),
            // A Monday; the first Wednesday is the 9th.
            date: "2026-12-07".into(),
            times: vec!["09:00".into(), "23:50".into()],
            duration_min: 30,
            remind_before_min: Some(5),
            repeat: Repeat {
                freq: Freq::Daily,
                weekdays: vec![2],
                ..Default::default()
            },
            ..Default::default()
        };
        let bodies = event_bodies(&draft, "Europe/Berlin", &chrono::Utc).unwrap();
        assert_eq!(bodies.len(), 2);
        assert_eq!(bodies[0]["start"]["dateTime"], "2026-12-09T09:00:00");
        assert_eq!(bodies[0]["start"]["timeZone"], "Europe/Berlin");
        assert_eq!(bodies[1]["end"]["dateTime"], "2026-12-10T00:20:00");
        assert_eq!(bodies[0]["recurrence"][0], "RRULE:FREQ=WEEKLY;BYDAY=WE");
        assert_eq!(bodies[0]["description"], "https://example.com/x");
        assert_eq!(bodies[0]["reminders"]["overrides"][0]["minutes"], 5);
        assert_eq!(bodies[0]["transparency"], "transparent");
        assert!(bodies[0].get("attendees").is_none());
    }

    #[test]
    fn unticked_permissions_are_noticed() {
        assert_eq!(
            granted_access(&format!("openid {SCOPE_EVENTS} {SCOPE_LIST_READONLY}")),
            Some(false)
        );
        assert_eq!(granted_access(SCOPE_READONLY), Some(true));
        assert_eq!(
            granted_access(&format!("openid {SCOPE_LIST_READONLY}")),
            None
        );
        assert_eq!(granted_access("openid email"), None);
    }

    #[test]
    fn the_address_is_read_from_the_id_token() {
        let payload = URL_SAFE_NO_PAD.encode(r#"{"email":"me@example.com"}"#);
        assert_eq!(
            email_from_id_token(&format!("h.{payload}.s")).as_deref(),
            Some("me@example.com")
        );
        assert_eq!(email_from_id_token("nope"), None);
    }
}
