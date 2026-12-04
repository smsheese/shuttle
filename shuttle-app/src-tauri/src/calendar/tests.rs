//! Sign-in and sync against a stand-in for Google on the loopback address.

use super::*;
use base64::Engine;
use std::sync::atomic::AtomicUsize;
use tokio::io::{AsyncReadExt, AsyncWriteExt};

#[derive(Default, Clone)]
struct Memory(Arc<Mutex<HashMap<String, Value>>>);

impl CredentialStore for Memory {
    fn load(&self, id: &str) -> Value {
        self.0.lock().get(id).cloned().unwrap_or_default()
    }
    fn save(&self, id: &str, value: &Value) -> Result<(), String> {
        let mut all = self.0.lock();
        let entry = all.entry(id.to_string()).or_insert_with(|| json!({}));
        for (k, v) in value.as_object().into_iter().flatten() {
            entry[k] = v.clone();
        }
        Ok(())
    }
    fn delete(&self, id: &str) {
        self.0.lock().remove(id);
    }
}

#[derive(Default)]
struct Fake {
    /// Event reads answered so far: full, then incremental, then expired, then full again.
    reads: AtomicUsize,
    revoked: AtomicBool,
    /// Grant the editing scopes at sign-in.
    editable: AtomicBool,
    created: Mutex<Vec<Value>>,
    requests: Mutex<Vec<String>>,
}

fn event(id: &str, title: &str) -> Value {
    let start = Utc::now() + chrono::Duration::days(1);
    json!({
        "id": id, "summary": title, "status": "confirmed",
        "start": {"dateTime": start.to_rfc3339()},
        "end": {"dateTime": (start + chrono::Duration::hours(1)).to_rfc3339()},
    })
}

impl Fake {
    fn answer(&self, line: &str, body: &str) -> (u16, Value) {
        self.requests.lock().push(line.to_string());
        if line.contains("/token") {
            if body.contains("grant_type=refresh_token") && self.revoked.load(Ordering::SeqCst) {
                return (400, json!({"error": "invalid_grant"}));
            }
            let claims = base64::engine::general_purpose::URL_SAFE_NO_PAD
                .encode(r#"{"email":"me@example.com"}"#);
            let refresh = body
                .contains("grant_type=authorization_code")
                .then_some("refresh-1");
            return (
                200,
                json!({
                    "access_token": "access", "expires_in": 3600, "refresh_token": refresh,
                    "id_token": format!("h.{claims}.s"),
                    "scope": if self.editable.load(Ordering::SeqCst) {
                        "openid https://www.googleapis.com/auth/calendar.events https://www.googleapis.com/auth/calendar.calendarlist.readonly"
                    } else {
                        "openid https://www.googleapis.com/auth/calendar.readonly"
                    },
                }),
            );
        }
        if line.contains("/calendarList") {
            return (
                200,
                json!({"items": [
                    {"id": "me@example.com", "summary": "Me", "primary": true, "accessRole": "owner", "backgroundColor": "#112233"},
                    {"id": "other", "summary": "Unticked"}
                ]}),
            );
        }
        if line.starts_with("POST") {
            let mut created = self.created.lock();
            created.push(serde_json::from_str(body).unwrap());
            return (200, json!({"id": format!("new-{}", created.len())}));
        }
        match self.reads.fetch_add(1, Ordering::SeqCst) {
            0 => (
                200,
                json!({"items": [event("a", "First"), event("b", "Second")], "nextSyncToken": "s1"}),
            ),
            1 => (
                200,
                json!({"items": [{"id": "a", "status": "cancelled"}, event("b", "Moved")], "nextSyncToken": "s2"}),
            ),
            2 => (
                410,
                json!({"error": {"message": "Sync token is no longer valid"}}),
            ),
            _ => (
                200,
                json!({"items": [event("c", "Fresh")], "nextSyncToken": "s3"}),
            ),
        }
    }
}

async fn serve(fake: Arc<Fake>) -> String {
    let listener = tokio::net::TcpListener::bind(("127.0.0.1", 0))
        .await
        .unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        loop {
            let (mut stream, _) = listener.accept().await.unwrap();
            let fake = fake.clone();
            tokio::spawn(async move {
                let mut buf = Vec::new();
                let mut chunk = [0u8; 4096];
                let (head, body) = loop {
                    let n = stream.read(&mut chunk).await.unwrap_or(0);
                    buf.extend_from_slice(&chunk[..n]);
                    let text = String::from_utf8_lossy(&buf).into_owned();
                    if let Some((head, body)) = text.split_once("\r\n\r\n") {
                        let length: usize = head
                            .to_ascii_lowercase()
                            .lines()
                            .find_map(|l| l.strip_prefix("content-length:")?.trim().parse().ok())
                            .unwrap_or(0);
                        if body.len() >= length || n == 0 {
                            break (head.to_string(), body.to_string());
                        }
                    }
                    if n == 0 {
                        return;
                    }
                };
                let (status, json) = fake.answer(head.lines().next().unwrap_or_default(), &body);
                let json = json.to_string();
                let response = format!(
                    "HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{json}",
                    json.len()
                );
                let _ = stream.write_all(response.as_bytes()).await;
                let _ = stream.shutdown().await;
            });
        }
    });
    base
}

fn titles(service: &CalendarService) -> Vec<String> {
    let mut titles: Vec<String> = service
        .store
        .events_between(
            "2000-01-01T00:00:00.000Z",
            "2100-01-01T00:00:00.000Z",
            "2000-01-01",
            "2100-01-01",
        )
        .unwrap()
        .into_iter()
        .map(|e| e.event.title)
        .collect();
    titles.sort();
    titles
}

/// Plays the browser: follows the sign-in address straight back to the app's listener.
fn browser(url: &str) -> Result<(), String> {
    let url = reqwest::Url::parse(url).unwrap();
    let param = |name: &str| {
        url.query_pairs()
            .find(|(k, _)| k == name)
            .unwrap()
            .1
            .into_owned()
    };
    assert_eq!(param("code_challenge_method"), "S256");
    let back = format!(
        "{}/?code=the-code&state={}",
        param("redirect_uri"),
        param("state")
    );
    tokio::spawn(async move { reqwest::get(back).await.unwrap() });
    Ok(())
}

#[tokio::test]
async fn sign_in_then_full_incremental_and_expired_sync() {
    let fake = Arc::new(Fake::default());
    let base = serve(fake.clone()).await;
    let memory = Memory::default();
    let changes = Arc::new(AtomicUsize::new(0));
    let counter = changes.clone();
    let service = CalendarService::with_google(
        CalendarStore::in_memory().unwrap(),
        Box::new(memory.clone()),
        Box::new(move |_| {
            counter.fetch_add(1, Ordering::SeqCst);
        }),
        GoogleApi::at(
            &format!("{base}/auth"),
            &format!("{base}/token"),
            &format!("{base}/api"),
        ),
    );
    let client = OAuthClient {
        id: "client".into(),
        secret: None,
    };
    let id = service
        .connect_google(client.clone(), false, browser)
        .await
        .unwrap();
    assert_eq!(memory.load(&id)["refresh_token"], "refresh-1");

    service.sync_account(&id, true).await;
    assert_eq!(titles(&service), ["First", "Second"]);
    let account = service.store.account(&id).unwrap().unwrap();
    assert_eq!(account.identity, "me@example.com");
    assert!(account.read_only, "only the read scope was granted");
    assert_eq!(account.status, STATUS_OK);
    let visible: Vec<bool> = account.calendars.iter().map(|c| c.visible).collect();
    assert_eq!(visible, [true, false]);

    service.sync_account(&id, false).await;
    assert_eq!(titles(&service), ["Moved"]);
    let incremental = fake.requests.lock().last().unwrap().clone();
    assert!(incremental.contains("syncToken=s1"));
    assert!(!incremental.contains("timeMin"));

    // 410: everything is read again and what vanished meanwhile is gone.
    service.sync_account(&id, false).await;
    assert_eq!(titles(&service), ["Fresh"]);
    assert!(changes.load(Ordering::SeqCst) >= 4);

    // Signing in again as the same person is the same account.
    let again = service
        .connect_google(client, false, browser)
        .await
        .unwrap();
    assert_eq!(again, id);
    assert_eq!(service.store.accounts().unwrap().len(), 1);

    // A revoked grant asks for sign-in and keeps what was already read.
    fake.revoked.store(true, Ordering::SeqCst);
    service.access.lock().clear();
    service.sync_account(&id, false).await;
    let account = service.store.account(&id).unwrap().unwrap();
    assert_eq!(account.status, STATUS_NEEDS_REAUTH);
    assert_eq!(titles(&service), ["Fresh"]);

    service.remove_account(&id).await.unwrap();
    assert!(titles(&service).is_empty());
    assert!(memory.0.lock().is_empty());
}

#[test]
fn a_hidden_calendar_leaves_the_view_and_keeps_the_chosen_colour() {
    let store = CalendarStore::in_memory().unwrap();
    let id = store.save_account(PROVIDER_GOOGLE, "a@b.c", true).unwrap();
    let remote = [RemoteCalendar {
        remote_id: "r".into(),
        name: "R".into(),
        color: Some("#000000".into()),
        is_primary: true,
        ..Default::default()
    }];
    store.replace_calendars(&id, &remote).unwrap();
    let calendar = store.account(&id).unwrap().unwrap().calendars[0].id.clone();
    let day = EventRecord {
        remote_id: "d".into(),
        all_day: true,
        start_date: Some(Utc::now().date_naive().to_string()),
        end_date: Some(
            (Utc::now() + chrono::Duration::days(1))
                .date_naive()
                .to_string(),
        ),
        ..Default::default()
    };
    let window = Window::around(Utc::now());
    store
        .apply_sync(
            &calendar,
            &[Change::Upsert(Box::new(day.clone()))],
            true,
            Some("c"),
            window,
        )
        .unwrap();
    let find = || {
        store
            .events_between(
                "2000-01-01T00:00:00.000Z",
                "2100-01-01T00:00:00.000Z",
                "2000-01-01",
                "2100-01-01",
            )
            .unwrap()
    };
    store
        .set_calendar_prefs(&calendar, None, Some("#ff0000"))
        .unwrap();
    store.replace_calendars(&id, &remote).unwrap();
    assert_eq!(find()[0].color.as_deref(), Some("#ff0000"));
    // An all-day event ending where the range begins is not in it.
    let end = day.end_date.clone().unwrap();
    assert!(store
        .events_between(
            "2000-01-01T00:00:00.000Z",
            "2100-01-01T00:00:00.000Z",
            &end,
            "2100-01-01"
        )
        .unwrap()
        .is_empty());
    store
        .set_calendar_prefs(&calendar, Some(false), None)
        .unwrap();
    assert!(find().is_empty());
}

#[tokio::test]
async fn new_events_go_only_into_a_writable_calendar() {
    let fake = Arc::new(Fake::default());
    let base = serve(fake.clone()).await;
    let service = CalendarService::with_google(
        CalendarStore::in_memory().unwrap(),
        Box::new(Memory::default()),
        Box::new(|_| {}),
        GoogleApi::at(
            &format!("{base}/auth"),
            &format!("{base}/token"),
            &format!("{base}/api"),
        ),
    );
    let client = OAuthClient {
        id: "client".into(),
        secret: None,
    };
    let draft = planner::EntryDraft {
        kind: "event".into(),
        title: "Review".into(),
        date: "2026-12-07".into(),
        times: vec!["09:00".into(), "15:00".into()],
        duration_min: 30,
        ..Default::default()
    };

    let id = service
        .connect_google(client.clone(), true, browser)
        .await
        .unwrap();
    service.sync_account(&id, true).await;
    let calendar = service.store.account(&id).unwrap().unwrap().calendars[0]
        .id
        .clone();
    let (created, error) = service
        .create_events(&calendar, &draft, "UTC")
        .await
        .unwrap_err();
    assert!(created.is_empty() && error.contains("cannot be written"));

    fake.editable.store(true, Ordering::SeqCst);
    service
        .connect_google(client, false, browser)
        .await
        .unwrap();
    let created = service
        .create_events(&calendar, &draft, "UTC")
        .await
        .unwrap();
    assert_eq!(created, ["new-1", "new-2"]);
    assert_eq!(
        fake.created.lock()[1]["start"]["dateTime"],
        "2026-12-07T15:00:00"
    );
}

#[test]
fn saved_entries_come_back_and_linked_events_are_announced_from_the_synced_copy() {
    let dir = tempfile::tempdir().unwrap();
    let db = crate::db::Database::open(dir.path()).unwrap();
    let draft = planner::validate(planner::EntryDraft {
        kind: "reminder".into(),
        title: "Call".into(),
        date: "2030-01-07".into(),
        times: vec!["09:00".into()],
        ..Default::default()
    })
    .unwrap();
    let saved = db.save_planner_entry(None, &draft).unwrap();
    assert_eq!(db.planner_entries().unwrap(), [saved.clone()]);
    db.set_planner_mark(&saved.id, "2030-01-07T09:00", planner::MARK_DONE, true)
        .unwrap();
    assert_eq!(db.planner_marks().unwrap().len(), 1);
    db.delete_planner_entry(&saved.id).unwrap();
    assert!(db.planner_entries().unwrap().is_empty() && db.planner_marks().unwrap().is_empty());

    let store = CalendarStore::in_memory().unwrap();
    let account = store.save_account(PROVIDER_GOOGLE, "a@b.c", false).unwrap();
    store
        .replace_calendars(
            &account,
            &[RemoteCalendar {
                remote_id: "r".into(),
                is_primary: true,
                ..Default::default()
            }],
        )
        .unwrap();
    let calendar = store.account(&account).unwrap().unwrap().calendars[0]
        .id
        .clone();
    let now = Utc::now();
    let event = EventRecord {
        remote_id: "series_1".into(),
        series_id: Some("series".into()),
        title: "Moved in Google".into(),
        start_utc: Some(fmt_instant(now + chrono::Duration::minutes(4))),
        end_utc: Some(fmt_instant(now + chrono::Duration::minutes(34))),
        ..Default::default()
    };
    store
        .apply_sync(
            &calendar,
            &[Change::Upsert(Box::new(event))],
            true,
            None,
            Window::around(now),
        )
        .unwrap();
    db.add_planner_link(&planner::ExternalLink {
        id: "link-1".into(),
        calendar_id: calendar,
        remote_id: "series".into(),
        kind: "event".into(),
        remind_before_min: Some(5),
        people: Vec::new(),
        created_at: fmt_instant(now),
    })
    .unwrap();
    let due = alerts::due(&db, &store, &Utc, now).unwrap();
    assert_eq!(due.len(), 1);
    assert_eq!(due[0].title, "Moved in Google");
    db.set_planner_mark(&due[0].id, &due[0].occurrence, planner::MARK_ALERTED, true)
        .unwrap();
    assert!(alerts::due(&db, &store, &Utc, now).unwrap().is_empty());
}
