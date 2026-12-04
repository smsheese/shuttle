//! Telemetry and build-channel configuration.
//!
//! Resolution order (first non-empty wins):
//! 1. Process environment (including values loaded from `.env`)
//! 2. Values baked in at compile time (`option_env!` / `cargo:rustc-env`)

/// Load `.env` from the repo root, `shuttle-app/`, or the current directory.
/// Existing process env vars are not overwritten.
pub fn load_dotenv() {
    for path in candidate_env_files() {
        if path.is_file() {
            let _ = dotenvy::from_path(&path);
            tracing::debug!("loaded env file {}", path.display());
            break;
        }
    }
}

fn candidate_env_files() -> Vec<std::path::PathBuf> {
    let mut paths = Vec::new();
    if let Ok(cwd) = std::env::current_dir() {
        paths.push(cwd.join(".env"));
        paths.push(cwd.join("shuttle-app").join(".env"));
    }
    let manifest = std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    paths.push(manifest.join(".env"));
    paths.push(manifest.join("..").join(".env"));
    paths.push(manifest.join("..").join("..").join(".env"));
    paths
}

pub fn posthog_api_key() -> Option<String> {
    runtime_or_embedded("POSTHOG_API_KEY", option_env!("SHUTTLE_POSTHOG_API_KEY"))
}

/// Shuttle's own Telegram `api_id` / `api_hash` (from https://my.telegram.org), as a pair.
/// Without them the Telegram form asks the person for their own.
pub fn telegram_api_credentials() -> Option<(String, String)> {
    let id = runtime_or_embedded(
        "SHUTTLE_TELEGRAM_API_ID",
        option_env!("SHUTTLE_TELEGRAM_API_ID"),
    )?;
    let hash = runtime_or_embedded(
        "SHUTTLE_TELEGRAM_API_HASH",
        option_env!("SHUTTLE_TELEGRAM_API_HASH"),
    )?;
    Some((id, hash))
}

/// Shuttle's own Google OAuth "Desktop app" client, and its secret when it has one. Without it
/// the calendar sign-in asks for the person's own.
pub fn google_oauth_client() -> Option<(String, Option<String>)> {
    let id = runtime_or_embedded(
        "SHUTTLE_GOOGLE_CLIENT_ID",
        option_env!("SHUTTLE_GOOGLE_CLIENT_ID"),
    )?;
    let secret = runtime_or_embedded(
        "SHUTTLE_GOOGLE_CLIENT_SECRET",
        option_env!("SHUTTLE_GOOGLE_CLIENT_SECRET"),
    );
    Some((id, secret))
}

pub fn posthog_host() -> String {
    runtime_or_embedded("POSTHOG_HOST", option_env!("SHUTTLE_POSTHOG_HOST"))
        .unwrap_or_else(|| "https://eu.i.posthog.com".into())
}

pub fn build_channel() -> String {
    let raw = runtime_or_embedded(
        "SHUTTLE_BUILD_CHANNEL",
        option_env!("SHUTTLE_EMBEDDED_BUILD_CHANNEL"),
    )
    .unwrap_or_else(|| "testing".into());
    normalize_environment(&raw)
}

/// PostHog environment: `testing` or `production`.
pub fn telemetry_environment() -> String {
    build_channel()
}

fn normalize_environment(value: &str) -> String {
    match value.trim().to_ascii_lowercase().as_str() {
        "prod" | "production" => "production".into(),
        _ => "testing".into(),
    }
}

pub fn git_commit() -> Option<String> {
    runtime_or_embedded(
        "SHUTTLE_GIT_COMMIT",
        option_env!("SHUTTLE_EMBEDDED_GIT_COMMIT"),
    )
}

fn runtime_or_embedded(key: &str, embedded: Option<&str>) -> Option<String> {
    if let Ok(value) = std::env::var(key) {
        let trimmed = value.trim();
        if !trimmed.is_empty() {
            return Some(trimmed.to_string());
        }
    }
    embedded
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_string)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_runtime_falls_through() {
        // Safety: tests run serially enough for this crate's env helper.
        std::env::remove_var("SHUTTLE_TEST_ENV_KEY");
        assert!(runtime_or_embedded("SHUTTLE_TEST_ENV_KEY", None).is_none());
        assert_eq!(
            runtime_or_embedded("SHUTTLE_TEST_ENV_KEY", Some("example")).unwrap(),
            "example"
        );
        assert_eq!(normalize_environment("prod"), "production");
        assert_eq!(normalize_environment("dev"), "testing");
    }
}
