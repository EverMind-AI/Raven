//! The turn's delivered files: one section per turn, capped like the web
//! client's delivery shelf and unfolded on demand.

use super::*;

/// How many deliveries a turn shows before folding the rest behind a button.
const DELIVERY_CAP: usize = 3;

fn file_title(file: &Deliverable) -> &str {
    file.title
        .as_deref()
        .filter(|title| !title.trim().is_empty())
        .unwrap_or(file.name.as_str())
}

/// One delivered file's tile: its mark, its name and what it is, and the way
/// to open it or download it.
fn deliverable_tile(id: u64, index: usize, file: &Deliverable) -> El {
    let title = file_title(file);
    let extension = super::file_extension(&file.name);
    let mut mark = col()
        .size(32.0, 38.0)
        .radius(6.0)
        .fill(color(super::file_mark_tone(&extension)))
        .center();
    let letters: String = extension.chars().take(4).collect::<String>().to_uppercase();
    if !letters.is_empty() {
        mark = mark.child(label(letters.as_str(), 9.0, 700.0, Tone::fixed(0xf5efe4)));
    }
    let mut caption = col()
        .grow(1.0)
        .min_w(0.0)
        .gap(3.0)
        .child(label(title, 12.5, 600.0, CHAT_FILE_INK).wrap_anywhere());
    if let Some(description) = file
        .description
        .as_deref()
        .filter(|description| !description.trim().is_empty())
    {
        caption = caption.child(label(description, 11.5, 450.0, MUTED).wrap_anywhere());
    }
    let meta = if file.missing {
        shared_word("gui.arts.missing", "[missing]")
    } else {
        crate::app::file_size_label(file.size)
    };
    caption = caption.child(label(meta.as_str(), 11.0, 450.0, MUTED));
    let open_label = shared_fill("gui.arts.open", "Open {f}", &[("f", &file.name)]);
    let tile_key = if index == 0 {
        format!("artifact-{id}")
    } else {
        format!("artifact-{id}-{index}")
    };
    let download_key = if index == 0 {
        format!("artifact-download-{id}")
    } else {
        format!("artifact-download-{id}-{index}")
    };
    let opened = file.clone();
    let tile = row()
        .key(tile_key)
        .role("button")
        .label(open_label)
        .help(title)
        .focusable(true)
        .press_on_return()
        .grow(1.0)
        .min_w(0.0)
        .gap(11.0)
        .center_y()
        .hover_fill(color(WASH))
        .child(mark)
        .child(caption)
        .on_press(move |s: &mut State, _tx: &mut rune::Tx| {
            s.open_deliverable_file(&opened);
        });
    let mut acts = row().gap(6.0);
    if !file.download_path.is_empty() {
        let path = file.download_path.clone();
        let name = file.name.clone();
        let download = shared_word("gui.arts.download", "Download");
        acts = acts.child(icon_button(
            &download_key,
            &icons::DOWNLOAD,
            download.as_str(),
            false,
            true,
            move |s: &mut State| {
                s.request_download(&path, &name);
            },
        ));
    }
    col()
        .w_full()
        .max_w(COLUMN)
        .padding(10.0)
        .radius(8.0)
        .fill(color(PANEL))
        .border_sides([1.0; 4], color(AMBER_DP))
        .gap(8.0)
        .child(row().w_full().gap(8.0).center_y().child(tile).child(acts))
}

/// The deliveries of one turn: the first three as tiles, and the rest behind
/// a button that shows and hides them.
pub(super) fn deliverable_group(id: u64, files: &[&Deliverable], open: bool) -> El {
    if files.is_empty() {
        return col();
    }
    let shown = if open {
        files.len()
    } else {
        files.len().min(DELIVERY_CAP)
    };
    let rest = files.len() - shown;
    let delivered = shared_word("gui.arts.delivered", "Delivered this turn");
    let mut section = col()
        .key(format!("arts-{id}"))
        .role("region")
        .label(delivered)
        .w_full()
        .gap(6.0);
    for (index, file) in files.iter().take(shown).enumerate() {
        section = section.child(deliverable_tile(id, index, file));
    }
    if rest > 0 || open {
        let word = if open {
            shared_word("gui.arts.less", "Show less")
        } else {
            shared_fill(
                "gui.arts.more",
                "Show {n} remaining",
                &[("n", &rest.to_string())],
            )
        };
        section = section.child(
            row()
                .key(format!("arts-more-{id}"))
                .role("button")
                .label(word.clone())
                .focusable(true)
                .press_on_return()
                .h(24.0)
                .px(7.0)
                .center_y()
                .radius(6.0)
                .hover_fill(color(WASH))
                .child(label(word, 12.0, 550.0, MUTED))
                .on_press(move |s: &mut State| s.toggle_artifacts(id)),
        );
    }
    col().w_full().gap(6.0).child(section)
}
