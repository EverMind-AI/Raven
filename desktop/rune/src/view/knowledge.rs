//! Knowledge document pages, chunk controls and editor.

use super::*;

/// The pieces one document was cut into: what the search matches against, so
/// a reader checking why a document answers the way it does reads the index
/// rather than a fresh parse of the file.
/// The file itself, as the pages it has. The pieces below name the page
/// they were cut from, and this is that page: the gateway draws it, the
/// reader steps through it.
fn knowledge_pages_view(state: &State) -> Option<El> {
    let page = state.knowledge_pages.get(state.knowledge_page_at)?;
    let number = page.number;
    let total = state.knowledge_pages.len();
    let mut panel = col()
        .key("knowledge-pages")
        .w_full()
        .gap(6.0)
        .padding(8.0)
        .radius(6.0)
        .fill(color(BASE));
    panel = panel.child(
        row()
            .w_full()
            .center_y()
            .justify_between()
            .child(
                label(
                    crate::i18n::fill(
                        "Page {page} of {total}",
                        &[("page", &number.to_string()), ("total", &total.to_string())],
                    ),
                    12.0,
                    600.0,
                    TEXT,
                )
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
            )
            .child(
                row()
                    .gap(6.0)
                    .child(caption_button(
                        "knowledge-page-prev",
                        "Previous",
                        state.knowledge_page_at > 0,
                        |s| s.step_knowledge_page(false),
                    ))
                    .child(caption_button(
                        "knowledge-page-next",
                        "Next",
                        state.knowledge_page_at + 1 < total,
                        |s| s.step_knowledge_page(true),
                    )),
            ),
    );
    match state.knowledge_page_image.as_ref() {
        Some(pixels) => {
            panel = panel.child(el().w(260.0).h(340.0).pixels_fit(pixels, SurfaceFit::Fit));
        }
        None => {
            panel = panel.child(label(
                if state.knowledge_page_busy {
                    "Drawing the page..."
                } else {
                    "The gateway drew no picture of this page."
                },
                11.5,
                450.0,
                MUTED,
            ));
        }
    }
    Some(panel)
}

pub(super) fn kb_word(key: &str) -> String {
    crate::i18n::shared_fill(&format!("gui.knowledge.{key}"), &[])
}

pub(super) fn knowledge_option(
    key: &str,
    selected: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let title = kb_word(key);
    let control = row()
        .key(format!("kb-{key}"))
        .role("button")
        .label(&title)
        .checked(selected)
        .disabled(!enabled)
        .focusable(enabled)
        .h(28.0)
        .px(9.0)
        .center()
        .radius(7.0)
        .fill(color(if selected { WASH } else { PANEL }))
        .hover_fill(color(WASH))
        .child(label(
            title,
            12.0,
            550.0,
            if selected { GOLD } else { MUTED },
        ));
    if enabled {
        control.on_press(action)
    } else {
        control
    }
}

fn chunk_toolbar(state: &State) -> El {
    let chunks = &state.chunk_panel;
    let ready = !state.knowledge_chunks_busy;
    let picked = chunks.selected.len();
    let count = state.selectable_chunks().count();
    let all = count > 0 && count == picked;
    let mut bar = row().w_full().center_y().flex_wrap().gap(6.0);
    if chunks.confirm_batch {
        return bar
            .child(label(
                crate::i18n::shared_fill(
                    "gui.knowledge.chunk_picked",
                    &[("n", &picked.to_string())],
                ),
                12.5,
                600.0,
                ERROR,
            ))
            .child(button(
                "chunk-delete-cancel",
                "Cancel",
                false,
                true,
                State::cancel_delete_knowledge_chunk,
            ))
            .child(button(
                "chunk-delete-confirm",
                &kb_word("chunk_delete_sure"),
                true,
                ready,
                State::confirm_delete_knowledge_chunk,
            ));
    }
    bar = bar.child(
        button(
            "chunk-select-all",
            &kb_word("chunk_all"),
            all,
            ready && count > 0,
            State::select_chunk_page,
        )
        .checked(all),
    );
    if picked > 0 {
        return bar
            .child(label(
                crate::i18n::shared_fill(
                    "gui.knowledge.chunk_picked",
                    &[("n", &picked.to_string())],
                ),
                12.0,
                550.0,
                GOLD,
            ))
            .child(button(
                "chunk-enable-selected",
                &kb_word("chunk_enable"),
                false,
                ready,
                |s| s.switch_selected_chunks(true),
            ))
            .child(button(
                "chunk-disable-selected",
                &kb_word("chunk_disable"),
                false,
                ready,
                |s| s.switch_selected_chunks(false),
            ))
            .child(button(
                "chunk-delete-selected",
                &kb_word("chunk_delete"),
                false,
                ready,
                State::ask_delete_selected_chunks,
            ))
            .child(caption_button(
                "chunk-clear-selection",
                "Clear",
                ready,
                |s| s.chunk_panel.selected.clear(),
            ));
    }
    for (key, value) in [
        ("chunk_any", None),
        ("chunk_on", Some(true)),
        ("chunk_off_only", Some(false)),
    ] {
        let selected = chunks.available == value && chunks.query.is_empty();
        bar = bar.child(knowledge_option(key, selected, !chunks.writing, move |s| {
            s.filter_chunks(value)
        }));
    }
    bar.child(el().grow(1.0))
        .child(knowledge_option("chunk_full", !chunks.clipped, true, |s| {
            s.chunk_panel.clipped = false
        }))
        .child(knowledge_option("chunk_clip", chunks.clipped, true, |s| {
            s.chunk_panel.clipped = true
        }))
}

pub(super) fn knowledge_chunks_panel(state: &State) -> El {
    let document_id = state
        .knowledge_chunk_document
        .as_deref()
        .unwrap_or_default();
    let source = state
        .knowledge_docs
        .iter()
        .flatten()
        .find(|doc| doc.id == document_id)
        .map(|doc| doc.source.as_str())
        .unwrap_or(document_id);
    let panel_state = &state.chunk_panel;
    let ready = !state.knowledge_chunks_busy;
    let mut panel = col()
        .key("knowledge-chunks")
        .w_full()
        .h_full()
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .gap(9.0)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(
                        crate::i18n::fill("Chunks of {name}", &[("name", source)]),
                        16.0,
                        620.0,
                        TEXT,
                    )
                    .grow(1.0)
                    .min_w(0.0)
                    .truncate(),
                )
                .child(caption_button("knowledge-source", "Download", true, {
                    let url = state.knowledge_file_url(document_id);
                    let name = source.to_owned();
                    move |s| s.request_download(&url, &name)
                }))
                .child(button(
                    "knowledge-pages-toggle",
                    if state.knowledge_pages_open {
                        "Hide pages"
                    } else {
                        "Pages"
                    },
                    state.knowledge_pages_open,
                    ready,
                    State::toggle_knowledge_pages,
                ))
                .child(button_tx(
                    "knowledge-chunk-write",
                    "Write a piece",
                    false,
                    ready,
                    |s, tx| {
                        s.draft_knowledge_chunk();
                        tx.scroll_into_view_in("knowledge-chunk-list", "knowledge-chunk-draft-row");
                        tx.focus("knowledge-chunk-draft-input", false);
                    },
                ))
                .child(button(
                    "knowledge-chunks-close",
                    "Close",
                    false,
                    !panel_state.writing,
                    State::close_knowledge_chunks,
                )),
        );
    let search = text_input(&panel_state.search, TextStyle::new(12.5, 450.0))
        .key("chunk-query")
        .py(8.0)
        .label(kb_word("chunk_search"))
        .single_line()
        .grow(1.0)
        .min_w(80.0)
        .h(34.0)
        .px(10.0)
        .radius(7.0)
        .fill(color(PANEL))
        .color(color(TEXT))
        .placeholder(kb_word("chunk_search"), color(MUTED))
        .disabled(panel_state.writing)
        .on_edit(|s: &mut State| &mut s.chunk_panel.search)
        .on_submit(|s: &mut State, _| s.search_chunks());
    let mut line = row().w_full().center_y().gap(8.0).child(search);
    if !panel_state.search.text.is_empty() {
        line = line.child(caption_button(
            "chunk-search-clear",
            "Clear",
            !panel_state.writing,
            |s| {
                s.chunk_panel.search = TextEdit::new("");
                s.search_chunks();
            },
        ));
    }
    panel = panel.child(line).child(chunk_toolbar(state));
    if let Some(error) = &panel_state.error {
        let mut failure = row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(label(error, 12.0, 500.0, ERROR).grow(1.0).wrap_anywhere());
        if state.knowledge_chunks.is_none() {
            failure = failure.child(caption_button(
                "chunk-retry",
                "Retry",
                ready,
                State::load_chunk_page,
            ));
        }
        panel = panel.child(failure);
    }
    if !ready {
        return panel.child(label(
            if panel_state.writing {
                "Saving."
            } else {
                "Loading chunks..."
            },
            12.0,
            500.0,
            MUTED,
        ));
    }
    let chunks = state.knowledge_chunks.as_deref().unwrap_or_default();
    let mut body = row().w_full().grow(1.0).min_h(0.0).gap(12.0);
    if state.knowledge_pages_open {
        let pages = knowledge_pages_view(state).unwrap_or_else(|| {
            label(
                if state.knowledge_page_busy {
                    "Loading..."
                } else {
                    "The gateway drew no picture of this page."
                },
                12.0,
                500.0,
                MUTED,
            )
            .wrap_anywhere()
        });
        body = body.child(
            col()
                .w(284.0)
                .h_full()
                .scroll(ScrollSpec::default())
                .child(pages),
        );
    }
    let mut list = col()
        .key("knowledge-chunk-list")
        .grow(1.0)
        .min_w(0.0)
        .min_h(0.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .gap(7.0);
    if state.knowledge_chunk_drafting {
        list = list.child(knowledge_chunk_editor(
            state,
            "knowledge-chunk-draft",
            false,
        ));
    }
    if chunks.is_empty() && panel_state.error.is_none() {
        let empty = if !panel_state.query.is_empty() || panel_state.available.is_some() {
            kb_word("chunk_nomatch")
        } else {
            "This document indexed to no pieces.".to_owned()
        };
        list = list.child(label(empty, 12.5, 500.0, MUTED));
    }
    for chunk in chunks {
        list = list.child(knowledge_chunk_row(state, document_id, chunk));
    }
    panel = panel.child(body.child(list));
    let page = panel_state.page;
    let total = state.knowledge_chunk_total;
    let pages = state.chunk_pages();
    let mut footer = row().w_full().center_y().gap(8.0);
    if pages > 1 && panel_state.query.is_empty() {
        let first = (page - 1) * PAGE_SIZE + 1;
        let range = crate::i18n::shared_fill(
            "gui.knowledge.chunk_range",
            &[
                ("a", &first.to_string()),
                ("b", &(page * PAGE_SIZE).min(total).to_string()),
                ("n", &total.to_string()),
            ],
        );
        footer = footer
            .child(label(range, 12.0, 550.0, MUTED).grow(1.0))
            .child(button(
                "chunk-prev",
                &kb_word("chunk_prev"),
                false,
                page > 1,
                move |s| s.set_chunk_page(page - 1),
            ))
            .child(button(
                "chunk-next",
                &kb_word("chunk_next"),
                false,
                page < pages,
                move |s| s.set_chunk_page(page + 1),
            ));
    } else {
        footer = footer.child(label(
            crate::i18n::fill("{n} pieces", &[("n", &total.to_string())]),
            12.0,
            500.0,
            MUTED,
        ));
    }
    panel.child(footer)
}

/// The box a reader writes a piece into. The draft at the top of the list
/// and the correction under a piece are the same box: one piece of text,
/// kept until it is saved or dropped.
fn knowledge_chunk_editor(state: &State, key: &str, editing: bool) -> El {
    let ready = !state.knowledge_chunk_input.text.trim().is_empty();
    let save: fn(&mut State) = if editing {
        State::save_knowledge_chunk_edit
    } else {
        State::save_knowledge_chunk_draft
    };
    let cancel: fn(&mut State) = if editing {
        State::cancel_knowledge_chunk_edit
    } else {
        State::cancel_knowledge_chunk_draft
    };
    let editor = text_input(
        &state.knowledge_chunk_input,
        TextStyle::new(12.0, 450.0).lh(17.0),
    )
    .key(format!("{key}-input"))
    .label(crate::i18n::tr("The text of this piece."))
    .w_full()
    .min_h(76.0)
    .px(8.0)
    .py(6.0)
    .color(color(TEXT))
    .placeholder(crate::i18n::tr("Write the piece here."), color(MUTED))
    .reveal_caret_on_focus(true)
    .on_edit(|s: &mut State| &mut s.knowledge_chunk_input);
    col()
        .key(format!("{key}-row"))
        .w_full()
        .gap(6.0)
        .child(editor)
        .child(
            row()
                .w_full()
                .gap(8.0)
                .center_y()
                .child(button(&format!("{key}-save"), "Save", true, ready, save))
                .child(button(
                    &format!("{key}-cancel"),
                    "Cancel",
                    false,
                    true,
                    cancel,
                )),
        )
}

/// One indexed piece, its source and its editing controls.
fn knowledge_chunk_row(state: &State, document_id: &str, chunk: &KnowledgeChunk) -> El {
    let busy = state.knowledge_chunks_busy || chunk.chunk_id.is_empty();
    let selected = state.chunk_panel.selected.contains(&chunk.chunk_id);
    let picked_id = chunk.chunk_id.clone();
    let mut box_mark = el()
        .size(15.0, 15.0)
        .radius(4.0)
        .border_sides([1.0; 4], color(if selected { GOLD } else { MUTED }))
        .fill(if selected {
            color(GOLD)
        } else {
            Color::TRANSPARENT
        })
        .center();
    if selected {
        box_mark = box_mark.child(glyph(&icons::TICK, 12.0, BASE));
    }
    let number = format!("#{}", chunk.chunk_index + 1);
    let mut select = row()
        .key(format!("knowledge-chunk-pick-{}", chunk.chunk_index))
        .role("checkbox")
        .label(number.as_str())
        .checked(selected)
        .disabled(busy)
        .focusable(!busy)
        .gap(7.0)
        .center_y()
        .h(28.0)
        .px(5.0)
        .radius(5.0)
        .hover_fill(color(WASH))
        .child(box_mark)
        .child(label(number, 12.0, 600.0, TEXT));
    if !busy {
        select = select.on_press(move |s: &mut State| s.select_chunk(&picked_id));
    }
    let chunk_id = chunk.chunk_id.clone();
    let toggle_id = chunk_id.clone();
    let delete_id = chunk_id.clone();
    let toggle_doc = document_id.to_owned();
    let toggle_key = format!("knowledge-chunk-toggle-{}", chunk.chunk_index);
    let delete_key = format!("knowledge-chunk-delete-{}", chunk.chunk_index);
    let mut head = row()
        .w_full()
        .gap(8.0)
        .center_y()
        .child(select)
        .child(label(chunk.layout_type.as_str(), 10.5, 500.0, MUTED));
    if let Some(page) = chunk.page_number {
        let extent = match chunk.page_end {
            Some(end) if end > page => format!("pages {page}-{end}"),
            _ => format!("page {page}"),
        };
        head = head.child(label(extent, 10.5, 500.0, MUTED));
    }
    if !chunk.heading_path.is_empty() {
        head = head.child(
            label(chunk.heading_path.join(" / ").as_str(), 10.5, 500.0, MUTED)
                .grow(1.0)
                .min_w(0.0)
                .truncate(),
        );
    }
    if !chunk.enabled {
        head = head.child(label("excluded from search", 10.5, 600.0, ERROR));
    }
    if chunk.manual {
        head = head.child(label("written by hand", 10.5, 500.0, GOLD));
    }
    let editing = state.knowledge_chunk_editing.as_deref() == Some(chunk_id.as_str());
    let mut panel = col()
        .key(format!("knowledge-chunk-{}", chunk.chunk_index))
        .w_full()
        .gap(3.0)
        .padding(8.0)
        .radius(6.0)
        .fill(color(
            if selected || state.chunk_panel.target == Some(chunk.chunk_index) {
                WASH
            } else {
                PANEL
            },
        ))
        .child(head);
    // While the piece is being corrected, the box holds its text: showing
    // the old wording beside it says two things about one piece.
    if !editing {
        let text = label(chunk.text.as_str(), 12.5, 450.0, TEXT);
        panel = panel.child(if state.chunk_panel.clipped {
            text.truncate()
        } else {
            text.wrap_anywhere()
        });
    }
    if chunk.chunk_id.is_empty() {
        return panel.child(label(kb_word("chunk_noid"), 11.5, 500.0, MUTED).wrap_anywhere());
    }
    let mut actions = row().w_full().gap(8.0).center_y().flex_wrap();
    if chunk.enabled {
        actions = actions.child(caption_button(&toggle_key, "Disable", !busy, move |s| {
            s.set_knowledge_chunk_enabled(&toggle_doc, &toggle_id, false);
        }));
    } else {
        actions = actions.child(caption_button(&toggle_key, "Enable", !busy, move |s| {
            s.set_knowledge_chunk_enabled(&toggle_doc, &toggle_id, true);
        }));
    }
    actions = actions.child(caption_button(&delete_key, "Delete", !busy, move |s| {
        s.ask_delete_knowledge_chunk(&delete_id);
    }));
    let edit_key = format!("knowledge-chunk-edit-{}", chunk.chunk_index);
    let edit_id = chunk_id.clone();
    let edit_text = chunk.text.clone();
    actions = actions.child(caption_button(&edit_key, "Edit", !busy, move |s| {
        s.edit_knowledge_chunk(&edit_id, &edit_text);
    }));
    if chunk.has_crop {
        let id = chunk.chunk_id.clone();
        let name = crate::i18n::shared_fill(
            "gui.knowledge.chunk_crop",
            &[("n", &(chunk.chunk_index + 1).to_string())],
        );
        actions = actions.child(caption_button(
            &format!("knowledge-crop-{}", chunk.chunk_index),
            &name,
            !busy,
            move |s| s.open_chunk_crop(&id),
        ));
    }
    // The piece names the page it was cut from, and that page can be brought
    // up to be looked at.
    if let Some(page) = chunk.page_number {
        let page_key = format!("knowledge-chunk-page-{}", chunk.chunk_index);
        actions = actions.child(caption_button(
            &page_key,
            &format!("Page {page}"),
            !busy,
            move |s| {
                s.knowledge_pages_open = true;
                s.show_knowledge_page(page);
            },
        ));
    }
    panel = panel.child(actions);
    if editing {
        panel = panel.child(knowledge_chunk_editor(state, &edit_key, true));
    }
    if state.knowledge_chunk_delete.as_deref() == Some(chunk_id.as_str()) {
        let cancel_key = format!("knowledge-chunk-delete-cancel-{}", chunk.chunk_index);
        let confirm_key = format!("knowledge-chunk-delete-sure-{}", chunk.chunk_index);
        panel = panel.child(
            row()
                .key(format!("knowledge-chunk-delete-row-{}", chunk.chunk_index))
                .w_full()
                .gap(8.0)
                .center_y()
                .child(
                    label("Remove this piece from the index?", 11.5, 500.0, TEXT)
                        .grow(1.0)
                        .wrap_anywhere(),
                )
                .child(button(
                    &cancel_key,
                    "Cancel",
                    false,
                    !busy,
                    State::cancel_delete_knowledge_chunk,
                ))
                .child(button(
                    &confirm_key,
                    "Delete, really",
                    true,
                    !busy,
                    State::confirm_delete_knowledge_chunk,
                )),
        );
    }
    panel
}
