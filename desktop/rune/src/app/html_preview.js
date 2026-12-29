// Build a static, opaque-origin workspace document from inert template contents.
const tags = new Set((
  "main article section aside header footer address center nav div span p h1 h2 h3 h4 h5 h6 " +
  "pre code kbd samp blockquote ul ol li dl dt dd bdi bdo ruby rp rt table caption colgroup col " +
  "thead tbody tfoot tr th td strong b i em u s small sub sup mark del ins " +
  "figure figcaption details summary time abbr cite q a br hr wbr"
).split(" "));
const voidTags = new Set(["br", "hr", "col", "wbr"]);
const attributes = ["class", "id", "style", "dir", "lang", "colspan", "rowspan", "open", "start"];

function escape(value) {
  return value.replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;");
}

export function createHtmlPreview(source, title) {
  const frame = document.createElement("iframe");
  if (!("sandbox" in frame && "srcdoc" in frame)) throw new Error("No sandboxed frame");
  frame.setAttribute("sandbox", "");
  frame.referrerPolicy = "no-referrer";
  frame.title = title;
  // A solid rectangular overlay can incorrectly occlude the toolbar on Chromium's WebGL canvas.
  frame.style.cssText = "width:100%;height:100%;border:0;border-radius:8px;background:white;display:block";

  // Sandbox alone permits self-navigation. Never adopt source nodes or copy URLs,
  // refresh directives, forms, base tags, event handlers or nested documents.
  const template = document.createElement("template");
  template.innerHTML = source;
  const html = [
    '<!doctype html><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; ' +
    'style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">',
    '<style>body{overflow-wrap:anywhere;font:16px/1.5 system-ui;margin:16px}pre{white-space:pre-wrap}</style>'
  ];
  let visible = false;
  function append(node) {
    if (node.nodeType === Node.TEXT_NODE) {
      html.push(escape(node.data));
      if (node.data.trim()) visible = true;
      return;
    }
    if (node.namespaceURI !== "http://www.w3.org/1999/xhtml") return;
    const tag = node.localName;
    if (tag === "style") {
      html.push("<style>", node.textContent.replaceAll("<", "\\3c "), "</style>");
      return;
    }
    if (!tags.has(tag)) return;
    html.push("<", tag);
    for (const name of attributes) {
      const value = node.getAttribute(name);
      if (value !== null) html.push(" ", name, '="', escape(value), '"');
    }
    html.push(">");
    if (voidTags.has(tag)) return;
    for (const child of node.childNodes) append(child);
    html.push("</", tag, ">");
  }
  for (const child of template.content.childNodes) append(child);
  if (!visible) return null;
  frame.srcdoc = html.join("");
  return frame;
}
