//! Native gateway transport: launch the CLI, exchange the sign-in nonce, and drive the shared client.

use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use rune::Pixels;
use serde_json::json;
use tokio::net::TcpStream;
use tokio::process::Command;
use tokio::sync::mpsc;
use tokio::time::{sleep, timeout};
use tokio_tungstenite::tungstenite::{
    Message,
    client::IntoClientRequest,
    http::header::{COOKIE, ORIGIN},
};
use tokio_tungstenite::{MaybeTlsStream, WebSocketStream, connect_async};
use url::Url;

use crate::app::{Action, Update};
use crate::rpc::{
    Client, Failure, PreviewPage, Result, RootProbe, Rpc, UpgradeStatus, Wire, WireMessage,
    parse_upgrade_status,
};

const REQUEST_TIMEOUT: Duration = Duration::from_secs(20);
const RECONNECT_DELAY: Duration = Duration::from_millis(500);

type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;

struct NativeWire {
    socket: Socket,
    cookie: String,
    origin: String,
}

impl Wire for NativeWire {
    async fn send_text(&mut self, text: String) -> Result<()> {
        self.socket
            .send(Message::Text(text.into()))
            .await
            .map_err(|_| Failure::Connection("The gateway connection was lost."))
    }

    async fn recv_message(&mut self) -> Result<WireMessage> {
        loop {
            match self.socket.next().await {
                Some(Ok(Message::Text(text))) => return Ok(WireMessage::Text(text.to_string())),
                Some(Ok(Message::Binary(bytes))) => return Ok(WireMessage::Binary(bytes.to_vec())),
                Some(Ok(Message::Ping(_))) => self
                    .socket
                    .flush()
                    .await
                    .map_err(|_| Failure::Connection("The gateway connection was lost."))?,
                Some(Ok(Message::Close(_))) | None => break,
                Some(Ok(_)) => {}
                Some(Err(_)) => {
                    return Err(Failure::Connection("The gateway connection was lost."));
                }
            }
        }
        Err(Failure::Connection("The gateway disconnected."))
    }

    async fn download(&mut self, url: &str, file_name: &str) -> Result<String> {
        if !same_gateway_url(&self.origin, url) {
            return Err(Failure::Download(
                "The export link does not belong to the local gateway.".into(),
            ));
        }
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(120))
            .build()
            .map_err(|_| Failure::Download("Could not start the download.".into()))?;
        let reply = http
            .get(url)
            .header(COOKIE, &self.cookie)
            .header(ORIGIN, &self.origin)
            .send()
            .await
            .map_err(|_| {
                Failure::Download("Could not reach the gateway for the download.".into())
            })?;
        if !reply.status().is_success() {
            return Err(Failure::Download(format!(
                "The gateway answered {} for the download.",
                reply.status().as_u16()
            )));
        }
        let bytes = reply
            .bytes()
            .await
            .map_err(|_| Failure::Download("The download was interrupted.".into()))?;
        save_download(file_name, &bytes).map_err(Failure::Download)
    }

    /// One picture the gateway draws, read over the session the socket uses.
    async fn fetch_knowledge_text(&mut self, url: &str) -> Result<Option<String>> {
        if !same_gateway_url(&self.origin, url) {
            return Err(Failure::Download(
                "The document does not belong to the local gateway.".into(),
            ));
        }
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(60))
            .build()
            .map_err(|_| Failure::Download("Could not start the request.".into()))?;
        let reply = http
            .get(url)
            .header(COOKIE, &self.cookie)
            .header(ORIGIN, &self.origin)
            .send()
            .await
            .map_err(|_| {
                Failure::Download("Could not reach the gateway for the document.".into())
            })?;
        if !reply.status().is_success() {
            return Ok(None);
        }
        let mut reply = reply;
        let mut data = Vec::new();
        while let Some(part) = reply
            .chunk()
            .await
            .map_err(|_| Failure::Download("Incomplete document.".into()))?
        {
            if data.len() + part.len() > 8 * 1024 * 1024 {
                return Ok(None);
            }
            data.extend_from_slice(&part);
        }
        Ok(String::from_utf8(data).ok())
    }

    async fn fetch_image(&mut self, url: &str) -> Result<Option<Pixels>> {
        if !same_gateway_url(&self.origin, url) {
            return Err(Failure::Download(
                "The picture does not belong to the local gateway.".into(),
            ));
        }
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(60))
            .build()
            .map_err(|_| Failure::Download("Could not start the request.".into()))?;
        let reply = http
            .get(url)
            .header(COOKIE, &self.cookie)
            .header(ORIGIN, &self.origin)
            .send()
            .await
            .map_err(|_| {
                Failure::Download("Could not reach the gateway for the picture.".into())
            })?;
        if !reply.status().is_success() {
            return Ok(None);
        }
        let bytes = reply
            .bytes()
            .await
            .map_err(|_| Failure::Download("The picture was cut short.".into()))?;
        Ok(crate::rpc::decode_image_bytes(&bytes)
            .map(|(width, height, rgba)| Pixels::from_rgba(width, height, rgba)))
    }

    /// One rendered page of a document, drawn by the gateway's file route.
    async fn fetch_page(&mut self, url: &str) -> Result<PreviewPage> {
        if !same_gateway_url(&self.origin, url) {
            return Err(Failure::Download(
                "The page does not belong to the local gateway.".into(),
            ));
        }
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(200))
            .build()
            .map_err(|_| Failure::Download("Could not start the request.".into()))?;
        let reply = http
            .get(url)
            .header(COOKIE, &self.cookie)
            .header(ORIGIN, &self.origin)
            .send()
            .await
            .map_err(|_| Failure::Download("Could not reach the gateway for the page.".into()))?;
        let status = reply.status().as_u16();
        let pages = reply
            .headers()
            .get("x-raven-pdf-pages")
            .and_then(|value| value.to_str().ok())
            .and_then(|value| value.parse::<u32>().ok());
        if status == 404 {
            return Ok(PreviewPage {
                gone: true,
                ..PreviewPage::default()
            });
        }
        if !(200..300).contains(&status) {
            let detail = reply.text().await.unwrap_or_default().trim().to_owned();
            let error = if detail.is_empty() {
                format!("The gateway answered {status} for this page.")
            } else {
                detail
            };
            return Ok(PreviewPage {
                pages,
                error: Some(error),
                ..PreviewPage::default()
            });
        }
        let bytes = reply
            .bytes()
            .await
            .map_err(|_| Failure::Download("The page was cut short.".into()))?;
        let image = crate::rpc::decode_image_bytes(&bytes)
            .map(|(width, height, rgba)| Pixels::from_rgba(width, height, rgba));
        let error = image
            .is_none()
            .then(|| "This file could not be rendered as a PDF.".to_owned());
        Ok(PreviewPage {
            pages,
            image,
            error,
            gone: false,
        })
    }

    async fn upgrade_status(&mut self) -> Option<UpgradeStatus> {
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(5))
            .build()
            .ok()?;
        let reply = http
            .get(format!("{}/upgrade/status", self.origin))
            .send()
            .await
            .ok()?;
        if !reply.status().is_success() {
            return None;
        }
        parse_upgrade_status(&reply.text().await.ok()?)
    }

    async fn probe_root(&mut self) -> RootProbe {
        let Ok(http) = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(5))
            .build()
        else {
            return RootProbe::Unreachable;
        };
        match http
            .head(format!("{}/", self.origin))
            .header(COOKIE, &self.cookie)
            .header(ORIGIN, &self.origin)
            .send()
            .await
        {
            Ok(reply) => {
                let status = reply.status().as_u16();
                if (200..300).contains(&status) {
                    RootProbe::Ready
                } else if status == 401 || status == 403 {
                    RootProbe::Unauthorized
                } else {
                    RootProbe::Unavailable
                }
            }
            Err(_) => RootProbe::Unreachable,
        }
    }
}

fn same_gateway_url(origin: &str, url: &str) -> bool {
    let (Ok(base), Ok(target)) = (Url::parse(origin), Url::parse(url)) else {
        return false;
    };
    target.scheme() == base.scheme()
        && target.host_str() == base.host_str()
        && target.port_or_known_default() == base.port_or_known_default()
        && target.username().is_empty()
        && target.password().is_none()
}

fn safe_download_name(name: &str) -> String {
    let base = name.rsplit(['/', '\\']).next().unwrap_or("").trim();
    let cleaned: String = base
        .chars()
        .map(|ch| {
            if ch.is_control() || matches!(ch, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|')
            {
                '_'
            } else {
                ch
            }
        })
        .collect();
    let cleaned = cleaned.trim().trim_matches('.').trim();
    if cleaned.is_empty() {
        "export.zip".into()
    } else {
        cleaned.to_owned()
    }
}

fn unique_download_path(dir: &Path, name: &str) -> PathBuf {
    let candidate = dir.join(name);
    if !candidate.exists() {
        return candidate;
    }
    let path = Path::new(name);
    let (stem, extension) = match (
        path.file_stem().and_then(|value| value.to_str()),
        path.extension().and_then(|value| value.to_str()),
    ) {
        (Some(stem), Some(extension)) if !stem.is_empty() => {
            (stem.to_owned(), format!(".{extension}"))
        }
        _ => (name.to_owned(), String::new()),
    };
    for index in 1..10_000 {
        let next = dir.join(format!("{stem} ({index}){extension}"));
        if !next.exists() {
            return next;
        }
    }
    dir.join(format!("{stem}-1{extension}"))
}

fn download_dir() -> Option<PathBuf> {
    if let Some(dir) = std::env::var_os("RAVEN_DOWNLOAD_DIR").filter(|value| !value.is_empty()) {
        return Some(PathBuf::from(dir));
    }
    crate::launch::home_dir().map(|home| home.join("Downloads"))
}

fn save_download_in(dir: &Path, name: &str, bytes: &[u8]) -> std::result::Result<PathBuf, String> {
    std::fs::create_dir_all(dir)
        .map_err(|error| format!("Could not open the downloads folder: {error}"))?;
    let path = unique_download_path(dir, &safe_download_name(name));
    std::fs::write(&path, bytes).map_err(|error| format!("Could not save the export: {error}"))?;
    Ok(path)
}

fn save_download(name: &str, bytes: &[u8]) -> std::result::Result<String, String> {
    let dir = download_dir().ok_or_else(|| "Could not find a downloads folder.".to_owned())?;
    save_download_in(&dir, name, bytes).map(|path| path.display().to_string())
}

struct Endpoint {
    origin: String,
    socket: String,
    cookie_name: String,
    nonce: String,
}

impl Endpoint {
    fn from_launch_output(output: &[u8]) -> Result<Self> {
        let url = std::str::from_utf8(output)
            .ok()
            .and_then(|value| Url::parse(value.trim()).ok())
            .ok_or(Failure::Protocol("Raven returned an invalid launch link."))?;
        if url.scheme() != "http"
            || url.host_str() != Some("127.0.0.1")
            || url.path() != "/auth"
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
        {
            return Err(Failure::Protocol(
                "Raven returned a launch link outside the local gateway.",
            ));
        }
        let (Some(port), Some(nonce)) = (url.port_or_known_default(), url.fragment()) else {
            return Err(Failure::Protocol(
                "Raven returned an incomplete sign-in link.",
            ));
        };
        if nonce.is_empty()
            || !nonce
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || b"-_".contains(&byte))
        {
            return Err(Failure::Protocol("Raven returned an invalid sign-in link."));
        }
        Ok(Self {
            origin: format!("http://127.0.0.1:{port}"),
            socket: format!("ws://127.0.0.1:{port}/rpc"),
            cookie_name: format!("raven_session_{port}"),
            nonce: nonce.to_owned(),
        })
    }

    async fn launch() -> Result<Self> {
        let plan = crate::launch::plan().map_err(Failure::Connection)?;
        let mut command = Command::new(&plan.program);
        command
            .args(["web", "--print-url"])
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        if let Some(cwd) = &plan.cwd {
            command.current_dir(cwd);
        }
        if let Some(home) = &plan.raven_home {
            command.env("RAVEN_HOME", home);
        }
        if let Some(path) = &plan.path {
            command.env("PATH", path);
        }
        #[cfg(windows)]
        command.creation_flags(0x0800_0000);
        let output = timeout(Duration::from_secs(90), command.output())
            .await
            .map_err(|_| Failure::Connection("Raven took too long to start."))?
            .map_err(|_| Failure::Connection("Could not start the Raven launcher."))?;
        if !output.status.success() {
            return Err(Failure::Connection(
                "Could not start Raven. Check that the Raven CLI is installed and configured.",
            ));
        }
        Self::from_launch_output(&output.stdout)
    }

    async fn authenticate(&self) -> Result<(Socket, String)> {
        let http = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(REQUEST_TIMEOUT)
            .build()
            .map_err(|_| Failure::Connection("Could not initialize local sign-in."))?;
        let reply = http
            .post(format!("{}/auth/exchange", self.origin))
            .header(ORIGIN, &self.origin)
            .json(&json!({"nonce": self.nonce}))
            .send()
            .await
            .map_err(|_| Failure::Connection("Could not reach the local gateway."))?;
        if !reply.status().is_success() {
            return Err(Failure::Connection(
                "The gateway refused the one-time sign-in link.",
            ));
        }
        let cookie = reply
            .headers()
            .get_all("set-cookie")
            .iter()
            .filter_map(|value| value.to_str().ok())
            .filter_map(|value| value.split(';').next())
            .find(|value| {
                value
                    .split_once('=')
                    .is_some_and(|(name, secret)| name == self.cookie_name && !secret.is_empty())
            })
            .ok_or(Failure::Protocol(
                "The gateway did not issue a session cookie.",
            ))?;
        let cookie = cookie.to_owned();
        let mut request = self
            .socket
            .as_str()
            .into_client_request()
            .map_err(|_| Failure::Protocol("Could not construct the gateway connection."))?;
        request.headers_mut().insert(
            COOKIE,
            cookie
                .parse()
                .map_err(|_| Failure::Protocol("The gateway issued an invalid session cookie."))?,
        );
        request.headers_mut().insert(
            ORIGIN,
            self.origin
                .parse()
                .map_err(|_| Failure::Protocol("Invalid gateway origin."))?,
        );
        let (socket, _) = timeout(REQUEST_TIMEOUT, connect_async(request))
            .await
            .map_err(|_| Failure::Connection("The gateway connection timed out."))?
            .map_err(|_| {
                Failure::Connection("Could not open the authenticated gateway connection.")
            })?;
        Ok((socket, cookie))
    }
}

async fn connect() -> Result<(Rpc<'static, NativeWire>, String, crate::rpc::HostHello)> {
    let endpoint = Endpoint::launch().await?;
    let origin = endpoint.origin.clone();
    let (socket, cookie) = endpoint.authenticate().await?;
    let mut rpc = Rpc::new(NativeWire {
        socket,
        cookie,
        origin: origin.clone(),
    });
    let hello = rpc.hello("shell").await?;
    Ok((rpc, origin, hello))
}

pub async fn run(mut actions: mpsc::UnboundedReceiver<Action>, notify: impl Fn(Update)) {
    let mut current = None;
    loop {
        notify(Update::Connecting);
        let disconnected = match connect().await {
            Ok((rpc, origin, hello)) => {
                notify(Update::Origin(origin.clone()));
                notify(Update::Host(hello));
                let mut client = Client {
                    rpc,
                    current: &mut current,
                    subscription: None,
                    notify: &notify,
                    ready: false,
                    last_import: None,
                    origin,
                    include_completed: false,
                };
                match client.drive(&mut actions).await {
                    Ok(()) => return,
                    Err(Failure::Connection(_)) if client.ready => {
                        notify(Update::Connecting);
                        sleep(RECONNECT_DELAY).await;
                        // A mutation without an acknowledgement may already have reached the gateway.
                        while actions.try_recv().is_ok() {}
                        continue;
                    }
                    Err(error) => error,
                }
            }
            Err(error) => error,
        };
        notify(Update::Offline(disconnected.message()));
        loop {
            match actions.recv().await {
                Some(Action::Reconnect) => break,
                Some(_) => {}
                None => return,
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{Endpoint, safe_download_name, same_gateway_url, save_download_in};

    #[test]
    fn accepts_the_cli_link_and_keeps_the_nonce_out_of_the_socket_url() {
        let endpoint =
            Endpoint::from_launch_output(b"http://127.0.0.1:18792/auth#test-nonce\n").unwrap();
        assert_eq!(endpoint.origin, "http://127.0.0.1:18792");
        assert_eq!(endpoint.socket, "ws://127.0.0.1:18792/rpc");
        assert_eq!(endpoint.cookie_name, "raven_session_18792");
        assert_eq!(endpoint.nonce, "test-nonce");
    }

    #[test]
    fn refuses_urls_that_cannot_be_used_for_local_sign_in() {
        for link in [
            "http://example.invalid:18792/auth#test-nonce",
            "http://127.0.0.1@example.invalid:18792/auth#test-nonce",
            "http://127.0.0.1:18792/auth?next=elsewhere#test-nonce",
            "http://127.0.0.1:18792/other#test-nonce",
            "http://127.0.0.1:18792/auth",
        ] {
            assert!(Endpoint::from_launch_output(link.as_bytes()).is_err());
        }
    }

    #[test]
    fn downloads_stay_on_the_local_gateway() {
        let origin = "http://127.0.0.1:18792";
        assert!(same_gateway_url(
            origin,
            "http://127.0.0.1:18792/trajectory/export/download?token=abc"
        ));
        assert!(!same_gateway_url(
            origin,
            "http://127.0.0.1:18792.evil.test/trajectory/export/download"
        ));
        assert!(!same_gateway_url(
            origin,
            "http://127.0.0.1:18793/trajectory/export/download"
        ));
        assert!(!same_gateway_url(
            origin,
            "https://example.test/trajectory/export/download"
        ));
    }

    #[test]
    fn download_names_are_sanitized() {
        assert_eq!(safe_download_name("../../plan.zip"), "plan.zip");
        assert_eq!(safe_download_name("..\\..\\evil.zip"), "evil.zip");
        assert_eq!(safe_download_name("  "), "export.zip");
        assert_eq!(safe_download_name("report.tar.gz"), "report.tar.gz");
        assert_eq!(safe_download_name("a:b*c?.zip"), "a_b_c_.zip");
    }

    #[test]
    fn downloads_get_a_unique_name() {
        let dir = std::env::temp_dir().join(format!("raven-download-test-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let first = save_download_in(&dir, "plan.zip", b"one").unwrap();
        assert_eq!(first.file_name().unwrap(), "plan.zip");
        let second = save_download_in(&dir, "plan.zip", b"two").unwrap();
        assert_eq!(second.file_name().unwrap(), "plan (1).zip");
        let third = save_download_in(&dir, "plan.zip", b"three").unwrap();
        assert_eq!(third.file_name().unwrap(), "plan (2).zip");
        assert_eq!(std::fs::read(&third).unwrap(), b"three");
        let _ = std::fs::remove_dir_all(&dir);
    }
}
