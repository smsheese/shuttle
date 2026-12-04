use crate::config::{AppConfig, NotificationConfig};
use crate::db::Database;
use crate::models::{Account, Conversation, ConversationType};
use chrono::{Local, NaiveTime};
use std::path::Path;

/// The id Windows and macOS know the app by. Must match `identifier` in tauri.conf.json: the
/// Windows installer stamps that one on the Start menu shortcut.
#[cfg(any(windows, target_os = "macos", test))]
const APP_ID: &str = "com.shuttle.app";

/// Make desktop notifications show up as Shuttle's. Linux reads the name sent with each one;
/// Windows and macOS look the sending app up by id. Failure only costs the name and icon, so it
/// is logged and startup carries on.
pub fn register_app_identity(data_dir: &Path) {
    #[cfg(windows)]
    if let Err(e) = register_windows_identity(data_dir) {
        tracing::warn!(target: "shuttle::notification", "app identity not registered: {e}");
    }
    // A development build has no installed bundle, so this fails there and macOS keeps its
    // default sender.
    #[cfg(target_os = "macos")]
    if let Err(e) = notify_rust::set_application(APP_ID) {
        tracing::debug!(target: "shuttle::notification", "app identity not set: {e}");
    }
    #[cfg(not(windows))]
    let _ = data_dir;
}

/// Without an id of its own, a toast is sent as PowerShell. This per-user registry entry gives
/// Windows the name and icon for ours, including in a development build that no installer has
/// created a shortcut for.
#[cfg(windows)]
fn register_windows_identity(data_dir: &Path) -> std::io::Result<()> {
    use windows_sys::Win32::System::Registry::{RegSetKeyValueW, HKEY_CURRENT_USER, REG_SZ};

    let icon = data_dir.join("notification-icon.png");
    let bytes: &[u8] = include_bytes!("../icons/128x128.png");
    if std::fs::read(&icon).ok().as_deref() != Some(bytes) {
        std::fs::write(&icon, bytes)?;
    }

    let wide = |s: &str| s.encode_utf16().chain([0]).collect::<Vec<u16>>();
    let key = wide(&format!("Software\\Classes\\AppUserModelId\\{APP_ID}"));
    for (name, value) in [
        ("DisplayName", "Shuttle".to_string()),
        ("IconUri", icon.to_string_lossy().into_owned()),
    ] {
        let name = wide(name);
        let value = wide(&value);
        // SAFETY: every pointer is to a null-terminated buffer that outlives the call, and the
        // length is that buffer's size in bytes.
        let status = unsafe {
            RegSetKeyValueW(
                HKEY_CURRENT_USER,
                key.as_ptr(),
                name.as_ptr(),
                REG_SZ,
                value.as_ptr().cast(),
                std::mem::size_of_val(value.as_slice()) as u32,
            )
        };
        if status != 0 {
            return Err(std::io::Error::from_raw_os_error(status as i32));
        }
    }
    Ok(())
}

pub fn notify(title: &str, body: &str) {
    show(title, None, body);
}

/// A new message: who wrote it and in which chat, the account it reached, then the text.
pub fn notify_message(account: &Account, conv: &Conversation, sender: Option<&str>, text: &str) {
    let (title, context) = message_heading(
        &account.connector_id,
        &account.name,
        &conv.conversation_type,
        &conv.title,
        sender,
    );
    show(&title, Some(&context), text);
}

/// The first two lines of a message notification. A direct chat is named by its chat title
/// (the saved contact), not by whatever name the sender gave themselves. A group or channel
/// names the sender too, when there is one besides the chat itself.
fn message_heading(
    connector_id: &str,
    account_name: &str,
    kind: &ConversationType,
    chat: &str,
    sender: Option<&str>,
) -> (String, String) {
    let chat = chat.trim();
    let sender = sender
        .map(str::trim)
        .filter(|s| !s.is_empty() && *s != chat);
    let title = match sender {
        Some(sender) if chat.is_empty() => sender.to_string(),
        Some(sender) if *kind != ConversationType::Direct => format!("{sender} · {chat}"),
        _ if chat.is_empty() => "New message".to_string(),
        _ => chat.to_string(),
    };
    let platform = platform_name(connector_id);
    let account = account_name.trim();
    let context = if account.is_empty() || account.eq_ignore_ascii_case(&platform) {
        platform
    } else {
        format!("{platform} · {account}")
    };
    (title, context)
}

fn platform_name(connector_id: &str) -> String {
    if connector_id == "whatsapp" {
        return "WhatsApp".to_string();
    }
    let mut chars = connector_id.chars();
    chars
        .next()
        .map(|first| first.to_uppercase().chain(chars).collect())
        .unwrap_or_default()
}

fn show(title: &str, context: Option<&str>, body: &str) {
    tracing::info!(
        target: "shuttle::notification",
        title = %title,
        context = context.unwrap_or_default(),
        body = %body,
        "desktop notification"
    );
    let preview: String = body.chars().take(180).collect();
    // The Linux notification spec has no subtitle line, so there the context leads the body.
    #[cfg(not(any(windows, target_os = "macos")))]
    let preview = match context {
        Some(context) => format!("{context}\n{preview}"),
        None => preview,
    };
    let mut notification = notify_rust::Notification::new();
    notification
        .summary(title)
        .body(&preview)
        .appname("Shuttle")
        .timeout(notify_rust::Timeout::Milliseconds(8000));
    #[cfg(windows)]
    notification.app_id(APP_ID);
    #[cfg(any(windows, target_os = "macos"))]
    if let Some(context) = context {
        notification.subtitle(context);
    }
    if let Err(e) = notification.show() {
        tracing::debug!(target: "shuttle::notification", "native notify failed: {e}");
    }
}

pub fn in_quiet_hours(cfg: &NotificationConfig) -> bool {
    if !cfg.quiet_hours_enabled {
        return false;
    }
    let Ok(start) = NaiveTime::parse_from_str(&cfg.quiet_hours_start, "%H:%M") else {
        return false;
    };
    let Ok(end) = NaiveTime::parse_from_str(&cfg.quiet_hours_end, "%H:%M") else {
        return false;
    };
    let now = Local::now().time();
    if start <= end {
        now >= start && now < end
    } else {
        now >= start || now < end
    }
}

/// Most specific wins: muted always blocks. Then chat → account → app-wide + quiet hours.
pub fn should_notify(cfg: &AppConfig, account: &Account, conv: &Conversation) -> bool {
    if conv.muted || account.muted {
        return false;
    }
    if let Some(chat) = conv.notify_enabled {
        if !chat {
            return false;
        }
    } else if let Some(acct) = account.notify_enabled {
        if !acct {
            return false;
        }
    }
    if !cfg.notifications.enabled || in_quiet_hours(&cfg.notifications) {
        return false;
    }
    true
}

pub fn should_send_receipt(account: &Account, conv: &Conversation) -> bool {
    conv.send_receipts.unwrap_or(account.send_receipts)
}

pub fn should_notify_ids(
    db: &Database,
    cfg: &AppConfig,
    account_id: &str,
    conversation_id: &str,
) -> bool {
    let Ok(account) = db.get_account(account_id) else {
        return false;
    };
    let Ok(conv) = db.get_conversation(conversation_id) else {
        return false;
    };
    should_notify(cfg, &account, &conv)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn app_id_matches_the_bundle_identifier() {
        let conf: serde_json::Value =
            serde_json::from_str(include_str!("../tauri.conf.json")).unwrap();
        assert_eq!(conf["identifier"], APP_ID);
    }

    fn heading(kind: ConversationType, chat: &str, sender: Option<&str>) -> (String, String) {
        message_heading("telegram", "Work", &kind, chat, sender)
    }

    #[test]
    fn a_group_notification_names_the_sender_the_chat_and_the_account() {
        assert_eq!(
            heading(ConversationType::Group, "Family", Some("Sam")),
            ("Sam · Family".into(), "Telegram · Work".into())
        );
    }

    #[test]
    fn a_direct_chat_is_named_once_by_its_title() {
        let (title, _) = heading(ConversationType::Direct, "Dad", Some("Daniel"));
        assert_eq!(title, "Dad");
    }

    #[test]
    fn a_channel_posting_as_itself_is_named_once() {
        for sender in [None, Some("News"), Some("  ")] {
            let (title, _) = heading(ConversationType::Channel, "News", sender);
            assert_eq!(title, "News");
        }
    }

    #[test]
    fn missing_names_still_leave_a_title_and_the_platform() {
        let (title, context) =
            message_heading("whatsapp", "WhatsApp", &ConversationType::Direct, "", None);
        assert_eq!(
            (title.as_str(), context.as_str()),
            ("New message", "WhatsApp")
        );
    }
}
