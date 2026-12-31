//! Browser gateway transport: a same-origin WebSocket against the page's Gateway.

use futures_util::{SinkExt, StreamExt};
use gloo_net::websocket::Message;
use gloo_net::websocket::futures::WebSocket;
use rune::Pixels;
use tokio::sync::mpsc;

use crate::app::{Action, Update};
use crate::rpc::{
    Client, Failure, PreviewPage, Result, RootProbe, Rpc, UpgradeStatus, Wire, WireMessage,
    parse_upgrade_status,
};

const RECONNECT_DELAY_MS: u32 = 500;

struct WebWire(WebSocket);

impl Wire for WebWire {
    async fn send_text(&mut self, text: String) -> Result<()> {
        self.0
            .send(Message::Text(text))
            .await
            .map_err(|_| Failure::Connection("The gateway connection was lost."))
    }

    async fn recv_message(&mut self) -> Result<WireMessage> {
        loop {
            match self.0.next().await {
                Some(Ok(Message::Text(text))) => return Ok(WireMessage::Text(text)),
                Some(Ok(Message::Bytes(bytes))) => return Ok(WireMessage::Binary(bytes)),
                Some(Err(_)) | None => {
                    return Err(Failure::Connection("The gateway disconnected."));
                }
            }
        }
    }

    /// One picture the gateway draws, read from the page's own origin.
    async fn fetch_knowledge_text(&mut self, url: &str) -> Result<Option<String>> {
        let response = gloo_net::http::Request::get(url)
            .credentials(web_sys::RequestCredentials::Include)
            .send()
            .await
            .map_err(|_| {
                Failure::Download("Could not reach the gateway for the document.".into())
            })?;
        if !response.ok() {
            return Ok(None);
        }
        if response
            .headers()
            .get("content-length")
            .and_then(|s| s.parse::<usize>().ok())
            .is_some_and(|n| n > 8 * 1024 * 1024)
        {
            return Ok(None);
        }
        Ok(response
            .text()
            .await
            .ok()
            .filter(|s| s.len() <= 8 * 1024 * 1024))
    }

    async fn fetch_image(&mut self, url: &str) -> Result<Option<Pixels>> {
        let response = gloo_net::http::Request::get(url)
            .credentials(web_sys::RequestCredentials::Include)
            .send()
            .await
            .map_err(|_| {
                Failure::Download("Could not reach the gateway for the picture.".into())
            })?;
        if !response.ok() {
            return Ok(None);
        }
        let bytes = response
            .binary()
            .await
            .map_err(|_| Failure::Download("The picture was cut short.".into()))?;
        Ok(crate::rpc::decode_image_bytes(&bytes)
            .map(|(width, height, rgba)| Pixels::from_rgba(width, height, rgba)))
    }

    async fn fetch_page(&mut self, url: &str) -> Result<PreviewPage> {
        let response = gloo_net::http::Request::get(url)
            .credentials(web_sys::RequestCredentials::Include)
            .send()
            .await
            .map_err(|_| Failure::Download("Could not reach the gateway for the page.".into()))?;
        let status = response.status();
        let pages = response
            .headers()
            .get("x-raven-pdf-pages")
            .and_then(|value| value.parse::<u32>().ok());
        if status == 404 {
            return Ok(PreviewPage {
                gone: true,
                ..PreviewPage::default()
            });
        }
        if !(200..300).contains(&status) {
            let detail = response.text().await.unwrap_or_default().trim().to_owned();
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
        let bytes = response
            .binary()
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
        let response = gloo_net::http::Request::get("/upgrade/status")
            .cache(web_sys::RequestCache::NoStore)
            .credentials(web_sys::RequestCredentials::Include)
            .send()
            .await
            .ok()?;
        if !response.ok() {
            return None;
        }
        parse_upgrade_status(&response.text().await.ok()?)
    }

    async fn probe_root(&mut self) -> RootProbe {
        let response = match gloo_net::http::Request::get("/")
            .method(gloo_net::http::Method::HEAD)
            .cache(web_sys::RequestCache::NoStore)
            .credentials(web_sys::RequestCredentials::Include)
            .send()
            .await
        {
            Ok(response) => response,
            Err(_) => return RootProbe::Unreachable,
        };
        let status = response.status();
        if (200..300).contains(&status) {
            RootProbe::Ready
        } else if status == 401 || status == 403 {
            RootProbe::Unauthorized
        } else {
            RootProbe::Unavailable
        }
    }
}

/// Reload this tab: the page has a newer build on disk than the one it runs.
pub fn reload_page() {
    if let Some(window) = web_sys::window() {
        let _ = window.location().reload();
    }
}

/// What one HEAD look at the served page says: the build's validator, and
/// whether the server judged it older than its sources.
async fn page_probe() -> Option<(Option<String>, bool)> {
    let response = gloo_net::http::Request::get("/")
        .method(gloo_net::http::Method::HEAD)
        .cache(web_sys::RequestCache::NoStore)
        .credentials(web_sys::RequestCredentials::Include)
        .send()
        .await
        .ok()?;
    if !response.ok() {
        return None;
    }
    let headers = response.headers();
    let tag = headers
        .get("etag")
        .filter(|tag| !tag.is_empty())
        .or_else(|| headers.get("last-modified"))
        .filter(|tag| !tag.is_empty());
    let behind = headers.get("x-raven-page-behind").is_some();
    Some((tag, behind))
}

/// Watch the served build for the lifetime of the page. A tab returning to
/// the foreground probes immediately without moving the periodic deadline.
pub async fn watch_page(notify: impl Fn(Update) + Clone + 'static) {
    use wasm_bindgen::{JsCast, closure::Closure};

    let probe = move || {
        let notify = notify.clone();
        wasm_bindgen_futures::spawn_local(async move {
            if let Some((tag, behind)) = page_probe().await {
                notify(Update::PageProbe { tag, behind });
            }
        });
    };
    if let Some(document) = web_sys::window().and_then(|window| window.document()) {
        let visible = document.clone();
        let on_visible = probe.clone();
        let listener = Closure::<dyn Fn()>::new(move || {
            if !visible.hidden() {
                on_visible();
            }
        });
        let _ = document.add_event_listener_with_callback(
            "visibilitychange",
            listener.into_js_value().unchecked_ref(),
        );
    }
    loop {
        probe();
        gloo_timers::future::TimeoutFuture::new(30_000).await;
    }
}

/// The page a browser address asks for, read before the first frame.
pub fn requested_route() -> Option<crate::app::WebRoute> {
    let window = web_sys::window()?;
    let search = window.location().search().ok()?;
    crate::app::parse_web_route(&search)
}

/// Open one preview page in a browser tab of its own.
pub fn open_tab(url: &str) {
    if let Some(window) = web_sys::window() {
        let _ = window.open_with_url_and_target_and_features(url, "_blank", "noopener");
    }
}

async fn connect() -> Result<(Rpc<'static, WebWire>, String, crate::rpc::HostHello)> {
    let window =
        web_sys::window().ok_or(Failure::Connection("The browser window is unavailable."))?;
    let location = window.location();
    let protocol = location
        .protocol()
        .map_err(|_| Failure::Connection("The page address is unavailable."))?;
    let host = location
        .host()
        .map_err(|_| Failure::Connection("The page address is unavailable."))?;
    let scheme = if protocol == "https:" { "wss" } else { "ws" };
    let socket = WebSocket::open(&format!("{scheme}://{host}/rpc"))
        .map_err(|_| Failure::Connection("Could not open the gateway connection."))?;
    let mut rpc = Rpc::new(WebWire(socket));
    let hello = rpc.hello("page").await?;
    Ok((rpc, format!("{protocol}//{host}"), hello))
}

async fn sleep() {
    gloo_timers::future::TimeoutFuture::new(RECONNECT_DELAY_MS).await;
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
                        sleep().await;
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
