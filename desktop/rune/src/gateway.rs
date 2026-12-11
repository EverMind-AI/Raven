//! Authenticated loopback transport and session lifecycle for the native client.

use std::process::Stdio;
use std::time::Duration;

use futures_util::{SinkExt, StreamExt};
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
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

use crate::protocol::{
    Approval, ApprovalList, ApprovalResult, Cancelled, Decision, Push, Sent, Session, SessionList,
    SessionOpen, StoredMessage, Subscription, TurnEvent,
};

const LAUNCH: &str = include_str!("../../macos/scripts/launch.sh");
const REQUEST_TIMEOUT: Duration = Duration::from_secs(20);

pub enum Action {
    Reconnect,
    Refresh,
    Open(Session),
    New,
    Send {
        session: String,
        text: String,
    },
    Stop {
        session: String,
        turn: String,
    },
    Respond {
        session: String,
        approval: String,
        decision: Decision,
    },
}

pub enum Update {
    Connecting,
    Connected,
    Offline(String),
    Sessions(Vec<Session>),
    Opened {
        session: Session,
        messages: Vec<StoredMessage>,
    },
    Sent {
        text: String,
        turn: String,
    },
    Event(TurnEvent),
    Approval(Approval),
    ApprovalClosed(String),
    Failed(String),
}

#[derive(Debug)]
enum Failure {
    Connection(&'static str),
    Protocol(&'static str),
    Rejected { method: &'static str, code: i64 },
}

impl Failure {
    fn message(&self) -> String {
        match self {
            Self::Connection(message) | Self::Protocol(message) => (*message).into(),
            Self::Rejected {
                method: "turn.send",
                code: -32003,
            } => "A turn is already running in this session.".into(),
            Self::Rejected {
                method: "turn.send",
                code: -32008,
            } => "The gateway needs a configured model. Set one up in Raven and try again.".into(),
            Self::Rejected { method, code } => format!("The gateway refused {method} ({code})."),
        }
    }
}

type Result<T> = std::result::Result<T, Failure>;
type Socket = WebSocketStream<MaybeTlsStream<TcpStream>>;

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
        let mut command = Command::new("/bin/sh");
        command
            .args(["-c", LAUNCH])
            .stderr(Stdio::null())
            .kill_on_drop(true);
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

    async fn authenticate(&self) -> Result<Socket> {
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
        Ok(socket)
    }
}

struct Rpc {
    socket: Socket,
    request_id: u64,
    buffered: Vec<Push>,
}

impl Rpc {
    async fn connect() -> Result<Self> {
        let socket = Endpoint::launch().await?.authenticate().await?;
        let mut rpc = Self {
            socket,
            request_id: 0,
            buffered: Vec::new(),
        };
        rpc.call::<Value>(
            "system.hello",
            json!({
                "client_version": env!("CARGO_PKG_VERSION"),
                "surface": "shell",
                "client_capabilities": ["task-board-delta-v1"]
            }),
        )
        .await?;
        Ok(rpc)
    }

    async fn receive(&mut self) -> Result<Value> {
        while let Some(frame) = self.socket.next().await {
            match frame.map_err(|_| Failure::Connection("The gateway connection was lost."))? {
                Message::Text(text) => {
                    return serde_json::from_str(&text)
                        .map_err(|_| Failure::Protocol("The gateway sent an invalid RPC frame."));
                }
                Message::Ping(_) => self
                    .socket
                    .flush()
                    .await
                    .map_err(|_| Failure::Connection("The gateway connection was lost."))?,
                Message::Close(_) => break,
                _ => {}
            }
        }
        Err(Failure::Connection("The gateway disconnected."))
    }

    async fn call<T: DeserializeOwned>(
        &mut self,
        method: &'static str,
        params: Value,
    ) -> Result<T> {
        self.request_id += 1;
        let id = self.request_id;
        let frame = json!({"jsonrpc": "2.0", "id": id, "method": method, "params": params});
        timeout(REQUEST_TIMEOUT, async {
            self.socket
                .send(Message::Text(frame.to_string().into()))
                .await
                .map_err(|_| Failure::Connection("The gateway connection was lost."))?;
            loop {
                let mut reply = self.receive().await?;
                if reply["id"].as_u64() == Some(id) {
                    if let Some(code) = reply["error"]["code"].as_i64() {
                        return Err(Failure::Rejected { method, code });
                    }
                    return serde_json::from_value(reply["result"].take()).map_err(|_| {
                        Failure::Protocol("The gateway returned an invalid RPC result.")
                    });
                }
                if let Ok(push) = serde_json::from_value(reply) {
                    self.buffered.push(push);
                }
            }
        })
        .await
        .map_err(|_| Failure::Connection("The gateway did not answer in time."))?
    }
}

struct Client<'a, F> {
    rpc: Rpc,
    current: &'a mut Option<Session>,
    subscription: Option<String>,
    notify: &'a F,
    ready: bool,
}

impl<F: Fn(Update)> Client<'_, F> {
    async fn refresh(&mut self) -> Result<()> {
        let list: SessionList = self.rpc.call("session.list", json!({"limit": 100})).await?;
        (self.notify)(Update::Sessions(list.sessions));
        Ok(())
    }

    async fn open(
        &mut self,
        mut session: Session,
        mut view: SessionOpen,
        restoring: bool,
    ) -> Result<()> {
        if view.session_id != session.id && !restoring {
            (self.notify)(Update::Failed(
                "This session is no longer available. Refresh the session list.".into(),
            ));
            return Ok(());
        }
        let sub: Subscription = self
            .rpc
            .call("turn.subscribe", json!({"session_key": session.id}))
            .await?;
        if view.info.running && !sub.running {
            // The turn finished before this subscription existed, so its final reply is on disk.
            view = self.resume(&session.id).await?;
        }
        if let Some(old) = self.subscription.replace(sub.subscription_id) {
            self.rpc
                .call::<Value>("turn.unsubscribe", json!({"subscription_id": old}))
                .await?;
        }
        session.running = sub.running;
        if let Some(title) = view.info.title {
            session.title = title;
        }
        *self.current = Some(session.clone());
        (self.notify)(Update::Opened {
            session: session.clone(),
            messages: view.messages,
        });
        match self
            .rpc
            .call::<ApprovalList>("approval.pending", json!({"session_id": session.id}))
            .await
        {
            Ok(pending) => {
                for approval in pending.requests {
                    self.push(Push::Approval(approval));
                }
            }
            Err(Failure::Rejected { code: -32601, .. }) => {}
            Err(error) => return Err(error),
        }
        Ok(())
    }

    async fn resume(&mut self, id: &str) -> Result<SessionOpen> {
        self.rpc
            .call("session.resume", json!({"session_id": id}))
            .await
    }

    fn push(&self, push: Push) {
        let Some(active) = self.current.as_ref() else {
            return;
        };
        match push {
            Push::Event {
                subscription_id,
                event,
            } if Some(&subscription_id) == self.subscription.as_ref() => {
                (self.notify)(Update::Event(event));
            }
            Push::Approval(approval) if approval.conversation_id.as_ref() == Some(&active.id) => {
                (self.notify)(Update::Approval(approval));
            }
            Push::ApprovalClosed { approval_id } => {
                (self.notify)(Update::ApprovalClosed(approval_id))
            }
            _ => {}
        }
    }

    fn flush(&mut self) {
        for push in std::mem::take(&mut self.rpc.buffered) {
            self.push(push);
        }
    }

    async fn act(&mut self, action: Action) -> Result<()> {
        let active = self.current.as_ref().map(|entry| entry.id.as_str());
        match action {
            Action::Reconnect => {}
            Action::Refresh => self.refresh().await?,
            Action::Open(session) => {
                let view = self.resume(&session.id).await?;
                self.open(session, view, false).await?;
            }
            Action::New => {
                let view: SessionOpen = self.rpc.call("session.create", json!({})).await?;
                let session = Session::new(view.session_id.clone(), "");
                self.open(session, view, false).await?;
            }
            Action::Send { session, text } if active == Some(session.as_str()) => {
                let sent: Sent = self
                    .rpc
                    .call(
                        "turn.send",
                        json!({"session_key": session, "content": text}),
                    )
                    .await?;
                if sent.accepted {
                    (self.notify)(Update::Sent {
                        text,
                        turn: sent.turn_id,
                    });
                } else {
                    (self.notify)(Update::Failed(
                        "The gateway did not accept the message.".into(),
                    ));
                }
            }
            Action::Stop { session, turn } if active == Some(session.as_str()) => {
                let reply: Cancelled = self
                    .rpc
                    .call(
                        "turn.cancel",
                        json!({"session_key": session, "turn_id": turn}),
                    )
                    .await?;
                if !reply.cancelled {
                    (self.notify)(Update::Failed(
                        "That turn is no longer available to stop.".into(),
                    ));
                }
            }
            Action::Respond {
                session,
                approval,
                decision,
            } if active == Some(session.as_str()) => {
                let result: ApprovalResult = self.rpc.call("approval.respond", json!({
                    "session_id": session, "approval_id": approval, "choice": decision.wire()
                })).await?;
                (self.notify)(Update::ApprovalClosed(approval));
                if !result.ok {
                    (self.notify)(Update::Failed("This approval is no longer pending.".into()));
                }
            }
            _ => (self.notify)(Update::Failed(
                "The action belongs to a different session.".into(),
            )),
        }
        Ok(())
    }

    async fn drive(&mut self, actions: &mut mpsc::UnboundedReceiver<Action>) -> Result<()> {
        self.refresh().await?;
        if let Some(session) = self.current.clone() {
            let view = self.resume(&session.id).await?;
            self.open(session, view, true).await?;
        }
        self.flush();
        self.ready = true;
        (self.notify)(Update::Connected);
        loop {
            tokio::select! {
                action = actions.recv() => {
                    let Some(action) = action else { return Ok(()) };
                    match self.act(action).await {
                        Ok(()) => {}
                        Err(error @ Failure::Rejected { .. }) => (self.notify)(Update::Failed(error.message())),
                        Err(error) => return Err(error),
                    }
                    self.flush();
                }
                frame = self.rpc.receive() => {
                    if let Ok(push) = serde_json::from_value(frame?) {
                        self.push(push);
                    }
                }
            }
        }
    }
}

pub async fn run(mut actions: mpsc::UnboundedReceiver<Action>, notify: impl Fn(Update)) {
    let mut current = None;
    loop {
        notify(Update::Connecting);
        let disconnected = match Rpc::connect().await {
            Ok(rpc) => {
                let mut client = Client {
                    rpc,
                    current: &mut current,
                    subscription: None,
                    notify: &notify,
                    ready: false,
                };
                match client.drive(&mut actions).await {
                    Ok(()) => return,
                    Err(Failure::Connection(_)) if client.ready => {
                        notify(Update::Connecting);
                        sleep(Duration::from_millis(500)).await;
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
    use super::Endpoint;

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
}
