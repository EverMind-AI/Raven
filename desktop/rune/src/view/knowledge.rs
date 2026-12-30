//! Knowledge bases, documents, search, chunk controls and editor.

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

fn kb_word(key: &str) -> String {
    crate::i18n::shared_fill(&format!("gui.knowledge.{key}"), &[])
}

fn knowledge_option(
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

fn knowledge_chunks_panel(state: &State) -> El {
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

fn knowledge_base_row(state: &State, base: &KnowledgeBase) -> El {
    let selected = state.knowledge_base.as_deref() == Some(base.id.as_str());
    let id = base.id.clone();
    let mut item = row()
        .key(format!("kb-{}", base.id))
        .role("button")
        .label(base.name.as_str())
        .focusable(true)
        .h(44.0)
        .center_y()
        .gap(8.0)
        .px(9.0)
        .w_full()
        .radius(CTL_R)
        .fill(if selected {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            col()
                .grow(1.0)
                .min_w(0.0)
                .gap(1.0)
                .child(
                    label(
                        base.name.as_str(),
                        12.5,
                        550.0,
                        if selected { TEXT } else { MUTED },
                    )
                    .truncate(),
                )
                .child(label(
                    crate::i18n::fill(
                        "{docs} docs / {chunks} chunks",
                        &[
                            ("docs", &base.documents.to_string()),
                            ("chunks", &base.chunks.to_string()),
                        ],
                    ),
                    10.5,
                    450.0,
                    MUTED,
                )),
        );
    if base.pinned {
        item = item.child(label("\u{25c6}", 11.0, 600.0, GOLD));
    }
    if base.starred {
        item = item.child(label("\u{2605}", 12.0, 600.0, GOLD));
    }
    item = item.on_press(move |s: &mut State| s.select_knowledge_base(&id));
    item
}

fn knowledge_doc_row(state: &State, doc: &KnowledgeDocument) -> El {
    let ink = if doc.status == "indexed" {
        GREEN
    } else if doc.status == "failed" {
        ERROR
    } else {
        MUTED
    };
    let reindex_key = format!("knowledge-doc-reindex-{}", doc.id);
    let delete_key = format!("knowledge-doc-delete-{}", doc.id);
    let move_key = format!("knowledge-doc-move-{}", doc.id);
    let chunks_key = format!("knowledge-doc-chunks-{}", doc.id);
    let doc_id = doc.id.clone();
    let doc_for_delete = doc.id.clone();
    let doc_for_move = doc.id.clone();
    let doc_for_chunks = doc.id.clone();
    let busy = state.knowledge_busy;
    let mut panel = col()
        .key(format!("knowledge-doc-{}", doc.id))
        .w_full()
        .padding(9.0)
        .gap(2.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(doc.source.as_str(), 12.5, 550.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(doc.status.as_str(), 10.5, 600.0, ink))
                .child(caption_button(&move_key, "Move", !busy, move |s| {
                    s.open_knowledge_move(&doc_for_move);
                }))
                .child(caption_button(&chunks_key, "Chunks", !busy, move |s| {
                    s.open_knowledge_chunks(&doc_for_chunks);
                }))
                .child(caption_button(&reindex_key, "Rebuild", !busy, move |s| {
                    s.reindex_knowledge_doc(&doc_id);
                }))
                .child(caption_button(&delete_key, "Delete", !busy, move |s| {
                    s.ask_delete_knowledge_doc(&doc_for_delete);
                })),
        )
        .child(label(
            format!(
                "{} / {} chunks / {}",
                doc.media_type,
                doc.chunk_count,
                file_size(doc.size)
            ),
            10.5,
            450.0,
            MUTED,
        ));
    if state.knowledge_doc_delete.as_deref() == Some(doc.id.as_str()) {
        let cancel_key = format!("knowledge-doc-delete-cancel-{}", doc.id);
        let confirm_key = format!("knowledge-doc-delete-confirm-{}", doc.id);
        panel = panel.child(
            row()
                .key(format!("knowledge-doc-delete-confirm-row-{}", doc.id))
                .w_full()
                .center_y()
                .gap(6.0)
                .pt(4.0)
                .child(
                    label("Delete this document?", 11.5, 500.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(button(
                    &cancel_key,
                    "Cancel",
                    false,
                    !busy,
                    State::cancel_delete_knowledge_doc,
                ))
                .child(button(
                    &confirm_key,
                    "Delete",
                    true,
                    !busy,
                    State::confirm_delete_knowledge_doc,
                )),
        );
    }
    if !doc.error.is_empty() {
        panel = panel.child(label(doc.error.as_str(), 11.0, 450.0, ERROR).wrap_anywhere());
    }
    if !doc.warning.is_empty() {
        panel = panel.child(label(doc.warning.as_str(), 11.0, 450.0, MUTED).wrap_anywhere());
    }
    panel
}

fn knowledge_create_form(state: &State) -> El {
    let can_create = !state.knowledge_new_name.text.trim().is_empty() && !state.knowledge_busy;
    let name = text_input(&state.knowledge_new_name, TextStyle::new(12.5, 450.0))
        .key("knowledge-new-name")
        .label(crate::i18n::localize("Name".into()))
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Name".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_new_name)
        .on_submit(|s: &mut State, _| s.create_knowledge_base());
    let desc = text_input(&state.knowledge_new_desc, TextStyle::new(12.5, 450.0))
        .key("knowledge-new-desc")
        .label(crate::i18n::localize("Description".into()))
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Description".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_new_desc)
        .on_submit(|s: &mut State, _| s.create_knowledge_base());
    col()
        .key("knowledge-create-form")
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label("New knowledge base", 13.0, 600.0, TEXT))
        .child(row().w_full().gap(8.0).center_y().child(name).child(desc))
        .child(
            row()
                .gap(8.0)
                .center_y()
                .child(switch_control(
                    "knowledge-new-noembed",
                    state.knowledge_new_no_embed,
                    "Create without an embedding model",
                    !state.knowledge_busy,
                    State::toggle_knowledge_no_embed,
                ))
                .child(label(
                    "Create without an embedding model",
                    12.0,
                    500.0,
                    MUTED,
                )),
        )
        .child(
            row()
                .gap(8.0)
                .child(button(
                    "knowledge-create-submit",
                    "Create",
                    true,
                    can_create,
                    State::create_knowledge_base,
                ))
                .child(button(
                    "knowledge-create-cancel",
                    "Cancel",
                    false,
                    true,
                    State::close_knowledge_create,
                )),
        )
}

fn knowledge_add_note_form(state: &State) -> El {
    let can_add = !state.knowledge_note_title.text.trim().is_empty()
        && !state.knowledge_note_text.text.trim().is_empty()
        && !state.knowledge_busy;
    let title = text_input(&state.knowledge_note_title, TextStyle::new(12.5, 450.0))
        .key("knowledge-note-title")
        .label(crate::i18n::localize("Title".into()))
        .w(200.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Title".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_note_title)
        .on_submit(|s: &mut State, _| s.submit_knowledge_note());
    let body = text_input(&state.knowledge_note_text, TextStyle::new(12.5, 450.0))
        .key("knowledge-note-text")
        .label(crate::i18n::localize("Note text".into()))
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Note text".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_note_text)
        .on_submit(|s: &mut State, _| s.submit_knowledge_note());
    col()
        .key("knowledge-note-form")
        .w_full()
        .padding(10.0)
        .gap(8.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label("Add note", 12.5, 600.0, TEXT))
        .child(row().w_full().gap(8.0).center_y().child(title).child(body))
        .child(
            row()
                .gap(8.0)
                .child(button(
                    "knowledge-note-submit",
                    "Add",
                    true,
                    can_add,
                    State::submit_knowledge_note,
                ))
                .child(button(
                    "knowledge-note-cancel",
                    "Cancel",
                    false,
                    true,
                    State::close_knowledge_add,
                )),
        )
}

fn knowledge_add_url_form(state: &State) -> El {
    let can_add = !state.knowledge_url.text.trim().is_empty() && !state.knowledge_busy;
    let url = text_input(&state.knowledge_url, TextStyle::new(12.5, 450.0))
        .key("knowledge-url")
        .label(crate::i18n::localize("URL".into()))
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder("https://example.com/page", color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_url)
        .on_submit(|s: &mut State, _| s.submit_knowledge_url());
    col()
        .key("knowledge-url-form")
        .w_full()
        .padding(10.0)
        .gap(8.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(label("Add URL", 12.5, 600.0, TEXT))
        .child(url)
        .child(
            row()
                .gap(8.0)
                .child(button(
                    "knowledge-url-submit",
                    "Add",
                    true,
                    can_add,
                    State::submit_knowledge_url,
                ))
                .child(button(
                    "knowledge-url-cancel",
                    "Cancel",
                    false,
                    true,
                    State::close_knowledge_add,
                )),
        )
}

fn knowledge_embedding_menu(state: &State, base: &KnowledgeBase) -> El {
    let mut menu = col().w_full().gap(4.0);
    if base.chunks > 0 {
        return menu.child(label(kb_word("set_embed_help"), 11.5, 450.0, MUTED).wrap_anywhere());
    }
    let (provider, model) = state
        .knowledge_embedding
        .as_ref()
        .map(|(p, m)| (p.as_str(), m.as_str()))
        .unwrap_or((&base.embedding_provider, &base.embedding_model));
    let mut choices = row().w_full().flex_wrap().gap(6.0).child(button(
        "knowledge-model-off",
        &kb_word("set_embed_none"),
        model.is_empty(),
        !state.knowledge_busy,
        |s| s.knowledge_embedding = Some(Default::default()),
    ));
    for account in role_providers(state, "chat") {
        for id in &account.models {
            let Some(meta) = account
                .model_labels
                .get(id)
                .filter(|meta| meta.kind == "embedding")
            else {
                continue;
            };
            let name = if meta.label.is_empty() {
                id
            } else {
                &meta.label
            };
            let label = format!("{} / {name}", account.name);
            let selected = id == model && account.slug == provider;
            let pair = (account.slug.clone(), id.clone());
            choices = choices.child(
                button(
                    &format!("knowledge-model-{}-{id}", account.slug),
                    &label,
                    selected,
                    !state.knowledge_busy,
                    move |s| s.knowledge_embedding = Some(pair.clone()),
                )
                .checked(selected),
            );
        }
    }
    menu = menu.child(label(kb_word("set_embed_free"), 11.5, 450.0, MUTED).wrap_anywhere());
    menu.child(
        col()
            .w_full()
            .max_h(94.0)
            .scroll(ScrollSpec::default())
            .child(choices),
    )
}

fn knowledge_settings_form(state: &State, base: &KnowledgeBase) -> El {
    let busy = state.knowledge_busy;
    let can_save = !state.knowledge_set_name.text.trim().is_empty() && !busy;
    let field = |title: &'static str, input: El| {
        col()
            .gap(3.0)
            .child(label(title, 11.0, 500.0, MUTED))
            .child(input)
    };
    let name = text_input(&state.knowledge_set_name, TextStyle::new(12.5, 450.0))
        .key("knowledge-set-name")
        .label(crate::i18n::localize("Name".into()))
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Name".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_set_name)
        .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let desc = text_input(&state.knowledge_set_desc, TextStyle::new(12.5, 450.0))
        .key("knowledge-set-desc")
        .label(crate::i18n::localize("Description".into()))
        .grow(1.0)
        .min_w(0.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Description".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_set_desc)
        .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let top_k = text_input(&state.knowledge_set_top_k, TextStyle::new(12.5, 450.0))
        .key("knowledge-set-top-k")
        .label(crate::i18n::localize("Top K".into()))
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .on_edit(|s: &mut State| &mut s.knowledge_set_top_k)
        .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let chunk_size = text_input(&state.knowledge_set_chunk_size, TextStyle::new(12.5, 450.0))
        .key("knowledge-set-chunk-size")
        .label(crate::i18n::localize("Chunk size".into()))
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .on_edit(|s: &mut State| &mut s.knowledge_set_chunk_size)
        .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let chunk_overlap = text_input(
        &state.knowledge_set_chunk_overlap,
        TextStyle::new(12.5, 450.0),
    )
    .key("knowledge-set-chunk-overlap")
    .label(crate::i18n::localize("Chunk overlap".into()))
    .w_full()
    .h(32.0)
    .px(9.0)
    .color(color(TEXT))
    .on_edit(|s: &mut State| &mut s.knowledge_set_chunk_overlap)
    .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let table = text_input(&state.knowledge_set_table, TextStyle::new(12.5, 450.0))
        .key("knowledge-set-table")
        .label(crate::i18n::localize("Table context".into()))
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .on_edit(|s: &mut State| &mut s.knowledge_set_table)
        .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let image = text_input(&state.knowledge_set_image, TextStyle::new(12.5, 450.0))
        .key("knowledge-set-image")
        .label(crate::i18n::localize("Image context".into()))
        .w_full()
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .on_edit(|s: &mut State| &mut s.knowledge_set_image)
        .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let separator = text_input(&state.knowledge_set_separator, TextStyle::new(12.5, 450.0))
        .key("knowledge-set-separator")
        .label(crate::i18n::localize("Separator".into()))
        .w(220.0)
        .h(32.0)
        .px(9.0)
        .color(color(TEXT))
        .on_edit(|s: &mut State| &mut s.knowledge_set_separator)
        .on_submit(|s: &mut State, _| s.save_knowledge_settings());
    let model = if base.embedding_model.is_empty() {
        "No embedding model"
    } else {
        base.embedding_model.as_str()
    };
    col()
        .key("knowledge-settings-form")
        .w_full()
        .padding(12.0)
        .gap(8.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(label("Base settings", 13.0, 600.0, TEXT).grow(1.0))
                .child(label("Embedding model", 11.0, 500.0, MUTED))
                .child(label(model, 12.0, 500.0, TEXT)),
        )
        .child(knowledge_embedding_menu(state, base))
        .child(row().w_full().gap(8.0).center_y().child(name).child(desc))
        .child(
            row()
                .w_full()
                .gap(8.0)
                .child(col().w(72.0).child(field("Top K", top_k)))
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .child(field("Chunk size", chunk_size)),
                )
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .child(field("Chunk overlap", chunk_overlap)),
                )
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .child(field("Table context", table)),
                )
                .child(
                    col()
                        .grow(1.0)
                        .min_w(0.0)
                        .child(field("Image context", image)),
                )
                .child(col().w(150.0).child(field("Separator", separator))),
        )
        .child(
            row()
                .gap(8.0)
                .child(button(
                    "knowledge-settings-save",
                    "Save",
                    true,
                    can_save,
                    State::save_knowledge_settings,
                ))
                .child(button(
                    "knowledge-settings-cancel",
                    "Cancel",
                    false,
                    true,
                    State::close_knowledge_settings,
                )),
        )
}

fn knowledge_folder_row(state: &State, id: &str, name: &str, count: u64, selected: bool) -> El {
    let key = if id.is_empty() {
        "knowledge-folder-root".to_owned()
    } else {
        format!("knowledge-folder-{id}")
    };
    let target = id.to_owned();
    let weight = if selected { 600.0 } else { 450.0 };
    let ink = if selected { TEXT } else { MUTED };
    let pick = row()
        .grow(1.0)
        .min_w(0.0)
        .h(30.0)
        .center_y()
        .gap(6.0)
        .px(6.0)
        .radius(6.0)
        .hover_fill(color(WASH))
        .child(
            label(name.to_owned(), 12.0, weight, ink)
                .grow(1.0)
                .truncate(),
        )
        .child(mono_label(count.to_string(), 10.5, 500.0, MUTED))
        .on_press(move |s: &mut State| s.select_knowledge_folder(&target));
    let mut item = row()
        .key(key)
        .w_full()
        .center_y()
        .gap(2.0)
        .radius(6.0)
        .fill(if selected {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .child(pick);
    if !id.is_empty() {
        let delete_key = format!("knowledge-folder-delete-{id}");
        let folder_id = id.to_owned();
        item = item.child(caption_button(
            &delete_key,
            "Delete",
            !state.knowledge_busy,
            move |s: &mut State| s.delete_knowledge_folder(&folder_id),
        ));
    }
    item
}

fn knowledge_folder_tree(state: &State) -> El {
    let busy = state.knowledge_busy;
    let mut tree = col()
        .key("knowledge-folders")
        .w(190.0)
        .h_full()
        .min_h(0.0)
        .gap(4.0)
        .scroll(ScrollSpec::default());
    tree = tree.child(
        row()
            .w_full()
            .center_y()
            .gap(6.0)
            .child(label("Folders", 12.0, 600.0, MUTED).grow(1.0))
            .child(caption_button(
                "knowledge-folder-new",
                "New folder",
                !busy,
                State::start_knowledge_folder_naming,
            ))
            .child(caption_button(
                "knowledge-folder-hide",
                "Hide folders",
                true,
                State::toggle_knowledge_tree,
            )),
    );
    if state.knowledge_folder_naming {
        let can_add = !state.knowledge_folder_name.text.trim().is_empty() && !busy;
        let input = text_input(&state.knowledge_folder_name, TextStyle::new(12.0, 450.0))
            .key("knowledge-folder-name")
            .label(crate::i18n::localize("Folder name".into()))
            .w_full()
            .h(30.0)
            .px(8.0)
            .color(color(TEXT))
            .placeholder(crate::i18n::localize("Folder name".into()), color(MUTED))
            .on_edit(|s: &mut State| &mut s.knowledge_folder_name)
            .on_submit(|s: &mut State, _| s.submit_knowledge_folder());
        tree = tree.child(input).child(
            row()
                .gap(6.0)
                .child(button(
                    "knowledge-folder-create",
                    "Add",
                    true,
                    can_add,
                    State::submit_knowledge_folder,
                ))
                .child(button(
                    "knowledge-folder-cancel",
                    "Cancel",
                    false,
                    true,
                    State::cancel_knowledge_folder_naming,
                )),
        );
    }
    let root_count = state.knowledge_docs.as_ref().map_or(0, |docs| {
        docs.iter().filter(|doc| doc.folder_id.is_empty()).count() as u64
    });
    tree = tree.child(knowledge_folder_row(
        state,
        "",
        "Root",
        root_count,
        state.knowledge_folder.is_empty(),
    ));
    if let Some(folders) = &state.knowledge_folders {
        for folder in folders {
            tree = tree.child(knowledge_folder_row(
                state,
                &folder.id,
                &folder.name,
                folder.documents,
                state.knowledge_folder == folder.id,
            ));
        }
    }
    tree
}

fn knowledge_move_option(state: &State, id: &str, name: &str, current: bool) -> El {
    let target = id.to_owned();
    let mut item = row()
        .key(format!("knowledge-move-{id}"))
        .role("button")
        .label(name.to_owned())
        .focusable(!state.knowledge_busy)
        .disabled(state.knowledge_busy)
        .w_full()
        .h(28.0)
        .px(8.0)
        .center_y()
        .gap(6.0)
        .radius(5.0)
        .fill(if current {
            color(SELECTED)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(WASH))
        .child(
            label(
                name.to_owned(),
                12.0,
                if current { 600.0 } else { 450.0 },
                if current { GOLD } else { TEXT },
            )
            .grow(1.0)
            .truncate(),
        );
    if current {
        item = item.child(label("Current", 10.5, 600.0, GOLD));
    }
    if state.knowledge_busy {
        item
    } else {
        item.on_press(move |s: &mut State| s.submit_knowledge_move(&target))
    }
}

fn knowledge_move_sheet(state: &State) -> Option<El> {
    let doc_id = state.knowledge_move_doc.as_deref()?;
    let doc = state
        .knowledge_docs
        .as_ref()?
        .iter()
        .find(|doc| doc.id == doc_id)?;
    let busy = state.knowledge_busy;
    let mut sheet = col()
        .key("knowledge-move-sheet")
        .w_full()
        .padding(10.0)
        .gap(6.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(label("Move document", 12.5, 600.0, TEXT).grow(1.0))
                .child(caption_button(
                    "knowledge-move-cancel",
                    "Cancel",
                    true,
                    State::close_knowledge_move,
                )),
        );
    let mut list = col().w_full().gap(2.0);
    list = list.child(knowledge_move_option(
        state,
        "root",
        "Root",
        doc.folder_id.is_empty(),
    ));
    if let Some(folders) = &state.knowledge_folders {
        for folder in folders {
            list = list.child(knowledge_move_option(
                state,
                &folder.id,
                &folder.name,
                doc.folder_id == folder.id,
            ));
        }
    }
    sheet = sheet.child(list);
    if state.knowledge_move_naming {
        let can_create = !state.knowledge_move_folder_name.text.trim().is_empty() && !busy;
        let input = text_input(
            &state.knowledge_move_folder_name,
            TextStyle::new(12.0, 450.0),
        )
        .key("knowledge-move-folder-name")
        .label(crate::i18n::localize("Folder name".into()))
        .w_full()
        .h(30.0)
        .px(8.0)
        .color(color(TEXT))
        .placeholder(crate::i18n::localize("Folder name".into()), color(MUTED))
        .on_edit(|s: &mut State| &mut s.knowledge_move_folder_name)
        .on_submit(|s: &mut State, _| s.submit_knowledge_move_folder());
        sheet = sheet.child(input).child(
            row()
                .gap(6.0)
                .child(button(
                    "knowledge-move-folder-create",
                    "Create and move",
                    true,
                    can_create,
                    State::submit_knowledge_move_folder,
                ))
                .child(button(
                    "knowledge-move-folder-cancel",
                    "Cancel",
                    false,
                    true,
                    State::close_knowledge_move,
                )),
        );
    } else {
        sheet = sheet.child(caption_button(
            "knowledge-move-new-folder",
            "New folder",
            !busy,
            State::start_knowledge_move_naming,
        ));
    }
    Some(sheet)
}

fn knowledge_hit_row(hit: &KnowledgeHit) -> El {
    col()
        .w_full()
        .padding(9.0)
        .gap(3.0)
        .radius(CTL_R)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(RULE))
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.0)
                .child(
                    label(hit.source.as_str(), 12.0, 600.0, TEXT)
                        .grow(1.0)
                        .truncate(),
                )
                .child(label(
                    format!("{:.3} {}", hit.score, hit.retrieval),
                    10.5,
                    450.0,
                    MUTED,
                )),
        )
        .child(label(hit.text.as_str(), 11.5, 450.0, MUTED).wrap_anywhere())
}

pub(super) fn knowledge_page(state: &State) -> El {
    let mut panel = col()
        .key("knowledge-page")
        .w_full()
        .h_full()
        .padding(28.0)
        .gap(14.0)
        .fill(color(PAGE));
    panel = panel.child(page_bar(
        shared_word("gui.page.knowledge", "Knowledge").as_str(),
        vec![button(
            "knowledge-new-base",
            "New base",
            false,
            !state.knowledge_busy,
            State::open_knowledge_create,
        )],
        "knowledge-close",
        State::close_knowledge,
    ));
    if let Some(error) = &state.error {
        panel = panel.child(label(error, 13.0, 500.0, ERROR).wrap_anywhere());
    }
    if let Some(status) = &state.knowledge_status {
        panel = panel.child(label(
            if status.configured {
                crate::i18n::fill(
                    "Embedding: {model} ({provider})",
                    &[("model", &status.model), ("provider", &status.provider)],
                )
            } else {
                "No embedding model configured.".to_string()
            },
            12.0,
            450.0,
            MUTED,
        ));
    }
    if state.knowledge_base_create_open {
        panel = panel.child(knowledge_create_form(state));
    }
    let Some(bases) = &state.knowledge_bases else {
        return panel.child(label(
            if state.knowledge_busy {
                "Loading knowledge bases..."
            } else {
                "No knowledge bases loaded."
            },
            14.0,
            500.0,
            MUTED,
        ));
    };
    let mut list = col()
        .key("knowledge-bases")
        .w(300.0)
        .h_full()
        .scroll(ScrollSpec::default())
        .gap(3.0);
    let mut tabs = row().w_full().gap(4.0).flex_wrap();
    for (tab, key) in [
        (BaseTab::All, "tab_all"),
        (BaseTab::Recent, "tab_recent"),
        (BaseTab::Starred, "tab_starred"),
    ] {
        tabs = tabs.child(knowledge_option(
            key,
            state.knowledge_tab == tab,
            true,
            move |s| s.knowledge_tab = tab,
        ));
    }
    list = list.child(tabs);
    let visible = state.visible_bases();
    if visible.is_empty() {
        let empty = if state.knowledge_tab == BaseTab::Starred {
            kb_word("none_starred")
        } else {
            "No knowledge bases.".into()
        };
        list = list.child(label(empty, 12.0, 450.0, MUTED));
    }
    for base in visible {
        list = list.child(knowledge_base_row(state, base));
    }
    let detail = match state
        .knowledge_base
        .as_deref()
        .and_then(|id| bases.iter().find(|base| base.id == id))
    {
        Some(_) if state.knowledge_chunk_document.is_some() => knowledge_chunks_panel(state),
        Some(base) => {
            let mut head = row().w_full().center_y().gap(8.0).flex_wrap().child(
                label(base.name.as_str(), 16.0, 620.0, TEXT)
                    .grow(1.0)
                    .truncate(),
            );
            if state.knowledge_base_delete.as_deref() == Some(base.id.as_str()) {
                let title = crate::i18n::fill("Delete {name}?", &[("name", base.name.as_str())]);
                head = head.child(
                    row()
                        .key("knowledge-base-delete-confirm")
                        .gap(6.0)
                        .center_y()
                        .child(label(title.as_str(), 12.0, 600.0, TEXT))
                        .child(label(
                            "This removes its documents and chunks.",
                            11.5,
                            450.0,
                            MUTED,
                        ))
                        .child(button(
                            "knowledge-base-delete-cancel",
                            "Cancel",
                            false,
                            !state.knowledge_busy,
                            State::cancel_delete_knowledge_base,
                        ))
                        .child(button(
                            "knowledge-base-delete-sure",
                            "Delete",
                            true,
                            !state.knowledge_busy,
                            State::confirm_delete_knowledge_base,
                        )),
                );
            } else {
                let (star, pin) = (!base.starred, !base.pinned);
                let star_id = base.id.clone();
                let pin_id = base.id.clone();
                head = head
                    .child(caption_button(
                        "knowledge-star",
                        &kb_word(if star { "star" } else { "unstar" }),
                        !state.knowledge_busy,
                        move |s| s.mark_base(&star_id, BaseMark::Star(star)),
                    ))
                    .child(caption_button(
                        "knowledge-pin",
                        &kb_word(if pin { "pin" } else { "unpin" }),
                        !state.knowledge_busy,
                        move |s| s.mark_base(&pin_id, BaseMark::Pin(pin)),
                    ))
                    .child(button(
                        "knowledge-base-settings",
                        "Settings",
                        false,
                        !state.knowledge_busy,
                        State::open_knowledge_settings,
                    ))
                    .child(button(
                        "knowledge-base-delete",
                        "Delete base",
                        false,
                        !state.knowledge_busy,
                        State::ask_delete_knowledge_base,
                    ));
            }
            let mut detail = col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .min_h(0.0)
                .gap(8.0)
                .child(head);
            if !base.description.is_empty() {
                detail = detail
                    .child(label(base.description.as_str(), 12.0, 450.0, MUTED).wrap_anywhere());
            }
            if state.knowledge_settings_open {
                detail = detail.child(knowledge_settings_form(state, base));
            }
            detail = detail.child(
                row()
                    .gap(8.0)
                    .child(button(
                        "knowledge-add-file",
                        "Add file",
                        false,
                        !state.knowledge_busy && !state.knowledge_add_file_busy,
                        State::pick_knowledge_document,
                    ))
                    .child(button(
                        "knowledge-add-note",
                        "Add note",
                        false,
                        !state.knowledge_busy,
                        |s: &mut State| s.open_knowledge_add(KnowledgeAddKind::Note),
                    ))
                    .child(button(
                        "knowledge-add-url",
                        "Add URL",
                        false,
                        !state.knowledge_busy,
                        |s: &mut State| s.open_knowledge_add(KnowledgeAddKind::Url),
                    ))
                    .child(button(
                        "knowledge-folders-toggle",
                        if state.knowledge_tree_open {
                            "Hide folders"
                        } else {
                            "Folders"
                        },
                        false,
                        true,
                        State::toggle_knowledge_tree,
                    )),
            );
            match state.knowledge_add_kind {
                Some(KnowledgeAddKind::Note) => {
                    detail = detail.child(knowledge_add_note_form(state));
                }
                Some(KnowledgeAddKind::Url) => {
                    detail = detail.child(knowledge_add_url_form(state));
                }
                None => {}
            }
            if let Some(status) = &state.knowledge_add_file_status {
                detail = detail.child(label(status.as_str(), 11.5, 500.0, MUTED).wrap_anywhere());
            }
            if let Some(sheet) = knowledge_move_sheet(state) {
                detail = detail.child(sheet);
            }
            let mut search = text_input(&state.knowledge_query, TextStyle::new(12.5, 450.0))
                .key("knowledge-search")
                .label(crate::i18n::localize("Search this base".into()))
                .w_full()
                .h(32.0)
                .px(9.0)
                .color(color(TEXT))
                .placeholder(
                    crate::i18n::localize("Search this base".into()),
                    color(MUTED),
                )
                .on_edit(|s: &mut State| &mut s.knowledge_query)
                .on_submit(|s: &mut State, _| s.search_knowledge());
            if state.knowledge_busy {
                search = search.disabled(true);
            }
            detail = detail.child(search);
            let mut content = col()
                .w_full()
                .grow(1.0)
                .min_w(0.0)
                .min_h(0.0)
                .scroll(ScrollSpec::default())
                .gap(5.0);
            if let Some(hits) = &state.knowledge_hits {
                content = content.child(label(
                    crate::i18n::fill("{count} hits", &[("count", &hits.len().to_string())]),
                    12.0,
                    500.0,
                    MUTED,
                ));
                if hits.is_empty() {
                    content = content.child(label("No hits.", 12.0, 450.0, MUTED));
                }
                for hit in hits {
                    content = content.child(knowledge_hit_row(hit));
                }
            } else {
                match &state.knowledge_docs {
                    Some(docs) => {
                        let shown: Vec<&KnowledgeDocument> = docs
                            .iter()
                            .filter(|doc| {
                                if state.knowledge_folder.is_empty() {
                                    doc.folder_id.is_empty()
                                } else {
                                    doc.folder_id == state.knowledge_folder
                                }
                            })
                            .collect();
                        content = content.child(label(
                            crate::i18n::fill(
                                "{count} documents",
                                &[("count", &shown.len().to_string())],
                            ),
                            12.0,
                            500.0,
                            MUTED,
                        ));
                        if shown.is_empty() {
                            content = content.child(label(
                                if docs.is_empty() {
                                    "No documents in this base."
                                } else {
                                    "No documents in this folder."
                                },
                                12.0,
                                450.0,
                                MUTED,
                            ));
                        }
                        for doc in shown {
                            content = content.child(knowledge_doc_row(state, doc));
                        }
                    }
                    None => {
                        content = content.child(label(
                            if state.knowledge_busy {
                                "Loading documents..."
                            } else {
                                "No documents loaded."
                            },
                            12.0,
                            450.0,
                            MUTED,
                        ));
                    }
                }
            }
            let mut body = row().w_full().grow(1.0).min_h(0.0).gap(12.0);
            if state.knowledge_tree_open {
                body = body
                    .child(knowledge_folder_tree(state))
                    .child(el().w(1.0).h_full().fill(color(RULE)));
            }
            body = body.child(content);
            detail = detail.child(body);
            detail
        }
        None => {
            col()
                .grow(1.0)
                .center()
                .child(label("Select a knowledge base", 13.0, 500.0, MUTED))
        }
    };
    panel.child(
        row()
            .w_full()
            .grow(1.0)
            .min_h(0.0)
            .gap(18.0)
            .child(list)
            .child(el().w(1.0).h_full().fill(color(RULE)))
            .child(detail),
    )
}
