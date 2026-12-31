//! Keep each conversation's pending question, draft answers and submission together.

use super::{Action, ClarifyRequest, State, TextEdit};
use crate::protocol::ClarifyQuestion;
use std::collections::BTreeSet;

pub struct ClarifyStep {
    pub question: ClarifyQuestion,
    pub text: TextEdit,
    pub selected: BTreeSet<usize>,
    pub skipped: bool,
}

impl ClarifyStep {
    fn new(question: ClarifyQuestion) -> Self {
        Self {
            question,
            text: TextEdit::new(""),
            selected: BTreeSet::new(),
            skipped: false,
        }
    }

    pub fn filled(&self) -> bool {
        self.skipped || !self.selected.is_empty() || !self.text.text.trim().is_empty()
    }

    pub fn edited(&mut self) {
        self.skipped = false;
        if !self.question.multi_select && !self.text.text.trim().is_empty() {
            self.selected.clear();
        }
    }

    fn answer(&self) -> String {
        if self.skipped {
            return crate::i18n::localize(
                "(the user skipped this question - use your best judgement and continue)".into(),
            );
        }
        let mut parts: Vec<_> = self
            .selected
            .iter()
            .map(|&i| self.question.choices()[i].as_str())
            .collect();
        let text = self.text.text.trim();
        if (self.question.multi_select || parts.is_empty()) && !text.is_empty() {
            parts.push(text);
        }
        parts.join(", ")
    }
}

pub struct ClarifyForm {
    pub request_id: String,
    pub offset: usize,
    pub total: usize,
    pub steps: Vec<ClarifyStep>,
    pub at: usize,
    pub reached: usize,
    pub sending: bool,
    pub error: Option<String>,
    batch: bool,
}

impl ClarifyForm {
    fn new(request: ClarifyRequest) -> Self {
        let offset = request.index;
        let total = if request.total == 0 {
            request.batch.len()
        } else {
            request.total
        };
        // An empty array allows a typed answer. A missing array means the
        // producer only sent progress information, not a complete form.
        let batch = total > 1
            && total == request.batch.len()
            && offset < total
            && request.batch[offset..].iter().all(|q| q.choices.is_some());
        let mut steps = vec![ClarifyStep::new(request.current)];
        if batch {
            steps.extend(
                request
                    .batch
                    .into_iter()
                    .skip(offset + 1)
                    .map(ClarifyStep::new),
            );
        }
        Self {
            request_id: request.request_id,
            offset,
            total,
            steps,
            at: 0,
            reached: 0,
            sending: false,
            error: None,
            batch,
        }
    }

    pub fn current(&self) -> &ClarifyStep {
        &self.steps[self.at]
    }

    pub fn current_mut(&mut self) -> &mut ClarifyStep {
        &mut self.steps[self.at]
    }

    pub fn enabled(&self) -> bool {
        !self.sending && !self.current().text.is_composing()
    }

    pub fn last(&self) -> bool {
        self.at + 1 == self.steps.len()
    }

    pub fn can_forward(&self) -> bool {
        self.enabled()
            && self.current().filled()
            && (!self.last() || self.steps.iter().all(ClarifyStep::filled))
    }

    fn advance(&mut self) {
        self.at += 1;
        self.reached = self.reached.max(self.at);
    }

    fn response(&self) -> Action {
        let answer = self.steps[0].answer();
        let answers = self.batch.then(|| {
            let mut answers = vec![String::new(); self.offset];
            answers.push(answer.clone());
            answers.extend(self.steps[1..].iter().map(ClarifyStep::answer));
            answers
        });
        Action::AnswerClarify {
            request_id: self.request_id.clone(),
            answer,
            answers,
        }
    }
}

impl State {
    pub(super) fn receive_clarify(&mut self, mut request: ClarifyRequest) {
        let mut owner = std::mem::take(&mut request.conversation_id);
        if owner.is_empty()
            && let Some(session) = &self.selected
        {
            owner = session.id.clone();
        }
        if self
            .clarifications
            .get(&owner)
            .is_some_and(|f| f.request_id == request.request_id)
        {
            return;
        }
        self.clarify_folded = false;
        self.clarifications.insert(owner, ClarifyForm::new(request));
    }

    pub fn clarify(&self) -> Option<&ClarifyForm> {
        self.clarifications
            .get(self.selected.as_ref().map_or("", |s| s.id.as_str()))
    }

    pub fn clarify_mut(&mut self) -> Option<&mut ClarifyForm> {
        self.clarifications
            .get_mut(self.selected.as_ref().map_or("", |s| s.id.as_str()))
    }

    pub fn toggle_clarify_fold(&mut self) {
        self.clarify_folded = !self.clarify_folded;
    }

    pub fn jump_clarify(&mut self, to: usize) {
        if let Some(form) = self.clarify_mut()
            && form.enabled()
            && to <= form.reached
        {
            form.at = to;
        }
    }

    pub fn toggle_clarify_choice(&mut self, index: usize) {
        let Some(form) = self.clarify_mut().filter(|form| form.enabled()) else {
            return;
        };
        let step = form.current_mut();
        if index >= step.question.choices().len() {
            return;
        }
        step.skipped = false;
        if step.question.multi_select {
            if !step.selected.insert(index) {
                step.selected.remove(&index);
            }
            return;
        }
        step.selected.clear();
        step.selected.insert(index);
        if form.steps.len() == 1 {
            self.submit_clarify();
        } else if !form.last() {
            form.advance();
        }
    }

    pub fn skip_clarify(&mut self) {
        let Some(form) = self.clarify_mut().filter(|form| form.enabled()) else {
            return;
        };
        form.current_mut().skipped = true;
        if form.last()
            && let Some(empty) = form.steps.iter().position(|step| !step.filled())
        {
            form.at = empty;
            return;
        }
        self.submit_clarify();
    }

    pub fn submit_clarify(&mut self) {
        let Some(form) = self.clarify_mut().filter(|form| form.can_forward()) else {
            return;
        };
        if !form.last() {
            form.advance();
            return;
        }
        form.error = None;
        let action = form.response();
        if self.dispatch(action)
            && let Some(form) = self.clarify_mut()
        {
            form.sending = true;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::app::{Connection, Update};
    use crate::protocol::Session;
    use rune::{Ime, Tx};
    use serde_json::{Value, json};
    use tokio::sync::mpsc::{UnboundedReceiver, unbounded_channel};

    fn reading() -> (State, UnboundedReceiver<Action>) {
        let (commands, actions) = unbounded_channel();
        let mut state = State::default();
        state.commands = Some(commands);
        state.connection = Connection::Online;
        state.selected = Some(Session::new("a".into(), "A"));
        (state, actions)
    }

    fn ask(state: &mut State, params: Value) {
        let request = serde_json::from_value(params).unwrap();
        state.apply(Update::Clarify(Box::new(request)), &mut Tx::default());
    }

    fn batch(session: &str, id: &str) -> Value {
        json!({
            "conversation_id": session, "request_id": id, "total": 3,
            "question": "Build?", "header": "Build", "choices": ["Debug", "Release"],
            "batch": [
                {"question": "Old?", "choices": ["Old"], "multi_select": true},
                {"question": "Targets?", "choices": ["Mac", "Linux"], "multi_select": true, "recommended":"Linux"},
                {"question": "Notes?", "choices": []}
            ]
        })
    }

    fn type_answer(state: &mut State, text: &str) {
        let step = state.clarify_mut().unwrap().current_mut();
        step.text = TextEdit::new(text);
        step.edited();
    }

    fn open(state: &mut State, session: &str) {
        state.apply(
            Update::Opened {
                session: Session::new(session.into(), session),
                messages: Vec::new(),
                knowledge: Vec::new(),
            },
            &mut Tx::default(),
        );
    }

    fn response(actions: &mut UnboundedReceiver<Action>) -> (String, Option<Vec<String>>) {
        let Action::AnswerClarify {
            answer, answers, ..
        } = actions.try_recv().unwrap()
        else {
            panic!("expected a clarification response");
        };
        assert!(actions.try_recv().is_err());
        (answer, answers)
    }

    #[test]
    fn clarify_revises_choices_and_reports_once_in_question_and_option_order() {
        let (mut state, mut actions) = reading();
        ask(&mut state, batch("a", "one"));
        state.jump_clarify(2);
        assert_eq!(
            state.clarify().unwrap().current().question.question,
            "Build?"
        );
        state.toggle_clarify_choice(0);
        assert_eq!(
            state.clarify().unwrap().current().question.recommended,
            "Linux"
        );
        state.toggle_clarify_choice(1);
        state.toggle_clarify_choice(0);
        type_answer(&mut state, " BSD ");
        state.jump_clarify(0);
        assert!(state.clarify().unwrap().current().selected.contains(&0));
        state.toggle_clarify_choice(1);
        state.submit_clarify();
        type_answer(&mut state, " ");
        state.submit_clarify();
        assert!(actions.try_recv().is_err());
        type_answer(&mut state, " Ship ");
        state.submit_clarify();
        state.submit_clarify();
        state.skip_clarify();
        let (answer, answers) = response(&mut actions);
        assert_eq!(answer, "Release");
        assert_eq!(answers.unwrap(), ["Release", "Mac, Linux, BSD", "Ship"]);
    }

    #[test]
    fn clarify_skip_survives_a_jump_and_an_empty_earlier_step_blocks_submission() {
        let (mut state, mut actions) = reading();
        ask(&mut state, batch("a", "one"));
        state.toggle_clarify_choice(0);
        state.skip_clarify();
        type_answer(&mut state, "notes");
        state.jump_clarify(0);
        type_answer(&mut state, "instead");
        type_answer(&mut state, "");
        state.jump_clarify(2);
        assert!(!state.clarify().unwrap().can_forward());
        state.submit_clarify();
        state.skip_clarify();
        assert_eq!(state.clarify().unwrap().at, 0);
        assert!(actions.try_recv().is_err());
        type_answer(&mut state, "custom");
        state.submit_clarify();
        assert!(state.clarify().unwrap().current().skipped);
        state.jump_clarify(2);
        assert!(state.clarify().unwrap().current().skipped);
        state.submit_clarify();
        let (answer, answers) = response(&mut actions);
        let answers = answers.unwrap();
        assert_eq!(answer, "custom");
        assert_eq!(answers[0], answer);
        assert!(answers[1].contains("skipped this question"));
        assert_eq!(answers[2], answers[1]);
    }

    #[test]
    fn clarify_offset_ignores_missing_prior_choices_and_holds_the_last_pick() {
        let (mut state, mut actions) = reading();
        let mut params = batch("a", "one");
        params["index"] = json!(1);
        params["batch"][0] = json!({"question": "Earlier?"});
        params["batch"][2]["choices"] = json!(["yes", "no"]);
        ask(&mut state, params);
        state.toggle_clarify_choice(0);
        state.toggle_clarify_choice(1);
        assert!(actions.try_recv().is_err());
        state.submit_clarify();
        let (answer, answers) = response(&mut actions);
        assert_eq!(answer, "Debug");
        assert_eq!(answers.unwrap(), ["", "Debug", "no"]);
    }

    #[test]
    fn clarify_legacy_and_incomplete_batches_send_only_the_current_answer() {
        for entries in [
            Value::Null,
            json!([{"choices": []}, {"question": "Next?"}]),
            json!([{}, {"choices": []}]),
            json!([{"choices": []}, {"choices": "bad"}]),
            json!([{"choices": []}]),
        ] {
            let (mut state, mut actions) = reading();
            let mut params =
                json!({"request_id": "one", "question": "Build?", "choices": ["Debug"]});
            if !entries.is_null() {
                params["batch"] = entries;
                params["total"] = json!(2);
            }
            ask(&mut state, params);
            state.toggle_clarify_choice(0);
            assert_eq!(response(&mut actions), ("Debug".into(), None));
        }
    }

    #[test]
    fn clarify_drafts_follow_sessions_and_timeouts_only_close_their_request() {
        let (mut state, _actions) = reading();
        ask(&mut state, batch("a", "one"));
        state.toggle_clarify_choice(0);
        state.toggle_clarify_choice(1);
        type_answer(&mut state, "BSD");
        state
            .clarify_mut()
            .unwrap()
            .current_mut()
            .text
            .ime(&Ime::Preedit("ni".into(), None, vec![]));
        ask(&mut state, batch("b", "two"));
        open(&mut state, "b");
        state.skip_clarify();
        ask(&mut state, batch("a", "one"));
        open(&mut state, "a");
        let form = state.clarify().unwrap();
        assert_eq!(form.at, 1);
        assert_eq!(form.current().text.text, "BSD");
        assert!(form.can_forward());
        assert!(form.current().selected.contains(&1));
        state.start_draft(None);
        assert!(state.clarify().is_none());
        open(&mut state, "b");
        assert!(state.clarify().unwrap().steps[0].skipped);
        state.apply(Update::ClarifyClosed("one".into()), &mut Tx::default());
        assert!(!state.waiting_in("a"));
        assert_eq!(state.clarify().unwrap().request_id, "two");
        state.apply(Update::ClarifyClosed("two".into()), &mut Tx::default());
        assert!(state.clarify().is_none());
    }

    #[test]
    fn clarify_replacement_ignores_late_acknowledgements_and_rejections() {
        let (mut state, mut actions) = reading();
        ask(&mut state, json!({"request_id":"old", "choices":["yes"]}));
        state.toggle_clarify_choice(0);
        response(&mut actions);
        ask(&mut state, batch("a", "new"));
        assert!(!state.clarify().unwrap().sending);
        state.skip_clarify();
        state.skip_clarify();
        state.skip_clarify();
        response(&mut actions);
        state.apply(Update::ClarifyClosed("old".into()), &mut Tx::default());
        state.apply(
            Update::ClarifyError {
                request_id: "old".into(),
                message: "late".into(),
            },
            &mut Tx::default(),
        );
        assert!(state.clarify().unwrap().sending);
        assert!(state.clarify().unwrap().error.is_none());
        ask(&mut state, batch("b", "other"));
        open(&mut state, "b");
        state.apply(Update::ClarifyClosed("new".into()), &mut Tx::default());
        assert!(!state.waiting_in("a"));
        assert_eq!(state.clarify().unwrap().request_id, "other");
    }

    #[test]
    fn clarify_composition_cannot_advance_or_submit_partial_text() {
        let (mut state, mut actions) = reading();
        ask(&mut state, batch("a", "one"));
        for at in 0..3 {
            type_answer(&mut state, "start");
            let edit = &mut state.clarify_mut().unwrap().current_mut().text;
            edit.ime(&Ime::Preedit("ni".into(), None, vec![]));
            assert!(edit.is_composing());
            state.submit_clarify();
            state.skip_clarify();
            state.toggle_clarify_choice(0);
            state.jump_clarify(0);
            assert_eq!(state.clarify().unwrap().at, at);
            assert!(actions.try_recv().is_err());
            let step = state.clarify_mut().unwrap().current_mut();
            step.text.ime(&Ime::Commit("\u{4f60}".into()));
            step.edited();
            state.submit_clarify();
        }
        let (_, answers) = response(&mut actions);
        assert!(
            answers
                .unwrap()
                .iter()
                .all(|answer| answer.contains('\u{4f60}'))
        );
    }

    #[test]
    fn a_skipped_question_is_answered_with_the_words_of_a_skip() {
        let (mut state, mut actions) = reading();
        ask(&mut state, json!({"request_id": "one", "question": "Why?"}));
        state.skip_clarify();
        let (answer, answers) = response(&mut actions);
        assert!(answer.contains("skipped this question"));
        assert!(answers.is_none());
    }

    #[test]
    fn the_preview_waits_with_a_question_that_names_what_it_would_pick() {
        let mut state = State::default();
        state.demo();
        let waiting = &state.clarifications["demo:notes"];
        assert_eq!(waiting.current().question.recommended, "The release notes");
    }
}
