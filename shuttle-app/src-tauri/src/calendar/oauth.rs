//! Sign-in for a desktop app: PKCE, and a one-shot listener on the loopback address that the
//! system browser is redirected to.

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use sha2::{Digest, Sha256};
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};
use uuid::Uuid;

/// How long the browser has to come back.
pub const SIGN_IN_TIMEOUT: Duration = Duration::from_secs(300);

pub fn random_token() -> String {
    format!("{}{}", Uuid::new_v4().simple(), Uuid::new_v4().simple())
}

pub struct Pkce {
    pub verifier: String,
    pub challenge: String,
}

impl Pkce {
    pub fn new() -> Self {
        let verifier = random_token();
        let challenge = challenge_for(&verifier);
        Self {
            verifier,
            challenge,
        }
    }
}

fn challenge_for(verifier: &str) -> String {
    URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()))
}

/// What one request to the listener means.
#[derive(Debug, PartialEq)]
enum Redirect {
    Code(String),
    Denied(String),
    /// A favicon, a stray visit, or a redirect carrying someone else's `state`.
    Ignore,
}

fn read_redirect(request_line: &str, state: &str) -> Redirect {
    let Some(path) = request_line
        .strip_prefix("GET ")
        .and_then(|rest| rest.split(' ').next())
    else {
        return Redirect::Ignore;
    };
    let Ok(url) = reqwest::Url::parse(&format!("http://127.0.0.1{path}")) else {
        return Redirect::Ignore;
    };
    let param = |name: &str| {
        url.query_pairs()
            .find(|(k, _)| k == name)
            .map(|(_, v)| v.into_owned())
    };
    if param("state").as_deref() != Some(state) {
        return Redirect::Ignore;
    }
    match (param("code"), param("error")) {
        (_, Some(error)) => Redirect::Denied(error),
        (Some(code), None) => Redirect::Code(code),
        _ => Redirect::Ignore,
    }
}

/// Waits for the provider to send the browser back with an authorization code.
pub async fn wait_for_code(listener: TcpListener, state: &str) -> Result<String, String> {
    let accept = async {
        loop {
            let (stream, _) = listener.accept().await.map_err(|e| e.to_string())?;
            if let Some(result) = answer(stream, state).await {
                return result;
            }
        }
    };
    tokio::time::timeout(SIGN_IN_TIMEOUT, accept)
        .await
        .map_err(|_| "Sign-in timed out. Try again.".to_string())?
}

async fn answer(mut stream: TcpStream, state: &str) -> Option<Result<String, String>> {
    let mut buf = Vec::new();
    let mut chunk = [0u8; 1024];
    let read = async {
        while !buf.windows(2).any(|w| w == b"\r\n") && buf.len() < 16 * 1024 {
            match stream.read(&mut chunk).await {
                Ok(0) | Err(_) => break,
                Ok(n) => buf.extend_from_slice(&chunk[..n]),
            }
        }
    };
    tokio::time::timeout(Duration::from_secs(5), read)
        .await
        .ok()?;
    let text = String::from_utf8_lossy(&buf);
    let outcome = read_redirect(text.lines().next().unwrap_or_default(), state);
    let (status, message) = match &outcome {
        Redirect::Code(_) => (
            "200 OK",
            "Signed in. You can close this tab and return to Shuttle.",
        ),
        Redirect::Denied(_) => ("200 OK", "Sign-in was cancelled. You can close this tab."),
        Redirect::Ignore => ("404 Not Found", "Nothing here."),
    };
    let body = format!(
        "<!doctype html><meta charset=utf-8><title>Shuttle</title><body style=\"font-family:system-ui;padding:3rem\"><p>{message}</p>"
    );
    let response = format!(
        "HTTP/1.1 {status}\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let _ = stream.write_all(response.as_bytes()).await;
    let _ = stream.shutdown().await;
    match outcome {
        Redirect::Code(code) => Some(Ok(code)),
        Redirect::Denied(error) => Some(Err(format!("Sign-in was not completed ({error})."))),
        Redirect::Ignore => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn challenge_matches_the_rfc_7636_example() {
        assert_eq!(
            challenge_for("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"),
            "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
        );
        assert!(Pkce::new().verifier.len() >= 43);
    }

    #[test]
    fn only_a_redirect_with_our_state_counts() {
        assert_eq!(
            read_redirect("GET /?state=s&code=4%2Fabc HTTP/1.1", "s"),
            Redirect::Code("4/abc".into())
        );
        assert_eq!(
            read_redirect("GET /?state=other&code=x HTTP/1.1", "s"),
            Redirect::Ignore
        );
        assert_eq!(
            read_redirect("GET /favicon.ico HTTP/1.1", "s"),
            Redirect::Ignore
        );
        assert_eq!(
            read_redirect("GET /?state=s&error=access_denied HTTP/1.1", "s"),
            Redirect::Denied("access_denied".into())
        );
    }
}
