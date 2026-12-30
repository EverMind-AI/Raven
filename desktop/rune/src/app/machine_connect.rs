//! The machine connect form: connecting or reconnecting a preset on a machine,
//! with a countdown, Cancel and the wait's settled outcomes.

use super::*;

pub const MACHINE_CONNECT_CEILING_MS: u64 = 10 * 60 * 1000;
pub const MACHINE_CONNECT_GRACE_MS: u64 = 8_000;

/// How a machine connect form's wait ended without the connect's own answer.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MachineConnectStopped {
    Cancelled,
    Timeout,
    Missed,
    Unconfirmed,
}

impl MachineConnectStopped {
    pub fn head_key(self) -> &'static str {
        match self {
            Self::Cancelled => "gui.machine.connect_cancelled_head",
            Self::Timeout => "gui.machine.connect_timeout_head",
            Self::Missed => "gui.machine.connect_missed_head",
            Self::Unconfirmed => "gui.machine.connect_unconfirmed_head",
        }
    }

    pub fn said_key(self) -> &'static str {
        match self {
            Self::Cancelled => "gui.machine.connect_cancelled",
            Self::Timeout => "gui.machine.connect_timeout",
            Self::Missed => "gui.machine.connect_missed",
            Self::Unconfirmed => "gui.machine.connect_unconfirmed",
        }
    }

    pub fn unsure(self) -> bool {
        matches!(self, Self::Timeout | Self::Missed | Self::Unconfirmed)
    }
}

/// Whether a machine connect form's write adds an entry or reconnects one.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum MachineConnectKind {
    Connect,
    Reconnect,
}

impl State {
    /// The form that connects an agent on a machine, opened from its sheet.
    pub fn open_machine_connect(&mut self, id: &str) {
        self.agent_selected = None;
        self.agent_form = None;
        self.agent_family_selected = None;
        self.channel_selected = None;
        self.machine_selected = None;
        self.machine_form = None;
        self.machine_connect = Some(id.to_owned());
        self.machine_connect_preset = None;
        self.machine_connect_cwd = TextEdit::new("");
        self.presets_failed = None;
        self.reset_machine_connect_form();
        if self.commands.is_some() {
            self.presets_busy = self.dispatch(Action::LoadSubagentPresets);
        }
    }

    pub(crate) fn reset_machine_connect_form(&mut self) {
        self.machine_connect_gen = self.machine_connect_gen.wrapping_add(1);
        self.machine_connect_active_gen = None;
        self.machine_connect_since = None;
        self.machine_connect_cancelling = false;
        self.machine_connect_late = false;
        self.machine_connect_stopped = None;
        self.machine_connect_failed = None;
        self.machine_connect_cancel = None;
    }

    pub fn close_machine_connect(&mut self) {
        self.machine_connect = None;
        self.machine_connect_preset = None;
        self.machine_connect_cwd = TextEdit::new("");
        self.reset_machine_connect_form();
    }

    pub fn machine_connect_busy(&self) -> bool {
        self.machine_connect_active_gen == Some(self.machine_connect_gen)
            && self.machine_connect.is_some()
    }

    pub fn machine_connect_elapsed(&self) -> u64 {
        let since = self.machine_connect_since.unwrap_or(self.clock_s);
        (self.clock_s - since).max(0.0).floor() as u64
    }

    pub fn cancel_machine_connect(&mut self) {
        if !self.machine_connect_busy()
            || self.machine_connect_cancelling
            || self.machine_connect_late
        {
            return;
        }
        self.machine_connect_cancelling = true;
        if let Some(stop) = self.machine_connect_cancel.take() {
            let _ = stop.send(());
        }
    }

    pub fn select_machine_preset(&mut self, key: &str) {
        self.machine_connect_preset = Some(key.to_owned());
    }

    pub fn edit_machine_cwd(&mut self) -> &mut TextEdit {
        &mut self.machine_connect_cwd
    }

    /// Open or close the machine sheet's preset list. The presets are read
    /// the first time the section opens: a reader wants them when they are
    /// about to connect one, not before.
    pub fn toggle_presets(&mut self) {
        self.presets_open = !self.presets_open;
        if self.presets_open && self.subagent_presets.is_none() && self.commands.is_some() {
            self.presets_busy = self.dispatch(Action::LoadSubagentPresets);
        }
    }

    /// Put a preset on a machine's node. The server names it
    /// `<preset>@<machine>`, so a second entry of one preset on one machine
    /// is refused before anything is spent.
    pub fn connect_preset(&mut self, machine: &str, preset: &str) {
        self.connect_preset_with_cwd(machine, preset, "");
    }

    pub fn connect_preset_with_cwd(&mut self, machine: &str, preset: &str, remote_cwd: &str) {
        if self.preset_busy.is_some() || self.commands.is_none() {
            return;
        }
        self.machine_connect_failed = None;
        self.machine_connect_stopped = None;
        self.machine_connect_late = false;
        self.machine_connect_cancelling = false;
        self.machine_connect_since = Some(self.clock_s);
        self.machine_connect_active_gen = Some(self.machine_connect_gen);
        self.preset_busy = Some(format!("{preset}@{machine}"));
        self.machine_connect_pending_gen = Some(self.machine_connect_gen);
        let (cancel_tx, cancel) = oneshot::channel();
        self.machine_connect_cancel = Some(cancel_tx);
        if !self.dispatch(Action::ConnectPresetOnMachine {
            machine: machine.to_owned(),
            preset: preset.to_owned(),
            remote_cwd: remote_cwd.trim().to_owned(),
            generation: self.machine_connect_gen,
            cancel,
            ceiling_ms: MACHINE_CONNECT_CEILING_MS,
            grace_ms: MACHINE_CONNECT_GRACE_MS,
        }) {
            self.preset_busy = None;
            self.machine_connect_pending_gen = None;
            self.machine_connect_active_gen = None;
            self.machine_connect_since = None;
            self.machine_connect_cancel = None;
        }
    }

    pub fn reconnect_preset_on_machine(&mut self, machine: &str, name: &str) {
        if self.preset_busy.is_some() || self.commands.is_none() {
            return;
        }
        self.machine_connect_failed = None;
        self.machine_connect_stopped = None;
        self.machine_connect_late = false;
        self.machine_connect_cancelling = false;
        self.machine_connect_since = Some(self.clock_s);
        self.machine_connect_active_gen = Some(self.machine_connect_gen);
        self.preset_busy = Some(name.to_owned());
        self.machine_connect_pending_gen = Some(self.machine_connect_gen);
        let (cancel_tx, cancel) = oneshot::channel();
        self.machine_connect_cancel = Some(cancel_tx);
        if !self.dispatch(Action::ReconnectPresetOnMachine {
            machine: machine.to_owned(),
            name: name.to_owned(),
            generation: self.machine_connect_gen,
            cancel,
            ceiling_ms: MACHINE_CONNECT_CEILING_MS,
            grace_ms: MACHINE_CONNECT_GRACE_MS,
        }) {
            self.preset_busy = None;
            self.machine_connect_pending_gen = None;
            self.machine_connect_active_gen = None;
            self.machine_connect_since = None;
            self.machine_connect_cancel = None;
        }
    }

    pub(super) fn apply_preset_connected(
        &mut self,
        generation: u64,
        kind: MachineConnectKind,
        name: String,
        ok: bool,
        detail: String,
        cancelled: bool,
        late: bool,
    ) {
        let current = self.machine_connect_gen == generation && self.machine_connect.is_some();
        if self.machine_connect_active_gen == Some(generation) {
            self.machine_connect_active_gen = None;
            self.machine_connect_cancel = None;
            self.machine_connect_cancelling = false;
            self.machine_connect_late = false;
            self.machine_connect_since = None;
        }
        if self.machine_connect_pending_gen == Some(generation) {
            self.preset_busy = None;
            self.machine_connect_pending_gen = None;
        }
        if ok {
            if current {
                if !late {
                    if let Some(machine) = self.machine_connect.take() {
                        self.machine_connect_preset = None;
                        self.machine_connect_cwd = TextEdit::new("");
                        self.machine_selected = Some(machine);
                        self.machine_remove_ask = None;
                    }
                }
                self.machine_connect_failed = None;
                self.machine_connect_stopped = None;
            }
            let key = if late {
                "gui.machine.connected_said"
            } else {
                match kind {
                    MachineConnectKind::Connect => "gui.machine.connected_said",
                    MachineConnectKind::Reconnect => "gui.machine.reconnected_said",
                }
            };
            let said = crate::i18n::shared_fill(key, &[("name", &name)]);
            self.notify(&said);
        } else if late && cancelled {
            if current && self.machine_connect_stopped == Some(MachineConnectStopped::Unconfirmed) {
                self.machine_connect_stopped = Some(MachineConnectStopped::Cancelled);
            }
        } else if current {
            self.machine_connect_failed = (!cancelled).then_some(detail);
            self.machine_connect_stopped = cancelled.then_some(MachineConnectStopped::Cancelled);
        } else {
            let said =
                crate::i18n::shared_fill("gui.machine.connect_bad_named", &[("name", &name)]);
            self.notify(&said);
        }
    }

    pub(super) fn apply_machine_connect_late(&mut self, generation: u64) {
        if self.machine_connect_active_gen == Some(generation)
            && self.machine_connect_gen == generation
        {
            self.machine_connect_late = true;
            self.machine_connect_cancelling = false;
            self.machine_connect_cancel = None;
        }
    }

    pub(super) fn apply_machine_connect_stopped(
        &mut self,
        generation: u64,
        stopped: MachineConnectStopped,
    ) {
        let current = self.machine_connect_gen == generation && self.machine_connect.is_some();
        if self.machine_connect_active_gen == Some(generation) {
            self.machine_connect_active_gen = None;
            self.machine_connect_cancel = None;
            self.machine_connect_cancelling = false;
            self.machine_connect_late = false;
            self.machine_connect_since = None;
        }
        if self.machine_connect_pending_gen == Some(generation) {
            self.preset_busy = None;
            self.machine_connect_pending_gen = None;
        }
        if current {
            self.machine_connect_stopped = Some(stopped);
            self.machine_connect_failed = None;
            self.machine_connect_late = false;
        }
    }
}
