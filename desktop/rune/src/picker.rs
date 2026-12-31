//! Host file pickers for attachments, imports and knowledge documents.

use base64::Engine as _;
use tokio::sync::mpsc::UnboundedSender;

use crate::app::Action;

const MAX_UPLOAD_BYTES: usize = 100 * 1024 * 1024;

fn over_limit_message(name: &str, size: u64) -> String {
    let megabytes = |bytes: u64| format!("{:.1} MB", bytes as f64 / 1_048_576.0);
    crate::i18n::shared_fill(
        "gui.att.too_big",
        &[
            ("name", name),
            ("size", &megabytes(size)),
            ("limit", &megabytes(MAX_UPLOAD_BYTES as u64)),
        ],
    )
}

fn rejected_action(purpose: Option<&PickPurpose>, name: String, message: String) -> Action {
    if matches!(purpose, Some(PickPurpose::Imported)) {
        Action::ImportRejected { message }
    } else {
        Action::AttachmentRejected { name, message }
    }
}

fn read_failed_message(error: &impl std::fmt::Display) -> String {
    crate::i18n::fill(
        "cannot read the file: {error}",
        &[("error", &error.to_string())],
    )
}

#[cfg(not(target_arch = "wasm32"))]
fn picker_failed_message(error: &impl std::fmt::Display) -> String {
    crate::i18n::fill(
        "could not open the file picker: {error}",
        &[("error", &error.to_string())],
    )
}

/// What a picked file is for. The bytes are the same either way; what they
/// are put to is not.
#[derive(Clone)]
pub enum PickPurpose {
    /// An attachment on the message being written.
    Attachment,
    /// A document to add to a knowledge base.
    Knowledge {
        folder_id: String,
        base_id: String,
        extensions: Vec<String>,
        folder: bool,
    },
    /// A session package: the kind of package a reader is sent.
    Imported,
}

impl PickPurpose {
    #[cfg(not(target_arch = "wasm32"))]
    fn file_title(&self) -> String {
        let key = match self {
            Self::Attachment => "gui.plus.upload",
            Self::Imported => "gui.nav.import",
            Self::Knowledge { .. } => "gui.knowledge.add_file",
        };
        crate::i18n::shared(key).unwrap_or_else(|| crate::i18n::tr("Open"))
    }

    fn accepts(&self, name: &str) -> bool {
        let name = name.to_ascii_lowercase();
        match self {
            Self::Knowledge { extensions, .. } if !extensions.is_empty() => extensions
                .iter()
                .any(|ext| name.ends_with(&ext.to_ascii_lowercase())),
            _ => true,
        }
    }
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
    send_bytes(sender, purpose, name, bytes, reported, None);
}

fn send_bytes(
    sender: &UnboundedSender<Action>,
    purpose: &PickPurpose,
    name: String,
    bytes: Vec<u8>,
    reported: Option<u64>,
    processed: Option<tokio::sync::oneshot::Sender<()>>,
) {
    let size = reported.unwrap_or(bytes.len() as u64);
    if bytes.len() > MAX_UPLOAD_BYTES {
        let _ = sender.send(rejected_action(
            Some(purpose),
            name.clone(),
            over_limit_message(&name, bytes.len() as u64),
        ));
        return;
    }
    if bytes.is_empty() {
        let _ = sender.send(rejected_action(
            Some(purpose),
            name.clone(),
            crate::i18n::localize("The file is empty.".into()),
        ));
        return;
    }
    let content_b64 = base64::engine::general_purpose::STANDARD.encode(&bytes);
    let action = match purpose {
        PickPurpose::Attachment => Action::UploadAttachment {
            name,
            content_b64,
            size: Some(size),
        },
        PickPurpose::Knowledge {
            base_id, folder_id, ..
        } => Action::UploadKnowledgeDocument {
            processed,
            folder_id: folder_id.clone(),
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

    use super::{MAX_UPLOAD_BYTES, PickPurpose, UnboundedSender, over_limit_message, upload_bytes};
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
                message: crate::i18n::localize("Could not start the upload.".into()),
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
            let message = over_limit_message(&name, size);
            let _ = sender.send(Action::AttachmentRejected { name, message });
            return;
        }
        match handle.read_bytes() {
            Ok(bytes) => upload_bytes(sender, &PickPurpose::Attachment, name, bytes, handle.size()),
            Err(error) => {
                let _ = sender.send(Action::AttachmentRejected {
                    name,
                    message: super::read_failed_message(&error),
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
        let purpose_for_spawn_error = purpose.clone();
        let spawned = std::thread::Builder::new()
            .name("raven-picker".into())
            .spawn(move || {
                let directory = matches!(purpose, PickPurpose::Knowledge { folder: true, .. });
                let paths = match if directory {
                    choose_folder()
                } else {
                    choose_files(
                        matches!(purpose, PickPurpose::Imported),
                        &purpose.file_title(),
                    )
                } {
                    Ok(paths) => paths,
                    Err(message) => {
                        let _ = sender.send(super::rejected_action(
                            Some(&purpose),
                            "file picker".into(),
                            crate::i18n::localize(message),
                        ));
                        return;
                    }
                };
                let mut skipped = 0;
                for path in paths {
                    let name = path
                        .file_name()
                        .and_then(|name| name.to_str())
                        .unwrap_or("file")
                        .to_owned();
                    if !purpose.accepts(&name) {
                        skipped += 1;
                        continue;
                    }
                    let size = match std::fs::metadata(&path) {
                        Ok(meta) => meta.len(),
                        Err(error) => {
                            let message = super::read_failed_message(&error);
                            let _ =
                                sender.send(super::rejected_action(Some(&purpose), name, message));
                            continue;
                        }
                    };
                    if size as usize > MAX_UPLOAD_BYTES {
                        let message = over_limit_message(&name, size);
                        let _ = sender.send(super::rejected_action(Some(&purpose), name, message));
                        continue;
                    }
                    match std::fs::read(&path) {
                        Ok(bytes) if !bytes.is_empty() => {
                            if directory {
                                // Wait for the worker before buffering another file from this folder.
                                let (done, wait) = tokio::sync::oneshot::channel();
                                super::send_bytes(
                                    &sender,
                                    &purpose,
                                    name,
                                    bytes,
                                    Some(size),
                                    Some(done),
                                );
                                let _ = wait.blocking_recv();
                            } else {
                                upload_bytes(&sender, &purpose, name, bytes, Some(size));
                            }
                        }
                        Ok(_) => {
                            let message = crate::i18n::localize("The file is empty.".into());
                            let _ =
                                sender.send(super::rejected_action(Some(&purpose), name, message));
                        }
                        Err(error) => {
                            let message = super::read_failed_message(&error);
                            let _ =
                                sender.send(super::rejected_action(Some(&purpose), name, message));
                        }
                    }
                }
                if matches!(purpose, PickPurpose::Knowledge { .. }) {
                    let _ = sender.send(Action::KnowledgePicked { skipped });
                }
            });
        if spawned.is_err() {
            let _ = spare.send(super::rejected_action(
                Some(&purpose_for_spawn_error),
                "file picker".into(),
                crate::i18n::localize("Could not start the file picker.".into()),
            ));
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

    fn choose_folder() -> Result<Vec<PathBuf>, String> {
        #[cfg(target_os = "macos")]
        let selection = Command::new("osascript")
            .args(["-e", "POSIX path of (choose folder)"])
            .output();
        #[cfg(all(unix, not(target_os = "macos")))]
        let selection = Command::new("zenity")
            .args(["--file-selection", "--directory"])
            .output()
            .or_else(|_| {
                Command::new("kdialog")
                    .arg("--getexistingdirectory")
                    .output()
            });
        #[cfg(target_os = "windows")]
        let selection = Command::new("powershell").args(["-NoProfile", "-Command",
            "Add-Type -AssemblyName System.Windows.Forms; $d = New-Object System.Windows.Forms.FolderBrowserDialog; if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { $d.SelectedPath }"]).output();
        #[cfg(not(any(unix, target_os = "windows")))]
        let selection: std::io::Result<std::process::Output> =
            Err(std::io::ErrorKind::Unsupported.into());
        let output = selection.map_err(|e| super::picker_failed_message(&e))?;
        if !output.status.success() {
            return Ok(vec![]);
        }
        let selected =
            String::from_utf8(output.stdout).map_err(|e| super::read_failed_message(&e))?;
        let dir = selected.trim_end_matches(['\r', '\n']);
        if dir.is_empty() {
            return Ok(vec![]);
        }
        folder_files(dir.into())
    }

    fn folder_files(root: PathBuf) -> Result<Vec<PathBuf>, String> {
        let mut files = vec![];
        let mut pending = vec![root];
        while let Some(dir) = pending.pop() {
            for entry in std::fs::read_dir(dir).map_err(|e| super::read_failed_message(&e))? {
                let entry = entry.map_err(|e| super::read_failed_message(&e))?;
                let kind = entry
                    .file_type()
                    .map_err(|e| super::read_failed_message(&e))?;
                if kind.is_dir() {
                    pending.push(entry.path());
                } else if kind.is_file() {
                    files.push(entry.path());
                }
            }
        }
        files.sort();
        Ok(files)
    }

    #[cfg(target_os = "macos")]
    fn choose_files(imported: bool, title: &str) -> Result<Vec<PathBuf>, String> {
        let script = if imported {
            "POSIX path of (choose file with prompt (system attribute \"RAVEN_PICKER_TITLE\") of type {\"gz\", \"tgz\"})"
        } else {
            concat!(
                "set chosen to choose file with prompt (system attribute \"RAVEN_PICKER_TITLE\") ",
                "with multiple selections allowed\n",
                "set out to \"\"\n",
                "repeat with f in chosen\n",
                "set out to out & (POSIX path of f) & linefeed\n",
                "end repeat\n",
                "return out"
            )
        };
        let output = Command::new("osascript")
            .env("RAVEN_PICKER_TITLE", title)
            .args(["-e", script])
            .output()
            .map_err(|error| super::picker_failed_message(&error))?;
        if !output.status.success() {
            return Ok(Vec::new());
        }
        Ok(parse_lines(&output.stdout))
    }

    #[cfg(all(unix, not(target_os = "macos")))]
    fn choose_files(imported: bool, title: &str) -> Result<Vec<PathBuf>, String> {
        match Command::new("zenity")
            .arg(format!("--title={title}"))
            .args(if imported {
                &["--file-selection", "--file-filter=*.tar.gz *.tgz"][..]
            } else {
                &["--file-selection", "--multiple", "--separator=\n"]
            })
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
                    .args(if imported {
                        &["--getopenfilename", ".", "*.tar.gz *.tgz"][..]
                    } else {
                        &[
                            "--getopenfilename",
                            ".",
                            "*",
                            "--multiple",
                            "--separate-output",
                        ]
                    })
                    .args(["--title", title])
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
                    Err(error) => Err(super::picker_failed_message(&error)),
                }
            }
            Err(error) => Err(super::picker_failed_message(&error)),
        }
    }

    #[cfg(target_os = "windows")]
    fn choose_files(imported: bool, title: &str) -> Result<Vec<PathBuf>, String> {
        let script = concat!(
            "Add-Type -AssemblyName System.Windows.Forms; ",
            "$d = New-Object System.Windows.Forms.OpenFileDialog; ",
            "$d.Title = $env:RAVEN_PICKER_TITLE; ",
            "$d.Multiselect = $true; ",
            "if ($d.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) { ",
            "$d.FileNames -join \"`n\" }"
        );
        let script = if imported {
            script.replace(
                "$d.Multiselect = $true;",
                "$d.Filter = $env:RAVEN_PICKER_FILTER;",
            )
        } else {
            script.to_owned()
        };
        let output = Command::new("powershell")
            .env("RAVEN_PICKER_TITLE", title)
            .env(
                "RAVEN_PICKER_FILTER",
                format!("{}|*.tar.gz;*.tgz", crate::i18n::tr("Session packages")),
            )
            .args(["-NoProfile", "-Command", &script])
            .output()
            .map_err(|error| super::picker_failed_message(&error))?;
        if !output.status.success() {
            return Ok(Vec::new());
        }
        Ok(parse_lines(&output.stdout))
    }

    #[cfg(not(any(target_os = "macos", target_os = "windows", unix)))]
    fn choose_files(_imported: bool, _title: &str) -> Result<Vec<PathBuf>, String> {
        Err("No file chooser is available on this platform; use Path.".into())
    }
}

#[cfg(target_arch = "wasm32")]
mod host {
    use std::cell::RefCell;

    use wasm_bindgen::JsCast;
    use wasm_bindgen::closure::Closure;
    use web_sys::{Blob, FileReader, HtmlInputElement};

    use super::{MAX_UPLOAD_BYTES, PickPurpose, UnboundedSender, over_limit_message, upload_bytes};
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
            Some(PickPurpose::Knowledge {
                base_id, folder_id, ..
            }) => Action::UploadKnowledgeDocument {
                processed: None,
                folder_id: folder_id.clone(),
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
                    let message = over_limit_message(&name, size);
                    let _ = sender.send(Action::AttachmentRejected { name, message });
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
                    Err(error) => reject(&sender, name, &super::read_failed_message(&error)),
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
                    let message = over_limit_message(&name, size);
                    let _ = sender.send(Action::AttachmentRejected { name, message });
                    return;
                }
                match file.read(MAX_UPLOAD_BYTES).await {
                    Some(bytes) => {
                        upload_bytes(&sender, &PickPurpose::Attachment, name, bytes, Some(size))
                    }
                    None => reject(
                        &sender,
                        name,
                        &crate::i18n::localize("The file is empty or could not be read.".into()),
                    ),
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
        let imported = matches!(purpose, PickPurpose::Imported);
        SENDER.with(|cell| *cell.borrow_mut() = Some(sender));
        let directory = matches!(purpose, PickPurpose::Knowledge { folder: true, .. });
        let accept = if imported {
            ".tar.gz,.tgz,application/gzip,application/x-gzip".to_owned()
        } else if let PickPurpose::Knowledge { extensions, .. } = &purpose {
            extensions.join(",")
        } else {
            String::new()
        };
        PURPOSE.with(|cell| *cell.borrow_mut() = Some(purpose));
        let input = PICKER.with(|cell| {
            if let Some(input) = cell.borrow().as_ref() {
                return Some(input.clone());
            }
            let document = web_sys::window()?.document()?;
            let element = document.create_element("input").ok()?;
            let input: HtmlInputElement = element.dyn_into().ok()?;
            input.set_type("file");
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
                if let Some(batch @ PickPurpose::Knowledge { folder: true, .. }) = purpose.as_ref()
                {
                    let files: Vec<_> = (0..files.length()).filter_map(|i| files.get(i)).collect();
                    input.set_value("");
                    let batch = batch.clone();
                    let Some(sender) = SENDER.with(|s| s.borrow().clone()) else {
                        return;
                    };
                    wasm_bindgen_futures::spawn_local(async move {
                        let mut skipped = 0;
                        for file in files {
                            let name = file.name();
                            if !batch.accepts(&name) {
                                skipped += 1;
                                continue;
                            }
                            let size = file.size() as u64;
                            if size as usize > MAX_UPLOAD_BYTES {
                                reject(
                                    &sender,
                                    name,
                                    &crate::i18n::localize(
                                        "The file exceeds the 100 MB upload limit.".into(),
                                    ),
                                );
                                continue;
                            }
                            let Ok(buffer) =
                                wasm_bindgen_futures::JsFuture::from(file.array_buffer()).await
                            else {
                                reject(
                                    &sender,
                                    name,
                                    &crate::i18n::localize(
                                        "The file is empty or could not be read.".into(),
                                    ),
                                );
                                continue;
                            };
                            let (done, wait) = tokio::sync::oneshot::channel();
                            super::send_bytes(
                                &sender,
                                &batch,
                                name,
                                js_sys::Uint8Array::new(&buffer).to_vec(),
                                Some(size),
                                Some(done),
                            );
                            let _ = wait.await;
                        }
                        let _ = sender.send(Action::KnowledgePicked { skipped });
                    });
                    return;
                }
                let mut skipped = 0;
                for index in 0..files.length() {
                    let Some(file) = files.get(index) else {
                        continue;
                    };
                    let name = file.name();
                    if purpose.as_ref().is_some_and(|p| !p.accepts(&name)) {
                        skipped += 1;
                        continue;
                    }
                    let size = file.size() as u64;
                    if size as usize > MAX_UPLOAD_BYTES {
                        let message = over_limit_message(&name, size);
                        send(super::rejected_action(purpose.as_ref(), name, message));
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
                            let message =
                                crate::i18n::localize("The file is empty or unreadable.".into());
                            send(super::rejected_action(
                                purpose_for_load.as_ref(),
                                name_for_load.clone(),
                                message,
                            ));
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
                if matches!(purpose, Some(PickPurpose::Knowledge { .. })) {
                    send(Action::KnowledgePicked { skipped });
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
            let _ = input.toggle_attribute_with_force("webkitdirectory", directory);
            input.set_multiple(!imported);
            input.set_accept(&accept);
            input.set_value("");
            let _ = input.click();
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[cfg(not(target_arch = "wasm32"))]
    #[test]
    fn native_file_titles_follow_the_action_and_language() {
        crate::i18n::set_language("zh");
        let upload = PickPurpose::Attachment.file_title();
        let import = PickPurpose::Imported.file_title();
        let package = crate::i18n::tr("Session packages");
        crate::i18n::set_language("en");
        assert!(!upload.is_ascii() && !import.is_ascii() && !package.is_ascii());
        assert_ne!(upload, import);
        assert_eq!(PickPurpose::Imported.file_title(), "Import session");
        assert_eq!(PickPurpose::Attachment.file_title(), "Upload files");
    }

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
                folder_id: "folder".into(),
                folder: false,
                extensions: vec![],
            },
            "handbook.pdf".into(),
            b"hello".to_vec(),
            Some(5),
        );
        match actions.try_recv() {
            Ok(Action::UploadKnowledgeDocument {
                processed: None,
                folder_id,
                base_id,
                name,
                content_b64,
            }) => {
                assert_eq!(folder_id, "folder");
                assert_eq!(base_id, "kb-1");
                assert_eq!(name, "handbook.pdf");
                assert!(!content_b64.is_empty());
            }
            _ => panic!("the file must be sent for the base it was picked for"),
        }
    }

    #[test]
    fn knowledge_filters_extensions_without_guessing_when_the_catalog_is_empty() {
        let purpose = |extensions| PickPurpose::Knowledge {
            base_id: "b".into(),
            folder_id: "".into(),
            extensions,
            folder: true,
        };
        let picker = purpose(vec![".md".into(), ".PDF".into()]);
        assert!(picker.accepts("README.MD"));
        assert!(picker.accepts("plan.pdf"));
        assert!(!picker.accepts("plan.pdf.exe"));
        assert!(purpose(vec![]).accepts("unknown.bin"));
    }

    #[test]
    fn an_imported_package_refusal_is_sent_as_an_import_notice() {
        let (sender, mut actions) = tokio::sync::mpsc::unbounded_channel();
        upload_bytes(
            &sender,
            &PickPurpose::Imported,
            "package.tar.gz".into(),
            Vec::new(),
            None,
        );
        assert!(matches!(
            actions.try_recv(),
            Ok(Action::ImportRejected { .. })
        ));
        let message = super::over_limit_message("big.tar.gz", 50 * 1024 * 1024);
        assert_eq!(
            message,
            "big.tar.gz is 50.0 MB; this connection carries at most 100.0 MB"
        );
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
