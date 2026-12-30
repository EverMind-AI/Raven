//! Direct chat with subagent instances: sending, queueing and draining turns.

use super::*;

impl State {
    /// Say something to the instance that is open. A message typed while the
    /// instance is answering waits in its queue, drained when the turn ends.
    pub fn send_to_subagent_instance(&mut self, agent: &str, handle: &str) {
        let text = self.subagent_instance_input.text.trim().to_owned();
        let media = self.instance_files(agent, handle);
        if text.is_empty() && media.is_empty() {
            return;
        }
        let Some(session) = self.selected.as_ref().map(|entry| entry.id.clone()) else {
            return;
        };
        let key = (agent.to_owned(), handle.to_owned());
        if self.subagent_instance_is_busy(&key) {
            self.instance_queue
                .entry(key.clone())
                .or_default()
                .push(InstanceQueued { text, media });
            self.subagent_instance_input = TextEdit::new("");
            self.clear_instance_files(&key);
            return;
        }
        self.subagent_instance_send_busy = true;
        self.subagent_instance_send_target = Some(key.clone());
        self.subagent_instance_sent_queued = None;
        self.subagent_instance_status = None;
        if !self.dispatch(Action::SendToInstance {
            session,
            agent: agent.to_owned(),
            handle: handle.to_owned(),
            text,
            media,
        }) {
            self.subagent_instance_send_busy = false;
            self.subagent_instance_send_target = None;
        }
    }

    fn clear_instance_files(&mut self, key: &(String, String)) {
        if let Some(entry) = self.instance_attach.get_mut(key) {
            entry.files.clear();
        }
    }

    fn subagent_instance_is_busy(&self, key: &(String, String)) -> bool {
        self.subagent_instance_running.as_ref() == Some(key)
            || (self.subagent_instance_send_busy
                && self
                    .subagent_instance_send_target
                    .as_ref()
                    .is_none_or(|target| target == key))
    }

    pub fn instance_queued(&self, agent: &str, handle: &str) -> &[InstanceQueued] {
        self.instance_queue
            .get(&(agent.to_owned(), handle.to_owned()))
            .map(Vec::as_slice)
            .unwrap_or(&[])
    }

    pub fn remove_queued_instance(&mut self, agent: &str, handle: &str, index: usize) {
        let key = (agent.to_owned(), handle.to_owned());
        let Some(queue) = self.instance_queue.get_mut(&key) else {
            return;
        };
        if index < queue.len() {
            queue.remove(index);
        }
        if queue.is_empty() {
            self.instance_queue.remove(&key);
        }
    }

    pub fn drain_instance_queue(&mut self, agent: &str, handle: &str) {
        if self.subagent_instance_send_busy {
            return;
        }
        let key = (agent.to_owned(), handle.to_owned());
        if self.subagent_instance_running.as_ref() == Some(&key) {
            return;
        }
        let Some(session) = self.selected.as_ref().map(|entry| entry.id.clone()) else {
            return;
        };
        let Some(item) = self.instance_queue.get_mut(&key).and_then(|queue| {
            if queue.is_empty() {
                None
            } else {
                Some(queue.remove(0))
            }
        }) else {
            self.instance_queue.remove(&key);
            return;
        };
        if self
            .instance_queue
            .get(&key)
            .is_some_and(|queue| queue.is_empty())
        {
            self.instance_queue.remove(&key);
        }
        self.subagent_instance_send_busy = true;
        self.subagent_instance_send_target = Some(key.clone());
        self.subagent_instance_sent_queued = Some(key);
        self.subagent_instance_status = None;
        if !self.dispatch(Action::SendToInstance {
            session,
            agent: agent.to_owned(),
            handle: handle.to_owned(),
            text: item.text.clone(),
            media: item.media.clone(),
        }) {
            self.subagent_instance_send_busy = false;
            self.subagent_instance_send_target = None;
            self.subagent_instance_sent_queued = None;
            self.instance_queue
                .entry((agent.to_owned(), handle.to_owned()))
                .or_default()
                .insert(0, item);
        }
    }

    /// Say something to the instance a desk pane holds.
    pub fn send_to_desk_instance(&mut self, pane_id: u64, agent: &str, handle: &str) {
        let text = self
            .desk_instance_input
            .get(&pane_id)
            .map(|edit| edit.text.trim().to_owned())
            .unwrap_or_default();
        let media = self.instance_files(agent, handle);
        if text.is_empty() && media.is_empty() {
            return;
        }
        let Some(session) = self.selected.as_ref().map(|entry| entry.id.clone()) else {
            return;
        };
        let key = (agent.to_owned(), handle.to_owned());
        if self.subagent_instance_is_busy(&key) {
            self.instance_queue
                .entry(key.clone())
                .or_default()
                .push(InstanceQueued { text, media });
            self.desk_instance_input.insert(pane_id, TextEdit::new(""));
            self.clear_instance_files(&key);
            return;
        }
        self.subagent_instance_send_busy = true;
        self.subagent_instance_send_target = Some(key);
        self.subagent_instance_sent_queued = None;
        self.subagent_instance_status = None;
        if !self.dispatch(Action::SendToInstance {
            session,
            agent: agent.to_owned(),
            handle: handle.to_owned(),
            text,
            media,
        }) {
            self.subagent_instance_send_busy = false;
            self.subagent_instance_send_target = None;
        }
    }
}
