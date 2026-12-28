//! Browser gateway transport: a same-origin WebSocket against the page's Gateway.

use futures_util::{SinkExt, StreamExt};
use gloo_net::websocket::Message;
use gloo_net::websocket::futures::WebSocket;
use rune::Pixels;
use tokio::sync::mpsc;

use crate::app::{Action, Update};
use crate::rpc::{Client, Failure, Result, Rpc, Wire, WireMessage};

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
}

async fn connect() -> Result<(Rpc<WebWire>, String, crate::rpc::HostHello)> {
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
