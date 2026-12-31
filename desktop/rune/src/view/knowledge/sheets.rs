//! Anchored menus and forms for bases, documents and chunks.

use super::*;

fn item(
    key: &str,
    title: &str,
    selected: Option<bool>,
    danger: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let mut line = row()
        .key(key)
        .role(if selected.is_some() {
            "menuitemradio"
        } else {
            "menuitem"
        })
        .label(title)
        .focusable(true)
        .w_full()
        .h(33.)
        .px(10.)
        .center_y()
        .gap(6.)
        .radius(7.)
        .hover_fill(color(RAISED))
        .child(
            content(
                title,
                13.,
                if selected == Some(true) { 600. } else { 400. },
                if danger { CLAY } else { TEXT },
            )
            .grow(1.)
            .min_w(0.)
            .truncate(),
        );
    if let Some(on) = selected {
        line = line.checked(on);
        if on {
            line = line.child(glyph(&icons::CHECK, 14., AMBER));
        }
    }
    line.on_press(move |s: &mut State| {
        s.kb.menu = None;
        action(s);
        if s.kb.menu.is_none() {
            s.close_kb_menu();
        }
    })
}

fn command(key: &str, word: &str, action: impl Fn(&mut State) + 'static) -> El {
    item(key, &kb_word(word), None, false, action)
}

fn divider() -> El {
    el().h(1.).w_full().fill(color(LINE_SOFT))
}

fn options(state: &State) -> Vec<(&ProviderModels, &str, &str)> {
    let mut result = Vec::new();
    for provider in state
        .models
        .iter()
        .flat_map(|catalog| catalog.providers.iter())
        .filter(|p| p.authenticated)
    {
        for id in &provider.models {
            if let Some(meta) = provider
                .model_labels
                .get(id)
                .filter(|m| m.kind == "embedding")
            {
                let title = if meta.label.is_empty() {
                    id
                } else {
                    &meta.label
                };
                result.push((provider, id.as_str(), title.as_str()));
            }
        }
    }
    result
}

fn chosen<'a>(state: &'a State, base: &'a KnowledgeBase) -> (&'a str, &'a str) {
    state
        .knowledge_embedding
        .as_ref()
        .map(|(p, m)| (p.as_str(), m.as_str()))
        .unwrap_or((&base.embedding_provider, &base.embedding_model))
}

fn model_list(state: &State, base: &KnowledgeBase) -> El {
    let (provider, model) = chosen(state, base);
    let mut list = col().w_full().child(item(
        "knowledge-model-off",
        &kb_word("set_embed_none"),
        Some(model.is_empty()),
        false,
        |s| s.knowledge_embedding = Some(Default::default()),
    ));
    let choices = options(state);
    if !base.embedding_model.is_empty()
        && !choices
            .iter()
            .any(|(p, id, _)| p.slug == base.embedding_provider && *id == base.embedding_model)
    {
        list = list.child(item(
            "knowledge-model-orphan",
            &base.embedding_model,
            Some(provider == base.embedding_provider && model == base.embedding_model),
            false,
            |s| s.knowledge_embedding = None,
        ));
    }
    let mut group = String::new();
    for (p, id, title) in choices {
        if p.slug != group {
            group = p.slug.clone();
            list = list.child(
                content(&p.name, 11.5, 600., MUTED)
                    .px(8.)
                    .py(5.)
                    .role("heading")
                    .truncate(),
            );
        }
        let pair = (p.slug.clone(), id.to_owned());
        list = list.child(item(
            &format!("knowledge-model-{}-{id}", p.slug),
            title,
            Some(p.slug == provider && id == model),
            false,
            move |s| s.knowledge_embedding = Some(pair.clone()),
        ));
    }
    list
}

pub(super) fn menu(state: &State, layout: Layout) -> Option<El> {
    let choice = state.kb.menu.as_ref()?;
    let mut items = col().w_full();
    let anchor = match choice {
        Menu::Base(id) => {
            let b = state
                .knowledge_bases
                .iter()
                .flatten()
                .find(|b| b.id == *id)?;
            let pin = !b.pinned;
            let target = id.clone();
            items = items.child(command(
                "knowledge-base-pin",
                if pin { "pin" } else { "unpin" },
                move |s| s.mark_base(&target, BaseMark::Pin(pin)),
            ));
            let target = id.clone();
            items = items.child(command("knowledge-base-settings", "settings", move |s| {
                s.open_settings_for_base(&target)
            }));
            let confirm = state.knowledge_base_delete.as_ref() == Some(id);
            let target = id.clone();
            items = items.child(item(
                "knowledge-base-delete",
                &kb_word(if confirm { "delete_sure" } else { "delete" }),
                None,
                true,
                move |s| {
                    if confirm {
                        s.confirm_delete_knowledge_base();
                    } else {
                        s.knowledge_base_delete = Some(target.clone());
                        s.kb.menu = Some(Menu::Base(target.clone()));
                    }
                },
            ));
            format!("knowledge-base-more-{id}")
        }
        Menu::Switch => {
            for b in state.knowledge_bases.iter().flatten() {
                let id = b.id.clone();
                items = items.child(item(
                    &format!("knowledge-switch-{id}"),
                    &b.name,
                    Some(state.knowledge_base.as_ref() == Some(&id)),
                    false,
                    move |s| s.select_knowledge_base(&id),
                ));
            }
            "knowledge-switch".into()
        }
        Menu::Document(id) => {
            let doc = state
                .knowledge_docs
                .iter()
                .flatten()
                .find(|d| d.id == *id)?;
            let name = doc.source.clone();
            let url = state.knowledge_file_url(id);
            let rebuild = id.clone();
            let moving = id.clone();
            let target = id.clone();
            let confirm = state.knowledge_doc_delete.as_ref() == Some(id);
            items = items
                .child(command("knowledge-download", "download", move |s| {
                    s.request_download(&url, &name)
                }))
                .child(command(
                    &format!("knowledge-doc-reindex-{id}"),
                    "rebuild",
                    move |s| s.reindex_knowledge_doc(&rebuild),
                ))
                .child(command(
                    &format!("knowledge-doc-move-{id}"),
                    "move",
                    move |s| s.open_knowledge_move(&moving),
                ))
                .child(divider())
                .child(item(
                    &format!("knowledge-doc-delete-{id}"),
                    &kb_word(if confirm {
                        "doc_delete_sure"
                    } else {
                        "doc_delete"
                    }),
                    None,
                    true,
                    move |s| {
                        if confirm {
                            s.confirm_delete_knowledge_doc();
                        } else {
                            s.ask_delete_knowledge_doc(&target);
                            s.kb.menu = Some(Menu::Document(target.clone()));
                        }
                    },
                ));
            format!("knowledge-doc-more-{id}")
        }
        Menu::Add => {
            items = items
                .child(command(
                    "knowledge-add-file",
                    "add_file",
                    State::pick_knowledge_document,
                ))
                .child(command("knowledge-add-folder", "add_folder", |s| {
                    s.pick_knowledge_upload(true)
                }))
                .child(command("knowledge-add-url", "add_url", |s| {
                    s.open_knowledge_add(KnowledgeAddKind::Url)
                }))
                .child(command("knowledge-add-note", "add_note", |s| {
                    s.open_knowledge_add(KnowledgeAddKind::Note)
                }));
            "knowledge-add".into()
        }
        Menu::Folder(id) => {
            let target = id.clone();
            items = items.child(item(
                &format!("knowledge-folder-delete-{id}"),
                &kb_word("folder_delete"),
                None,
                true,
                move |s| s.delete_knowledge_folder(&target),
            ));
            format!("knowledge-folder-more-{id}")
        }
        Menu::Filter => {
            for (filter, word) in [
                (None, "chunk_any"),
                (Some(true), "chunk_on"),
                (Some(false), "chunk_off_only"),
            ] {
                items = items.child(item(
                    &format!("kb-{word}"),
                    &kb_word(word),
                    Some(state.chunk_panel.available == filter),
                    false,
                    move |s| s.filter_chunks(filter),
                ));
            }
            "chunk-filter".into()
        }
        Menu::Chunk(index) => {
            let index = *index;
            let c = state
                .knowledge_chunks
                .iter()
                .flatten()
                .find(|c| c.chunk_index == index && !c.chunk_id.is_empty())?;
            let doc = state.knowledge_chunk_document.clone()?;
            let (edit, body) = (c.chunk_id.clone(), c.text.clone());
            let toggle = edit.clone();
            let on = c.enabled;
            let target = edit.clone();
            let confirm = state.knowledge_chunk_delete.as_ref() == Some(&edit);
            items = items
                .child(command(
                    &format!("knowledge-chunk-edit-{index}"),
                    "chunk_edit",
                    move |s| s.edit_knowledge_chunk(&edit, &body),
                ))
                .child(command(
                    &format!("knowledge-chunk-enable-{index}"),
                    if on { "chunk_disable" } else { "chunk_enable" },
                    move |s| s.set_knowledge_chunk_enabled(&doc, &toggle, !on),
                ))
                .child(divider())
                .child(item(
                    &format!("knowledge-chunk-delete-{index}"),
                    &kb_word(if confirm {
                        "chunk_delete_sure"
                    } else {
                        "chunk_delete"
                    }),
                    None,
                    true,
                    move |s| {
                        if confirm {
                            s.confirm_delete_knowledge_chunk();
                        } else {
                            s.ask_delete_knowledge_chunk(&target);
                            s.kb.menu = Some(Menu::Chunk(index));
                        }
                    },
                ));
            format!("knowledge-chunk-more-{index}")
        }
        Menu::Models => {
            let base = state
                .knowledge_bases
                .iter()
                .flatten()
                .find(|b| Some(&b.id) == state.kb.settings_id.as_ref() && b.chunks == 0)?;
            items = model_list(state, base);
            "knowledge-model-picker".into()
        }
    };
    let models = matches!(choice, Menu::Models);
    let width: f32 = if models { 350. } else { 205. };
    Some(
        col()
            .key("knowledge-popup")
            .transition(appear())
            .role("menu")
            .label(kb_word(if models { "set_embed" } else { "more" }))
            .modal(true, State::close_kb_menu)
            .w(width.min(layout.width - 24.))
            .max_h((layout.height - 48.).min(320.))
            .scroll(ScrollSpec::default())
            .padding(5.)
            .radius(10.)
            .fill(color(INK))
            .border_sides([1.; 4], color(LINE))
            .box_shadows_slice(&modal_shadow(light_mode()))
            .child(items)
            .anchored_fit(anchor, rune::Side::Bottom, rune::Align::Start, 4.),
    )
}

fn cancel(key: &str, close: fn(&mut State)) -> El {
    mini(
        key,
        &shared_word("gui.cancel", "Cancel"),
        false,
        true,
        close,
    )
}

pub(super) fn actions(
    cancel_key: &str,
    save_key: &str,
    close: fn(&mut State),
    save: fn(&mut State),
    ready: bool,
) -> El {
    row()
        .w_full()
        .justify_end()
        .gap(8.)
        .child(cancel(cancel_key, close))
        .child(mini(
            save_key,
            &shared_word("gui.save", "Save"),
            true,
            ready,
            save,
        ))
}

fn form_field(word: &str, field: El) -> El {
    col()
        .key(format!("knowledge-form-{word}"))
        .w_full()
        .gap(5.)
        .child(label(kb_word(word), 12.5, 400., MUTED).font(TextStyle::new(12.5, 400.).lh(18.75)))
        .child(field.w_full())
}

fn focus(field: El, key: &'static str) -> El {
    field.on_mount(move |_: &mut State, tx| tx.focus_when_shown(key, false))
}

fn create(state: &State, cx: &Cx<State>) -> El {
    let busy = state.knowledge_busy;
    let name = focus(
        input(
            "knowledge-new-name",
            &kb_word("name"),
            &state.knowledge_new_name,
        )
        .on_edit(|s: &mut State| &mut s.knowledge_new_name)
        .on_submit(|s: &mut State, _| s.create_knowledge_base()),
        "knowledge-new-name",
    );
    let desc = textarea(
        "knowledge-new-desc",
        &kb_word("description"),
        &state.knowledge_new_desc,
    )
    .h(73.)
    .on_edit(|s: &mut State| &mut s.knowledge_new_desc);
    let title = kb_word("no_embedding");
    let check = reader::check(
        "knowledge-new-noembed",
        &title,
        state.knowledge_new_no_embed,
        !busy,
    )
    .on_press(State::toggle_knowledge_no_embed);
    let save = if busy {
        control("knowledge-create-submit", &kb_word("creating"), false)
            .w(cx
                .window_layout("knowledge-create-submit")
                .map_or(155., |r| r[2]))
            .h(28.)
            .busy(true)
            .fill(color(INK))
            .border_sides([1.; 4], color(LINE))
            .child(spinner(12., TEXT))
    } else {
        mini(
            "knowledge-create-submit",
            &kb_word("create"),
            true,
            !state.knowledge_new_name.text.trim().is_empty(),
            State::create_knowledge_base,
        )
    };
    col()
        .key("knowledge-create-form")
        .w_full()
        .gap(12.)
        .child(form_field("name", name))
        .child(form_field("description", desc))
        .child(
            row()
                .w_full()
                .gap(8.)
                .center_y()
                .help(kb_word("no_embedding_help"))
                .child(check)
                .child(
                    label(title, 12.5, 400., MUTED)
                        .font(TextStyle::new(12.5, 400.).lh(18.75))
                        .min_w(0.)
                        .grow(1.)
                        .wrap_anywhere()
                        .on_press(State::toggle_knowledge_no_embed),
                ),
        )
        .child(
            col().w_full().h(54.).scroll(ScrollSpec::default()).child(
                label(state.error.clone().unwrap_or_default(), 12., 400., CLAY)
                    .role("alert")
                    .wrap_anywhere(),
            ),
        )
        .child(
            row()
                .w_full()
                .gap(8.)
                .justify_end()
                .child(cancel(
                    "knowledge-create-cancel",
                    State::close_knowledge_create,
                ))
                .child(save),
        )
}

fn add(state: &State, kind: KnowledgeAddKind) -> El {
    let mut body = col().key("knowledge-add-form").w_full().gap(12.);
    let (submit, ready): (fn(&mut State), bool) = match kind {
        KnowledgeAddKind::Url => {
            let field = focus(
                input("knowledge-url", &kb_word("url"), &state.knowledge_url)
                    .on_edit(|s: &mut State| &mut s.knowledge_url)
                    .on_submit(|s: &mut State, _| s.submit_knowledge_url()),
                "knowledge-url",
            );
            body = body.child(form_field("url", field));
            (
                State::submit_knowledge_url,
                !state.knowledge_url.text.trim().is_empty(),
            )
        }
        KnowledgeAddKind::Note => {
            let title = focus(
                input(
                    "knowledge-note-title",
                    &kb_word("note_title"),
                    &state.knowledge_note_title,
                )
                .on_edit(|s: &mut State| &mut s.knowledge_note_title),
                "knowledge-note-title",
            );
            let text = textarea(
                "knowledge-note-text",
                &kb_word("note_text"),
                &state.knowledge_note_text,
            )
            .h(130.)
            .on_edit(|s: &mut State| &mut s.knowledge_note_text);
            body = body
                .child(form_field("note_title", title))
                .child(form_field("note_text", text));
            (
                State::submit_knowledge_note,
                !state.knowledge_note_title.text.trim().is_empty()
                    && !state.knowledge_note_text.text.trim().is_empty(),
            )
        }
    };
    body.child(actions(
        "knowledge-add-cancel",
        "knowledge-add-submit",
        State::close_knowledge_add,
        submit,
        ready && !state.knowledge_busy,
    ))
}

pub(super) fn folder_input(state: &State, moving: bool) -> El {
    let title = kb_word("folder_name");
    let (key, field) = if moving {
        (
            "knowledge-move-folder-name",
            input(
                "knowledge-move-folder-name",
                &title,
                &state.knowledge_move_folder_name,
            )
            .on_edit(|s: &mut State| &mut s.knowledge_move_folder_name)
            .on_submit(|s: &mut State, _| s.submit_knowledge_move_folder()),
        )
    } else {
        (
            "knowledge-folder-name",
            text_input(
                &state.knowledge_folder_name,
                TextStyle::new(12.5, 400.).lh(18.75),
            )
            .key("knowledge-folder-name")
            .label(title.clone())
            .single_line()
            .w_full()
            .h(30.75)
            .py(5.)
            .px(7.)
            .mt(2.)
            .color(color(TEXT))
            .fill(color(SURFACE))
            .radius(7.)
            .border_layout()
            .border_sides([1.; 4], color(LINE))
            .reveal_caret_on_focus(true)
            .on_edit(|s: &mut State| &mut s.knowledge_folder_name)
            .on_submit(|s: &mut State, _| s.submit_knowledge_folder()),
        )
    };
    focus(field.w_full().placeholder(title, color(FAINT)), key)
}

fn move_sheet(state: &State, id: &str) -> Option<El> {
    let doc = state.knowledge_docs.iter().flatten().find(|d| d.id == id)?;
    let mut list = col().w_full().gap(1.);
    let root = kb_word("root");
    for (id, name) in std::iter::once(("", &root)).chain(
        state
            .knowledge_folders
            .iter()
            .flatten()
            .map(|f| (f.id.as_str(), &f.name)),
    ) {
        let target = id.to_string();
        list = list.child(item(
            &format!("knowledge-move-{}", if id.is_empty() { "root" } else { id }),
            name,
            Some(doc.folder_id == id),
            false,
            move |s| s.submit_knowledge_move(&target),
        ));
    }
    Some(
        col()
            .key("knowledge-move-sheet")
            .w_full()
            .gap(10.)
            .child(
                col()
                    .w_full()
                    .max_h(260.)
                    .scroll(ScrollSpec::default())
                    .child(list),
            )
            .child(if state.knowledge_move_naming {
                folder_input(state, true)
            } else {
                mini(
                    "knowledge-move-new",
                    &kb_word("folder_new"),
                    false,
                    true,
                    State::start_knowledge_move_naming,
                )
            })
            .child(
                row()
                    .w_full()
                    .justify_end()
                    .child(cancel("knowledge-move-cancel", State::close_knowledge_move)),
            ),
    )
}

fn field(word: &str, help: &str, widget: El) -> El {
    col()
        .key(format!("knowledge-field-{word}"))
        .w_full()
        .gap(3.)
        .py(9.)
        .border_layout()
        .border_sides([0., 0., 1., 0.], color(LINE_SOFT))
        .child(
            row()
                .w_full()
                .center_y()
                .min_h(26.)
                .gap(12.)
                .child(
                    label(kb_word(word), 13., 600., TEXT)
                        .font(TextStyle::new(13., 600.).lh(19.5))
                        .grow(1.)
                        .min_w(0.)
                        .wrap_anywhere(),
                )
                .child(widget),
        )
        .child(
            label(kb_word(help), 11.5, 400., MUTED)
                .font(TextStyle::new(11.5, 400.).lh(16.675))
                .w_full()
                .wrap_anywhere(),
        )
}

fn slider(state: &State, width: f32) -> El {
    let value = state
        .knowledge_set_top_k
        .text
        .parse::<i32>()
        .unwrap_or(6)
        .clamp(1, 50);
    let x = (value - 1) as f32 / 49. * (width - 14.);
    let track = el()
        .key("knowledge-set-top-k")
        .role("slider")
        .label(kb_word("set_topk"))
        .focusable(true)
        .range_value(value as f64, 1., 50.)
        .range_step(1.)
        .size(width, 26.)
        .child(
            el().absolute(7., 11.)
                .size(width - 14., 4.)
                .radius(2.)
                .fill(color(LINE)),
        )
        .child(
            el().absolute(7., 11.)
                .size(x, 4.)
                .radius(2.)
                .fill(color(AMBER)),
        )
        .child(
            el().absolute(x, 6.)
                .size(14., 14.)
                .radius(7.)
                .fill(color(AMBER)),
        )
        .on_set_value(|s: &mut State, n, _| {
            s.knowledge_set_top_k = TextEdit::new(n.round().clamp(1., 50.).to_string())
        })
        .on_drag(|s: &mut State, d, _| {
            let ratio = ((d.x - 7.) / (d.w - 14.).max(1.)).clamp(0., 1.);
            s.knowledge_set_top_k = TextEdit::new((1 + (ratio * 49.).round() as i32).to_string());
        })
        .on_key(move |s: &mut State, event, _| {
            let n = match event.key {
                rune::Key::Left | rune::Key::Down => value - 1,
                rune::Key::Right | rune::Key::Up => value + 1,
                rune::Key::Home => 1,
                rune::Key::End => 50,
                _ => return false,
            };
            s.knowledge_set_top_k = TextEdit::new(n.clamp(1, 50).to_string());
            true
        });
    row()
        .gap(9.)
        .center_y()
        .child(track)
        .child(label(value.to_string(), 13., 600., TEXT).w(20.))
}

fn embedding(state: &State, base: &KnowledgeBase, narrow: bool) -> El {
    if base.chunks > 0 {
        let name = if base.embedding_model.is_empty() {
            kb_word("set_embed_off")
        } else {
            base.embedding_model.clone()
        };
        return field(
            "set_embed",
            "set_embed_help",
            content(&name, 12.5, 400., MUTED)
                .max_w(if narrow { 138. } else { 260. })
                .truncate(),
        );
    }
    let (provider, model) = chosen(state, base);
    let title = if model.is_empty() {
        kb_word("set_embed_none")
    } else {
        options(state)
            .iter()
            .find(|(p, id, _)| p.slug == provider && *id == model)
            .map_or(model, |(_, _, name)| name)
            .to_owned()
    };
    let picker = control("knowledge-model-picker", &kb_word("set_embed"), true)
        .px(8.)
        .gap(6.)
        .h(28.)
        .w(if narrow { 144. } else { 260. })
        .fill(color(SURFACE))
        .border_sides([1.; 4], color(LINE_SOFT))
        .child(
            content(&title, 12.5, 400., TEXT)
                .grow(1.)
                .min_w(0.)
                .truncate(),
        )
        .child(glyph(&icons::CHEVRON_DOWN, 12., MUTED));
    field(
        "set_embed",
        "set_embed_free",
        menu_trigger(state, picker, Menu::Models),
    )
}

fn small_input(key: &str, title: &str, edit: &TextEdit) -> El {
    text_input(edit, TextStyle::new(12.5, 400.).lh(18.75))
        .key(key)
        .label(title)
        .h(28.75)
        .py(4.)
        .px(8.)
        .color(color(TEXT))
        .fill(color(SURFACE))
        .radius(7.)
        .border_layout()
        .border_sides([1.; 4], color(LINE_SOFT))
        .reveal_caret_on_focus(true)
        .single_line()
}

fn settings(state: &State, base: &KnowledgeBase, narrow: bool) -> El {
    let mut body = col()
        .key("knowledge-settings-form")
        .role("group")
        .label(kb_word("set_adv"))
        .w_full()
        .gap(12.);
    if state.kb.edit_name {
        body = body
            .child(form_field(
                "name",
                input(
                    "knowledge-set-name",
                    &kb_word("name"),
                    &state.knowledge_set_name,
                )
                .on_edit(|s: &mut State| &mut s.knowledge_set_name),
            ))
            .child(form_field(
                "description",
                textarea(
                    "knowledge-set-desc",
                    &kb_word("description"),
                    &state.knowledge_set_desc,
                )
                .h(73.)
                .on_edit(|s: &mut State| &mut s.knowledge_set_desc),
            ));
    }
    body = body
        .child(embedding(state, base, narrow))
        .child(field(
            "set_topk",
            "set_topk_help",
            slider(state, if narrow { 100. } else { 170. }),
        ))
        .child(field(
            "set_smart",
            "set_smart_help",
            reader::switch(
                "knowledge-set-smart",
                &kb_word("set_smart"),
                state.kb.smart,
                false,
            ),
        ))
        .child(field(
            "set_sep",
            "set_sep_help",
            small_input(
                "knowledge-set-separator",
                &kb_word("set_sep"),
                &state.knowledge_set_separator,
            )
            .w(104.)
            .on_edit(|s: &mut State| &mut s.knowledge_set_separator),
        ));
    let fields: [(&str, &str, &str, &TextEdit, fn(&mut State) -> &mut TextEdit); 4] = [
        (
            "chunk-size",
            "set_size",
            "set_size_help",
            &state.knowledge_set_chunk_size,
            |s| &mut s.knowledge_set_chunk_size,
        ),
        (
            "chunk-overlap",
            "set_lap",
            "set_lap_help",
            &state.knowledge_set_chunk_overlap,
            |s| &mut s.knowledge_set_chunk_overlap,
        ),
        (
            "table",
            "set_table",
            "set_table_help",
            &state.knowledge_set_table,
            |s| &mut s.knowledge_set_table,
        ),
        (
            "image",
            "set_figure",
            "set_figure_help",
            &state.knowledge_set_image,
            |s| &mut s.knowledge_set_image,
        ),
    ];
    for (id, key, help, edit, change) in fields {
        let unit = row()
            .center_y()
            .gap(6.)
            .child(
                small_input(&format!("knowledge-set-{id}"), &kb_word(key), edit)
                    .w(if narrow { 72. } else { 104. })
                    .on_edit(change),
            )
            .child(label(kb_word("set_tokens"), 11.5, 400., MUTED));
        body = body.child(field(key, help, unit));
    }
    body = body.child(
        label(kb_word("set_newonly"), 11.5, 400., MUTED)
            .w_full()
            .wrap_anywhere(),
    );
    let valid = matches!(state.knowledge_numbers(),(Some(_),Some(size),Some(lap),Some(_),Some(_)) if lap<size);
    if !valid {
        body = body.child(
            label(kb_word("set_range"), 11.5, 400., CLAY)
                .role("alert")
                .wrap_anywhere(),
        );
    }
    body.child(
        row()
            .w_full()
            .center_y()
            .gap(8.)
            .flex_wrap()
            .child(mini(
                "knowledge-restore",
                &kb_word("set_restore"),
                false,
                true,
                State::restore_knowledge_defaults,
            ))
            .child(flex())
            .child(cancel(
                "knowledge-settings-cancel",
                State::close_knowledge_settings,
            ))
            .child(mini(
                "knowledge-settings-save",
                &shared_word("gui.save", "Save"),
                true,
                valid && !state.knowledge_busy && !state.knowledge_set_name.text.trim().is_empty(),
                State::save_knowledge_settings,
            )),
    )
}

pub(super) fn sheet(state: &State, layout: Layout, cx: &Cx<State>) -> Option<El> {
    let (word, width, body, close): (&str, f32, El, fn(&mut State)) =
        if state.knowledge_base_create_open {
            (
                "create",
                440.,
                create(state, cx),
                State::close_knowledge_create,
            )
        } else if state.knowledge_settings_open {
            let base = state
                .knowledge_bases
                .iter()
                .flatten()
                .find(|b| Some(&b.id) == state.kb.settings_id.as_ref())?;
            (
                "set_title",
                560.,
                settings(state, base, layout.width < 530.),
                State::close_knowledge_settings,
            )
        } else if let Some(kind) = state.knowledge_add_kind {
            (
                match kind {
                    KnowledgeAddKind::Note => "add_note",
                    KnowledgeAddKind::Url => "add_url",
                },
                440.,
                add(state, kind),
                State::close_knowledge_add,
            )
        } else if let Some(id) = &state.knowledge_move_doc {
            (
                "move",
                360.,
                move_sheet(state, id)?,
                State::close_knowledge_move,
            )
        } else if let Some(id) = &state.knowledge_chunk_editing {
            let c = state
                .knowledge_chunks
                .iter()
                .flatten()
                .find(|c| c.chunk_id == *id)?;
            (
                "chunk_edit",
                720.,
                reader::editor(
                    state,
                    &format!("knowledge-chunk-edit-{}", c.chunk_index),
                    true,
                ),
                State::cancel_knowledge_chunk_edit,
            )
        } else {
            return None;
        };
    let mut heading = row().center_y().w_full().child(
        label(kb_word(word), 15., 700., TEXT)
            .font(TextStyle::new(15., 700.).lh(22.5))
            .min_w(0.)
            .grow(1.)
            .truncate(),
    );
    if state.knowledge_settings_open {
        heading = heading.child(
            tool(
                "knowledge-edit-name",
                &kb_word("name"),
                &icons::PENCIL_EDIT,
                MUTED,
            )
            .expanded(state.kb.edit_name)
            .on_press(|s: &mut State| s.kb.edit_name = !s.kb.edit_name),
        );
    }
    let mut inner = col().w_full().padding(18.).gap(12.).child(heading);
    if !state.knowledge_base_create_open
        && let Some(error) = state.chunk_panel.error.as_ref().or(state.error.as_ref())
    {
        inner = inner.child(label(error, 12., 400., CLAY).role("alert").wrap_anywhere());
    }
    inner = inner.child(body);
    let height = layout.height - layout.keyboard.max(layout.safe_bottom) - layout.safe_top;
    let mut dialog = col()
        .key("knowledge-sheet")
        .role("dialog")
        .label(kb_word(word))
        .modal(true, close)
        .w(width.min(layout.width - 48.))
        .max_h(
            (height
                - if state.knowledge_settings_open {
                    96.
                } else {
                    32.
                })
            .max(120.),
        )
        .radius(14.)
        .clip_rounded(14.)
        .fill(color(INK))
        .box_shadows_slice(&modal_shadow(light_mode()))
        .scroll(ScrollSpec::default())
        .child(inner);
    let mut scrim = el()
        .key("knowledge-scrim")
        .absolute(0., 0.)
        .w_full()
        .h_full()
        .pt(layout.safe_top)
        .pb(layout.keyboard.max(layout.safe_bottom))
        .fill(color(SCRIM_DETAIL))
        .center();
    if motion_allowed() {
        let sheet = Transition::scale_anchor(0.94, rune::Vec2::new(0.5, 0.5))
            .combined(Transition::offset(0.0, 8.0));
        let spring = Easing::cubic(0.18, 1.32, 0.32, 1.0);
        let fade = Easing::cubic(0.22, 1.0, 0.36, 1.0);
        dialog = dialog
            .transition(Transition::asymmetric(sheet, Transition::none()))
            .transition_motion(Curve::tween(0.18, spring), Anim::INSTANT)
            .transition_opacity_motion(Curve::tween(0.10, fade), Anim::INSTANT);
        scrim = scrim
            .transition(Transition::asymmetric(
                Transition::opacity(),
                Transition::none(),
            ))
            .transition_opacity_motion(Curve::tween(0.10, fade), Anim::INSTANT);
    } else {
        dialog = dialog.transition(Transition::none());
        scrim = scrim.transition(Transition::none());
    }
    Some(scrim.child(dialog))
}
