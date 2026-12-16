//! Open an exported trajectory package through the browser or host opener.

#[cfg(target_arch = "wasm32")]
pub fn trigger(url: &str, file_name: &str) -> Result<(), String> {
    use wasm_bindgen::JsCast;

    let window = web_sys::window().ok_or("The browser window is unavailable.")?;
    let document = window
        .document()
        .ok_or("The page document is unavailable.")?;
    let element = document
        .create_element("a")
        .map_err(|_| "Could not create the download link.")?;
    let anchor: web_sys::HtmlAnchorElement = element
        .dyn_into()
        .map_err(|_| "Could not create the download link.")?;
    anchor.set_href(url);
    anchor.set_download(file_name);
    let _ = anchor.set_attribute("style", "display:none");
    let body = document.body().ok_or("The page body is unavailable.")?;
    let node: &web_sys::Node = anchor.as_ref();
    body.append_child(node)
        .map_err(|_| "Could not start the download.")?;
    anchor.click();
    let _ = body.remove_child(node);
    Ok(())
}

#[cfg(not(target_arch = "wasm32"))]
pub fn trigger(_url: &str, _file_name: &str) -> Result<(), String> {
    Err("native downloads use the host opener".into())
}
