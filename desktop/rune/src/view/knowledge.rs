//! Knowledge library, document browser and their shared controls.

mod files;
mod reader;
mod sheets;

use super::*;
use crate::app::knowledge::Menu;

static BOOK: Icon = Icon {
    name: "kb-book",
    view: 24.,
    body: r#"<path d="M4 5.5A1.5 1.5 0 0 1 5.5 4H11v16H5.5A1.5 1.5 0 0 1 4 18.5z M20 5.5A1.5 1.5 0 0 0 18.5 4H13v16h5.5a1.5 1.5 0 0 0 1.5-1.5z" stroke="currentColor" stroke-width="1.7"/>"#,
};
static STAR: Icon = Icon {
    name: "kb-star",
    view: 24.,
    body: r#"<path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8L3.5 9.7l5.9-.9z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.7"/>"#,
};
static STARRED: Icon = Icon {
    name: "kb-starred",
    view: 24.,
    body: r#"<path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8-5.2-2.7-5.2 2.7 1-5.8L3.5 9.7l5.9-.9z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.7" fill="currentColor"/>"#,
};
static GRID: Icon = Icon {
    name: "kb-grid",
    view: 24.,
    body: r#"<g stroke="currentColor" stroke-width="1.7"><rect x="4" y="4" width="7" height="7" rx="1.4"/><rect x="13" y="4" width="7" height="7" rx="1.4"/><rect x="4" y="13" width="7" height="7" rx="1.4"/><rect x="13" y="13" width="7" height="7" rx="1.4"/></g>"#,
};
static LIST: Icon = Icon {
    name: "kb-list",
    view: 24.,
    body: r#"<path d="M4 7h16M4 12h16M4 17h16" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>"#,
};
static GEAR: Icon = Icon {
    name: "kb-gear",
    view: 24.,
    body: r#"<g stroke="currentColor" stroke-width="1.7"><path d="M12 2.9l7.9 4.55v9.1L12 21.1 4.1 16.55v-9.1z"/><circle cx="12" cy="12" r="2.6"/></g>"#,
};

fn kb_word(key: &str) -> String {
    kb_fill(key, &[])
}
fn kb_fill(key: &str, args: &[(&str, &str)]) -> String {
    crate::i18n::shared_fill(&format!("gui.knowledge.{key}"), args)
}
fn count(key: &str, n: impl ToString) -> String {
    kb_fill(key, &[("n", &n.to_string())])
}

fn content(value: &str, size: f32, weight: f32, tone: Tone) -> El {
    text(value.to_owned())
        .font(TextStyle::new(size, weight).lh(size + 6.))
        .color(color(tone))
        .help_when_truncated(value.to_owned())
}

fn flex() -> El {
    el().grow(1.).min_w(0.)
}
fn scroll(key: &str) -> El {
    col()
        .key(key)
        .w_full()
        .grow(1.)
        .min_h(0.)
        .scroll(ScrollSpec::default())
}

fn empty(title: &str) -> El {
    col()
        .w_full()
        .grow(1.)
        .center()
        .child(content(title, 14., 550., MUTED).wrap_anywhere())
}

fn control(key: &str, title: &str, enabled: bool) -> El {
    row()
        .key(key)
        .role("button")
        .label(title)
        .disabled(!enabled)
        .focusable(enabled)
        .center()
        .radius(7.)
        .hover_fill(color(RAISED))
}

fn mini(
    key: &str,
    title: &str,
    plain: bool,
    enabled: bool,
    action: impl Fn(&mut State) + 'static,
) -> El {
    let base = control(key, title, enabled)
        .h(28.)
        .px(12.)
        .min_w(if title.is_ascii() { 96. } else { 68. })
        .fill(if plain {
            color(INK)
        } else {
            Color::TRANSPARENT
        })
        .hover_fill(color(SURFACE))
        .border_sides([1.; 4], color(LINE))
        .child(content(title, 12.5, 400., if plain { TEXT } else { MUTED }));
    if enabled {
        base.on_press(action)
    } else {
        base.opacity(0.5)
    }
}

fn tool(key: &str, title: &str, icon: &'static Icon, tone: Tone) -> El {
    control(key, title, true)
        .size(26., 26.)
        .help(title.to_string())
        .child(glyph(icon, 16., tone))
}

fn toggle_tab(key: &str, title: &str, active: bool) -> El {
    control(key, title, true)
        .h(28.)
        .px(11.)
        .fill(if active {
            color(RAISED)
        } else {
            Color::TRANSPARENT
        })
        .child(label(
            title,
            13.,
            if active { 600. } else { 400. },
            if active { TEXT } else { MUTED },
        ))
}

fn menu_trigger(state: &State, trigger: El, menu: Menu) -> El {
    trigger
        .has_popup(HasPopup::Menu)
        .expanded(state.kb.menu.as_ref() == Some(&menu))
        .on_press(move |s: &mut State| {
            s.close_kb_menu();
            s.kb.menu = Some(menu.clone());
        })
}

fn dots(state: &State, key: &str, menu: Menu) -> El {
    menu_trigger(
        state,
        tool(key, &kb_word("more"), &icons::MORE, FAINT),
        menu,
    )
}

fn input(key: &str, title: &str, edit: &TextEdit) -> El {
    field_input(key, title, edit).single_line()
}

fn textarea(key: &str, title: &str, edit: &TextEdit) -> El {
    field_input(key, title, edit).return_inserts_newline(true)
}

fn field_input(key: &str, title: &str, edit: &TextEdit) -> El {
    text_input(edit, TextStyle::new(13., 400.).lh(19.))
        .key(key)
        .label(title)
        .h(32.)
        .py(5.)
        .px(9.)
        .color(color(TEXT))
        .fill(color(SURFACE))
        .radius(8.)
        .border_sides([1.; 4], color(LINE))
        .reveal_caret_on_focus(true)
}

fn library_search(state: &State, width: f32) -> El {
    let title = kb_word("chunk_search");
    input("knowledge-library-search", &title, &state.kb.search)
        .w(width)
        .placeholder(title, color(FAINT))
        .on_edit(|s: &mut State| &mut s.kb.search)
}

fn columns(width: f32) -> usize {
    (((width + 12.) / 272.).floor() as usize).max(1)
}
fn grid<T>(key: &str, width: f32, items: &[&T], card: impl Fn(&T) -> El) -> El {
    let n = columns(width);
    let mut body = col().w_full().gap(12.).pb(8.);
    for group in items.chunks(n) {
        let mut line = row().w_full().gap(12.);
        for item in group {
            line = line.child(card(item).grow(1.).w(0.).min_w(0.));
        }
        for _ in group.len()..n {
            line = line.child(flex().w(0.));
        }
        body = body.child(line);
    }
    scroll(key).child(body)
}

fn footer() -> El {
    row()
        .w_full()
        .gap(8.)
        .center_y()
        .pt(8.)
        .border_sides([1., 0., 0., 0.], color(LINE_SOFT))
}

fn card(key: &str, title: &str) -> El {
    col()
        .key(key)
        .label(title)
        .role("button")
        .focusable(true)
        .gap(8.)
        .radius(12.)
        .fill(color(INK))
        .border_sides([1.; 4], color(LINE))
        .hover_fill(color(SURFACE))
}

fn base_card(state: &State, base: &KnowledgeBase) -> El {
    let id = base.id.clone();
    let mark = id.clone();
    let active = base.starred;
    let mut title = row()
        .w_full()
        .center_y()
        .gap(8.)
        .child(glyph(&BOOK, 17., MUTED))
        .child(
            content(&base.name, 14.5, 600., TEXT)
                .grow(1.)
                .min_w(0.)
                .truncate(),
        );
    title = title
        .child(
            tool(
                &format!("knowledge-star-{id}"),
                &kb_word(if active { "unstar" } else { "star" }),
                if active { &STARRED } else { &STAR },
                if active { AMBER } else { FAINT },
            )
            .checked(active)
            .on_press(move |s: &mut State| s.mark_base(&mark, BaseMark::Star(!active))),
        )
        .child(dots(
            state,
            &format!("knowledge-base-more-{id}"),
            Menu::Base(id.clone()),
        ));
    let mut foot = footer().child(
        label(count("documents_n", base.documents), 11.5, 400., MUTED)
            .grow(1.)
            .min_w(0.)
            .truncate(),
    );
    if base.embedding_model.is_empty() {
        foot = foot.child(label(kb_word("no_model"), 11.5, 400., CLAY));
    }
    let no_desc = base.description.is_empty();
    let desc = if no_desc {
        kb_word("no_description")
    } else {
        base.description.clone()
    };
    let mut tile = card(&format!("knowledge-card-{id}"), &base.name)
        .px(14.)
        .pt(14.)
        .pb(11.)
        .child(title)
        .child(
            content(&desc, 12.5, 400., if no_desc { FAINT } else { MUTED })
                .w_full()
                .wrap_anywhere()
                .max_lines(2),
        )
        .child(foot)
        .on_press(move |s: &mut State| s.select_knowledge_base(&id));
    if base.pinned {
        tile = tile.child(
            el().absolute(0., 0.)
                .w(3.)
                .h_full()
                .radius(1.5)
                .fill(color(AMBER)),
        );
    }
    tile
}

fn base_tabs(state: &State) -> El {
    let mut tabs = row()
        .key("knowledge-tabs")
        .role("tablist")
        .gap(2.)
        .center_y();
    for (tab, word) in [
        (BaseTab::All, "tab_all"),
        (BaseTab::Starred, "tab_starred"),
        (BaseTab::Recent, "tab_recent"),
    ] {
        let active = state.knowledge_tab == tab;
        tabs = tabs.child(
            toggle_tab(&format!("kb-{word}"), &kb_word(word), active)
                .role("tab")
                .a11y_selected(active)
                .on_press(move |s: &mut State| s.knowledge_tab = tab),
        );
    }
    tabs
}

fn library(state: &State, mut page: El, width: f32) -> El {
    let mut bar = row()
        .key("page-bar")
        .min_h(33.)
        .flex_wrap()
        .w_full()
        .gap(12.)
        .center_y()
        .child(label(kb_word("title"), 18., 600., TEXT).role("heading"));
    if width >= 730. {
        bar = bar
            .child(base_tabs(state))
            .child(flex())
            .child(library_search(state, 155.));
    } else {
        bar = bar.child(flex());
    }
    page = page.child(
        bar.child(mini(
            "knowledge-new-base",
            &kb_word("create"),
            true,
            !state.knowledge_busy,
            State::open_knowledge_create,
        ))
        .child(close_button()),
    );
    if width < 730. {
        page = page.child(
            row()
                .w_full()
                .center_y()
                .flex_wrap()
                .gap(6.)
                .child(base_tabs(state))
                .child(library_search(state, 110.)),
        );
    }
    let rows = state.visible_bases();
    if rows.is_empty() {
        let msg = if state.knowledge_bases.is_none() {
            "loading"
        } else if !state.kb.search.text.trim().is_empty() {
            "chunk_nomatch"
        } else if state.knowledge_tab == BaseTab::Starred {
            "none_starred"
        } else {
            "none"
        };
        return page.child(empty(&kb_word(msg)));
    }
    page.child(grid("knowledge-grid", width, &rows, |base| {
        base_card(state, base)
    }))
}

fn close_button() -> El {
    tool(
        "knowledge-close",
        &shared_word("gui.close", "Close"),
        &icons::CLOSE,
        MUTED,
    )
    .on_press(State::close_knowledge)
}

fn document_menu(state: &State, doc: &KnowledgeDocument) -> El {
    dots(
        state,
        &format!("knowledge-doc-more-{}", doc.id),
        Menu::Document(doc.id.clone()),
    )
}

fn file_icon(doc: &KnowledgeDocument) -> El {
    let ext = file_extension(&doc.source);
    let mark = match ext.as_str() {
        "htm" => "html",
        "markdown" | "mdx" => "md",
        "tif" => "tiff",
        "yml" | "yaml" | "rst" => "txt",
        "" => "file",
        other => other,
    };
    if let Some(icon) = files::for_extension(mark) {
        return glyph(icon, 30., MUTED).a11y_hidden();
    }
    let title = mark
        .chars()
        .take(4)
        .collect::<String>()
        .to_ascii_uppercase();
    row()
        .size(30., 30.)
        .center()
        .a11y_hidden()
        .child(glyph(&icons::FILE, 27., FAINT))
        .child(
            row()
                .absolute(0., 15.)
                .size(29., 12.)
                .center()
                .radius(2.)
                .fill(color(file_mark_tone(mark)))
                .child(
                    text(title)
                        .font(TextStyle::new(7.5, 700.))
                        .color(Color::WHITE),
                ),
        )
}

fn status(doc: &KnowledgeDocument) -> El {
    let (word, tone) = match doc.status.as_str() {
        "pending" => ("status_pending", MUTED),
        "indexing" => ("status_indexing", SKY),
        "ready" | "indexed" => ("status_ready", MUTED),
        "failed" => ("status_failed", CLAY),
        _ => return content(&doc.status, 11.5, 400., MUTED),
    };
    let why = if doc.error.is_empty() {
        &doc.warning
    } else {
        &doc.error
    };
    let value = label(kb_word(word), 11.5, 400., tone);
    if why.is_empty() {
        value
    } else {
        value
            .help(why.clone())
            .border_sides([0., 0., 1., 0.], color(tone))
    }
}

fn updated(doc: &KnowledgeDocument) -> String {
    let stamp = doc.updated_at.as_str();
    let at = if stamp.ends_with('Z') || stamp.get(10..).is_some_and(|t| t.contains(['+', '-'])) {
        clock::parse_ms(stamp).and_then(|ms| clock::from_epoch(ms as f64 / 1000.))
    } else {
        clock::parse(stamp)
    };
    at.map(|v| {
        format!(
            "{:04}-{:02}-{:02} {:02}:{:02}",
            v.year, v.month, v.day, v.hour, v.minute
        )
    })
    .unwrap_or_default()
}

fn size_of(bytes: u64) -> String {
    if bytes >= 1048576 {
        format!("{:.1} MB", bytes as f64 / 1048576.)
    } else if bytes >= 1024 {
        format!("{} KB", (bytes as f64 / 1024.).round())
    } else {
        format!("{bytes} B")
    }
}

fn doc_card(state: &State, doc: &KnowledgeDocument) -> El {
    let id = doc.id.clone();
    card(&format!("knowledge-doc-{id}"), &doc.source)
        .pt(12.)
        .px(12.)
        .pb(10.)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(8.)
                .child(file_icon(doc))
                .child(
                    content(&doc.source, 13.5, 600., TEXT)
                        .min_w(0.)
                        .grow(1.)
                        .truncate(),
                )
                .child(document_menu(state, doc)),
        )
        .child(
            footer()
                .child(
                    label(updated(doc), 11.5, 400., MUTED)
                        .min_w(0.)
                        .grow(1.)
                        .truncate(),
                )
                .child(status(doc)),
        )
        .on_press(move |s: &mut State| s.open_knowledge_chunks(&id))
}

fn doc_row(state: &State, doc: Option<&KnowledgeDocument>, width: f32) -> El {
    let mut line = row()
        .w_full()
        .gap(12.)
        .px(14.)
        .center_y()
        .border_sides([0., 0., 1., 0.], color(LINE_SOFT));
    if let Some(doc) = doc {
        let id = doc.id.clone();
        line = line
            .key(format!("knowledge-doc-{id}"))
            .h(49.)
            .hover_fill(color(RAISED))
            .label(&doc.source)
            .role("button")
            .focusable(true)
            .on_press(move |s: &mut State| s.open_knowledge_chunks(&id))
            .child(file_icon(doc))
            .child(
                content(&doc.source, 13., 400., TEXT)
                    .min_w(0.)
                    .grow(1.)
                    .truncate(),
            );
    } else {
        line = line.h(34.).fill(color(SURFACE)).child(el().w(30.)).child(
            label(kb_word("col_name"), 11.5, 400., MUTED)
                .min_w(0.)
                .grow(1.),
        );
    }
    if width >= 460. {
        line = line.child(
            label(
                doc.map_or_else(|| kb_word("col_size"), |d| size_of(d.size)),
                11.5,
                400.,
                MUTED,
            )
            .w(72.),
        );
    }
    if width >= 300. {
        line = line.child(
            doc.map_or_else(|| label(kb_word("col_status"), 11.5, 400., MUTED), status)
                .w(88.),
        );
    }
    if width >= 570. {
        line = line.child(row().w(130.).justify_end().child(label(
            doc.map_or_else(|| kb_word("col_updated"), updated),
            11.5,
            400.,
            MUTED,
        )));
    }
    line.child(doc.map_or_else(|| el().w(28.), |d| document_menu(state, d).w(28.)))
}

fn folder_row(state: &State, id: &str, name: &str, n: u64) -> El {
    let current = state.knowledge_folder == id;
    let target = id.to_owned();
    let key = if id.is_empty() { "root" } else { id };
    let mut item = row()
        .w_full()
        .center_y()
        .gap(2.)
        .pr(4.)
        .radius(7.)
        .hover_fill(color(RAISED))
        .child(
            row()
                .key(format!("knowledge-folder-{key}"))
                .role("button")
                .label(name)
                .checked(current)
                .focusable(true)
                .grow(1.)
                .min_w(0.)
                .gap(7.)
                .pl(7.)
                .py(6.)
                .center_y()
                .child(glyph(&icons::FOLDER, 15., MUTED))
                .child(
                    content(
                        name,
                        13.,
                        if current { 600. } else { 400. },
                        if current { TEXT } else { MUTED },
                    )
                    .grow(1.)
                    .min_w(0.)
                    .truncate(),
                )
                .on_press(move |s: &mut State| s.select_knowledge_folder(&target)),
        )
        .child(label(n.to_string(), 11., 400., FAINT));
    if current {
        item = item.fill(color(RAISED));
    }
    if !id.is_empty() {
        item = item.child(
            dots(
                state,
                &format!("knowledge-folder-more-{id}"),
                Menu::Folder(id.to_owned()),
            )
            .w(20.),
        );
    }
    item
}

fn folder_tree(state: &State, width: f32) -> El {
    if !state.knowledge_tree_open {
        return control("knowledge-folders-toggle", &kb_word("folders_show"), true)
            .size(24., 24.)
            .child(label("\u{bb}", 15., 400., MUTED))
            .on_press(State::toggle_knowledge_tree);
    }
    let root = state
        .knowledge_docs
        .iter()
        .flatten()
        .filter(|d| d.folder_id.is_empty())
        .count();
    let mut body = col()
        .w_full()
        .gap(2.)
        .child(
            row()
                .w_full()
                .center_y()
                .gap(4.)
                .pb(6.)
                .child(
                    label(kb_word("folders"), 12.5, 600., TEXT)
                        .grow(1.)
                        .min_w(0.)
                        .truncate(),
                )
                .child(
                    tool(
                        "knowledge-folder-new",
                        &kb_word("folder_new"),
                        &icons::PLUS,
                        MUTED,
                    )
                    .on_press(State::start_knowledge_folder_naming),
                )
                .child(
                    control("knowledge-folders-toggle", &kb_word("folders_hide"), true)
                        .size(24., 24.)
                        .child(label("\u{ab}", 15., 400., MUTED))
                        .on_press(State::toggle_knowledge_tree),
                ),
        )
        .child(folder_row(state, "", &kb_word("root"), root as u64));
    let mut children = col().w_full().pl(14.).gap(1.);
    for f in state.knowledge_folders.iter().flatten() {
        children = children.child(folder_row(state, &f.id, &f.name, f.documents));
    }
    if state.knowledge_folder_naming {
        children = children.child(sheets::folder_input(state, false));
    }
    body = body.child(children);
    col()
        .key("knowledge-folders")
        .w(width)
        .h_full()
        .pr(12.)
        .border_sides([0., 1., 0., 0.], color(LINE_SOFT))
        .scroll(ScrollSpec::default())
        .child(body)
}

fn breadcrumb(key: &str, title: &str) -> El {
    control(key, title, true)
        .px(7.)
        .py(3.)
        .child(content(title, 15., 400., MUTED).min_w(0.).truncate())
}

fn path() -> El {
    row()
        .role("navigation")
        .label(kb_word("title"))
        .min_w(0.)
        .grow(1.)
        .center_y()
        .gap(6.)
}
fn slash() -> El {
    label("/", 15., 400., FAINT).a11y_hidden()
}

fn documents(state: &State, base: &KnowledgeBase, mut page: El, width: f32) -> El {
    let home = breadcrumb("knowledge-back", &kb_word("title")).on_press(|s: &mut State| {
        s.knowledge_base = None;
        s.knowledge_hits = None;
    });
    let switch = menu_trigger(
        state,
        control("knowledge-switch", &base.name, true)
            .px(7.)
            .py(3.)
            .gap(4.)
            .min_w(0.)
            .shrink()
            .child(content(&base.name, 15., 600., TEXT).min_w(0.).truncate())
            .child(label("\u{25be}", 10., 400., FAINT)),
        Menu::Switch,
    );
    let mut crumbs = path().child(home).child(slash()).child(switch);
    if width > 520. {
        crumbs = crumbs
            .child(slash())
            .child(label(kb_word("documents"), 15., 600., TEXT));
    }
    let mut views = row()
        .key("knowledge-views")
        .role("group")
        .label(kb_word("view"))
        .gap(2.);
    for (grid, icon, key) in [(true, &GRID, "view_grid"), (false, &LIST, "view_list")] {
        let active = state.kb.grid == grid;
        views = views.child(
            tool(
                &format!("knowledge-{key}"),
                &kb_word(key),
                icon,
                if active { TEXT } else { MUTED },
            )
            .size(30., 28.)
            .checked(active)
            .fill(if active {
                color(RAISED)
            } else {
                Color::TRANSPARENT
            })
            .on_press(move |s: &mut State| s.kb.grid = grid),
        );
    }
    let tools = row()
        .gap(6.)
        .center_y()
        .child(views)
        .child(
            tool(
                "knowledge-base-settings",
                &kb_word("settings_open"),
                &GEAR,
                MUTED,
            )
            .on_press(State::open_knowledge_settings),
        )
        .child(menu_trigger(
            state,
            tool("knowledge-add", &kb_word("add"), &icons::PLUS, MUTED),
            Menu::Add,
        ))
        .child(close_button());
    page = page.child(
        row()
            .w_full()
            .center_y()
            .gap(12.)
            .child(crumbs)
            .child(tools),
    );
    if let Some(message) = &state.knowledge_add_file_status {
        page = page.child(label(message, 12., 400., MUTED).wrap_anywhere());
    }
    let tree_width = if state.knowledge_tree_open {
        if width < 640. { 140. } else { 190. }
    } else {
        24.
    };
    let available = (width - tree_width - 14.).max(0.);
    let mut here = row()
        .role("navigation")
        .label(kb_word("folders"))
        .gap(5.)
        .w_full()
        .center_y()
        .child(
            control("knowledge-root", &kb_word("root"), true)
                .px(7.)
                .py(3.)
                .child(label(kb_word("root"), 12.5, 400., MUTED))
                .on_press(|s: &mut State| s.select_knowledge_folder("")),
        );
    if let Some(folder) = state
        .knowledge_folders
        .iter()
        .flatten()
        .find(|f| f.id == state.knowledge_folder)
    {
        here = here
            .child(slash())
            .child(content(&folder.name, 12.5, 600., TEXT).min_w(0.).truncate());
    }
    let mut files = col().grow(1.).min_w(0.).h_full().gap(10.);
    if !base.embedding_model.is_empty() {
        let title = crate::i18n::tr("Search this base");
        let search = row()
            .gap(4.)
            .center_y()
            .child(
                input("knowledge-search", &title, &state.knowledge_query)
                    .w((available - 35.).clamp(80., 200.))
                    .placeholder(title.clone(), color(FAINT))
                    .on_edit(|s: &mut State| &mut s.knowledge_query)
                    .on_submit(|s: &mut State, _| s.search_knowledge()),
            )
            .child(
                tool("knowledge-search-submit", &title, &icons::SEARCH, MUTED)
                    .on_press(State::search_knowledge),
            );
        if available < 400. {
            files = files.child(search);
        } else {
            here = here.child(flex()).child(search);
        }
    }
    files = files.child(here);
    if let Some(hits) = &state.knowledge_hits
        && !state.knowledge_query.text.trim().is_empty()
    {
        let mut results = col().w_full().gap(8.);
        for (index, hit) in hits.iter().enumerate() {
            let id = hit.document_id.clone();
            let target = hit.chunk_index;
            let mut entry = knowledge_hit_row(hit).key(format!("knowledge-hit-{index}"));
            if !id.is_empty() {
                entry = entry
                    .role("button")
                    .focusable(true)
                    .label(&hit.source)
                    .on_press(move |s: &mut State| s.open_chunks_at(&id, Some(target)));
            }
            results = results.child(entry);
        }
        if hits.is_empty() {
            results = results.child(empty(&kb_word("chunk_nomatch")));
        }
        files = files.child(scroll("knowledge-results").child(results));
    } else if let Some(docs) = &state.knowledge_docs {
        let rows: Vec<_> = docs
            .iter()
            .filter(|d| d.folder_id == state.knowledge_folder)
            .collect();
        if rows.is_empty() {
            files = files.child(empty(&kb_word("no_documents")));
        } else if state.kb.grid {
            files = files.child(grid("knowledge-document-grid", available, &rows, |d| {
                doc_card(state, d)
            }));
        } else {
            let mut list = col().w_full().child(doc_row(state, None, available));
            for doc in rows {
                list = list.child(doc_row(state, Some(doc), available));
            }
            files = files.child(
                col()
                    .key("knowledge-documents")
                    .w_full()
                    .min_h(0.)
                    .shrink()
                    .scroll(ScrollSpec::default())
                    .radius(12.)
                    .clip_rounded(12.)
                    .fill(color(INK))
                    .border_sides([1.; 4], color(LINE))
                    .child(list),
            );
        }
    } else {
        files = files.child(empty(&kb_word("loading")));
    }
    page.child(
        row()
            .w_full()
            .grow(1.)
            .min_h(0.)
            .gap(14.)
            .key("knowledge-browser")
            .child(folder_tree(state, tree_width))
            .child(files),
    )
}

pub(super) fn knowledge_page(
    state: &State,
    layout: Layout,
    layer: &mut Vec<El>,
    cx: &Cx<State>,
) -> El {
    let padding = if layout.narrow() { 12. } else { 26. };
    let width = layout.width - layout.safe_left - layout.safe_right - padding * 2.;
    let mut page = col()
        .key("knowledge-page")
        .w_full()
        .h_full()
        .px(padding)
        .pt(24.)
        .pb(22.)
        .gap(18.)
        .fill(color(PAGE));
    let modal = sheets::sheet(state, layout, cx);
    if modal.is_none()
        && let Some(error) = &state.error
    {
        page = page.child(label(error, 13., 500., CLAY).role("alert").wrap_anywhere());
    }
    if let Some(id) = &state.knowledge_chunk_document {
        page = reader::document(state, id, page, width, layout, layer, cx);
    } else if let Some(base) = state
        .knowledge_bases
        .iter()
        .flatten()
        .find(|b| Some(&b.id) == state.knowledge_base.as_ref())
    {
        page = documents(state, base, page, width);
    } else {
        page = library(state, page, width);
    }
    layer.extend(modal);
    layer.extend(sheets::menu(state, layout));
    page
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

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn grid_breakpoints_include_the_column_gap() {
        assert_eq!([270., 531., 532., 803., 804.].map(columns), [1, 1, 2, 2, 3]);
        assert_eq!(size_of(1048576), "1.0 MB");
        assert_eq!(size_of(1536), "2 KB");
    }

    #[test]
    fn knowledge_uses_shared_bilingual_messages() {
        let catalog: Value =
            serde_json::from_str(include_str!("../../../../i18n/messages.json")).unwrap();
        let sources = [
            include_str!("knowledge.rs"),
            include_str!("knowledge/reader.rs"),
            include_str!("knowledge/sheets.rs"),
            include_str!("../app.rs"),
        ]
        .join("\n");
        let mut found = 0;
        for (key, message) in catalog["ui"].as_object().unwrap() {
            let Some(word) = key.strip_prefix("gui.knowledge.") else {
                continue;
            };
            for lang in ["en", "zh"] {
                assert!(
                    message[lang].as_str().is_some_and(|s| !s.is_empty()),
                    "{key} missing {lang}"
                );
            }
            assert!(
                sources.contains(&format!("\"{word}\"")) || sources.contains(key),
                "unused key {key}"
            );
            assert_ne!(kb_word(word), key.as_str());
            found += 1;
        }
        assert!(found >= 115);
    }
}
