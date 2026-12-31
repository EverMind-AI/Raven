//! The client icon set: the same drawings the React page uses.
//!
//! Every glyph here is a mark the page already shows, so both hosts draw the
//! same shapes: the Hugeicons set the page draws with, and the drawings
//! the page draws itself (usage, archive, providers, agents, branch, the file
//! a path chip wears). The Hugeicons paths ship under the Hugeicons MIT
//! licence; the drawings the page draws are the page own work.
//!
//! A body is an SVG fragment that takes the element colour through
//! `currentColor`, so an icon carries the ink of the row it sits in without a
//! second copy of the palette.

use rune::Icon;

pub static EXPAND_PANE: Icon = Icon {
    name: "expand-pane",
    view: 24.0,
    body: r#"<path d="M14 5h5v5M10 19H5v-5M19 5l-6 6M5 19l6-6" fill="none" stroke="currentColor" stroke-width="1.8"/>"#,
};

pub static RESTORE_PANE: Icon = Icon {
    name: "restore-pane",
    view: 24.0,
    body: r#"<path d="M19 10h-5V5M5 14h5v5M13 11l6-6M11 13l-6 6" fill="none" stroke="currentColor" stroke-width="1.8"/>"#,
};

pub static SETTINGS: Icon = Icon {
    name: "settings03",
    view: 24.0,
    body: r#"<path d="M15.5 12C15.5 13.933 13.933 15.5 12 15.5C10.067 15.5 8.5 13.933 8.5 12C8.5 10.067 10.067 8.5 12 8.5C13.933 8.5 15.5 10.067 15.5 12Z" stroke="currentColor" stroke-width="1.5"/><path d="M20.7906 9.15201C21.5969 10.5418 22 11.2366 22 12C22 12.7634 21.5969 13.4582 20.7906 14.848L18.8669 18.1638C18.0638 19.548 17.6623 20.2402 17.0019 20.6201C16.3416 21 15.5402 21 13.9373 21L10.0627 21C8.45982 21 7.6584 21 6.99807 20.6201C6.33774 20.2402 5.93619 19.548 5.13311 18.1638L3.20942 14.848C2.40314 13.4582 2 12.7634 2 12C2 11.2366 2.40314 10.5418 3.20942 9.152L5.13311 5.83621C5.93619 4.45196 6.33774 3.75984 6.99807 3.37992C7.6584 3 8.45982 3 10.0627 3L13.9373 3C15.5402 3 16.3416 3 17.0019 3.37992C17.6623 3.75984 18.0638 4.45197 18.8669 5.83622L20.7906 9.15201Z" stroke="currentColor" stroke-width="1.5"/>"#,
};

pub static MODEL_SETTINGS: Icon = Icon {
    name: "settings05",
    view: 24.0,
    body: r#"<path d="M2.5 12C2.5 7.52166 2.5 5.28249 3.89124 3.89124C5.28249 2.5 7.52166 2.5 12 2.5C16.4783 2.5 18.7175 2.5 20.1088 3.89124C21.5 5.28249 21.5 7.52166 21.5 12C21.5 16.4783 21.5 18.7175 20.1088 20.1088C18.7175 21.5 16.4783 21.5 12 21.5C7.52166 21.5 5.28249 21.5 3.89124 20.1088C2.5 18.7175 2.5 16.4783 2.5 12Z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.5"/><path d="M8.5 10C7.67157 10 7 9.32843 7 8.5C7 7.67157 7.67157 7 8.5 7C9.32843 7 10 7.67157 10 8.5C10 9.32843 9.32843 10 8.5 10Z" stroke="currentColor" stroke-width="1.5"/><path d="M15.5 17C16.3284 17 17 16.3284 17 15.5C17 14.6716 16.3284 14 15.5 14C14.6716 14 14 14.6716 14 15.5C14 16.3284 14.6716 17 15.5 17Z" stroke="currentColor" stroke-width="1.5"/><path d="M10 8.5L17 8.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M14 15.5L7 15.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static GEAR: Icon = Icon {
    name: "settings02",
    view: 24.0,
    body: r#"<path d="M15.5 12C15.5 13.933 13.933 15.5 12 15.5C10.067 15.5 8.5 13.933 8.5 12C8.5 10.067 10.067 8.5 12 8.5C13.933 8.5 15.5 10.067 15.5 12Z" stroke="currentColor" stroke-width="1.5"/><path d="M21.011 14.0965C21.5329 13.9558 21.7939 13.8854 21.8969 13.7508C22 13.6163 22 13.3998 22 12.9669V11.0332C22 10.6003 22 10.3838 21.8969 10.2493C21.7938 10.1147 21.5329 10.0443 21.011 9.90358C19.0606 9.37759 17.8399 7.33851 18.3433 5.40087C18.4817 4.86799 18.5509 4.60156 18.4848 4.44529C18.4187 4.28902 18.2291 4.18134 17.8497 3.96596L16.125 2.98673C15.7528 2.77539 15.5667 2.66972 15.3997 2.69222C15.2326 2.71472 15.0442 2.90273 14.6672 3.27873C13.208 4.73448 10.7936 4.73442 9.33434 3.27864C8.95743 2.90263 8.76898 2.71463 8.60193 2.69212C8.43489 2.66962 8.24877 2.77529 7.87653 2.98663L6.15184 3.96587C5.77253 4.18123 5.58287 4.28891 5.51678 4.44515C5.45068 4.6014 5.51987 4.86787 5.65825 5.4008C6.16137 7.3385 4.93972 9.37763 2.98902 9.9036C2.46712 10.0443 2.20617 10.1147 2.10308 10.2492C2 10.3838 2 10.6003 2 11.0332V12.9669C2 13.3998 2 13.6163 2.10308 13.7508C2.20615 13.8854 2.46711 13.9558 2.98902 14.0965C4.9394 14.6225 6.16008 16.6616 5.65672 18.5992C5.51829 19.1321 5.44907 19.3985 5.51516 19.5548C5.58126 19.7111 5.77092 19.8188 6.15025 20.0341L7.87495 21.0134C8.24721 21.2247 8.43334 21.3304 8.6004 21.3079C8.76746 21.2854 8.95588 21.0973 9.33271 20.7213C10.7927 19.2644 13.2088 19.2643 14.6689 20.7212C15.0457 21.0973 15.2341 21.2853 15.4012 21.3078C15.5682 21.3303 15.7544 21.2246 16.1266 21.0133L17.8513 20.034C18.2307 19.8187 18.4204 19.711 18.4864 19.5547C18.5525 19.3984 18.4833 19.132 18.3448 18.5991C17.8412 16.6616 19.0609 14.6226 21.011 14.0965Z" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static CLOCK: Icon = Icon {
    name: "timequarter02",
    view: 24.0,
    body: r#"<path d="M16 12H12L12 6" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M22 12C22 17.5228 17.5228 22 12 22C6.47715 22 2 17.5228 2 12C2 6.47715 6.47715 2 12 2" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M18.8475 4.17041C19.0217 4.3242 19.1911 4.48354 19.3555 4.648C19.5199 4.81246 19.6791 4.98203 19.8328 5.15629M15 2C15.4821 2.14255 15.9548 2.32634 16.4134 2.54664M21.4375 7.55457C21.6647 8.02313 21.8539 8.50663 22 9" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static INFO: Icon = Icon {
    name: "informationcircle",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12 16V12" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12.125 8.25H12M12.25 8.25C12.25 8.11193 12.1381 8 12 8C11.8619 8 11.75 8.11193 11.75 8.25C11.75 8.38807 11.8619 8.5 12 8.5C12.1381 8.5 12.25 8.38807 12.25 8.25Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static PLUG: Icon = Icon {
    name: "plug02",
    view: 24.0,
    body: r#"<path d="M14 8V11M10 11V8" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M8.00297 12.0267C7.95812 11.4726 8.42638 11 9.02009 11H14.9799C15.5736 11 16.0419 11.4726 15.997 12.0267L15.8745 13.5403C15.7864 14.6285 15.4008 15.6771 14.7546 16.5856L14.3541 17.1487C13.9759 17.6805 13.3385 18 12.6558 18H11.3442C10.6615 18 10.0241 17.6805 9.64588 17.1487L9.24535 16.5856C8.59923 15.6771 8.2136 14.6285 8.12551 13.5403L8.00297 12.0267Z" stroke="currentColor" stroke-width="1.5"/><path d="M16 21.2109C19.5318 19.6644 22 16.1323 22 12.0224C22 6.4872 17.5228 2 12 2C6.47715 2 2 6.4872 2 12.0224C2 17.2199 5.94741 21.4933 11.0014 21.9955C11.551 22.0501 12 21.5962 12 21.0426V18.0359" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static EXCHANGE: Icon = Icon {
    name: "exchange01",
    view: 24.0,
    body: r#"<path d="M16.9767 19.5C19.4017 17.8876 21 15.1305 21 12C21 7.02944 16.9706 3 12 3C11.3126 3 10.6432 3.07706 10 3.22302M16.9767 19.5V16M16.9767 19.5H20.5M7 4.51555C4.58803 6.13007 3 8.87958 3 12C3 16.9706 7.02944 21 12 21C12.6874 21 13.3568 20.9229 14 20.777M7 4.51555V8M7 4.51555H3.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static PLUS: Icon = Icon {
    name: "plussign",
    view: 24.0,
    body: r#"<path d="M12 4V20M20 12H4" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static SEARCH: Icon = Icon {
    name: "search01",
    view: 24.0,
    body: r#"<path d="M17 17L21 21" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M19 11C19 6.58172 15.4183 3 11 3C6.58172 3 3 6.58172 3 11C3 15.4183 6.58172 19 11 19C15.4183 19 19 15.4183 19 11Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static CLOSE: Icon = Icon {
    name: "cancel01",
    view: 24.0,
    body: r#"<path d="M18 6L6.00081 17.9992M17.9992 18L6 6.00085" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static RELOAD: Icon = Icon {
    name: "reload",
    view: 24.0,
    body: r#"<path d="M16.5 7.99976H18C19.4142 7.99976 20.1213 7.99976 20.5607 7.56042C21 7.12108 21 6.41397 21 4.99976V3.49976" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M3 11.9998C3 7.02919 7.0293 2.99976 12 2.99976C15.571 2.99976 18.0948 4.73029 20 7.08347M21 11.9998C21 16.9703 16.9707 20.9998 12 20.9998C8.42904 20.9998 5.90524 19.2692 4 16.916" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M7.5 15.9998H6C4.58579 15.9998 3.87868 15.9998 3.43934 16.4391C3 16.8784 3 17.5855 3 18.9998V20.4998" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static DOWNLOAD: Icon = Icon {
    name: "download04",
    view: 24.0,
    body: r#"<path d="M16.9504 12.1817C17.1981 12.814 16.5076 13.5726 15.1267 15.0899C13.6702 16.6902 12.9201 17.4904 12 17.5C11.0799 17.4904 10.3298 16.6902 8.87331 15.0899C7.49239 13.5726 6.80193 12.814 7.04964 12.1817C7.05868 12.1586 7.06851 12.1359 7.0791 12.1135C7.34928 11.542 8.24477 11.5029 10 11.5002V4.99998C10 4.53501 10 4.30253 10.0511 4.11179C10.1898 3.59414 10.5941 3.1898 11.1118 3.05111C11.3025 3 11.535 3 12 3C12.4649 3 12.6974 3 12.8882 3.05111C13.4058 3.1898 13.8102 3.59414 13.9489 4.11179C14 4.30253 14 4.53501 14 4.99998V11.5002C15.7552 11.5029 16.6507 11.542 16.9209 12.1135C16.9315 12.1359 16.9413 12.1586 16.9504 12.1817Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M5.00006 21H19.0001" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static MORE: Icon = Icon {
    name: "morehorizontal01",
    view: 24.0,
    body: r#"<path d="M6.00449 12.5V12M18.0045 12.5V12M12.0045 12.5V12M7.00449 12.5C7.00449 11.9477 6.55677 11.5 6.00449 11.5C5.4522 11.5 5.00449 11.9477 5.00449 12.5C5.00449 13.0523 5.4522 13.5 6.00449 13.5C6.55677 13.5 7.00449 13.0523 7.00449 12.5ZM19.0045 12.5C19.0045 11.9477 18.5568 11.5 18.0045 11.5C17.4522 11.5 17.0045 11.9477 17.0045 12.5C17.0045 13.0523 17.4522 13.5 18.0045 13.5C18.5568 13.5 19.0045 13.0523 19.0045 12.5ZM13.0045 12.5C13.0045 11.9477 12.5568 11.5 12.0045 11.5C11.4522 11.5 11.0045 11.9477 11.0045 12.5C11.0045 13.0523 11.4522 13.5 12.0045 13.5C12.5568 13.5 13.0045 13.0523 13.0045 12.5Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static COPY: Icon = Icon {
    name: "copy01",
    view: 24.0,
    body: r#"<path d="M7.5 14.5C7.5 11.2002 7.5 9.55025 8.52513 8.52513C9.55025 7.5 11.2002 7.5 14.5 7.5C17.7998 7.5 19.4497 7.5 20.4749 8.52513C21.5 9.55025 21.5 11.2002 21.5 14.5C21.5 17.7998 21.5 19.4497 20.4749 20.4749C19.4497 21.5 17.7998 21.5 14.5 21.5C11.2002 21.5 9.55025 21.5 8.52513 20.4749C7.5 19.4497 7.5 17.7998 7.5 14.5Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M7.5 16.5C6.10355 16.5 5.40533 16.5 4.84402 16.3036C3.83866 15.9518 3.0482 15.1613 2.69641 14.156C2.5 13.5947 2.5 12.8964 2.5 11.5V9.5C2.5 6.20017 2.5 4.55025 3.52513 3.52513C4.55025 2.5 6.20017 2.5 9.5 2.5H11.5C12.8964 2.5 13.5947 2.5 14.156 2.69641C15.1613 3.0482 15.9518 3.83866 16.3036 4.84402C16.5 5.40533 16.5 6.10355 16.5 7.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static BRANCH: Icon = Icon {
    name: "branch",
    view: 24.0,
    body: r#"<circle cx="7" cy="6" r="2.2" stroke="currentColor" stroke-width="1.5"/><circle cx="7" cy="18" r="2.2" stroke="currentColor" stroke-width="1.5"/><circle cx="17" cy="8" r="2.2" stroke="currentColor" stroke-width="1.5"/><path d="M7 8.2v7.6" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M17 10.2v1.3a3.5 3.5 0 0 1-3.5 3.5H10" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static CHEVRON_DOWN: Icon = Icon {
    name: "arrowdown01",
    view: 24.0,
    body: r#"<path d="M18 9.00005C18 9.00005 13.5811 15 12 15C10.4188 15 6 9 6 9" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

/// The arrow the web client's jump-to-latest pill draws: a stem and a
/// chevron under it, the mark that says "down".
pub static ARROW_DOWN: Icon = Icon {
    name: "arrowdown02",
    view: 24.0,
    body: r#"<path d="M12 5.5V18.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.8"/><path d="M6.5 12.5L12 18L17.5 12.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"/>"#,
};

/// The arrow the web client's way-back-up pill draws: a stem and a chevron
/// over it, the mark that says "up".
pub static ARROW_UP: Icon = Icon {
    name: "arrowup02",
    view: 24.0,
    body: r#"<path d="M12 18.5V5.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.8"/><path d="M6.5 11.5L12 6L17.5 11.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.8"/>"#,
};

pub static ARROW_RIGHT: Icon = Icon {
    name: "arrowright01",
    view: 24.0,
    body: r#"<path d="M9.00005 6C9.00005 6 15 10.4189 15 12C15 13.5812 9 18 9 18" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static SESSIONS: Icon = Icon {
    name: "layoutalignleft",
    view: 24.0,
    body: r#"<path d="M11 3H13C16.7712 3 18.6569 3 19.8284 4.17157C21 5.34315 21 7.22876 21 11V13C21 16.7712 21 18.6569 19.8284 19.8284C18.6569 21 16.7712 21 13 21H11C7.22876 21 5.34315 21 4.17157 19.8284C3 18.6569 3 16.7712 3 13V11C3 7.22876 3 5.34315 4.17157 4.17157C5.34315 3 7.22876 3 11 3Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M8.00488 16.0049L8.00488 8.00488" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static MEMORY: Icon = Icon {
    name: "brain",
    view: 24.0,
    body: r#"<path d="M16.998 7.12652C17.3182 7.04393 17.654 7 18 7C20.2091 7 22 8.79086 22 11C22 13.2091 20.2091 15 18 15C17.6451 15 17.3009 14.9538 16.9733 14.867M16.998 7.12652C16.9993 7.08451 17 7.04233 17 7C17 4.79086 15.2091 3 13 3C11.0824 3 9.47994 4.34939 9.09041 6.15043M16.998 7.12652C16.9769 7.80763 16.7854 8.44584 16.4649 9M16.9733 14.867C16.9909 14.7472 17 14.6247 17 14.5C17 13.2905 16.1411 12.2816 15 12.05M16.9733 14.867C16.7957 16.0737 15.756 17 14.5 17H14C11.7909 17 10 18.7909 10 21M9.09041 6.15043C8.74377 6.05243 8.37801 6 8 6C5.79086 6 4 7.79086 4 10C4 10.3886 4.05542 10.7643 4.15878 11.1195M9.09041 6.15043C10.1015 6.43625 10.9498 7.10965 11.4649 8M4.15878 11.1195C2.9114 11.4832 2 12.6352 2 14C2 15.6569 3.34315 17 5 17C6.30622 17 7.41746 16.1652 7.82929 15M4.15878 11.1195C4.24921 11.4303 4.37632 11.7255 4.53513 12" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M11.8361 11.7435C11.3257 12.2353 10.453 12.3202 9.70713 11.9008C8.9612 11.4814 8.58031 10.6917 8.73535 10" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static TASKS: Icon = Icon {
    name: "kanban",
    view: 24.0,
    body: r#"<path d="M12 21C15.7497 21 17.6246 21 18.9389 20.0451C19.3634 19.7367 19.7367 19.3634 20.0451 18.9389C21 17.6246 21 15.7497 21 12C21 8.25027 21 6.3754 20.0451 5.06107C19.7367 4.6366 19.3634 4.26331 18.9389 3.95491C17.6246 3 15.7497 3 12 3C8.25027 3 6.3754 3 5.06107 3.95491C4.6366 4.26331 4.26331 4.6366 3.95491 5.06107C3 6.3754 3 8.25027 3 12C3 15.7497 3 17.6246 3.95491 18.9389C4.26331 19.3634 4.6366 19.7367 5.06107 20.0451C6.3754 21 8.25027 21 12 21Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12 7V11M17 7V17M7 7V14" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static PLUGINS: Icon = Icon {
    name: "puzzle",
    view: 24.0,
    body: r#"<path d="M12.828 6.00096C12.9388 5.68791 12.999 5.35099 12.999 5C12.999 3.34315 11.6559 2 9.99904 2C8.34219 2 6.99904 3.34315 6.99904 5C6.99904 5.35099 7.05932 5.68791 7.17008 6.00096C4.88532 6.0093 3.66601 6.09039 2.87772 6.87868C2.08951 7.66689 2.00836 8.88603 2 11.1704C2.31251 11.06 2.64876 11 2.99904 11C4.6559 11 5.99904 12.3431 5.99904 14C5.99904 15.6569 4.6559 17 2.99904 17C2.64876 17 2.31251 16.94 2 16.8296C2.00836 19.114 2.08951 20.3331 2.87772 21.1213C3.66593 21.9095 4.88508 21.9907 7.16941 21.999C7.05908 21.6865 6.99904 21.3503 6.99904 21C6.99904 19.3431 8.34219 18 9.99904 18C11.6559 18 12.999 19.3431 12.999 21C12.999 21.3503 12.939 21.6865 12.8287 21.999C15.113 21.9907 16.3322 21.9095 17.1204 21.1213C17.9086 20.333 17.9897 19.1137 17.9981 16.829C18.3111 16.9397 18.648 17 18.999 17C20.6559 17 21.999 15.6569 21.999 14C21.999 12.3431 20.6559 11 18.999 11C18.648 11 18.3111 11.0603 17.9981 11.171C17.9897 8.88627 17.9086 7.66697 17.1204 6.87868C16.3321 6.09039 15.1128 6.0093 12.828 6.00096Z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static TOOLS: Icon = Icon {
    name: "wrench01",
    view: 24.0,
    body: r#"<path d="M20.3584 13.3567C19.1689 14.546 16.9308 14.4998 13.4992 14.4998C11.2914 14.4998 9.50138 12.7071 9.50024 10.4993C9.50024 7.07001 9.454 4.83065 10.6435 3.64138C11.8329 2.45212 12.3583 2.50027 17.6274 2.50027C18.1366 2.49809 18.3929 3.11389 18.0329 3.47394L15.3199 6.18714C14.6313 6.87582 14.6294 7.99233 15.3181 8.68092C16.0068 9.36952 17.1234 9.36959 17.8122 8.68109L20.5259 5.96855C20.886 5.60859 21.5019 5.86483 21.4997 6.37395C21.4997 11.6422 21.5479 12.1675 20.3584 13.3567Z" stroke="currentColor" stroke-width="1.5"/><path d="M13.5 14.5L7.32842 20.6716C6.22386 21.7761 4.433 21.7761 3.32843 20.6716C2.22386 19.567 2.22386 17.7761 3.32843 16.6716L9.5 10.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M5.50896 18.5H5.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="2"/>"#,
};

/// The file a path chip wears: the drawing the page draws on its own
/// path chips, so both hosts show the same shape on a chip that names a
/// file.
pub static FILE: Icon = Icon {
    name: "file",
    view: 24.0,
    body: r#"<path d="M7 3.5h7L19 8.5v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2v-13a2 2 0 0 1 2-2ZM13.5 4v5h5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static FOLDER: Icon = Icon {
    name: "folder01",
    view: 24.0,
    body: r#"<path d="M8 7H16.75C18.8567 7 19.91 7 20.6667 7.50559C20.9943 7.72447 21.2755 8.00572 21.4944 8.33329C22 9.08996 22 10.1433 22 12.25C22 15.7612 22 17.5167 21.1573 18.7779C20.7926 19.3238 20.3238 19.7926 19.7779 20.1573C18.5167 21 16.7612 21 13.25 21H12C7.28595 21 4.92893 21 3.46447 19.5355C2 18.0711 2 15.714 2 11V7.94427C2 6.1278 2 5.21956 2.38032 4.53806C2.65142 4.05227 3.05227 3.65142 3.53806 3.38032C4.21956 3 5.1278 3 6.94427 3C8.10802 3 8.6899 3 9.19926 3.19101C10.3622 3.62712 10.8418 4.68358 11.3666 5.73313L12 7" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static KNOWLEDGE: Icon = Icon {
    name: "bookopen02",
    view: 24.0,
    body: r#"<path d="M7.99988 4.98096H6C4.11438 4.98096 3.17157 4.98096 2.58579 5.56674C2 6.15253 2 7.09557 2 8.98164V15.8809C2 17.3806 2 18.1304 2.38151 18.6559C2.50511 18.8262 2.6548 18.9758 2.82505 19.0994C3.35059 19.481 4.10006 19.481 5.59901 19.481H8.95053C10.433 19.481 11.7093 20.5273 12 21.981V6.98096C11.7072 6.59051 11.5608 6.39529 11.401 6.22697C10.756 5.5476 9.89308 5.11614 8.96261 5.0078C8.73208 4.98096 8.48802 4.98096 7.99988 4.98096Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12 6.98096V21.981C12.2907 20.5273 13.5671 19.481 15.0495 19.481H18.401C19.8999 19.481 20.6494 19.481 21.1749 19.0994C21.3452 18.9758 21.4949 18.8262 21.6185 18.6559C22 18.1304 22 17.3806 22 15.8809V7.48149C22 7.01648 22 6.78397 21.9616 6.59078C21.8038 5.7974 21.1836 5.1772 20.3902 5.01939C20.197 4.98096 19.9647 4.98096 19.5 4.98096" stroke="currentColor" stroke-linecap="square" stroke-linejoin="round" stroke-width="1.5"/><path d="M12 7.48076C12 7.48076 12.7705 3.2432 17.0165 2.20721C17.829 2.00897 18.2353 1.90985 18.6176 2.21013C19 2.51042 19 3.00053 19 3.98076V14.4808C19 15.3494 19 15.7837 18.7865 16.0556C18.5729 16.3275 18.0541 16.4541 17.0165 16.7072C12.7705 17.7432 12 21.9808 12 21.9808" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static AGENTS: Icon = Icon {
    name: "bot",
    view: 24.0,
    body: r#"<path d="M13 7H11C8.19108 7 6.78661 7 5.77772 7.67412C5.34096 7.96596 4.96596 8.34096 4.67412 8.77772C4 9.78661 4 11.1911 4 14C4 16.8089 4 18.2134 4.67412 19.2223C4.96596 19.659 5.34096 20.034 5.77772 20.3259C6.78661 21 8.19108 21 11 21H13C15.8089 21 17.2134 21 18.2223 20.3259C18.659 20.034 19.034 19.659 19.3259 19.2223C20 18.2134 20 16.8089 20 14C20 11.1911 20 9.78661 19.3259 8.77772C19.034 8.34096 18.659 7.96596 18.2223 7.67412C17.2134 7 15.8089 7 13 7Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M4 14H2" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M10 17H14" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M22 14H20" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M15 11V13" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M9 11V13" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12 7C12 5.11438 12 4.17157 11.4142 3.58579C10.8284 3 9.88562 3 8 3" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static BROWSER: Icon = Icon {
    name: "globe02",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="1.5"/><path d="M8 12C8 18 12 22 12 22C12 22 16 18 16 12C16 6 12 2 12 2C12 2 8 6 8 12Z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.5"/><path d="M21 15H3" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M21 9H3" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static DESK: Icon = Icon {
    name: "desk",
    view: 24.0,
    body: r#"<path d="M3 8H21V12C21 14.357 21 15.5355 20.2678 16.2678C19.5355 17 18.357 17 16 17H8C5.64298 17 4.46447 17 3.73223 16.2678C3 15.5355 3 14.357 3 12V8Z" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M7 6C7 4.11438 7 3.17157 7.58579 2.58579C8.17157 2 9.11438 2 11 2H13C14.8856 2 15.8284 2 16.4142 2.58579C17 3.17157 17 4.11438 17 6V8H7V6Z" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M5 17V22M19 17V22" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M8 17V20M16 17V20" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M2 8L3.81818 8M20.1818 8L22 8" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static PLAY: Icon = Icon {
    name: "play",
    view: 24.0,
    body: r#"<path d="M18.8906 12.846C18.5371 14.189 16.8667 15.138 13.5257 17.0361C10.296 18.8709 8.6812 19.7884 7.37983 19.4196C6.8418 19.2671 6.35159 18.9776 5.95624 18.5787C5 17.6139 5 15.7426 5 12C5 8.2574 5 6.3861 5.95624 5.42132C6.35159 5.02245 6.8418 4.73288 7.37983 4.58042C8.6812 4.21165 10.296 5.12907 13.5257 6.96393C16.8667 8.86197 18.5371 9.811 18.8906 11.154C19.0365 11.7084 19.0365 12.2916 18.8906 12.846Z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static STOP: Icon = Icon {
    name: "stop",
    view: 24.0,
    body: r#"<path d="M4 12C4 8.72077 4 7.08116 4.81382 5.91891C5.1149 5.48891 5.48891 5.1149 5.91891 4.81382C7.08116 4 8.72077 4 12 4C15.2792 4 16.9188 4 18.0811 4.81382C18.5111 5.1149 18.8851 5.48891 19.1862 5.91891C20 7.08116 20 8.72077 20 12C20 15.2792 20 16.9188 19.1862 18.0811C18.8851 18.5111 18.5111 18.8851 18.0811 19.1862C16.9188 20 15.2792 20 12 20C8.72077 20 7.08116 20 5.91891 19.1862C5.48891 18.8851 5.1149 18.5111 4.81382 18.0811C4 16.9188 4 15.2792 4 12Z" stroke="currentColor" stroke-width="1.5"/>"#,
};

pub static TRASH: Icon = Icon {
    name: "delete02",
    view: 24.0,
    body: r#"<path d="M19.5 5.5L18.8803 15.5251C18.7219 18.0864 18.6428 19.3671 18.0008 20.2879C17.6833 20.7431 17.2747 21.1273 16.8007 21.416C15.8421 22 14.559 22 11.9927 22C9.42312 22 8.1383 22 7.17905 21.4149C6.7048 21.1257 6.296 20.7408 5.97868 20.2848C5.33688 19.3626 5.25945 18.0801 5.10461 15.5152L4.5 5.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M3 5.5H21M16.0557 5.5L15.3731 4.09173C14.9196 3.15626 14.6928 2.68852 14.3017 2.39681C14.215 2.3321 14.1231 2.27454 14.027 2.2247C13.5939 2 13.0741 2 12.0345 2C10.9688 2 10.436 2 9.99568 2.23412C9.8981 2.28601 9.80498 2.3459 9.71729 2.41317C9.32164 2.7167 9.10063 3.20155 8.65861 4.17126L8.05292 5.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M9.5 16.5L9.5 10.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M14.5 16.5L14.5 10.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static TICK: Icon = Icon {
    name: "tick01",
    view: 24.0,
    body: r#"<path d="M5 14.5C5 14.5 6.5 14.5 8.5 18C8.5 18 14.0588 8.83333 19 7" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static ANSWER_COPY: Icon = Icon {
    name: "answercopy",
    view: 24.0,
    body: r#"<rect x="9" y="9" width="11" height="11" rx="2.5" stroke="currentColor" stroke-width="1.5"/><path d="M5.5 15H5a1.5 1.5 0 0 1-1.5-1.5v-8A1.5 1.5 0 0 1 5 4h8A1.5 1.5 0 0 1 14.5 5.5V6" stroke="currentColor" stroke-width="1.5"/>"#,
};

pub static CODE_TICK: Icon = Icon {
    name: "codetick",
    view: 24.0,
    body: r#"<path d="M5 12.5l4.5 4.5L19 7" stroke="currentColor" stroke-width="2.1" stroke-linecap="round"/>"#,
};

pub static PAPERCLIP: Icon = Icon {
    name: "paperclip",
    view: 24.0,
    body: r#"<path d="M15 7l-6.2 6.2a2.6 2.6 0 0 0 3.7 3.7L19 10a4.4 4.4 0 0 0-6.2-6.2L6 10.5a6.2 6.2 0 0 0 8.8 8.8l3.4-3.4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static DECK_TEMPLATE: Icon = Icon {
    name: "decktemplate",
    view: 24.0,
    body: r#"<rect x="3" y="4.5" width="18" height="12" rx="2" stroke="currentColor" stroke-width="1.8"/><path d="M8 20.5h8M12 16.5v4M7 9h6M7 12.5h10" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>"#,
};

pub static SEND_UP: Icon = Icon {
    name: "sendup",
    view: 24.0,
    body: r#"<path d="M12 19V5M6.5 10.5 12 5l5.5 5.5" stroke="currentColor" stroke-width="2.25"/>"#,
};

pub static PIN: Icon = Icon {
    name: "pin02",
    view: 24.0,
    body: r#"<path d="M12 16V21" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M8 5.2918C8 5.02079 8 4.88529 8.01312 4.77132C8.1194 3.84789 8.84789 3.1194 9.77133 3.01312C9.88529 3 10.0208 3 10.2918 3H13.7082C13.9792 3 14.1147 3 14.2287 3.01312C15.1521 3.1194 15.8806 3.84789 15.9869 4.77132C16 4.88529 16 5.02079 16 5.2918C16 5.37885 16 5.42237 15.9967 5.46264C15.9708 5.78281 15.7927 6.07104 15.5179 6.2374C15.4834 6.25832 15.4444 6.27779 15.3666 6.31672L15.1055 6.44726C14.7021 6.64897 14.5003 6.74983 14.3681 6.90564C14.26 7.03286 14.1856 7.18509 14.1515 7.34846C14.1097 7.54854 14.1539 7.76968 14.2424 8.21197L15 12H15.3333C15.9533 12 16.2633 12 16.5176 12.0681C17.2078 12.2531 17.7469 12.7922 17.9319 13.4824C18 13.7367 18 14.0467 18 14.6667C18 14.9767 18 15.1317 17.9659 15.2588C17.8735 15.6039 17.6039 15.8735 17.2588 15.9659C17.1317 16 16.9767 16 16.6667 16H7.33333C7.02334 16 6.86835 16 6.74118 15.9659C6.39609 15.8735 6.12654 15.6039 6.03407 15.2588C6 15.1317 6 14.9767 6 14.6667C6 14.0467 6 13.7367 6.06815 13.4824C6.25308 12.7922 6.79218 12.2531 7.48236 12.0681C7.73669 12 8.04669 12 8.66667 12H9L9.75761 8.21197C9.84606 7.76968 9.89029 7.54854 9.84852 7.34846C9.81441 7.18509 9.73995 7.03286 9.63194 6.90564C9.49965 6.74983 9.29794 6.64897 8.89452 6.44726L8.63344 6.31672C8.55558 6.27779 8.51665 6.25832 8.48208 6.2374C8.20731 6.07104 8.02917 5.78281 8.00326 5.46264C8 5.42237 8 5.37885 8 5.2918Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static LAYERS: Icon = Icon {
    name: "layers01",
    view: 24.0,
    body: r#"<path d="M8.64298 3.14559L6.93816 3.93362C4.31272 5.14719 3 5.75397 3 6.75C3 7.74603 4.31272 8.35281 6.93817 9.56638L8.64298 10.3544C10.2952 11.1181 11.1214 11.5 12 11.5C12.8786 11.5 13.7048 11.1181 15.357 10.3544L17.0618 9.56638C19.6873 8.35281 21 7.74603 21 6.75C21 5.75397 19.6873 5.14719 17.0618 3.93362L15.357 3.14559C13.7048 2.38186 12.8786 2 12 2C11.1214 2 10.2952 2.38186 8.64298 3.14559Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M20.788 11.0972C20.9293 11.2959 21 11.5031 21 11.7309C21 12.7127 19.6873 13.3109 17.0618 14.5072L15.357 15.284C13.7048 16.0368 12.8786 16.4133 12 16.4133C11.1214 16.4133 10.2952 16.0368 8.64298 15.284L6.93817 14.5072C4.31272 13.3109 3 12.7127 3 11.7309C3 11.5031 3.07067 11.2959 3.212 11.0972" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M20.3767 16.2661C20.7922 16.5971 21 16.927 21 17.3176C21 18.2995 19.6873 18.8976 17.0618 20.0939L15.357 20.8707C13.7048 21.6236 12.8786 22 12 22C11.1214 22 10.2952 21.6236 8.64298 20.8707L6.93817 20.0939C4.31272 18.8976 3 18.2995 3 17.3176C3 16.927 3.20778 16.5971 3.62334 16.2661" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};
/// Usage: three bars in a rounded square, drawn by the page itself.
pub static USAGE: Icon = Icon {
    name: "usage",
    view: 16.0,
    body: r#"<g fill="none" transform="translate(1.5 1.5)" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 9.5V7.5M6.5 9.5V3.5M9.5 9.5V5.5" /><path d="M0.5 6.5C0.5 3.67157 0.5 2.25736 1.37868 1.37868C2.25736 0.5 3.67157 0.5 6.5 0.5C9.32843 0.5 10.7426 0.5 11.6213 1.37868C12.5 2.25736 12.5 3.67157 12.5 6.5C12.5 9.32843 12.5 10.7426 11.6213 11.6213C10.7426 12.5 9.32843 12.5 6.5 12.5C3.67157 12.5 2.25736 12.5 1.37868 11.6213C0.5 10.7426 0.5 9.32843 0.5 6.5Z" /></g>"#,
};

/// Archive: a lidded box with a handle, drawn by the page itself.
pub static ARCHIVE: Icon = Icon {
    name: "archive",
    view: 16.0,
    body: r#"<g fill="none" transform="translate(2 2)" stroke="currentColor"><path d="M2.8125 0.5H9.1875C9.48961 0.5 9.60467 0.500742 9.69629 0.509766C10.6456 0.603394 11.3966 1.35437 11.4902 2.30371C11.4993 2.39533 11.5 2.51039 11.5 2.8125C11.5 2.99802 11.4993 3.05497 11.4951 3.09766C11.4484 3.57243 11.0724 3.94836 10.5977 3.99512C10.555 3.99929 10.498 4 10.3125 4H1.6875C1.50198 4 1.44503 3.99929 1.40234 3.99512C0.927567 3.94836 0.551644 3.57243 0.504883 3.09766C0.500706 3.05497 0.5 2.99802 0.5 2.8125C0.5 2.51039 0.500742 2.39533 0.509766 2.30371C0.603394 1.35437 1.35437 0.603394 2.30371 0.509766C2.39533 0.500742 2.51039 0.5 2.8125 0.5Z" /><path d="M1 4V7C1 8.88562 1 9.82843 1.58579 10.4142C2.17157 11 3.11438 11 5 11H7C8.88562 11 9.82843 11 10.4142 10.4142C11 9.82843 11 8.88562 11 7V4" /><path stroke-linecap="round" d="M5 7L7 7" /></g>"#,
};

/// Model providers: a cube, drawn by the page itself.
pub static CUBE: Icon = Icon {
    name: "cube",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round"><path transform="translate(1.5 4.5)" d="M6.5 10.5C6.70941 10.5 6.90407 10.4058 7.29341 10.2173L10.4228 8.70271C11.8076 8.03247 12.5 7.69736 12.5 7.16667V0.5M6.5 10.5C6.29059 10.5 6.09593 10.4058 5.70659 10.2173L2.57717 8.7027C1.19239 8.03247 0.5 7.69736 0.5 7.16667V0.5M6.5 10.5V3.83333" /><path transform="translate(1.5 0.5)" d="M5.70659 0.79679C6.09593 0.59893 6.29059 0.5 6.5 0.5C6.70941 0.5 6.90407 0.59893 7.29341 0.79679L10.4228 2.38716C11.8076 3.09091 12.5 3.44278 12.5 4C12.5 4.55722 11.8076 4.90909 10.4228 5.61284L7.29341 7.20321C6.90407 7.40107 6.70941 7.5 6.5 7.5C6.29059 7.5 6.09593 7.40107 5.70659 7.20321L2.57717 5.61284C1.19239 4.90909 0.5 4.55722 0.5 4C0.5 3.44278 1.19239 3.09091 2.57717 2.38716L5.70659 0.79679Z" /></g>"#,
};

/// The agents row: a small robot head with a flame of a crest, drawn by the page itself.
pub static AGENTS_GLYPH: Icon = Icon {
    name: "agents_glyph",
    view: 16.0,
    body: r#"<g fill="none" transform="translate(1.6 0.17)"><path fill="currentColor" d="M6.31035 0.46582C6.87855 0.914637 7.44039 1.52667 7.75371 2.25098C7.86994 2.05417 7.96684 1.85245 8.03984 1.64551L8.26543 1.00586L8.80937 1.41113C9.65798 2.04238 10.4021 3.20917 10.4021 4.32715H9.40215C9.40211 3.78247 9.10594 3.14297 8.67851 2.64941C8.46209 3.03975 8.18782 3.40389 7.86504 3.73535L7.02324 4.59961L7.00664 3.39355C6.9987 2.83307 6.70656 2.27569 6.26152 1.78418C6.22384 1.9168 6.1882 2.04739 6.14824 2.17188C6.02853 2.54471 5.883 2.91364 5.67168 3.23633C5.4557 3.56606 5.17117 3.84829 4.78203 4.04297C4.3972 4.23548 3.94083 4.32715 3.40215 4.32715V3.32715C3.82898 3.32715 4.12309 3.25433 4.33476 3.14844C4.54198 3.04472 4.69998 2.89424 4.83476 2.68848C4.97419 2.4756 5.08735 2.20489 5.19609 1.86621C5.30625 1.52307 5.3992 1.15374 5.51836 0.724609L5.71953 0L6.31035 0.46582Z" /><path fill="currentColor" d="M4.72168 3.33496C4.39981 3.76723 3.97855 4.10734 3.40234 4.3252L3.69336 4.35449C3.5765 4.35986 3.46719 4.36644 3.36426 4.375C2.91215 4.41263 2.62465 4.48262 2.39355 4.59668C1.89751 4.84159 1.49669 5.24413 1.25391 5.74121C1.14079 5.97284 1.07182 6.26049 1.03613 6.71289C1.00003 7.17076 1 7.75405 1 8.57031V10.085C1 10.9046 1.0008 11.4905 1.03711 11.9502C1.07298 12.4042 1.14124 12.6927 1.25488 12.9248C1.49897 13.423 1.90215 13.8262 2.40039 14.0703C2.63246 14.184 2.921 14.2522 3.375 14.2881C3.83466 14.3244 4.42058 14.3252 5.24023 14.3252H7.75977C8.57942 14.3252 9.16534 14.3244 9.625 14.2881C10.079 14.2522 10.3675 14.184 10.5996 14.0703C11.0979 13.8262 11.501 13.423 11.7451 12.9248C11.8588 12.6927 11.927 12.4042 11.9629 11.9502C11.9992 11.4905 12 10.9046 12 10.085V8.57031C12 7.75405 12 7.17076 11.9639 6.71289C11.9282 6.26049 11.8592 5.97284 11.7461 5.74121C11.5033 5.24413 11.1025 4.84159 10.6064 4.59668C10.3753 4.48262 10.0878 4.41263 9.63574 4.375C9.63056 4.37457 9.62533 4.37445 9.62012 4.37402C9.61935 4.13228 9.62012 3.89759 9.62012 3.84668C9.62011 3.68607 9.61165 3.52723 9.59766 3.37109C9.63876 3.37392 9.67918 3.37561 9.71875 3.37891C10.2305 3.42151 10.6592 3.50735 11.0498 3.7002C11.7441 4.04311 12.3057 4.60686 12.6455 5.30273C12.8365 5.69394 12.9196 6.12217 12.96 6.63379C12.9999 7.14011 13 7.76983 13 8.57031V10.085C13 10.8888 13.0001 11.5211 12.96 12.0293C12.9194 12.543 12.8357 12.9729 12.6436 13.3652C12.3018 14.0628 11.7376 14.627 11.04 14.9688C10.6477 15.1609 10.2178 15.2446 9.7041 15.2852C9.19589 15.3253 8.56358 15.3252 7.75977 15.3252H5.24023C4.43642 15.3252 3.80411 15.3253 3.2959 15.2852C2.78221 15.2446 2.35227 15.1609 1.95996 14.9688C1.26244 14.627 0.698163 14.0628 0.356445 13.3652C0.164254 12.9729 0.080639 12.543 0.0400391 12.0293C-0.00011773 11.5211 8.00282e-09 10.8888 8.00282e-09 10.085V8.57031C-1.09254e-07 7.76983 0.000102925 7.14011 0.0400391 6.63379C0.0804164 6.12218 0.16355 5.69394 0.354492 5.30273C0.694312 4.60686 1.25586 4.04312 1.9502 3.7002C2.34079 3.50735 2.76946 3.42151 3.28125 3.37891C3.678 3.3459 4.15047 3.33878 4.72168 3.33496Z" /><path stroke="currentColor" stroke-linecap="round" d="M4.00337 7.75293L5.61976 8.71944C5.64762 8.73609 5.65143 8.77493 5.62736 8.79669L4.24475 10.046" /><path stroke="currentColor" stroke-linecap="round" d="M8.99995 10.0459L9 8.75293L9 7.75293" /></g>"#,
};

/// The permission tiers: a hand for the one that asks, a bolt for the one
/// that decides, an open lock for the one with nothing to decide.
pub static PERM_ASK: Icon = Icon {
    name: "hand",
    view: 24.0,
    body: r#"<path d="M18.5 11.5V8.75C18.5 7.7835 19.2835 7 20.25 7C21.2165 7 22 7.7835 22 8.75V14.8C22 18.7765 18.7764 22 14.8 22H12.0588M8 14L5.61507 11.2176C5.22468 10.7621 4.65476 10.5 4.05489 10.5H3.91898C2.85916 10.5 2 11.3592 2 12.419C2 12.7978 2.11214 13.1682 2.32229 13.4834L5.7812 18.6718C7.16738 20.7511 9.50102 22 12 22" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M18.5 8.5V5.75C18.5 4.7835 17.7165 4 16.75 4C15.7835 4 15 4.7835 15 5.75V10.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M15 10.5V3.75C15 2.7835 14.2165 2 13.25 2C12.2835 2 11.5 2.7835 11.5 3.75V10" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M11.5 10V5.75C11.5 4.7835 10.7165 4 9.75 4C8.7835 4 8 4.7835 8 5.75V14" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static PERM_SMART: Icon = Icon {
    name: "zap",
    view: 24.0,
    body: r#"<path d="M8.62814 12.6736H8.16918C6.68545 12.6736 5.94358 12.6736 5.62736 12.1844C5.31114 11.6953 5.61244 11.0138 6.21504 9.65083L8.02668 5.55323C8.57457 4.314 8.84852 3.69438 9.37997 3.34719C9.91142 3 10.5859 3 11.935 3H14.0244C15.6632 3 16.4826 3 16.7916 3.53535C17.1007 4.0707 16.6942 4.78588 15.8811 6.21623L14.8092 8.10188C14.405 8.81295 14.2029 9.16849 14.2057 9.45952C14.2094 9.83775 14.4105 10.1862 14.7354 10.377C14.9854 10.5239 15.3927 10.5239 16.2074 10.5239C17.2373 10.5239 17.7523 10.5239 18.0205 10.7022C18.3689 10.9338 18.5513 11.3482 18.4874 11.7632C18.4382 12.0826 18.0918 12.4656 17.399 13.2317L11.8639 19.3523C10.7767 20.5545 10.2331 21.1556 9.86807 20.9654C9.50303 20.7751 9.67833 19.9822 10.0289 18.3962L10.7157 15.2896C10.9826 14.082 11.1161 13.4782 10.7951 13.0759C10.4741 12.6736 9.85877 12.6736 8.62814 12.6736Z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static PERM_FULL: Icon = Icon {
    name: "lockopen",
    view: 24.0,
    body: r#"<path d="M13.4955 9H10.4961C8.16128 9 6.99386 9 6.11018 9.47237C5.41244 9.84535 4.84098 10.4169 4.46807 11.1146C3.99578 11.9984 3.99589 13.1658 3.9961 15.5006C3.99632 17.835 3.99643 19.0023 4.46877 19.8858C4.84172 20.5835 5.41317 21.1548 6.11085 21.5277C6.99445 22 8.16166 22 10.4961 22H13.4955C15.8301 22 16.9974 22 17.8811 21.5277C18.5788 21.1548 19.1503 20.5833 19.5232 19.8856C19.9955 19.0019 19.9955 17.8346 19.9955 15.5C19.9955 13.1654 19.9955 11.9981 19.5232 11.1144C19.1503 10.4167 18.5788 9.84525 17.8811 9.47231C16.9974 9 15.8301 9 13.4955 9Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M7.49609 9V6.5C7.49609 4.01472 9.51081 2 11.9961 2C13.9554 2 15.3783 3.25221 15.9961 5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static LIST_VIEW: Icon = Icon {
    name: "listview",
    view: 24.0,
    body: r#"<path d="M2 11.4C2 10.2417 2.24173 10 3.4 10H20.6C21.7583 10 22 10.2417 22 11.4V12.6C22 13.7583 21.7583 14 20.6 14H3.4C2.24173 14 2 13.7583 2 12.6V11.4Z" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M2 3.4C2 2.24173 2.24173 2 3.4 2H20.6C21.7583 2 22 2.24173 22 3.4V4.6C22 5.75827 21.7583 6 20.6 6H3.4C2.24173 6 2 5.75827 2 4.6V3.4Z" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M2 19.4C2 18.2417 2.24173 18 3.4 18H20.6C21.7583 18 22 18.2417 22 19.4V20.6C22 21.7583 21.7583 22 20.6 22H3.4C2.24173 22 2 21.7583 2 20.6V19.4Z" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static SPARKLES: Icon = Icon {
    name: "sparkles",
    view: 24.0,
    body: r#"<path d="M15 2L15.5387 4.39157C15.9957 6.42015 17.5798 8.00431 19.6084 8.46127L22 9L19.6084 9.53873C17.5798 9.99569 15.9957 11.5798 15.5387 13.6084L15 16L14.4613 13.6084C14.0043 11.5798 12.4202 9.99569 10.3916 9.53873L8 9L10.3916 8.46127C12.4201 8.00431 14.0043 6.42015 14.4613 4.39158L15 2Z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.5"/><path d="M7 12L7.38481 13.7083C7.71121 15.1572 8.84275 16.2888 10.2917 16.6152L12 17L10.2917 17.3848C8.84275 17.7112 7.71121 18.8427 7.38481 20.2917L7 22L6.61519 20.2917C6.28879 18.8427 5.15725 17.7112 3.70827 17.3848L2 17L3.70827 16.6152C5.15725 16.2888 6.28879 15.1573 6.61519 13.7083L7 12Z" stroke="currentColor" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static BUBBLE_CHAT: Icon = Icon {
    name: "bubblechat",
    view: 24.0,
    body: r#"<path d="M21.5 12C21.5 17.2467 17.2467 21.5 12 21.5C10.3719 21.5 8.8394 21.0904 7.5 20.3687C5.63177 19.362 4.37462 20.2979 3.26592 20.4658C3.09774 20.4913 2.93024 20.4302 2.80997 20.31C2.62741 20.1274 2.59266 19.8451 2.6935 19.6074C3.12865 18.5818 3.5282 16.6382 2.98341 15C2.6698 14.057 2.5 13.0483 2.5 12C2.5 6.75329 6.75329 2.5 12 2.5C17.2467 2.5 21.5 6.75329 21.5 12Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12.1257 12H12.0007M8.125 12H8M16.125 12H16M12.2507 12C12.2507 12.1381 12.1388 12.25 12.0007 12.25C11.8627 12.25 11.7507 12.1381 11.7507 12C11.7507 11.8619 11.8627 11.75 12.0007 11.75C12.1388 11.75 12.2507 11.8619 12.2507 12ZM8.25 12C8.25 12.1381 8.13807 12.25 8 12.25C7.86193 12.25 7.75 12.1381 7.75 12C7.75 11.8619 7.86193 11.75 8 11.75C8.13807 11.75 8.25 11.8619 8.25 12ZM16.25 12C16.25 12.1381 16.1381 12.25 16 12.25C15.8619 12.25 15.75 12.1381 15.75 12C15.75 11.8619 15.8619 11.75 16 11.75C16.1381 11.75 16.25 11.8619 16.25 12Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static LOADING: Icon = Icon {
    name: "loading03",
    view: 24.0,
    body: r#"<path d="M12 3V6" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M12 18V21" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M21 12L18 12" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M6 12L3 12" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M18.3635 5.63672L16.2422 7.75804" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M7.75804 16.2422L5.63672 18.3635" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M18.3635 18.3635L16.2422 16.2422" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M7.75804 7.75804L5.63672 5.63672" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static ALERT: Icon = Icon {
    name: "alert02",
    view: 24.0,
    body: r#"<path d="M13.9248 21H10.0752C5.44476 21 3.12955 21 2.27636 19.4939C1.42317 17.9879 2.60736 15.9914 4.97574 11.9985L6.90057 8.75333C9.17559 4.91778 10.3131 3 12 3C13.6869 3 14.8244 4.91777 17.0994 8.75332L19.0243 11.9985C21.3926 15.9914 22.5768 17.9879 21.7236 19.4939C20.8704 21 18.5552 21 13.9248 21Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12 9V13" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12.125 16.75H12M12.25 16.75C12.25 16.8881 12.1381 17 12 17C11.8619 17 11.75 16.8881 11.75 16.75C11.75 16.6119 11.8619 16.5 12 16.5C12.1381 16.5 12.25 16.6119 12.25 16.75Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static ALERT_CIRCLE: Icon = Icon {
    name: "alertcircle",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12 8V12" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M12.125 15.75H12M12.25 15.75C12.25 15.8881 12.1381 16 12 16C11.8619 16 11.75 15.8881 11.75 15.75C11.75 15.6119 11.8619 15.5 12 15.5C12.1381 15.5 12.25 15.6119 12.25 15.75Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static TICK_02: Icon = Icon {
    name: "tick02",
    view: 24.0,
    body: r#"<path d="M5 14L8.5 17.5L19 6.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static CHECK: Icon = Icon {
    name: "check",
    view: 24.0,
    body: r#"<path d="M5 13.2592L7.58583 15.9568C8.2525 16.6523 8.58583 17 9.00004 17C9.41425 17 9.74759 16.6523 10.4143 15.9568L19 7" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static MORE_VERTICAL: Icon = Icon {
    name: "morevertical",
    view: 24.0,
    body: r#"<path d="M11.9967 12.5V12M11.9967 6.5V6M11.9967 18.5V18M12.9967 12.5C12.9967 11.9477 12.549 11.5 11.9967 11.5C11.4444 11.5 10.9967 11.9477 10.9967 12.5C10.9967 13.0523 11.4444 13.5 11.9967 13.5C12.549 13.5 12.9967 13.0523 12.9967 12.5ZM12.9967 6.5C12.9967 5.94772 12.549 5.5 11.9967 5.5C11.4444 5.5 10.9967 5.94772 10.9967 6.5C10.9967 7.05228 11.4444 7.5 11.9967 7.5C12.549 7.5 12.9967 7.05228 12.9967 6.5ZM12.9967 18.5C12.9967 17.9477 12.549 17.5 11.9967 17.5C11.4444 17.5 10.9967 17.9477 10.9967 18.5C10.9967 19.0523 11.4444 19.5 11.9967 19.5C12.549 19.5 12.9967 19.0523 12.9967 18.5Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static PENCIL_EDIT: Icon = Icon {
    name: "penciledit01",
    view: 24.0,
    body: r#"<path d="M15.2141 5.98239L16.6158 4.58063C17.39 3.80646 18.6452 3.80646 19.4194 4.58063C20.1935 5.3548 20.1935 6.60998 19.4194 7.38415L18.0176 8.78591M15.2141 5.98239L6.98023 14.2163C5.93493 15.2616 5.41226 15.7842 5.05637 16.4211C4.70047 17.058 4.3424 18.5619 4 20C5.43809 19.6576 6.94199 19.2995 7.57889 18.9436C8.21579 18.5877 8.73844 18.0651 9.78375 17.0198L18.0176 8.78591M15.2141 5.98239L18.0176 8.78591" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M11 20H17" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static ARROW_UP_01: Icon = Icon {
    name: "arrowup01",
    view: 24.0,
    body: r#"<path d="M17.9998 15C17.9998 15 13.5809 9.00001 11.9998 9C10.4187 8.99999 5.99985 15 5.99985 15" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static ARROW_UP_RIGHT: Icon = Icon {
    name: "arrowupright01",
    view: 24.0,
    body: r#"<path d="M9 6.65032C9 6.65032 15.9383 6.10759 16.9154 7.08463C17.8924 8.06167 17.3496 15 17.3496 15M16.5 7.5L6.5 17.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static ARROW_RIGHT_02: Icon = Icon {
    name: "arrowright02",
    view: 24.0,
    body: r#"<path d="M18.5 12L4.99997 12" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M13 18C13 18 19 13.5811 19 12C19 10.4188 13 6 13 6" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static ARROW_TURN_BACKWARD: Icon = Icon {
    name: "arrowturnbackward",
    view: 24.0,
    body: r#"<path d="M11 6H15.5C17.9853 6 20 8.01472 20 10.5C20 12.9853 17.9853 15 15.5 15H4" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M6.99998 12C6.99998 12 4.00001 14.2095 4 15C3.99999 15.7906 7 18 7 18" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static AI_SEARCH: Icon = Icon {
    name: "aisearch02",
    view: 24.0,
    body: r#"<path d="M16.0001 16.5L20 20.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M18 11.5C18 15.366 14.866 18.5 11 18.5C7.13401 18.5 4 15.366 4 11.5C4 7.63404 7.13401 4.50003 11 4.50003" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M15.5 3.50003L15.7579 4.19706C16.0961 5.11105 16.2652 5.56805 16.5986 5.90142C16.932 6.2348 17.389 6.4039 18.303 6.74211L19 7.00003L18.303 7.25795C17.389 7.59616 16.932 7.76527 16.5986 8.09864C16.2652 8.43201 16.0961 8.88901 15.7579 9.803L15.5 10.5L15.2421 9.803C14.9039 8.88901 14.7348 8.43201 14.4014 8.09864C14.068 7.76527 13.611 7.59616 12.697 7.25795L12 7.00003L12.697 6.74211C13.611 6.4039 14.068 6.2348 14.4014 5.90142C14.7348 5.56805 14.9039 5.11105 15.2421 4.19706L15.5 3.50003Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static AI_CONTENT: Icon = Icon {
    name: "aicontentgenerator01",
    view: 24.0,
    body: r#"<path d="M11 21H10C6.22876 21 4.34315 21 3.17157 19.8284C2 18.6569 2 16.7712 2 13V10C2 6.22876 2 4.34315 3.17157 3.17157C4.34315 2 6.22876 2 10 2H12C15.7712 2 17.6569 2 18.8284 3.17157C20 4.34315 20 6.22876 20 10V10.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M17.4069 14.4036C17.6192 13.8655 18.3808 13.8655 18.5931 14.4036L18.6298 14.4969C19.1482 15.8113 20.1887 16.8518 21.5031 17.3702L21.5964 17.4069C22.1345 17.6192 22.1345 18.3808 21.5964 18.5931L21.5031 18.6298C20.1887 19.1482 19.1482 20.1887 18.6298 21.5031L18.5931 21.5964C18.3808 22.1345 17.6192 22.1345 17.4069 21.5964L17.3702 21.5031C16.8518 20.1887 15.8113 19.1482 14.4969 18.6298L14.4036 18.5931C13.8655 18.3808 13.8655 17.6192 14.4036 17.4069L14.4969 17.3702C15.8113 16.8518 16.8518 15.8113 17.3702 14.4969L17.4069 14.4036Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M7 7H15M7 11.5H15M7 16H11" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static DOCUMENT_CODE: Icon = Icon {
    name: "documentcode",
    view: 24.0,
    body: r#"<path d="M18 16L19.8398 17.5858C20.6133 18.2525 21 18.5858 21 19C21 19.4142 20.6133 19.7475 19.8398 20.4142L18 22" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M14 16L12.1602 17.5858C11.3867 18.2525 11 18.5858 11 19C11 19.4142 11.3867 19.7475 12.1602 20.4142L14 22" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M20 13.0032L20 7.8199C20 6.12616 20 5.27929 19.732 4.60291C19.3013 3.51555 18.3902 2.65784 17.2352 2.25228C16.5168 2 15.6173 2 13.8182 2C10.6698 2 9.09563 2 7.83836 2.44148C5.81714 3.15122 4.22281 4.6522 3.46894 6.55509C3 7.73875 3 9.22077 3 12.1848L3 14.731C3 17.8013 3 19.3364 3.8477 20.4025C4.09058 20.708 4.37862 20.9792 4.70307 21.2078C5.61506 21.8506 6.85019 21.9757 9 22" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M3 12C3 10.159 4.49238 8.66667 6.33333 8.66667C6.99912 8.66667 7.78404 8.78333 8.43137 8.60988C9.00652 8.45576 9.45576 8.00652 9.60988 7.43136C9.78333 6.78404 9.66667 5.99912 9.66667 5.33333C9.66667 3.49238 11.1591 2 13 2" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static FILE_01: Icon = Icon {
    name: "file01",
    view: 24.0,
    body: r#"<path d="M8 7L16 7" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M8 11L12 11" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M13 21.5V21C13 18.1716 13 16.7574 13.8787 15.8787C14.7574 15 16.1716 15 19 15H19.5M20 13.3431V10C20 6.22876 20 4.34315 18.8284 3.17157C17.6569 2 15.7712 2 12 2C8.22877 2 6.34315 2 5.17157 3.17157C4 4.34314 4 6.22876 4 10L4 14.5442C4 17.7892 4 19.4117 4.88607 20.5107C5.06508 20.7327 5.26731 20.9349 5.48933 21.1139C6.58831 22 8.21082 22 11.4558 22C12.1614 22 12.5141 22 12.8372 21.886C12.9044 21.8623 12.9702 21.835 13.0345 21.8043C13.3436 21.6564 13.593 21.407 14.0919 20.9081L18.8284 16.1716C19.4065 15.5935 19.6955 15.3045 19.8478 14.9369C20 14.5694 20 14.1606 20 13.3431Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static FILE_IMPORT: Icon = Icon {
    name: "fileimport",
    view: 24.0,
    body: r#"<path d="M20 15.0057V10.6606C20 9.84276 20 9.43383 19.8478 9.06613C19.6955 8.69843 19.4065 8.40927 18.8284 7.83096L14.0919 3.09236C13.593 2.59325 13.3436 2.3437 13.0345 2.19583C12.9702 2.16508 12.9044 2.13778 12.8372 2.11406C12.5141 2 12.1614 2 11.4558 2C8.21082 2 6.58831 2 5.48933 2.88646C5.26731 3.06554 5.06508 3.26787 4.88607 3.48998C4 4.58943 4 6.21265 4 9.45908V14.0052C4 17.7781 4 19.6645 5.17157 20.8366C6.11466 21.7801 7.52043 21.9641 10 22M13 2.50022V3.00043C13 5.83009 13 7.24492 13.8787 8.12398C14.7574 9.00304 16.1716 9.00304 19 9.00304H19.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M15 22C14.3932 21.4102 12 19.8403 12 19C12 18.1597 14.3932 16.5898 15 16M13 19H20" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static HARD_DRIVE: Icon = Icon {
    name: "harddrive",
    view: 24.0,
    body: r#"<path d="M20.7104 8.70122L21.9186 12.7288C21.9578 12.8592 21.9773 12.9244 21.9879 12.9914L21.9908 13.0118C22 13.079 22 13.147 22 13.2831C22 16.7797 22 18.528 20.9812 19.6669C20.8824 19.7774 20.7774 19.8824 20.6669 19.9812C19.528 21 17.7797 21 14.2831 21H9.71685C6.22026 21 4.47197 21 3.33311 19.9812C3.22259 19.8824 3.11765 19.7774 3.01877 19.6669C2 18.528 2 16.7797 2 13.2831C2 13.147 2 13.079 2.00915 13.0118L2.01215 12.9914C2.02269 12.9244 2.04225 12.8592 2.08136 12.7288L3.28963 8.70122C4.11355 5.95484 4.5255 4.58166 5.5884 3.79083C6.6513 3 8.08495 3 10.9522 3H13.0478C15.9151 3 17.3487 3 18.4116 3.79083C19.4745 4.58166 19.8865 5.95484 20.7104 8.70122Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M2 13H22" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M18.125 17H18M14.125 17H14M18.25 17C18.25 17.1381 18.1381 17.25 18 17.25C17.8619 17.25 17.75 17.1381 17.75 17C17.75 16.8619 17.8619 16.75 18 16.75C18.1381 16.75 18.25 16.8619 18.25 17ZM14.25 17C14.25 17.1381 14.1381 17.25 14 17.25C13.8619 17.25 13.75 17.1381 13.75 17C13.75 16.8619 13.8619 16.75 14 16.75C14.1381 16.75 14.25 16.8619 14.25 17Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static HOME: Icon = Icon {
    name: "home01",
    view: 24.0,
    body: r#"<path d="M3 11.9896V14.5C3 17.7998 3 19.4497 4.02513 20.4749C5.05025 21.5 6.70017 21.5 10 21.5H14C17.2998 21.5 18.9497 21.5 19.9749 20.4749C21 19.4497 21 17.7998 21 14.5V11.9896C21 10.3083 21 9.46773 20.6441 8.74005C20.2882 8.01237 19.6247 7.49628 18.2976 6.46411L16.2976 4.90855C14.2331 3.30285 13.2009 2.5 12 2.5C10.7991 2.5 9.76689 3.30285 7.70242 4.90855L5.70241 6.46411C4.37533 7.49628 3.71179 8.01237 3.3559 8.74005C3 9.46773 3 10.3083 3 11.9896Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static IMAGE: Icon = Icon {
    name: "image02",
    view: 24.0,
    body: r#"<path d="M3 16L7.46967 11.5303C7.80923 11.1908 8.26978 11 8.75 11C9.23022 11 9.69077 11.1908 10.0303 11.5303L14 15.5M15.5 17L14 15.5M21 16L18.5303 13.5303C18.1908 13.1908 17.7302 13 17.25 13C16.7698 13 16.3092 13.1908 15.9697 13.5303L14 15.5" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M15.5 8C15.7761 8 16 7.77614 16 7.5C16 7.22386 15.7761 7 15.5 7M15.5 8C15.2239 8 15 7.77614 15 7.5C15 7.22386 15.2239 7 15.5 7M15.5 8V7" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M3.69797 19.7472C2.5 18.3446 2.5 16.2297 2.5 12C2.5 7.77027 2.5 5.6554 3.69797 4.25276C3.86808 4.05358 4.05358 3.86808 4.25276 3.69797C5.6554 2.5 7.77027 2.5 12 2.5C16.2297 2.5 18.3446 2.5 19.7472 3.69797C19.9464 3.86808 20.1319 4.05358 20.302 4.25276C21.5 5.6554 21.5 7.77027 21.5 12C21.5 16.2297 21.5 18.3446 20.302 19.7472C20.1319 19.9464 19.9464 20.1319 19.7472 20.302C18.3446 21.5 16.2297 21.5 12 21.5C7.77027 21.5 5.6554 21.5 4.25276 20.302C4.05358 20.1319 3.86808 19.9464 3.69797 19.7472Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static INTERNET: Icon = Icon {
    name: "internet",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="10" stroke="currentColor" stroke-width="1.5"/><ellipse cx="12" cy="12" rx="4" ry="10" stroke="currentColor" stroke-width="1.5"/><path d="M2 12H22" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static LIST_BULLET: Icon = Icon {
    name: "lefttorightlistbullet",
    view: 24.0,
    body: r#"<path d="M8 5.5L20 5.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M8 12.5L20 12.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M8 19.5L20 19.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M4.375 5.5H4.25M4.5 5.5C4.5 5.63807 4.38807 5.75 4.25 5.75C4.11193 5.75 4 5.63807 4 5.5C4 5.36193 4.11193 5.25 4.25 5.25C4.38807 5.25 4.5 5.36193 4.5 5.5Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M4.375 12.5H4.25M4.5 12.5C4.5 12.6381 4.38807 12.75 4.25 12.75C4.11193 12.75 4 12.6381 4 12.5C4 12.3619 4.11193 12.25 4.25 12.25C4.38807 12.25 4.5 12.3619 4.5 12.5Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M4.375 19.5H4.25M4.5 19.5C4.5 19.6381 4.38807 19.75 4.25 19.75C4.11193 19.75 4 19.6381 4 19.5C4 19.3619 4.11193 19.25 4.25 19.25C4.38807 19.25 4.5 19.3619 4.5 19.5Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static LINK_SQUARE: Icon = Icon {
    name: "linksquare02",
    view: 24.0,
    body: r#"<path d="M11.0991 3.00012C7.45013 3.00669 5.53932 3.09629 4.31817 4.31764C3.00034 5.63568 3.00034 7.75704 3.00034 11.9997C3.00034 16.2424 3.00034 18.3638 4.31817 19.6818C5.63599 20.9999 7.75701 20.9999 11.9991 20.9999C16.241 20.9999 18.3621 20.9999 19.6799 19.6818C20.901 18.4605 20.9906 16.5493 20.9972 12.8998" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M20.556 3.49612L11.0487 13.0586M20.556 3.49612C20.062 3.00151 16.7343 3.04761 16.0308 3.05762M20.556 3.49612C21.05 3.99074 21.0039 7.32273 20.9939 8.02714" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static VIDEO: Icon = Icon {
    name: "video01",
    view: 24.0,
    body: r#"<path d="M2 11C2 7.70017 2 6.05025 3.02513 5.02513C4.05025 4 5.70017 4 9 4H10C13.2998 4 14.9497 4 15.9749 5.02513C17 6.05025 17 7.70017 17 11V13C17 16.2998 17 17.9497 15.9749 18.9749C14.9497 20 13.2998 20 10 20H9C5.70017 20 4.05025 20 3.02513 18.9749C2 17.9497 2 16.2998 2 13V11Z" stroke="currentColor" stroke-width="1.5"/><path d="M17 8.90585L17.1259 8.80196C19.2417 7.05623 20.2996 6.18336 21.1498 6.60482C22 7.02628 22 8.42355 22 11.2181V12.7819C22 15.5765 22 16.9737 21.1498 17.3952C20.2996 17.8166 19.2417 16.9438 17.1259 15.198L17 15.0941" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><circle cx="11.5" cy="9.5" r="1.5" stroke="currentColor" stroke-width="1.5"/>"#,
};

pub static VOLUME_HIGH: Icon = Icon {
    name: "volumehigh",
    view: 24.0,
    body: r#"<path d="M14 14.8135V9.18646C14 6.04126 14 4.46866 13.0747 4.0773C12.1494 3.68593 11.0603 4.79793 8.88232 7.02192C7.75439 8.17365 7.11085 8.42869 5.50604 8.42869C4.10257 8.42869 3.40084 8.42869 2.89675 8.77262C1.85035 9.48655 2.00852 10.882 2.00852 12C2.00852 13.118 1.85035 14.5134 2.89675 15.2274C3.40084 15.5713 4.10257 15.5713 5.50604 15.5713C7.11085 15.5713 7.75439 15.8264 8.88232 16.9781C11.0603 19.2021 12.1494 20.3141 13.0747 19.9227C14 19.5313 14 17.9587 14 14.8135Z" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M17 9C17.6254 9.81968 18 10.8634 18 12C18 13.1366 17.6254 14.1803 17 15" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/><path d="M20 7C21.2508 8.36613 22 10.1057 22 12C22 13.8943 21.2508 15.6339 20 17" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static RAIL_TOGGLE: Icon = Icon {
    name: "layoutalignleft",
    view: 24.0,
    body: r#"<rect x="3" y="4" width="18" height="16" rx="3" stroke="currentColor" stroke-width="1.5"/><path d="M9 4V20" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/><path d="M5.5 8H6.5M5.5 11.5H6.5M5.5 15H6.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static TRAJECTORY: Icon = Icon {
    name: "trajectory",
    view: 24.0,
    body: r#"<path d="M4 6.5H11M7.5 12H17M11 17.5H20" stroke="currentColor" stroke-linecap="round" stroke-linejoin="round" stroke-width="1.5"/>"#,
};

pub static DIFF: Icon = Icon {
    name: "diff",
    view: 24.0,
    body: r#"<rect x="4" y="4" width="16" height="16" rx="3" stroke="currentColor" stroke-width="1.5"/><path d="M12 8.5V15.5M8.5 12H15.5" stroke="currentColor" stroke-linecap="round" stroke-width="1.5"/>"#,
};

pub static WS_TOGGLE: Icon = Icon {
    name: "workspacetoggle",
    view: 24.0,
    body: r#"<rect x="3.5" y="4.5" width="17" height="15" rx="2.5" stroke="currentColor" stroke-width="1.8"/><path d="M14.5 4.5V19.5" stroke="currentColor" stroke-width="1.8"/>"#,
};

pub static CHEVRON_LEFT: Icon = Icon {
    name: "chevronleft",
    view: 24.0,
    body: r#"<path d="M14.5 6.5 9 12l5.5 5.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static LOCK: Icon = Icon {
    name: "lock",
    view: 24.0,
    body: r#"<path d="M8 11V8a4 4 0 0 1 8 0v3M6 11h12v9H6z" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static INSECURE: Icon = Icon {
    name: "insecure",
    view: 24.0,
    body: r#"<path d="M12 5v8M12 17.5v.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round"/>"#,
};

pub static POPOUT: Icon = Icon {
    name: "popout",
    view: 24.0,
    body: r#"<path d="M9 5H5v14h14v-4M14 4h6v6M20 4l-9 9" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static PACKAGE: Icon = Icon {
    name: "package",
    view: 24.0,
    body: r#"<path d="M3.5 8.5 12 4l8.5 4.5v7L12 20l-8.5-4.5z" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/><path d="M3.5 8.5 12 13l8.5-4.5M12 13v7" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static BOT: Icon = Icon {
    name: "bot",
    view: 24.0,
    body: r#"<rect x="5" y="7" width="14" height="11" rx="3" stroke="currentColor" stroke-width="1.8"/><path d="M9 12h.01M15 12h.01M12 7V4M9 18v2M15 18v2" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The model capability and kind glyphs shared by every list that offers models.
pub static TAG_TEXT: Icon = Icon {
    name: "mtag-text",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3.4 4.2V3h9.2v1.2" /><path d="M8 3v10M5.9 13h4.2" /></g>"#,
};

pub static TAG_REASONING: Icon = Icon {
    name: "mtag-reasoning",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M8 2.2l1.15 3.15L12.3 6.5 9.15 7.65 8 10.8 6.85 7.65 3.7 6.5l3.15-1.15z" /><path d="M12.2 10.4l.5 1.3 1.3.5-1.3.5-.5 1.3-.5-1.3-1.3-.5 1.3-.5z" /></g>"#,
};

pub static TAG_FUNCTION_CALL: Icon = Icon {
    name: "mtag-function-call",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M10.4 2.3a3.4 3.4 0 0 0-3.2 4.4l-4.5 4.5a1.6 1.6 0 0 0 2.3 2.3l4.5-4.5a3.4 3.4 0 0 0 4.4-3.2l-2.2 2.2-2-.5-.5-2z" /></g>"#,
};

pub static TAG_STRUCTURED_OUTPUT: Icon = Icon {
    name: "mtag-structured-output",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2.6" y="3" width="10.8" height="10" rx="2" /><path d="M5.2 6.2h5.6M5.2 8.5h5.6M5.2 10.8h3.2" /></g>"#,
};

pub static TAG_IMAGE_RECOGNITION: Icon = Icon {
    name: "mtag-image-recognition",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2.4" y="3.4" width="11.2" height="9.2" rx="1.8" /><path d="M2.9 10.6l2.7-2.5 2.3 2.1 2.1-1.9 2.9 2.6" /><circle cx="10.4" cy="6.2" r="1" /></g>"#,
};

pub static TAG_AUDIO_RECOGNITION: Icon = Icon {
    name: "mtag-audio-recognition",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="6.2" y="2.3" width="3.6" height="7" rx="1.8" /><path d="M4 7.6a4 4 0 0 0 8 0M8 11.6v2.1" /></g>"#,
};

pub static TAG_VIDEO_RECOGNITION: Icon = Icon {
    name: "mtag-video-recognition",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2.4" y="3.6" width="11.2" height="8.8" rx="1.8" /><path d="M6.7 6.4l3.5 1.6-3.5 1.6z" /></g>"#,
};

pub static TAG_FILE_INPUT: Icon = Icon {
    name: "mtag-file-input",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M4.2 2.6h4.4l3.2 3.2v7.6H4.2z" /><path d="M8.6 2.6v3.2h3.2" /></g>"#,
};

pub static TAG_IMAGE_GENERATION: Icon = Icon {
    name: "mtag-image-generation",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2.4" y="3.4" width="8.6" height="8.6" rx="1.8" /><path d="M2.9 10.2l2.3-2.2 2 1.8 1.6-1.5 2.2 2" /><path d="M12.4 2l.6 1.6 1.6.6-1.6.6-.6 1.6-.6-1.6-1.6-.6 1.6-.6z" /></g>"#,
};

pub static TAG_AUDIO_GENERATION: Icon = Icon {
    name: "mtag-audio-generation",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6.4h2.2L8.4 4v8L5.2 9.6H3z" /><path d="M10.6 6a3 3 0 0 1 0 4M12.6 4.4a5.4 5.4 0 0 1 0 7.2" /></g>"#,
};

pub static TAG_VIDEO_GENERATION: Icon = Icon {
    name: "mtag-video-generation",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2.4" y="3.8" width="8.6" height="8.4" rx="1.8" /><path d="M6 6.6l2.6 1.4L6 9.4z" /><path d="M12.6 2.2l.55 1.5 1.5.55-1.5.55-.55 1.5-.55-1.5-1.5-.55 1.5-.55z" /></g>"#,
};

pub static TAG_EMBEDDING: Icon = Icon {
    name: "mtag-embedding",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M3 13L13 3" /><path d="M9.4 3H13v3.6" /><circle cx="4.2" cy="6" r="1" /><circle cx="7" cy="11.4" r="1" /></g>"#,
};

pub static TAG_RERANK: Icon = Icon {
    name: "mtag-rerank",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12.8V3.6M5 3.6L3 5.8M5 3.6l2 2.2" /><path d="M11 3.2v9.2M11 12.4l2-2.2M11 12.4l-2-2.2" /></g>"#,
};

pub static TAG_COMPUTER_USE: Icon = Icon {
    name: "mtag-computer-use",
    view: 16.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"><rect x="2.2" y="3.2" width="11.6" height="7.6" rx="1.6" /><path d="M6.4 13.2h3.2M8 10.8v2.4" /></g>"#,
};

#[cfg(test)]
mod tests {
    use super::*;

    fn all() -> Vec<(&'static str, &'static Icon)> {
        vec![
            ("expand_pane", &EXPAND_PANE),
            ("restore_pane", &RESTORE_PANE),
            ("settings", &SETTINGS),
            ("model_settings", &MODEL_SETTINGS),
            ("gear", &GEAR),
            ("clock", &CLOCK),
            ("info", &INFO),
            ("plug", &PLUG),
            ("exchange", &EXCHANGE),
            ("plus", &PLUS),
            ("search", &SEARCH),
            ("close", &CLOSE),
            ("reload", &RELOAD),
            ("download", &DOWNLOAD),
            ("more", &MORE),
            ("copy", &COPY),
            ("answer_copy", &ANSWER_COPY),
            ("code_tick", &CODE_TICK),
            ("paperclip", &PAPERCLIP),
            ("deck_template", &DECK_TEMPLATE),
            ("send_up", &SEND_UP),
            ("branch", &BRANCH),
            ("chevron_down", &CHEVRON_DOWN),
            ("arrow_down", &ARROW_DOWN),
            ("arrow_up", &ARROW_UP),
            ("arrow_right", &ARROW_RIGHT),
            ("sessions", &SESSIONS),
            ("memory", &MEMORY),
            ("tasks", &TASKS),
            ("plugins", &PLUGINS),
            ("tools", &TOOLS),
            ("file", &FILE),
            ("folder", &FOLDER),
            ("knowledge", &KNOWLEDGE),
            ("agents", &AGENTS),
            ("browser", &BROWSER),
            ("desk", &DESK),
            ("play", &PLAY),
            ("stop", &STOP),
            ("trash", &TRASH),
            ("tick", &TICK),
            ("pin", &PIN),
            ("layers", &LAYERS),
            ("usage", &USAGE),
            ("archive", &ARCHIVE),
            ("cube", &CUBE),
            ("agents_glyph", &AGENTS_GLYPH),
            ("perm_ask", &PERM_ASK),
            ("perm_smart", &PERM_SMART),
            ("perm_full", &PERM_FULL),
            ("list_view", &LIST_VIEW),
            ("sparkles", &SPARKLES),
            ("bubble_chat", &BUBBLE_CHAT),
            ("loading", &LOADING),
            ("alert", &ALERT),
            ("alert_circle", &ALERT_CIRCLE),
            ("tick_02", &TICK_02),
            ("check", &CHECK),
            ("more_vertical", &MORE_VERTICAL),
            ("pencil_edit", &PENCIL_EDIT),
            ("arrow_up_01", &ARROW_UP_01),
            ("arrow_up_right", &ARROW_UP_RIGHT),
            ("arrow_right_02", &ARROW_RIGHT_02),
            ("arrow_turn_backward", &ARROW_TURN_BACKWARD),
            ("ai_search", &AI_SEARCH),
            ("ai_content", &AI_CONTENT),
            ("document_code", &DOCUMENT_CODE),
            ("file_01", &FILE_01),
            ("file_import", &FILE_IMPORT),
            ("hard_drive", &HARD_DRIVE),
            ("home", &HOME),
            ("image", &IMAGE),
            ("internet", &INTERNET),
            ("list_bullet", &LIST_BULLET),
            ("link_square", &LINK_SQUARE),
            ("video", &VIDEO),
            ("volume_high", &VOLUME_HIGH),
            ("rail_toggle", &RAIL_TOGGLE),
            ("trajectory", &TRAJECTORY),
            ("diff", &DIFF),
            ("ws_toggle", &WS_TOGGLE),
            ("chevron_left", &CHEVRON_LEFT),
            ("lock", &LOCK),
            ("insecure", &INSECURE),
            ("popout", &POPOUT),
            ("package", &PACKAGE),
            ("bot", &BOT),
            ("tag_text", &TAG_TEXT),
            ("tag_reasoning", &TAG_REASONING),
            ("tag_function_call", &TAG_FUNCTION_CALL),
            ("tag_structured_output", &TAG_STRUCTURED_OUTPUT),
            ("tag_image_recognition", &TAG_IMAGE_RECOGNITION),
            ("tag_audio_recognition", &TAG_AUDIO_RECOGNITION),
            ("tag_video_recognition", &TAG_VIDEO_RECOGNITION),
            ("tag_file_input", &TAG_FILE_INPUT),
            ("tag_image_generation", &TAG_IMAGE_GENERATION),
            ("tag_audio_generation", &TAG_AUDIO_GENERATION),
            ("tag_video_generation", &TAG_VIDEO_GENERATION),
            ("tag_embedding", &TAG_EMBEDDING),
            ("tag_rerank", &TAG_RERANK),
            ("tag_computer_use", &TAG_COMPUTER_USE),
            ("eye", &EYE),
            ("eye_off", &EYE_OFF),
            ("filter", &FILTER),
            ("open_path", &OPEN_PATH),
            ("fold_chevron", &FOLD_CHEVRON),
            ("fold_chevron_open", &FOLD_CHEVRON_OPEN),
            ("tier_bars", &TIER_BARS),
            ("effort_bulb", &EFFORT_BULB),
            ("help_ring", &HELP_RING),
            ("task_file_doc", &TASK_FILE_DOC),
            ("task_file_diff", &TASK_FILE_DIFF),
            ("chip_chev", &CHIP_CHEV),
        ]
    }

    #[test]
    fn every_glyph_draws_something() {
        for (name, icon) in all() {
            assert!(!icon.body.is_empty(), "{name} has no body");
            assert!(icon.view > 0.0, "{name} has no view box");
        }
    }

    #[test]
    fn every_glyph_takes_the_element_colour() {
        for (name, icon) in all() {
            assert!(
                icon.body.contains("currentColor"),
                "{name} does not take the element colour"
            );
        }
    }

    #[test]
    fn glyph_names_are_unique() {
        let mut names: Vec<&str> = all().iter().map(|(name, _)| *name).collect();
        names.sort_unstable();
        let count = names.len();
        names.dedup();
        assert_eq!(count, names.len(), "two glyphs share a name");
    }
}

pub static STAR: Icon = Icon {
    name: "star",
    view: 24.0,
    body: r#"<path d="M12 3.5L14.6 8.8L20.5 9.6L16.2 13.8L17.2 19.7L12 16.9L6.8 19.7L7.8 13.8L3.5 9.6L9.4 8.8L12 3.5Z" stroke="currentColor" stroke-width="1.5" stroke-linejoin="round"/>"#,
};

pub static RETRY: Icon = Icon {
    name: "retry",
    view: 24.0,
    body: r#"<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3M19.5 4.5v4h-4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static REFRESH: Icon = Icon {
    name: "refresh",
    view: 24.0,
    body: r#"<path d="M20 11a8 8 0 1 0-2.3 5.7" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/><path d="M20 4v7h-7" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static MACHINE: Icon = Icon {
    name: "machine",
    view: 24.0,
    body: r#"<path d="M4 5.5h16v9.5H4zM9.5 19h5M12 15.5V19" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static EXTERNAL: Icon = Icon {
    name: "external",
    view: 24.0,
    body: r#"<path d="M14 5h5v5M19 5l-7.5 7.5M17 14v4a1 1 0 0 1-1 1H6a1 1 0 0 1-1-1V8a1 1 0 0 1 1-1h4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

/// The open-location mark the settings path rows draw: an arrow leaving a
/// rounded window, the web dialog's OPEN_PATH glyph.
pub static OPEN_PATH: Icon = Icon {
    name: "open-path",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4h6v6"/><path d="M20 4 11.5 12.5"/><path d="M18 14v4.5A1.5 1.5 0 0 1 16.5 20h-11A1.5 1.5 0 0 1 4 18.5v-11A1.5 1.5 0 0 1 5.5 6H10"/></g>"#,
};

/// A fold's chevron: the web client's `.foldcap` path at the same weight,
/// and the same path turned a quarter turn while the fold is open.
pub static FOLD_CHEVRON: Icon = Icon {
    name: "fold-chevron",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m9 6 6 6-6 6"/></g>"#,
};

/// The model picker's tier row: three rising bars, the web picker's own mark.
pub static TIER_BARS: Icon = Icon {
    name: "tier-bars",
    view: 24.0,
    body: r#"<path d="M6 18.5v-4M12 18.5v-9M18 18.5v-14" fill="none" stroke="currentColor" stroke-width="1.8"/>"#,
};

/// The model picker's effort row: a bulb, how much the model thinks.
pub static EFFORT_BULB: Icon = Icon {
    name: "effort-bulb",
    view: 24.0,
    body: r#"<path d="M12 3.5c-3.3 0-5.8 2.5-5.8 5.6 0 1.9.9 3.2 1.9 4.2.7.7 1.1 1.4 1.2 2.3h5.4c.1-.9.5-1.6 1.2-2.3 1-1 1.9-2.3 1.9-4.2 0-3.1-2.5-5.6-5.8-5.6ZM9.8 19h4.4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/>"#,
};

/// The picker row's explanation mark: a ring with a question mark.
pub static HELP_RING: Icon = Icon {
    name: "help-ring",
    view: 24.0,
    body: r#"<path d="M12 3.5a8.5 8.5 0 1 0 0 17 8.5 8.5 0 1 0 0-17ZM9.6 9.6a2.4 2.4 0 1 1 3.3 2.2c-.6.3-.9.7-.9 1.3v.5M12 16.6h.01" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>"#,
};

/// The task file chips' own glyphs, the web task list's DocGlyph, DiffGlyph
/// and fold chevron, at the same weight.
pub static TASK_FILE_DOC: Icon = Icon {
    name: "task-file-doc",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.8"><path d="M7 3.5h7L18.5 8v12.5h-11z"/><path d="M13.5 3.5V8H18.5"/></g>"#,
};

pub static TASK_FILE_DIFF: Icon = Icon {
    name: "task-file-diff",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="1.8"><path d="M7 4h10a3 3 0 0 1 3 3v10a3 3 0 0 1-3 3H7a3 3 0 0 1-3-3V7a3 3 0 0 1 3-3z"/><path d="M8 12h8"/><path d="M12 8v8"/></g>"#,
};

pub static CHIP_CHEV: Icon = Icon {
    name: "chip-chev",
    view: 24.0,
    body: r#"<path d="m7 10 5 5 5-5" fill="none" stroke="currentColor" stroke-width="2"/>"#,
};

pub static FOLD_CHEVRON_OPEN: Icon = Icon {
    name: "fold-chevron-open",
    view: 24.0,
    body: r#"<g fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" transform="rotate(90 12 12)"><path d="m9 6 6 6-6 6"/></g>"#,
};

pub static EYE: Icon = Icon {
    name: "eye",
    view: 24.0,
    body: r#"<path d="M2.4 12S6 5.7 12 5.7 21.6 12 21.6 12 18 18.3 12 18.3 2.4 12 2.4 12Z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/><circle cx="12" cy="12" r="2.85" fill="none" stroke="currentColor" stroke-width="1.7"/>"#,
};

pub static EYE_OFF: Icon = Icon {
    name: "eye-off",
    view: 24.0,
    body: r#"<path d="M9.4 5.9A8.6 8.6 0 0 1 12 5.7c6 0 9.6 6.3 9.6 6.3a17.6 17.6 0 0 1-3.3 4M14.8 14.8A3 3 0 0 1 9.2 12.2M6.6 7.7A17.5 17.5 0 0 0 2.4 12s3.6 6.3 9.6 6.3c1.3 0 2.4-.2 3.5-.6M3.8 3.8l16.4 16.4" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static FILTER: Icon = Icon {
    name: "filter",
    view: 24.0,
    body: r#"<path d="M3 5h18l-7 8v6l-4-2v-4z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/>"#,
};

pub static MAIL: Icon = Icon {
    name: "mail",
    view: 24.0,
    body: r#"<rect x="3.5" y="5.5" width="17" height="13" rx="2.5" stroke="currentColor" stroke-width="1.8"/><path d="m4.5 7.5 7.5 5.5 7.5-5.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static CHANNEL_PLAIN: Icon = Icon {
    name: "channel-plain",
    view: 24.0,
    body: r#"<path d="M20.5 12c0 4-3.8 7.2-8.5 7.2-1 0-2-.15-2.9-.42L4.5 20.5l1.3-3.6C4.3 15.6 3.5 13.9 3.5 12c0-4 3.8-7.2 8.5-7.2s8.5 3.2 8.5 7.2Z" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static CHEVRON_RIGHT: Icon = Icon {
    name: "chevronright",
    view: 24.0,
    body: r#"<path d="m9.5 6.5 5.5 5.5-5.5 5.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>"#,
};

pub static NOT_EXECUTED: Icon = Icon {
    name: "notexecuted",
    view: 24.0,
    body: r#"<circle cx="12" cy="12" r="7.5" stroke="currentColor" stroke-linecap="round" stroke-width="2.4" stroke-dasharray="0.01 3.916"/>"#,
};
