//! The original document and its searchable, editable pieces.

use super::*;
use crate::protocol::{KnowledgePageRow, KnowledgeRegion};

static FILTER: Icon = Icon {
    name: "kb-filter",
    view: 24.,
    body: r#"<path d="M4 7h16M7 12h10M10 17h4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>"#,
};

pub(super) fn check(key: &str, title: &str, on: bool, enabled: bool) -> El {
    let mut box_ = control(key, title, enabled)
        .role("checkbox")
        .checked(on)
        .size(14., 14.)
        .radius(3.)
        .border_sides([1.; 4], color(if on { AMBER } else { LINE }))
        .fill(color(if on { AMBER } else { INK }));
    if on {
        box_ = box_.child(glyph(&icons::CHECK, 12., INK));
    }
    if !enabled {
        box_ = box_.opacity(0.4);
    }
    box_
}

pub(super) fn switch(key: &str, title: &str, on: bool, enabled: bool) -> El {
    let mut track = row()
        .key(key)
        .role("switch")
        .label(title)
        .help(title.to_owned())
        .checked(on)
        .focusable(enabled)
        .disabled(!enabled)
        .center_y()
        .px(2.)
        .size(26., 15.)
        .radius(8.)
        .fill(color(if on { AMBER } else { LINE }));
    if on {
        track = track.justify_end();
    }
    if !enabled {
        track = track.opacity(0.4);
    }
    track.child(el().size(11., 11.).radius(6.).fill(color(INK)))
}

fn region_rect(page: &KnowledgePageRow, r: &KnowledgeRegion, width: f32) -> Option<[f32; 4]> {
    if r.page_number != page.number || page.width <= 0. || page.height <= 0. {
        return None;
    }
    let x = r.x0.clamp(0., page.width);
    let y = r.top.clamp(0., page.height);
    let w = r.x1.clamp(0., page.width) - x;
    let h = r.bottom.clamp(0., page.height) - y;
    let scale = width as f64 / page.width;
    if w <= 0. || h <= 0. {
        return None;
    }
    Some([x, y, w, h].map(|v| (v * scale) as f32))
}

fn pages(state: &State, width: f32) -> El {
    let marks = state
        .knowledge_chunks
        .iter()
        .flatten()
        .find(|c| Some(c.chunk_index) == state.chunk_panel.target)
        .map(|c| c.regions.as_slice())
        .unwrap_or_default();
    let mut body = col().w_full().gap(12.);
    for p in &state.knowledge_pages {
        let number = p.number;
        let h = crate::app::knowledge::page_height(p, width);
        let mut sheet = el()
            .key(format!("knowledge-sheet-{number}"))
            .role("img")
            .label(count("chunk_page", number))
            .size(width, h)
            .radius(6.)
            .clip_rounded(6.)
            .fill(color(INK))
            .border_sides([1.; 4], color(LINE_SOFT))
            .on_intersection(Default::default(), move |s: &mut State, entry, _| {
                s.page_visible(number, entry.is_intersecting)
            });
        let image = if state.connection == Connection::Demo {
            state.knowledge_page_image.as_ref()
        } else {
            state.kb.preview.pages.get(&number).and_then(Option::as_ref)
        };
        if let Some(pixels) = image {
            sheet = sheet.pixels_fit(pixels, SurfaceFit::Fit);
        }
        for (i, r) in marks.iter().enumerate() {
            let Some([x, y, w, height]) = region_rect(p, r, width) else {
                continue;
            };
            let key = if i == 0 {
                "knowledge-first-mark".into()
            } else {
                format!("knowledge-mark-{i}")
            };
            sheet = sheet.child(
                el().absolute(x, y)
                    .key(key)
                    .size(w, height)
                    .radius(3.)
                    .fill(color(AMBER).alpha(0.26))
                    .border_sides([1.; 4], color(AMBER).alpha(0.7))
                    .a11y_hidden(),
            );
        }
        body = body.child(
            sheet.child(
                label(number.to_string(), 10.5, 500., MUTED)
                    .absolute((width - 39.).max(0.), (h - 24.).max(0.))
                    .px(6.)
                    .radius(9.)
                    .fill(color(RAISED)),
            ),
        );
    }
    scroll("knowledge-pages")
        .pr(4.)
        .child(body)
        .on_layout_tx(move |s: &mut State, _, tx| {
            if s.kb.preview.page_width != width {
                s.kb.preview.page_width = width;
                s.scroll_to_knowledge_target(tx);
            }
        })
}

pub(super) fn download(doc: &KnowledgeDocument, state: &State) -> El {
    let url = state.knowledge_file_url(&doc.id);
    let name = doc.source.clone();
    mini(
        "knowledge-download",
        &kb_word("download"),
        true,
        true,
        move |s| s.request_download(&url, &name),
    )
}

fn original(state: &State, doc: Option<&KnowledgeDocument>, width: f32) -> El {
    if !state.knowledge_pages.is_empty() {
        return pages(state, (width - 4.).max(1.));
    }
    if state.knowledge_page_busy {
        return empty(&kb_word("loading"));
    }
    if let Some(image) = &state.knowledge_page_image {
        return el().w_full().grow(1.).pixels_fit(image, SurfaceFit::Fit);
    }
    if let Some(body) = &state.kb.preview.text {
        let value = if doc.is_some_and(|d| {
            matches!(
                file_extension(&d.source).as_str(),
                "md" | "markdown" | "mdx"
            )
        }) {
            file_body(state, "knowledge.md", body, false, false)
        } else {
            content(body, 13.5, 400., TEXT).w_full().wrap_anywhere()
        };
        return scroll("knowledge-prose").px(2.).py(4.).child(value);
    }
    let mut blank = col()
        .grow(1.)
        .w_full()
        .gap(12.)
        .center()
        .child(label(kb_word("no_preview"), 13., 500., MUTED).wrap_anywhere());
    if let Some(doc) = doc {
        blank = blank.child(download(doc, state));
    }
    blank
}

fn seg_tab(key: &str, title: &str, active: bool) -> El {
    let localized = crate::i18n::localize(title.to_owned());
    let mut tab = control(key, &localized, true)
        .h(26.)
        .px(9.)
        .role("button")
        .fill(if active {
            color(RAISED)
        } else {
            Color::TRANSPARENT
        });
    let label_el = text(localized.clone())
        .font(TextStyle::new(12., 400.).lh(18.))
        .color(color(if active { TEXT } else { MUTED }))
        .group_color(color(TEXT));
    tab = if active {
        tab.child(label_el)
    } else {
        tab.hover_group_pointer().child(label_el)
    };
    tab
}

fn toolbar(state: &State, width: f32) -> El {
    let p = &state.chunk_panel;
    let selected = p.selected.len();
    let available = state.selectable_chunks().count();
    let ready = !state.knowledge_chunks_busy;
    let title = if selected > 0 {
        count("chunk_picked", selected)
    } else {
        kb_word("chunk_all")
    };
    let mut bar = row()
        .key("knowledge-chunk-toolbar")
        .w_full()
        .center_y()
        .flex_wrap()
        .gaps(8., 10.)
        .child(
            row()
                .center_y()
                .gap(6.)
                .child(
                    check(
                        "chunk-select-all",
                        &title,
                        selected > 0 && selected == available,
                        available > 0 && ready,
                    )
                    .on_press(State::select_chunk_page),
                )
                .child(
                    label(title, 12., 400., MUTED)
                        .font(TextStyle::new(12., 400.).lh(18.))
                        .on_press(State::select_chunk_page),
                ),
        );
    if selected > 0 {
        for on in [true, false] {
            let word = if on { "chunk_enable" } else { "chunk_disable" };
            bar = bar.child(mini(
                &format!("batch-{word}"),
                &kb_word(word),
                false,
                ready,
                move |s| s.switch_selected_chunks(on),
            ));
        }
        return bar.child(mini(
            "chunk-delete-selected",
            &kb_word(if p.confirm_batch {
                "chunk_delete_sure"
            } else {
                "chunk_delete"
            }),
            false,
            ready,
            |s| {
                if s.chunk_panel.confirm_batch {
                    s.confirm_delete_knowledge_chunk()
                } else {
                    s.ask_delete_selected_chunks()
                }
            },
        ));
    }
    let mut seg = row()
        .center_y()
        .gap(2.)
        .role("group")
        .label(kb_word("chunks"));
    for clipped in [false, true] {
        let key = if clipped { "chunk_clip" } else { "chunk_full" };
        seg = seg.child(
            seg_tab(&format!("kb-{key}"), &kb_word(key), p.clipped == clipped)
                .checked(p.clipped == clipped)
                .on_press(move |s: &mut State| s.chunk_panel.clipped = clipped),
        );
    }
    let title = kb_word("chunk_search");
    let query = text_input(&p.search, TextStyle::new(12.5, 400.).lh(18.75))
        .key("chunk-query")
        .label(title.clone())
        .w((width - 378.).clamp(130., 240.))
        .h(30.75)
        .py(5.)
        .px(9.)
        .radius(8.)
        .border_layout()
        .color(color(TEXT))
        .fill(color(SURFACE))
        .border_sides([1.; 4], color(LINE_SOFT))
        .reveal_caret_on_focus(true)
        .placeholder(title, color(FAINT))
        .on_edit(|s: &mut State| &mut s.chunk_panel.search)
        .on_submit(|s: &mut State, _| s.search_chunks());
    let filter = control("chunk-filter", &kb_word("chunk_filter"), true)
        .size(28., 28.)
        .radius(8.)
        .border_sides([1.; 4], color(LINE_SOFT))
        .fill(if p.available.is_some() {
            color(RAISED)
        } else {
            Color::TRANSPARENT
        })
        .child(glyph(&FILTER, 15., MUTED));
    bar.child(flex().key("knowledge-chunk-space"))
        .child(seg.key("knowledge-clip-options"))
        .child(query)
        .child(
            row()
                .key("knowledge-chunk-tools")
                .gap(8.)
                .child(menu_trigger(state, filter, Menu::Filter))
                .child(
                    square("knowledge-chunk-write", &kb_word("chunk_new"), "+")
                        .on_press(State::draft_knowledge_chunk),
                ),
        )
}

fn chip(title: &str) -> El {
    content(title, 11.5, 400., MUTED)
        .px(6.)
        .py(1.)
        .radius(999.)
        .fill(color(SURFACE))
}

fn crop(state: &State, c: &KnowledgeChunk, width: f32) -> El {
    let title = count("chunk_crop", c.chunk_index + 1);
    let id = c.chunk_id.clone();
    let hover = id.clone();
    let w = (width * 0.2).max(56.);
    let mut thumb = el()
        .key(format!("knowledge-crop-{}", c.chunk_index))
        .role("img")
        .label(&title)
        .radius(5.)
        .clip_rounded(5.)
        .border_layout()
        .fill(color(INK))
        .border_sides([1.; 4], color(LINE_SOFT))
        .on_intersection(Default::default(), move |s: &mut State, e, _| {
            if e.is_intersecting {
                s.load_chunk_crop(&id);
            } else if s.connection != Connection::Demo {
                s.kb.preview.crops.remove(&id);
            }
        })
        .on_hover_change(move |s: &mut State, inside, _| {
            if inside {
                s.kb.preview.hover = Some(hover.clone());
            } else if s.kb.preview.hover.as_ref() == Some(&hover) {
                s.kb.preview.hover = None;
            }
        });
    if let Some(Some(image)) = state.kb.preview.crops.get(&c.chunk_id) {
        let (iw, ih) = image.size();
        let h = (w * ih as f32 / iw.max(1) as f32).min(210.);
        let pixels = image.clone();
        thumb = thumb
            .size(w, h)
            .pixels_fit(image, SurfaceFit::Fit)
            .focusable(true)
            .on_press(move |s: &mut State| s.open_lightbox(pixels.clone(), title.clone()));
    } else {
        thumb = thumb.size(w, 36.);
    }
    thumb
}

fn chunk_row(state: &State, c: &KnowledgeChunk, doc: &str, width: f32) -> El {
    let index = c.chunk_index;
    let chosen = state.chunk_panel.target == Some(index);
    let addressable = !c.chunk_id.is_empty() && !state.knowledge_chunks_busy;
    let id = c.chunk_id.clone();
    let selected = state.chunk_panel.selected.contains(&id);
    let mut pick = check(
        &format!("knowledge-chunk-pick-{index}"),
        &count("chunk_picked", index + 1),
        selected,
        addressable,
    );
    if addressable {
        pick = pick.on_press(move |s: &mut State| s.select_chunk(&id));
    } else if c.chunk_id.is_empty() {
        pick = pick.help(kb_word("chunk_noid"));
    }
    let mut head = row()
        .w_full()
        .flex_wrap()
        .gap(6.)
        .center_y()
        .child(pick)
        .child(
            label(format!("#{}", index + 1), 11.5, 600., TEXT)
                .font(TextStyle::new(11.5, 600.).lh(17.25)),
        );
    if !c.layout_type.is_empty() {
        head = head.child(chip(&c.layout_type));
    }
    if let Some(a) = c.page_number {
        let word = if let Some(b) = c.page_end.filter(|b| *b != a) {
            kb_fill(
                "chunk_pages",
                &[("a", &a.to_string()), ("b", &b.to_string())],
            )
        } else {
            count("chunk_page", a)
        };
        head = head.child(chip(&word).key(format!("knowledge-chunk-page-{index}")));
    }
    if c.manual {
        head = head.child(chip(&kb_word("chunk_manual")));
    }
    let path = c.heading_path.join(" > ");
    head = head.child(
        row()
            .grow(1.)
            .min_w(0.)
            .justify_end()
            .child(content(&path, 11.5, 400., MUTED).min_w(0.).truncate()),
    );
    let enabled = c.enabled;
    let mut toggle = switch(
        &format!("knowledge-chunk-toggle-{index}"),
        &kb_word(if enabled {
            "chunk_disable"
        } else {
            "chunk_enable"
        }),
        enabled,
        addressable,
    );
    let mut more = tool(
        &format!("knowledge-chunk-more-{index}"),
        &kb_word("more"),
        &icons::MORE,
        FAINT,
    );
    if addressable {
        let (id, doc) = (c.chunk_id.clone(), doc.to_owned());
        toggle = toggle
            .on_press(move |s: &mut State| s.set_knowledge_chunk_enabled(&doc, &id, !enabled));
        more = menu_trigger(state, more, Menu::Chunk(index));
    } else {
        more = more
            .disabled(true)
            .focusable(false)
            .help(kb_word("chunk_noid"));
    }
    let mut row = col()
        .key(format!("knowledge-chunk-{index}"))
        .role("article")
        .w_full()
        .gap(6.)
        .px(11.)
        .py(10.)
        .radius(10.)
        .border_layout()
        .fill(color(RAISED))
        .border_sides([1.; 4], color(if chosen { FOCUS_WARM } else { LINE_SOFT }))
        .focusable(true)
        .on_press(move |s: &mut State, tx: &mut rune::Tx| s.aim_knowledge_chunk(index, tx))
        .child(head.child(toggle).child(more));
    if !enabled {
        row = row.opacity(0.55).help(kb_word("chunk_off"));
    }
    if addressable {
        let (id, value) = (c.chunk_id.clone(), c.text.clone());
        row = row.on_double_press(move |s: &mut State| s.edit_knowledge_chunk(&id, &value));
    }
    if c.has_crop && !c.chunk_id.is_empty() {
        row = row.child(crop(state, c, width - 24.));
    }
    let mut body = content(&c.text, 12.5, 400., TEXT)
        .font(TextStyle::new(12.5, 400.).lh(19.375))
        .w_full()
        .wrap_anywhere();
    if state.chunk_panel.clipped {
        body = body.max_lines(4);
    }
    row.child(body)
}

pub(super) fn editor(state: &State, key: &str, editing: bool) -> El {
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
    let title = kb_word("chunk_text");
    let name = format!("{key}-input");
    let editor = text_input(
        &state.knowledge_chunk_input,
        TextStyle::new(12.5, 400.).lh(19.375),
    )
    .key(&name)
    .label(title.clone())
    .return_inserts_newline(true)
    .w_full()
    .h(if editing { 280. } else { 112. })
    .py(8.)
    .px(9.)
    .color(color(TEXT))
    .fill(color(SURFACE))
    .radius(8.)
    .border_layout()
    .border_sides([1.; 4], color(LINE_SOFT))
    .reveal_caret_on_focus(true)
    .placeholder(title, color(FAINT))
    .on_edit(|s: &mut State| &mut s.knowledge_chunk_input)
    .on_mount(move |_: &mut State, tx| tx.focus_when_shown(&name, false));
    col()
        .key(format!("{key}-row"))
        .w_full()
        .gap(8.)
        .child(editor)
        .child(sheets::actions(
            &format!("{key}-cancel"),
            &format!("{key}-save"),
            cancel,
            save,
            !state.knowledge_chunks_busy && !state.knowledge_chunk_input.text.trim().is_empty(),
        ))
}

fn pager(state: &State) -> El {
    let page = state.chunk_panel.page;
    let total = state.knowledge_chunk_total;
    let from = (page.saturating_sub(1)) * PAGE_SIZE + 1;
    let prev = kb_word("chunk_prev");
    let next = kb_word("chunk_next");
    row()
        .key("knowledge-chunk-pager")
        .w_full()
        .center()
        .center_y()
        .gap(10.)
        .child(mini_marked(
            "chunk-prev",
            &prev,
            "\u{2039}",
            false,
            page > 1,
            move |s: &mut State| s.set_chunk_page(page.saturating_sub(1)),
        ))
        .child(
            label(
                kb_fill(
                    "chunk_range",
                    &[
                        ("a", &from.to_string()),
                        ("b", &total.min(from + PAGE_SIZE - 1).to_string()),
                        ("n", &total.to_string()),
                    ],
                ),
                11.5,
                400.,
                MUTED,
            )
            .font(TextStyle::new(11.5, 400.).lh(17.25)),
        )
        .child(mini_marked(
            "chunk-next",
            &next,
            "\u{203a}",
            false,
            page < state.chunk_pages(),
            move |s: &mut State| s.set_chunk_page(page + 1),
        ))
}

fn chunks(state: &State, id: &str, width: f32) -> El {
    let mut panel = col()
        .key("knowledge-chunks")
        .role("region")
        .label(kb_word("chunks"))
        .min_w(0.)
        .grow(1.)
        .min_h(0.)
        .gap(8.)
        .child(
            row()
                .gap(8.)
                .items_baseline()
                .child(
                    label(kb_word("chunks"), 14., 700., TEXT)
                        .font(TextStyle::new(14., 700.).lh(21.)),
                )
                .child(
                    label(
                        count("chunks_total", state.knowledge_chunk_total),
                        14.,
                        400.,
                        TEXT,
                    )
                    .font(TextStyle::new(14., 400.).lh(21.))
                    .help(count("chunks_n", state.knowledge_chunk_total)),
                ),
        )
        .child(toolbar(state, width));
    if state.knowledge_chunk_drafting {
        panel = panel.child(editor(state, "knowledge-chunk-draft", false));
    }
    if let Some(error) = &state.chunk_panel.error {
        panel = panel.child(label(error, 12., 500., CLAY).wrap_anywhere().role("alert"));
    }
    let mut body = col().w_full().gap(8.);
    if let Some(rows) = &state.knowledge_chunks {
        if rows.is_empty() {
            body = body.child(empty(&kb_word(
                if !state.chunk_panel.query.is_empty() || state.chunk_panel.available.is_some() {
                    "chunk_nomatch"
                } else {
                    "no_chunks"
                },
            )));
        }
        for c in rows {
            body = body.child(chunk_row(state, c, id, width));
        }
    } else if state.chunk_panel.error.is_none() {
        body = body.child(empty(&kb_word("loading")));
    }
    panel = panel.child(scroll("knowledge-chunk-list").pr(2.).child(body));
    if state.chunk_pages() > 1 {
        panel = panel.child(pager(state));
    }
    panel
}

pub(super) fn document(
    state: &State,
    id: &str,
    mut page: El,
    width: f32,
    layout: Layout,
    layer: &mut Vec<El>,
    cx: &Cx<State>,
) -> El {
    let doc = state.knowledge_docs.iter().flatten().find(|d| d.id == id);
    let source = doc.map_or(id, |d| &d.source);
    let mut bar = row().w_full().center_y().gap(6.).child(
        path()
            .child(
                breadcrumb("knowledge-chunks-close", &kb_word("documents"))
                    .on_press(State::close_knowledge_chunks),
            )
            .child(slash())
            .child(
                content(source, 15., 600., TEXT)
                    .px(2.)
                    .py(3.)
                    .min_w(0.)
                    .truncate(),
            ),
    );
    if let Some(doc) = doc {
        bar = bar.child(document_menu(state, doc));
    }
    page = page.child(bar.key("knowledge-reader-bar").child(close_button()));
    let stacked = width < 560.;
    let left = if stacked { width } else { width * 0.4 };
    let mut preview = col().key("knowledge-original").min_h(0.);
    if stacked {
        preview = preview.w_full().h((layout.height * 0.3).min(210.));
    } else {
        preview = preview
            .w(left)
            .h_full()
            .pr(14.)
            .border_layout()
            .border_sides([0., 1., 0., 0.], color(LINE_SOFT));
    }
    preview = preview.child(original(
        state,
        doc,
        if stacked { left } else { left - 15. },
    ));
    let right = if stacked { width } else { width - left - 14. };
    let split = if stacked { col() } else { row() };
    if let Some(id) = &state.kb.preview.hover
        && let Some(Some(image)) = state.kb.preview.crops.get(id)
    {
        let (iw, ih) = image.size();
        let ratio = (layout.width * 0.38 / iw.max(1) as f32)
            .min(layout.height * 0.76 / ih.max(1) as f32)
            .min(1.);
        let top = state
            .knowledge_chunks
            .iter()
            .flatten()
            .find(|c| &c.chunk_id == id)
            .and_then(|c| cx.window_layout(&format!("knowledge-crop-{}", c.chunk_index)))
            .map_or(12., |r| r[1])
            .clamp(
                12.,
                (layout.height - 320.)
                    .min(layout.height - ih as f32 * ratio - 20.)
                    .max(12.),
            );
        layer.push(
            el().key("knowledge-crop-large")
                .absolute(12., top)
                .size(iw as f32 * ratio + 8., ih as f32 * ratio + 8.)
                .radius(9.)
                .padding(4.)
                .fill(color(INK))
                .box_shadows_slice(&modal_shadow(light_mode()))
                .child(el().w_full().h_full().pixels_fit(image, SurfaceFit::Fit)),
        );
    }
    page.child(
        split
            .w_full()
            .grow(1.)
            .min_h(0.)
            .gap(14.)
            .child(preview)
            .child(chunks(state, id, right)),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn marks_use_points_and_stay_inside_their_own_sheet() {
        let page = KnowledgePageRow {
            number: 2,
            width: 600.,
            height: 800.,
        };
        let mut r = KnowledgeRegion {
            page_number: 2,
            x0: 120.,
            top: 200.,
            x1: 480.,
            bottom: 1000.,
        };
        assert_eq!(region_rect(&page, &r, 300.), Some([60., 100., 180., 300.]));
        r.page_number = 1;
        assert!(region_rect(&page, &r, 300.).is_none());
        r.page_number = 2;
        r.x1 = 30.;
        assert!(region_rect(&page, &r, 300.).is_none());
    }
}
