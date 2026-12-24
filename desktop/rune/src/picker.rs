//! Host file picker for composer attachments.

use base64::Engine as _;
use tokio::sync::mpsc::UnboundedSender;

use crate::app::Action;

const MAX_UPLOAD_BYTES: usize = 100 * 1024 * 1024;

/// What a picked file is for. The bytes are the same either way; what they
/// are put to is not.
#[derive(Clone)]
pub enum PickPurpose {
    /// An attachment on the message being written.
    Attachment,
    /// A document to add to a knowledge base.
    Knowledge { base_id: String },
    /// A session package: the kind of package a reader is sent.
    Imported,
}

pub fn pick(purpose: PickPurpose, sender: UnboundedSender<Action>) {
    host::pick(purpose, sender);
}

pub fn upload_handles(sender: UnboundedSender<Action>, handles: &[rune::FileHandle]) {
    host::upload_handles(sender, handles.to_vec());
}

pub fn upload_paths(sender: UnboundedSender<Action>, paths: &[std::path::PathBuf]) {
    host::upload_paths(sender, paths.to_vec());
}

pub fn upload_web_files(sender: UnboundedSender<Action>, files: &[rune::WebFile]) {
    host::upload_web_files(sender, files.to_vec());
}

pub fn upload_image(sender: UnboundedSender<Action>, name: &str, png: Vec<u8>) {
    host::upload_image(sender, name.to_owned(), png);
}

fn upload_bytes(
    sender: &UnboundedSender<Action>,
    purpose: &PickPurpose,
    name: String,
    bytes: Vec<u8>,
    reported: Option<u64>,
) {
    let size = reported.unwrap_or(bytes.len() as u64);
    if bytes.len() > MAX_UPLOAD_BYTES {
        let _ = sender.send(Action::AttachmentRejected {
            name,
            message: format!(
                "The file is {:.1} MB; the limit is 100 MB.",
                bytes.len() as f64 / 1_048_576.0
            ),
        });
        return;
    }
    if bytes.is_empty() {
        let _ = sender.send(Action::AttachmentRejected {
            name,
            message: "The file is empty.".into(),
        });
        return;
    }
    let content_b64 = base64::engine::general_purpose::STANDARD.encode(&bytes);
    let action = match purpose {
        PickPurpose::Attachment => Action::UploadAttachment {
            name,
            content_b64,
            size: Some(size),
        },
        PickPurpose::Knowledge { base_id } => Action::UploadKnowledgeDocument {
            base_id: base_id.clone(),
            name,
            content_b64,
        },
        PickPurpose::Imported => Action::UploadImported { name, content_b64 },
    };
    let _ = sender.send(action);
}

#[cfg(not(target_arch = "wasm32"))]
mod host {
    use std::path::PathBuf;
    use std::process::Command;

    use rune::FileHandle;

    use super::{MAX_UPLOAD_BYTES, PickPurpose, UnboundedSender, upload_bytes};
    use crate::app::Action;

    fn spawn_uploader<F>(sender: UnboundedSender<Action>, label: &'static str, work: F)
    where
        F: FnOnce(UnboundedSender<Action>) + Send + 'static,
    {
        let spare = sender.clone();
        let spawned = std::thread::Builder::new()
            .name("raven-upload".into())
            .spawn(move || work(sender));
        if spawned.is_err() {
            let _ = spare.send(Action::AttachmentRejected {
                name: label.into(),
                message: "Could not start the upload.".into(),
            });
        }
    }

    fn upload_handle(sender: &UnboundedSender<Action>, handle: &FileHandle) {
        let name = if handle.name().is_empty() {
            "file".to_owned()
        } else {
            handle.name().to_owned()
        };
        if let Some(size) = handle.size()
            && size as usize > MAX_UPLOAD_BYTES
        {
            let _ = sender.send(Action::AttachmentRejected {
                name,
                message: format!(
                    "The file is {:.1} MB; the limit is 100 MB.",
                    size as f64 / 1_048_576.0
                ),
            });
            return;
        }
        match handle.read_bytes() {
            Ok(bytes) => upload_bytes(sender, &PickPurpose::Attachment, name, bytes, handle.size()),
            Err(error) => {
                let _ = sender.send(Action::AttachmentRejected {
                    name,
                    message: format!("cannot read the file: {error}"),
                });
            }
        }
    }

    pub fn upload_handles(sender: UnboundedSender<Action>, handles: Vec<FileHandle>) {
        spawn_uploader(sender, "file drop", move |sender| {
            for handle in handles {
                upload_handle(&sender, &handle);
            }
        });
    }

    pub fn upload_paths(sender: UnboundedSender<Action>, paths: Vec<PathBuf>) {
        upload_handles(
            sender,
            paths.into_iter().map(FileHandle::from_path).collect(),
        );
    }

    pub fn upload_web_files(_sender: UnboundedSender<Action>, _files: Vec<rune::WebFile>) {}

    pub fn upload_image(sender: UnboundedSender<Action>, name: String, png: Vec<u8>) {
        spawn_uploader(sender, "pasted image", move |sender| {
            upload_bytes(&sender, &PickPurpose::Attachment, name, png, None);
        });
    }

    pub fn pick(purpose: PickPurpose, sender: UnboundedSender<Action>) {
        let spare = sender.clone();
        let spawned = std::thread::Builder::new()
            .name("raven-picker".into())
            .spawn(move || {
                let paths = match choose_files() {
                    Ok(paths) => paths,
                    Err(message) => {
                        let _ = sender.send(Action::AttachmentRejected {
                            name: "file picker".into(),
                            message,
                        });
                        return;
                    }
                };
                for path in paths {
                    let name = path
                        .file_name()
                        .and_then(|name| name.to_str())
                        .unwrap_or("file")
                        .to_owned();
                    let size = match std::fs::metadata(&path) {
                        Ok(meta) => meta.len(),
                        Err(error) => {
                            let _ = sender.send(Action::AttachmentRejected {
                                name,
                                message: format!("cannot read the file: {error}"),
                            });
                            continue;
                        }
                    };
                    if size as usize > MAX_UPLOAD_BYTES {
                        let _ = sender.send(Action::AttachmentRejected {
                            name,
                            message: format!(
                                "The file is {:.1} MB; the limit is 100 MB.",
                                size as f64 / 1_048_576.0
                            ),
                        });
                        continue;
                    }
                    match std::fs::read(&path) {
                        Ok(bytes) if !bytes.is_empty() => {
                            upload_bytes(&sender, &purpose, name, bytes, Some(size));
                        }
                        Ok(_) => {
                            let _ = sender.send(Action::AttachmentRejected {
                                name,
                                message: "The file is empty.".into(),
                            });
                        }
                        Err(error) => {
                            let _ = sender.send(Action::AttachmentRejected {
                                name,
                                message: format!("cannot read the file: {error}"),
                            });
                        }
                    }
                }
            });
        if spawned.is_err() {
            let _ = spare.send(Action::AttachmentRejected {
                name: "file picker".into(),
                message: "Could not start the file picker.".into(),
            });
        }
    }

    fn parse_lines(output: &[u8]) -> Vec<PathBuf> {
        String::from_utf8_lossy(output)
            .lines()
            .map(str::trim)
            .filter(|line| !line.is_empty())
            .map(PathBuf::from)
            .collect()
    }

    #[cfg(target_os = "macos")]
    fn choose_files() -> Result<Vec<PathBuf>, String> {
        let script = concat!(
            "set chosen to choose file with prompt \"Attach files to Raven\" ",
            "with multiple selections allowed\n",
            "set out to \"\"\n",
            "repeat with f in chosen\n",
            "set out to out & (POSIX path of f) & linefeed\n",
            "end repeat\n",
            "return out"
        );
        let output = Command::new("osascript")
            .args(["-e", script])
            .output()
            .map_err(|error| format!("could not open the file picker: {error}"))?;
        if !output.status.success() {
            return Ok(Vec::new());
        }
        Ok(parse_lines(&output.stdout))
    }

    #[cfg(all(unix, not(target_os = "macos")))]
    fn choose_files() -> Result<Vec<PathBuf>, String> {
        match Command::new("zenity")
            .args([
                "--file-selection",
                "--multiple",
                "--separator=\n",
                "--title=Attach files to Raven",
            ])
            .output()
        {
            Ok(output) => {
                if !output.status.success() {
                    return Ok(Vec::new());
                }
                Ok(parse_lines(&output.stdout))
            }
            Err(error) if error.kind() == std::io::ErrorKind::NotFound => {
                match Command::new("kdialog")
                    .args([
                        "--getopenfilename",
                        ".",
                        "*",
                        "--multiple",
                        "--separate-output",
                        "--title",
                        "Attach files to Raven",
                    ])
                    .output()
                {
                    Ok(output) => {
                        if !output.status.success() {
                            return Ok(Vec::new());
                        }
                        Ok(parse_lines(&output.stdout))
                    }
                    Err(error) if error.kind() == std::io::ErrorKind::NotFound => Err(
                        "No file chooser is installed. Install zenity or kdialog, or use Path."
                            .into(),
                    ),
                    Err(error) => Err(format!("could not open the file picker: {error}")),
                }
            }
            Err(error) => Err(format!("could not open the file picker: {error}")),
        }
    }

    #[cfg(target_os = "windows")]
    fn choose_files() -> Result<Vec<PathBuf>, String> {
        let script = concat!(
            "Add-Type -AssemblyName System.Windows.Forms; ",
            "$d = New-Object System.Windows.Forms.OpenFileDialog; ",
            "$d.Multiselect = $true; ",
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { ",
            "$d.FileNames -join \"`n\" }"
        );
        let output = Command::new("powershell")
            .args(["-NoProfile", "-Command", script])
            .output()
            .map_err(|error| format!("could not open the file picker: {error}"))?;
        if !output.status.success() {
            return Ok(Vec::new());
        }
        Ok(parse_lines(&output.stdout))
    }

    #[cfg(not(any(target_os = "macos", target_os = "windows", unix)))]
    fn choose_files() -> Result<Vec<PathBuf>, String> {
        Err("No file chooser is available on this platform; use Path.".into())
    }
}

#[cfg(target_arch = "wasm32")]
mod host {
    use std::cell::RefCell;

    use wasm_bindgen::JsCast;
    use wasm_bindgen::closure::Closure;
    use web_sys::{Blob, FileReader, HtmlInputElement};

    use super::{MAX_UPLOAD_BYTES, PickPurpose, UnboundedSender, upload_bytes};
    use crate::app::Action;

    thread_local! {
        static SENDER: RefCell<Option<UnboundedSender<Action>>> = const { RefCell::new(None) };
        static PICKER: RefCell<Option<HtmlInputElement>> = const { RefCell::new(None) };
        static CHANGE: RefCell<Option<Closure<dyn FnMut()>>> = const { RefCell::new(None) };
        static PURPOSE: RefCell<Option<PickPurpose>> = const { RefCell::new(None) };
    }

    fn send(action: Action) {
        SENDER.with(|cell| {
            if let Some(sender) = cell.borrow().as_ref() {
                let _ = sender.send(action);
            }
        });
    }

    /// Send the bytes the reader picked as what they were picked for.
    fn send_upload(
        purpose: Option<&PickPurpose>,
        name: String,
        content_b64: String,
        size: Option<u64>,
    ) {
        let action = match purpose {
            Some(PickPurpose::Knowledge { base_id }) => Action::UploadKnowledgeDocument {
                base_id: base_id.clone(),
                name,
                content_b64,
            },
            Some(PickPurpose::Imported) => Action::UploadImported { name, content_b64 },
            _ => Action::UploadAttachment {
                name,
                content_b64,
                size,
            },
        };
        send(action);
    }

    fn reject(sender: &UnboundedSender<Action>, name: String, message: &str) {
        let _ = sender.send(Action::AttachmentRejected {
            name,
            message: message.into(),
        });
    }

    pub fn upload_handles(sender: UnboundedSender<Action>, handles: Vec<rune::FileHandle>) {
        for handle in handles {
            let sender = sender.clone();
            wasm_bindgen_futures::spawn_local(async move {
                let name = if handle.name().is_empty() {
                    "file".to_owned()
                } else {
                    handle.name().to_owned()
                };
                if let Some(size) = handle.size()
                    && size as usize > MAX_UPLOAD_BYTES
                {
                    let _ = sender.send(Action::AttachmentRejected {
                        name,
                        message: format!(
                            "The file is {:.1} MB; the limit is 100 MB.",
                            size as f64 / 1_048_576.0
                        ),
                    });
                    return;
                }
                match handle.read().await {
                    Ok(bytes) => upload_bytes(
                        &sender,
                        &PickPurpose::Attachment,
                        name,
                        bytes,
                        handle.size(),
                    ),
                    Err(error) => reject(&sender, name, &format!("cannot read the file: {error}")),
                }
            });
        }
    }

    pub fn upload_paths(_sender: UnboundedSender<Action>, _paths: Vec<std::path::PathBuf>) {}

    pub fn upload_web_files(sender: UnboundedSender<Action>, files: Vec<rune::WebFile>) {
        for file in files {
            let sender = sender.clone();
            wasm_bindgen_futures::spawn_local(async move {
                let name = file.name().to_owned();
                let size = file.size();
                if size as usize > MAX_UPLOAD_BYTES {
                    let _ = sender.send(Action::AttachmentRejected {
                        name,
                        message: format!(
                            "The file is {:.1} MB; the limit is 100 MB.",
                            size as f64 / 1_048_576.0
                        ),
                    });
                    return;
                }
                match file.read(MAX_UPLOAD_BYTES).await {
                    Some(bytes) => {
                        upload_bytes(&sender, &PickPurpose::Attachment, name, bytes, Some(size))
                    }
                    None => reject(&sender, name, "The file is empty or could not be read."),
                }
            });
        }
    }

    pub fn upload_image(sender: UnboundedSender<Action>, name: String, png: Vec<u8>) {
        wasm_bindgen_futures::spawn_local(async move {
            upload_bytes(&sender, &PickPurpose::Attachment, name, png, None);
        });
    }

    pub fn pick(purpose: PickPurpose, sender: UnboundedSender<Action>) {
        SENDER.with(|cell| *cell.borrow_mut() = Some(sender));
        PURPOSE.with(|cell| *cell.borrow_mut() = Some(purpose));
        let input = PICKER.with(|cell| {
            if let Some(input) = cell.borrow().as_ref() {
                return Some(input.clone());
            }
            let document = web_sys::window()?.document()?;
            let element = document.create_element("input").ok()?;
            let input: HtmlInputElement = element.dyn_into().ok()?;
            input.set_type("file");
            input.set_multiple(true);
            let _ = input.set_attribute("style", "display:none");
            document.body()?.append_child(&input).ok()?;
            let on_change = Closure::<dyn FnMut()>::new(move || {
                let Some(input) = PICKER.with(|cell| cell.borrow().clone()) else {
                    return;
                };
                let Some(files) = input.files() else {
                    return;
                };
                let purpose = PURPOSE.with(|cell| cell.borrow().clone());
                for index in 0..files.length() {
                    let Some(file) = files.get(index) else {
                        continue;
                    };
                    let name = file.name();
                    let size = file.size() as u64;
                    if size as usize > MAX_UPLOAD_BYTES {
                        send(Action::AttachmentRejected {
                            name,
                            message: format!(
                                "The file is {:.1} MB; the limit is 100 MB.",
                                size as f64 / 1_048_576.0
                            ),
                        });
                        continue;
                    }
                    let Ok(reader) = FileReader::new() else {
                        continue;
                    };
                    let reader_for_load = reader.clone();
                    let name_for_load = name.clone();
                    let purpose_for_load = purpose.clone();
                    let on_load = Closure::<dyn FnMut()>::new(move || {
                        let Some(text) = reader_for_load
                            .result()
                            .ok()
                            .and_then(|value| value.as_string())
                        else {
                            return;
                        };
                        let content_b64 = text
                            .split_once(',')
                            .map(|(_, rest)| rest.to_owned())
                            .unwrap_or_default();
                        if content_b64.is_empty() {
                            send(Action::AttachmentRejected {
                                name: name_for_load.clone(),
                                message: "The file is empty or unreadable.".into(),
                            });
                            return;
                        }
                        send_upload(
                            purpose_for_load.as_ref(),
                            name_for_load.clone(),
                            content_b64,
                            Some(size),
                        );
                    });
                    FileReader::set_onload(&reader, Some(on_load.as_ref().unchecked_ref()));
                    // The read resolves after this loop returns, so the callback
                    // closure has to outlive it; one small closure per picked file.
                    on_load.forget();
                    let _ = reader.read_as_data_url(file.unchecked_ref::<Blob>());
                }
                input.set_value("");
            });
            let _ = input
                .add_event_listener_with_callback("change", on_change.as_ref().unchecked_ref());
            CHANGE.with(|cell| *cell.borrow_mut() = Some(on_change));
            *cell.borrow_mut() = Some(input.clone());
            Some(input)
        });
        if let Some(input) = input {
            let _ = input.click();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_file_picked_for_the_message_is_an_attachment() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        upload_bytes(
            &sender,
            &PickPurpose::Attachment,
            "notes.md".into(),
            b"hello".to_vec(),
            Some(5),
        );
        match actions.try_recv() {
            Ok(Action::UploadAttachment {
                name,
                content_b64,
                size,
            }) => {
                assert_eq!(name, "notes.md");
                assert_eq!(size, Some(5));
                assert!(!content_b64.is_empty());
            }
            _ => panic!("the file must be sent as an attachment"),
        }
    }

    #[test]
    fn a_file_picked_for_a_knowledge_base_names_the_base() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        upload_bytes(
            &sender,
            &PickPurpose::Knowledge {
                base_id: "kb-1".into(),
            },
            "handbook.pdf".into(),
            b"hello".to_vec(),
            Some(5),
        );
        match actions.try_recv() {
            Ok(Action::UploadKnowledgeDocument {
                base_id,
                name,
                content_b64,
            }) => {
                assert_eq!(base_id, "kb-1");
                assert_eq!(name, "handbook.pdf");
                assert!(!content_b64.is_empty());
            }
            _ => panic!("the file must be sent for the base it was picked for"),
        }
    }

    #[test]
    fn an_empty_file_is_refused() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        upload_bytes(
            &sender,
            &PickPurpose::Attachment,
            "empty.txt".into(),
            Vec::new(),
            None,
        );
        assert!(matches!(
            actions.try_recv(),
            Ok(Action::AttachmentRejected { .. })
        ));
    }
}
