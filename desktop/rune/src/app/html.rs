//! Static workspace HTML previews. Only the explicit browser action opens a URL.

const EMPTY: &str = "This page has no static content to preview.";
const UNAVAILABLE: &str = "This page cannot be drawn here.";
// Bound the parser and layout work independently of the gateway's source limit.
const MAX_HTML_BYTES: usize = 2 * 1024 * 1024;

#[derive(Default)]
pub(crate) struct Preview {
    pub problem: Option<&'static str>,
    #[cfg(not(target_arch = "wasm32"))]
    pub document: rune::TextEdit,
    #[cfg(target_arch = "wasm32")]
    pub slot: Option<rune::NativeView>,
}

impl Preview {
    pub fn is_composing(&self) -> bool {
        #[cfg(not(target_arch = "wasm32"))]
        {
            self.document.is_composing()
        }
        #[cfg(target_arch = "wasm32")]
        {
            false
        }
    }

    pub fn new(content: &str, truncated: bool) -> Self {
        let mut preview = Self::default();
        preview.problem = if truncated {
            Some("The file is incomplete. Preview is unavailable.")
        } else if content.len() > MAX_HTML_BYTES {
            Some("This page is too large for a static preview.")
        } else if super::looks_binary(content) {
            Some(UNAVAILABLE)
        } else {
            preview.render(content).err()
        };
        preview
    }

    #[cfg(not(target_arch = "wasm32"))]
    fn render(&mut self, content: &str) -> Result<(), &'static str> {
        use rune::{HtmlOptions, Mark, TextEdit};

        // Never import app-specific pills, image loaders or actionable links.
        let mut document = TextEdit::from_html_with(content, HtmlOptions::new().keep_pills(false))
            .allow_marks([
                Mark::Bold,
                Mark::Italic,
                Mark::Underline,
                Mark::Strike,
                Mark::Code,
            ]);
        if document.text.trim().is_empty() {
            return Err(EMPTY);
        }
        document.set_selection(0, 0);
        self.document = document;
        Ok(())
    }

    #[cfg(target_arch = "wasm32")]
    fn render(&mut self, content: &str) -> Result<(), &'static str> {
        use wasm_bindgen::prelude::*;

        #[wasm_bindgen(module = "/src/app/html_preview.js")]
        extern "C" {
            #[wasm_bindgen(catch, js_name = createHtmlPreview)]
            fn create_frame(
                content: &str,
                title: &str,
            ) -> Result<Option<web_sys::Element>, JsValue>;
        }

        let title = crate::i18n::localize("Static HTML preview".into());
        let frame = create_frame(content, &title)
            .map_err(|_| UNAVAILABLE)?
            .ok_or(EMPTY)?;
        let slot = rune::NativeView::new();
        if !slot.attach_element(&frame) {
            return Err(UNAVAILABLE);
        }
        self.slot = Some(slot);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::app::{Action, State, Update};
    use rune::Tx;

    #[test]
    fn html_reads_retry_and_reject_late_replies_even_for_the_same_name() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        let mut state = State::default();
        state.commands = Some(sender);
        let path = "/work/report.HTM";
        let mut read = |state: &mut State| {
            state.read_file(path.into());
            let Action::ReadFile {
                request,
                path: name,
                session: None,
            } = actions.try_recv().unwrap()
            else {
                panic!("expected a text read");
            };
            assert_eq!(name, path);
            assert!(state.workspace_busy);
            assert_eq!(state.workspace_read_path.as_deref(), Some(path));
            request
        };
        let mut tx = Tx::default();
        let first = read(&mut state);
        let second = read(&mut state);
        let partial = |request| Update::WorkspaceFile {
            request,
            reply: Some(crate::protocol::FsRead {
                content: "<h1>partial".into(),
                truncated: true,
                size: 500,
            }),
        };
        state.apply(Update::Failed("Unrelated action failed".into()), &mut tx);
        assert!(state.workspace_busy);
        state.apply(partial(first), &mut tx);
        assert!(state.workspace_busy);
        assert!(state.workspace_preview.is_none());
        state.apply(
            Update::WorkspaceFile {
                request: second,
                reply: None,
            },
            &mut tx,
        );
        assert!(!state.workspace_busy);
        assert_eq!(state.workspace_read_path.as_deref(), Some(path));
        let third = read(&mut state);
        state.apply(partial(third), &mut tx);
        assert!(state.workspace_html.problem.is_some());
        assert!(state.workspace_read_path.is_none());
        state.toggle_file_source();
        assert_eq!(state.workspace_preview.as_ref().unwrap().1, "<h1>partial");
        state.clear_workspace_file();
        assert!(state.workspace_html.problem.is_none());
        assert!(!state.file_source);
    }

    #[test]
    fn incomplete_binary_or_oversize_files_never_reach_the_renderer() {
        assert!(Preview::new("<p>partial", true).problem.is_some());
        assert_eq!(Preview::new("a\0b", false).problem, Some(UNAVAILABLE));
        assert!(
            Preview::new(&"x".repeat(MAX_HTML_BYTES + 1), false)
                .problem
                .is_some()
        );
    }

    #[cfg(not(target_arch = "wasm32"))]
    #[test]
    fn native_preview_keeps_formatting_without_actions_or_resources() {
        let preview = Preview::new(
            r#"<h1>Report &amp; summary</h1><p><strong>Ready</strong></p>
               <script>neverRun()</script><style>neverStyle</style>
               <a href="https://example.invalid/">label</a>
               <img src="/never-fetch"><span data-pill="custom">text</span>
               <iframe src="/never-frame"></iframe>"#,
            false,
        );
        assert_eq!(preview.problem, None);
        let doc = preview.document;
        assert_eq!(doc.blocks()[0].heading_level(), Some(1));
        assert!(doc.text.contains("Report & summary"));
        assert!(doc.text.contains("label"));
        assert!(doc.marks().iter().any(|r| r.mark == rune::Mark::Bold));
        assert!(doc.marks().iter().all(|r| r.mark.link_url().is_none()));
        assert_eq!(doc.pills().count(), 0);
        assert!(!doc.text.contains("never"));
        assert_eq!(
            Preview::new("<script>only()</script>", false).problem,
            Some(EMPTY)
        );
    }
}
