//! OS-backed credential storage. Passwords never go in SQLite or the frontend.
//!
//! Windows Credential Manager holds at most 2560 bytes per entry (about 1280 characters, stored
//! as UTF-16), less than some OAuth refresh tokens. Longer values are split over several entries
//! and the account's own entry then only names them. The same layout is used on every system.

use serde_json::Value;
use std::fs;
use std::path::{Path, PathBuf};

const SERVICE: &str = "com.shuttle.app";

/// Longest value kept in one keyring entry, in UTF-16 code units.
const ENTRY_LIMIT: usize = 1200;
const CHUNKS_KEY: &str = "__shuttle_chunks";

#[cfg(unix)]
fn restrict_file(path: &Path) {
    use std::os::unix::fs::PermissionsExt;
    let _ = fs::set_permissions(path, fs::Permissions::from_mode(0o600));
}

/// On Windows the file inherits the access list of the person's own profile folder.
#[cfg(not(unix))]
fn restrict_file(_path: &Path) {}

fn fallback_path(data_dir: &Path, account_id: &str) -> PathBuf {
    let dir = data_dir.join("secrets");
    let _ = fs::create_dir_all(&dir);
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let _ = fs::set_permissions(&dir, fs::Permissions::from_mode(0o700));
    }
    dir.join(format!("{account_id}.json"))
}

fn persistable(credentials: &Value) -> Value {
    let mut out = serde_json::Map::new();
    if let Some(obj) = credentials.as_object() {
        for (k, v) in obj {
            if matches!(
                k.as_str(),
                "code" | "verification_code" | "captcha" | "two_factor_code"
            ) {
                continue;
            }
            if v.is_null() {
                continue;
            }
            if v.as_str().is_some_and(|s| s.is_empty()) {
                continue;
            }
            out.insert(k.clone(), v.clone());
        }
    }
    Value::Object(out)
}

fn merge(base: Value, overlay: &Value) -> Value {
    let mut map = base.as_object().cloned().unwrap_or_default();
    if let Some(obj) = overlay.as_object() {
        for (k, v) in obj {
            if v.is_null() || v.as_str().is_some_and(str::is_empty) {
                continue;
            }
            map.insert(k.clone(), v.clone());
        }
    }
    Value::Object(map)
}

/// Named entries of the OS keyring.
trait Vault {
    fn get(&self, name: &str) -> Option<String>;
    fn set(&self, name: &str, value: &str) -> Result<(), String>;
    fn remove(&self, name: &str);
}

struct Keyring;

impl Vault for Keyring {
    fn get(&self, name: &str) -> Option<String> {
        keyring::Entry::new(SERVICE, name).ok()?.get_password().ok()
    }

    fn set(&self, name: &str, value: &str) -> Result<(), String> {
        keyring::Entry::new(SERVICE, name)
            .and_then(|entry| entry.set_password(value))
            .map_err(|e| e.to_string())
    }

    fn remove(&self, name: &str) {
        if let Ok(entry) = keyring::Entry::new(SERVICE, name) {
            let _ = entry.delete_credential();
        }
    }
}

/// `(generation, count)` when an account's entry points at chunk entries.
fn chunk_marker(raw: &str) -> Option<(String, u64)> {
    let value: Value = serde_json::from_str(raw).ok()?;
    let marker = value.get(CHUNKS_KEY)?;
    Some((
        marker.get("gen")?.as_str()?.to_string(),
        marker.get("n")?.as_u64()?,
    ))
}

fn chunk_name(account_id: &str, generation: &str, index: u64) -> String {
    format!("{account_id}#{generation}#{index}")
}

fn remove_chunks(vault: &dyn Vault, account_id: &str, marker: Option<(String, u64)>) {
    if let Some((generation, count)) = marker {
        for i in 0..count {
            vault.remove(&chunk_name(account_id, &generation, i));
        }
    }
}

fn split_for_entries(raw: &str) -> Vec<String> {
    let mut parts = vec![String::new()];
    let mut units = 0;
    for c in raw.chars() {
        if units + c.len_utf16() > ENTRY_LIMIT {
            parts.push(String::new());
            units = 0;
        }
        units += c.len_utf16();
        parts.last_mut().expect("never empty").push(c);
    }
    parts
}

fn vault_read(vault: &dyn Vault, account_id: &str) -> Option<Value> {
    let raw = vault.get(account_id)?;
    let raw = match chunk_marker(&raw) {
        Some((generation, count)) => (0..count)
            .map(|i| vault.get(&chunk_name(account_id, &generation, i)))
            .collect::<Option<String>>()?,
        None => raw,
    };
    serde_json::from_str(&raw).ok()
}

/// Chunks are written under a new generation before the account's entry is switched to them, so
/// an interrupted write leaves the previous value readable.
fn vault_write(vault: &dyn Vault, account_id: &str, raw: &str) -> Result<(), String> {
    let previous = vault.get(account_id).as_deref().and_then(chunk_marker);
    let parts = split_for_entries(raw);
    if parts.len() == 1 {
        vault.set(account_id, raw)?;
    } else {
        let generation = uuid::Uuid::new_v4().simple().to_string();
        let marker = (generation.clone(), parts.len() as u64);
        for (i, part) in parts.iter().enumerate() {
            if let Err(e) = vault.set(&chunk_name(account_id, &generation, i as u64), part) {
                remove_chunks(vault, account_id, Some(marker));
                return Err(e);
            }
        }
        let head = serde_json::json!({ CHUNKS_KEY: { "gen": generation, "n": parts.len() } });
        if let Err(e) = vault.set(account_id, &head.to_string()) {
            remove_chunks(vault, account_id, Some(marker));
            return Err(e);
        }
    }
    remove_chunks(vault, account_id, previous);
    Ok(())
}

fn vault_delete(vault: &dyn Vault, account_id: &str) {
    let marker = vault.get(account_id).as_deref().and_then(chunk_marker);
    vault.remove(account_id);
    remove_chunks(vault, account_id, marker);
}

/// A fallback file exists only when the last save could not reach the keyring (a successful
/// save removes it), so it is newer than anything the keyring still holds.
fn load_from(vault: &dyn Vault, data_dir: &Path, account_id: &str) -> Value {
    fs::read_to_string(fallback_path(data_dir, account_id))
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .or_else(|| vault_read(vault, account_id))
        .unwrap_or(Value::Object(Default::default()))
}

fn save_to(
    vault: &dyn Vault,
    data_dir: &Path,
    account_id: &str,
    credentials: &Value,
) -> Result<(), String> {
    let merged = persistable(&merge(load_from(vault, data_dir, account_id), credentials));
    let raw = serde_json::to_string(&merged).map_err(|e| e.to_string())?;
    match vault_write(vault, account_id, &raw) {
        Ok(()) => {
            let _ = fs::remove_file(fallback_path(data_dir, account_id));
            return Ok(());
        }
        Err(err) => tracing::warn!("OS keyring unavailable ({err}); using file fallback"),
    }
    let path = fallback_path(data_dir, account_id);
    fs::write(&path, raw).map_err(|e| e.to_string())?;
    restrict_file(&path);
    vault_delete(vault, account_id);
    Ok(())
}

pub fn load(data_dir: &Path, account_id: &str) -> Value {
    load_from(&Keyring, data_dir, account_id)
}

pub fn save(data_dir: &Path, account_id: &str, credentials: &Value) -> Result<(), String> {
    save_to(&Keyring, data_dir, account_id, credentials)
}

pub fn delete(data_dir: &Path, account_id: &str) {
    vault_delete(&Keyring, account_id);
    let _ = fs::remove_file(fallback_path(data_dir, account_id));
}

#[cfg(test)]
mod tests {
    use super::*;
    use parking_lot::Mutex;
    use serde_json::json;
    use std::collections::HashMap;

    /// Behaves like Windows Credential Manager: 2560 bytes of UTF-16 per entry.
    #[derive(Default)]
    struct SmallVault {
        entries: Mutex<HashMap<String, String>>,
        locked: std::sync::atomic::AtomicBool,
    }

    impl Vault for SmallVault {
        fn get(&self, name: &str) -> Option<String> {
            self.entries.lock().get(name).cloned()
        }
        fn set(&self, name: &str, value: &str) -> Result<(), String> {
            if self.locked.load(std::sync::atomic::Ordering::SeqCst) {
                return Err("locked".into());
            }
            if value.encode_utf16().count() * 2 > 2560 {
                return Err("too long".into());
            }
            self.entries.lock().insert(name.into(), value.into());
            Ok(())
        }
        fn remove(&self, name: &str) {
            self.entries.lock().remove(name);
        }
    }

    #[test]
    fn long_values_are_split_replaced_and_deleted() {
        let dir = tempfile::tempdir().unwrap();
        let vault = SmallVault::default();
        let long = "t😀".repeat(2000);
        save_to(
            &vault,
            dir.path(),
            "cal-1",
            &json!({ "refresh_token": long }),
        )
        .unwrap();
        assert_eq!(
            load_from(&vault, dir.path(), "cal-1")["refresh_token"],
            long
        );
        assert!(!fallback_path(dir.path(), "cal-1").exists());
        let first = vault.entries.lock().len();
        assert!(first > 1);

        let next = "n".repeat(6000);
        save_to(
            &vault,
            dir.path(),
            "cal-1",
            &json!({ "refresh_token": next }),
        )
        .unwrap();
        assert_eq!(
            load_from(&vault, dir.path(), "cal-1")["refresh_token"],
            next
        );
        let raw = json!({ "refresh_token": next }).to_string();
        assert_eq!(
            vault.entries.lock().len(),
            split_for_entries(&raw).len() + 1,
            "old chunks are removed"
        );

        save_to(
            &vault,
            dir.path(),
            "cal-1",
            &json!({ "refresh_token": "short" }),
        )
        .unwrap();
        assert_eq!(vault.entries.lock().len(), 1);
        vault_delete(&vault, "cal-1");
        assert!(vault.entries.lock().is_empty());
    }

    #[test]
    fn a_failed_keyring_save_never_leaves_the_old_value_winning() {
        let dir = tempfile::tempdir().unwrap();
        let vault = SmallVault::default();
        save_to(
            &vault,
            dir.path(),
            "a",
            &json!({ "token": "old", "user": "u" }),
        )
        .unwrap();
        vault
            .locked
            .store(true, std::sync::atomic::Ordering::SeqCst);
        save_to(&vault, dir.path(), "a", &json!({ "token": "new" })).unwrap();
        let loaded = load_from(&vault, dir.path(), "a");
        assert_eq!(loaded["token"], "new");
        assert_eq!(loaded["user"], "u");

        vault
            .locked
            .store(false, std::sync::atomic::Ordering::SeqCst);
        save_to(&vault, dir.path(), "a", &json!({ "token": "newer" })).unwrap();
        assert!(!fallback_path(dir.path(), "a").exists());
        assert_eq!(load_from(&vault, dir.path(), "a")["token"], "newer");
    }
}
