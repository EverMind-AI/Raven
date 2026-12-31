//! Shared screen colors and measurements for the native and browser clients.

use super::{Layout, label, light_mode};
use rune::{Color, El, TextStyle, el, text};
use rune_kit::{Kit, MarkdownStyle, ScrollBarStyle};

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Tone {
    light: (u32, f32),
    dark: (u32, f32),
}

impl Tone {
    pub const fn pair(light: u32, dark: u32) -> Self {
        Self::rgba(light, 1.0, dark, 1.0)
    }

    pub const fn rgba(light: u32, light_alpha: f32, dark: u32, dark_alpha: f32) -> Self {
        Self {
            light: (light, light_alpha),
            dark: (dark, dark_alpha),
        }
    }

    pub const fn fixed(rgb: u32) -> Self {
        Self::pair(rgb, rgb)
    }

    pub fn resolve(self, light: bool) -> Color {
        let (rgb, alpha) = if light { self.light } else { self.dark };
        let [_, r, g, b] = rgb.to_be_bytes();
        Color::srgb_u8(r, g, b).alpha(alpha)
    }
}

pub const INK: Tone = Tone::pair(0xffffff, 0x1a1713);
pub const MARK_PLATE: Tone = Tone::pair(0xf7f7f7, 0xecebe7);
pub const MARK_PLATE_LINE: Tone = Tone::pair(0xf0f0f0, 0xecebe7);
pub const SURFACE: Tone = Tone::pair(0xf8f5ec, 0x211d18);
pub const RAISED: Tone = Tone::pair(0xf1f0ec, 0x2e2d2a);
pub const LINE: Tone = Tone::pair(0xe8e1d2, 0x2f2a23);
pub const LINE_SOFT: Tone = Tone::pair(0xf0ebe0, 0x25211b);
pub const TEXT: Tone = Tone::pair(0x2b2620, 0xf1e9da);
pub const MUTED: Tone = Tone::pair(0x6f675c, 0xa2988a);
pub const FAINT: Tone = Tone::pair(0x736c61, 0x9c9386);
pub const LINK: Tone = Tone::pair(0x3b6fd4, 0x86abe4);
pub const AMBER: Tone = Tone::pair(0xb5791c, 0xe9b44c);
pub const AMBER_DP: Tone = Tone::pair(0xf1e3c4, 0xc99a3c);
pub const WARM: Tone = Tone::pair(0xe0a63a, 0xf5c46a);
pub const FOCUS_WARM: Tone = Tone::pair(0xcf7e00, 0xf0b94d);
pub const MOSS: Tone = Tone::pair(0x3f7d2c, 0x7fbf6a);
pub const CLAY: Tone = Tone::pair(0xb4402f, 0xd96a5b);
pub const GOLD: Tone = Tone::pair(0x9a6516, 0xe9b44c);
pub const SKY: Tone = Tone::pair(0x2f6d9e, 0x6fa8d6);
pub const CTX_SYSTEM: Tone = Tone::pair(0x4f5a63, 0xcdd6dc);
pub const CTX_TOOLS: Tone = Tone::pair(0xc4cace, 0x8796a1);
pub const CTX_SKILLS: Tone = Tone::pair(0xe8c870, 0x9c7a38);
pub const CTX_CONVERSATION: Tone = Tone::pair(0x8fa9ab, 0x5e7678);
pub const CTX_FILES: Tone = Tone::pair(0x5f7595, 0x8fa8c9);
pub const CTX_MEMORY: Tone = Tone::pair(0x9c7a38, 0xe8c870);
pub const CTX_REASONING: Tone = Tone::pair(0x3f7d2c, 0x7fbf6a);
pub const CTX_INK: Tone = Tone::pair(0x6c551e, 0xe8c870);
pub const CTX_INK_BG: Tone = Tone::pair(0xe8dfb0, 0x4a4538);
pub const CTX_MUTED: Tone = Tone::pair(0x4f5a63, 0xcdd6dc);
pub const CTX_CHIP: Tone = Tone::pair(0xeef1f3, 0x2c3136);
pub const PAGE: Tone = Tone::pair(0xfbf9f4, 0x13110e);
pub const TOPBAR_TINT: Tone = Tone::rgba(0xfdfbf5, 0.3, 0x14110d, 0.3);
pub const TOPBAR_HALO: Tone = Tone::rgba(0xfffdf8, 0.75, 0x000000, 0.65);
pub const TOPBAR_PLATE: Tone = Tone::rgba(0xfdfbf5, 0.82, 0x1e1a15, 0.66);
pub const SIDE_BG: Tone = Tone::rgba(0xfdfcf9, 0.84, 0x16130f, 0.6);
pub const PAPER: Tone = Tone::pair(0xffffff, 0x202020);
pub const HOVER: Tone = Tone::pair(0xf1ece0, 0x24201a);
pub const ROW_HOVER: Tone = Tone::rgba(0x2b2620, 0.07, 0xf1e9da, 0.07);
pub const SELECTED: Tone = Tone::pair(0xece5d6, 0x2b261f);
pub const TRAJ_GLASS: Tone = Tone::rgba(0xffffff, 0.85, 0x222222, 0.58);
pub const TRAJ_EDGE: Tone = Tone::rgba(0xffffff, 0.72, 0xffffff, 0.07);
pub const TRAJ_LINE: Tone = Tone::rgba(0x1f2328, 0.09, 0xffffff, 0.08);
pub const TRAJ_HOVER: Tone = Tone::rgba(0xffffff, 0.52, 0xffffff, 0.05);
pub const TRAJ_RULE: Tone = Tone::rgba(0x1f2328, 0.12, 0xffffff, 0.1);
pub const TRAJ_SOLID: Tone = Tone::pair(0xfbfaf8, 0x1c1c1c);
pub const TEXT_3: Tone = Tone::pair(0x8a8275, 0x8f8578);
pub const RAIL_INK: Tone = Tone::pair(0x3b342a, 0xe6dccb);
pub const RAIL_INK_ON: Tone = Tone::pair(0x2b2620, 0xfbf5ea);
pub const RAIL_QUIET: Tone = Tone::pair(0x797166, 0x8f8578);
pub const RAIL_HOVER: Tone = Tone::rgba(0xb5791c, 0.06, 0xffe1b4, 0.05);
pub const RAIL_ON: Tone = Tone::rgba(0xfffffd, 0.95, 0xffebc8, 0.08);
pub const RAIL_TIP: Tone = Tone::pair(0x2b2620, 0x1a1a1a);
pub const RAIL_TIP_INK: Tone = Tone::pair(0xfdfbf5, 0xffffff);
pub const SNAV_BG: Tone = Tone::pair(0xfafafa, 0x262626);
pub const SETTINGS_NAV_ON: Tone = Tone::pair(0xf0f0f0, 0x333333);
pub const SETTINGS_NAV_ICO: Tone = Tone::pair(0x666666, 0x999999);
pub const COMPOSER_BG: Tone = Tone::rgba(0xffffff, 0.8, 0x202020, 0.85);
pub const COMPOSER_LINE: Tone = Tone::pair(0xe6e6e6, 0x333333);
pub const COMPOSER_SH: Tone = Tone::rgba(0x000000, 0.08, 0x000000, 0.45);
pub const COMPOSER_INK: Tone = Tone::pair(0x2b2620, 0xf1e9da);
pub const COMPOSER_PH: Tone = Tone::pair(0x797166, 0x8e8578);
pub const COMPOSER_HOVER: Tone = Tone::pair(0xf7f7f7, 0x2e2e2e);
pub const ATT_BG: Tone = Tone::pair(0xf0f0f0, 0x303030);
pub const SEND_OFF: Tone = Tone::rgba(0xa09682, 0.45, 0x38322a, 1.0);
pub const SEND_OFF_INK: Tone = Tone::pair(0xfdfbf5, 0x7c7367);
pub const SEND_ON: Tone = Tone::pair(0x2b2620, 0xe9b44c);
pub const SEND_ON_INK: Tone = Tone::pair(0xfdfbf5, 0x241b0c);
pub const PH: Tone = Tone::pair(0xbdb5a6, 0x6f675c);
pub const BLACK: Tone = Tone::pair(0x2b2620, 0xf1e9da);
pub const BUBBLE_ME: Tone = Tone::pair(0x333333, 0x343434);
pub const BUBBLE_ME_FG: Tone = Tone::pair(0xffffff, 0xededeb);
pub const CHAT_INK: Tone = Tone::pair(0x2b2620, 0xf1e9da);
pub const CHAT_QUIET: Tone = Tone::pair(0x7b7468, 0x908679);
pub const CHAT_SHINE: Tone = Tone::pair(0xe6e6e6, 0xd6d6d4);
pub const CHAT_DANGER: Tone = Tone::pair(0xd84520, 0xe0775e);
pub const CHAT_RULE: Tone = Tone::pair(0xe0e0e0, 0x333333);
pub const CHAT_HEAD: Tone = Tone::pair(0xf7f7f7, 0x262626);
pub const CHAT_HEAD_INK: Tone = Tone::pair(0x6f675c, 0xa2988a);
pub const CHAT_FILE_INK: Tone = Tone::pair(0x3b342a, 0xf1e9da);
pub const CHAT_FILE_META: Tone = Tone::pair(0x7b7468, 0x8f8578);
pub const BUBBLE_ATT: Tone = Tone::rgba(0xffffff, 0.2, 0xffffff, 0.12);
pub const BUBBLE_ATT_ON: Tone = Tone::rgba(0xffffff, 0.3, 0xffffff, 0.2);
pub const BUBBLE_ATT_INK: Tone = Tone::pair(0xf0f0f0, 0xededeb);
pub const CODE_KEYWORD: Tone = Tone::pair(0x94129d, 0xd68fe0);
pub const CODE_PROPERTY: Tone = Tone::pair(0xb8812c, 0xe2b265);
pub const CODE_STRING: Tone = Tone::pair(0x488c4b, 0x8fcf8a);
pub const CODE_TAG: Tone = Tone::pair(0x1b6ed5, 0x7fb0f0);
pub const CODE_COMMENT: Tone = Tone::pair(0x8a8a88, 0x7a7a78);
pub const CODE_DELETED: Tone = Tone::pair(0xd84520, 0xe0775e);
pub const RING: Tone = Tone::rgba(0x3c321e, 0.05, 0xffe1b4, 0.07);
pub const RING_2: Tone = Tone::rgba(0x3c321e, 0.08, 0xffe1b4, 0.12);
pub const SH_SOFT: Tone = Tone::rgba(0x3c2d14, 0.07, 0x000000, 0.5);
pub const SEG_ON: Tone = Tone::pair(0xffffff, 0x333333);
pub const SET_PAPER: Tone = Tone::pair(0xf3efe5, 0x15120f);
pub const SET_PAPER_2: Tone = Tone::pair(0xfffdf9, 0x211d18);
pub const SET_RAIL: Tone = Tone::pair(0xeae4d6, 0x0e0c0a);
pub const SET_RAIL_2: Tone = Tone::pair(0xe0d8c7, 0x2a241e);
pub const SET_TP_SIDE: Tone = Tone::pair(0xeee9dd, 0x110f0c);
pub const SET_INK: Tone = Tone::pair(0x1e1a15, 0xf4ede0);
pub const SET_INK_2: Tone = Tone::pair(0x383128, 0xe8dfd0);
pub const SET_MUTED: Tone = Tone::pair(0x524b40, 0xc4baa8);
pub const SET_FAINT: Tone = Tone::pair(0x61594d, 0xa49a89);
pub const SET_RULE: Tone = Tone::pair(0xcfc6b4, 0x463e34);
pub const SET_CONTROL: Tone = Tone::pair(0x837969, 0x857968);
pub const SET_SWITCH_OFF: Tone = Tone::pair(0xcfc6b4, 0x3b332b);
pub const SET_SCROLL_THUMB: Tone = Tone::pair(0x73695b, 0x9a8e7d);
pub const SET_SCROLL_HOT: Tone = Tone::pair(0x9c6108, 0xf0b94d);
pub const SET_SCROLL_SHADOW: Tone = Tone::rgba(0x1e180f, 0.14, 0x000000, 0.45);
pub const SET_RULE_SOFT: Tone = Tone::pair(0xe3dccb, 0x312b23);
pub const SET_ACCENT: Tone = Tone::pair(0x8f5a08, 0xf0b94d);
pub const SET_ACCENT_2: Tone = Tone::pair(0xb87918, 0xe6aa3e);
pub const SET_ACCENT_WASH: Tone = Tone::rgba(0xf4e6cb, 1.0, 0xf0b94d, 0.14);
pub const SET_GLOW: Tone = Tone::rgba(0xfcbf4e, 0.58, 0xe9b44c, 0.58);
pub const INK_ON_BADGE: Tone = Tone::pair(0x1c1814, 0x241b0c);
pub const RAIL_EDGE: Tone = Tone::rgba(0xffffff, 0.6, 0xffe1b4, 0.06);
pub const CARD_GLASS: Tone = Tone::rgba(0xffffff, 0.8, 0x1d1d1d, 0.82);
pub const DESK_GLASS: Tone = Tone::rgba(0xfefdfa, 0.86, 0x1c1813, 0.74);
pub const DESK_EDGE: Tone = Tone::rgba(0xffffff, 0.7, 0xffe1b4, 0.09);
pub const DESK_BOARD: Tone = Tone::rgba(0xf0eade, 0.25, 0x2c2720, 0.45);
pub const SCRIM_DETAIL: Tone = Tone::rgba(0x1a1814, 0.4, 0x060608, 0.55);

pub const ST_TRAY: Tone = Tone::pair(0xfaf8f3, 0x1c1915);
pub const ST_TRAY_LINE: Tone = Tone::pair(0xefeae0, 0x2a251e);
pub const ST_SEG_BG: Tone = Tone::pair(0xeae6dd, 0x1e1b16);
pub const ST_HUB_BG: Tone = Tone::pair(0xfffdf8, 0x1d1914);
pub const ST_HUB_BORDER: Tone = Tone::rgba(0xe6dcc6, 1.0, 0xe9b44c, 0.24);
pub const ST_HUB_DOT: Tone = Tone::rgba(0xb5791c, 0.15, 0xe9b44c, 0.16);
pub const ST_HUB_GLOW: Tone = Tone::rgba(0xe0a63a, 0.18, 0xe9b44c, 0.14);
pub const ST_CARD_HOVER: Tone = Tone::rgba(0xd4c4a2, 1.0, 0xe9b44c, 0.34);
pub const ST_PROJ_TINT: Tone = Tone::rgba(0xf3faf9, 1.0, 0x66c2c4, 0.10);
pub const ST_PROJ_BORDER: Tone = Tone::rgba(0xcde3e2, 1.0, 0x66c2c4, 0.26);
pub const ST_BAD_BG: Tone = Tone::rgba(0xfdf3f1, 1.0, 0xd96a5b, 0.12);
pub const ST_BAD_LINE: Tone = Tone::rgba(0xf4d8d3, 1.0, 0xd96a5b, 0.26);
pub const ST_WARN_BG: Tone = Tone::rgba(0xfdf8eb, 1.0, 0xe9b44c, 0.12);
pub const ST_WARN_LINE: Tone = Tone::rgba(0xf3e4bd, 1.0, 0xe9b44c, 0.24);
pub const ST_CMD_BG: Tone = Tone::pair(0x231f1a, 0x12100d);
pub const ST_CMD_FG: Tone = Tone::pair(0xf3ece0, 0xefe6d6);
pub const ST_CMD_LINE: Tone = Tone::rgba(0xffe8b8, 0.12, 0xffe1b4, 0.10);
pub const ST_GO: Tone = Tone::pair(0x1e1a15, 0xf0b94d);
pub const ST_GO_INK: Tone = Tone::pair(0xf3efe5, 0x241b0c);
pub const ST_TILE_BLUE_BG: Tone = Tone::rgba(0xedf4fe, 1.0, 0x6fa8d6, 0.22);
pub const ST_TILE_BLUE_END: Tone = Tone::rgba(0xdfeafa, 1.0, 0x6fa8d6, 0.11);
pub const ST_TILE_BLUE_FG: Tone = Tone::pair(0x2b5ea8, 0x8bc0eb);
pub const ST_TILE_AMBER_BG: Tone = Tone::rgba(0xfdf5e4, 1.0, 0xe9b44c, 0.24);
pub const ST_TILE_AMBER_END: Tone = Tone::rgba(0xf7e6c4, 1.0, 0xe9b44c, 0.12);
pub const ST_TILE_AMBER_FG: Tone = Tone::pair(0x9c6311, 0xf3c465);
pub const ST_TILE_MOSS_BG: Tone = Tone::rgba(0xedf6ea, 1.0, 0x7fbf6a, 0.22);
pub const ST_TILE_MOSS_END: Tone = Tone::rgba(0xdcedd6, 1.0, 0x7fbf6a, 0.11);
pub const ST_TILE_MOSS_FG: Tone = Tone::pair(0x2f6c21, 0x91cf7c);
pub const ST_TILE_CLAY_BG: Tone = Tone::rgba(0xfceee9, 1.0, 0xd96a5b, 0.22);
pub const ST_TILE_CLAY_END: Tone = Tone::rgba(0xf7dcd3, 1.0, 0xd96a5b, 0.11);
pub const ST_TILE_CLAY_FG: Tone = Tone::pair(0xa83c2b, 0xe5887a);
pub const ST_TILE_PLUM_BG: Tone = Tone::rgba(0xf5effb, 1.0, 0xba92e8, 0.22);
pub const ST_TILE_PLUM_END: Tone = Tone::rgba(0xe9ddf6, 1.0, 0xba92e8, 0.11);
pub const ST_TILE_PLUM_FG: Tone = Tone::pair(0x6a3ea1, 0xcfaef3);
pub const ST_TILE_TEAL_BG: Tone = Tone::rgba(0xeaf6f6, 1.0, 0x66c2c4, 0.22);
pub const ST_TILE_TEAL_END: Tone = Tone::rgba(0xd6ecec, 1.0, 0x66c2c4, 0.11);
pub const ST_TILE_TEAL_FG: Tone = Tone::pair(0x1d6b6e, 0x84d6d8);
pub const ST_TILE_SLATE_BG: Tone = Tone::rgba(0xf3f1ec, 1.0, 0xfff0d7, 0.10);
pub const ST_TILE_SLATE_END: Tone = Tone::rgba(0xe8e3d9, 1.0, 0xfff0d7, 0.05);
pub const ST_TILE_SLATE_FG: Tone = Tone::pair(0x4f483e, 0xc2b8a8);

pub const INK_ON_AMBER: Tone = Tone::pair(0xffffff, 0x241b0c);
pub const STAGE_BG: Tone = Tone::pair(0xffffff, 0x0e0e11);
pub const ERROR: Tone = Tone::pair(0xb4402f, 0xe0775e);
pub const GO: Tone = Tone::pair(0x2b2620, 0xf0b94d);
pub const GO_INK: Tone = INK_ON_AMBER;
pub const GO_HOVER: Tone = Tone::pair(0x383128, 0xf5c46a);
pub const GO_PRESS: Tone = Tone::pair(0x1e1a15, 0xe6aa3e);
pub const INK_ON_ACCENT: Tone = Tone::fixed(0xffffff);
pub const SUCCESS_BG: Tone = Tone::rgba(0x3f7d2c, 0.10, 0x7fbf6a, 0.10);

pub const SANS: &str = "-apple-system, BlinkMacSystemFont, Segoe UI Variable Text, Segoe UI, PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif";
pub const MONO: &str = "ui-monospace, SF Mono, SFMono-Regular, Cascadia Code, Cascadia Mono, Consolas, Liberation Mono, monospace";
pub const SERIF: &str = "ui-serif, New York, Georgia, Times New Roman, serif";

pub const FS_BODY: f32 = 15.0;
pub const FS_RAIL: f32 = 14.0;
pub const FS_TITLE: f32 = 16.0;
pub const FS_HEAD: f32 = 17.0;
pub const FS_DENSE: f32 = 14.0;
pub const FS_CODE: f32 = 13.5;
pub const FS_CTL: f32 = 13.0;
pub const FS_PAGE: f32 = 18.0;
pub const BODY_LINE: f32 = 27.0;
pub const CTL_R: f32 = 8.0;
pub const CARD_R: f32 = 12.0;
pub const POPOVER_R: f32 = 12.0;
pub const MODAL_R: f32 = 16.0;
pub const COMPOSER_R: f32 = 20.0;
pub const PATH_R: f32 = 7.0;
pub const IMAGE_R: f32 = 10.0;
pub const TOPBAR_HEIGHT: f32 = if cfg!(target_arch = "wasm32") {
    52.0
} else {
    38.0
};
pub const COLUMN: f32 = 1112.0;
pub const GUTTER: f32 = 36.0;
pub const COLUMN_OUTER: f32 = COLUMN + GUTTER * 2.0;
pub const BUBBLE_MAX: f32 = 0.7;
pub const PHONE: f32 = 640.0;
pub const COMPACT: f32 = 779.0;
pub const SETTINGS_COMPACT: f32 = 900.0;
pub const SPLIT_COMPACT: f32 = 1040.0;
pub const BOARD_COMPACT: f32 = 680.0;
pub const SMALL: f32 = 480.0;

pub(super) fn shadow(y: f32, blur: f32, spread: f32, color: Color) -> rune::Shadow {
    rune::Shadow {
        y,
        blur,
        spread,
        color,
        ..Default::default()
    }
}

pub(super) fn elevation(light: bool) -> Vec<rune::Shadow> {
    let ink = Tone::pair(0x3c2d14, 0x000000).resolve(light);
    vec![
        shadow(1.0, 2.0, 0.0, ink.alpha(if light { 0.05 } else { 0.45 })),
        shadow(
            6.0,
            16.0,
            if light { -10.0 } else { -8.0 },
            ink.alpha(if light { 0.14 } else { 0.5 }),
        ),
    ]
}

pub(super) fn floating(light: bool) -> Vec<rune::Shadow> {
    let ink = Tone::pair(0x1c1b19, 0x000000).resolve(light);
    if light {
        vec![
            shadow(2.0, 4.0, 0.0, ink.alpha(0.06)),
            shadow(14.0, 30.0, -12.0, ink.alpha(0.22)),
        ]
    } else {
        vec![
            shadow(2.0, 5.0, 0.0, ink.alpha(0.5)),
            shadow(16.0, 34.0, -12.0, ink.alpha(0.65)),
        ]
    }
}

pub(super) fn popover_shadow(light: bool) -> rune::Shadow {
    if light {
        shadow(14.0, 34.0, -22.0, Color::srgb_u8(28, 27, 25).alpha(0.35))
    } else {
        shadow(18.0, 40.0, -24.0, Color::BLACK.alpha(0.8))
    }
}

pub(super) fn modal_shadow(light: bool) -> Vec<rune::Shadow> {
    if light {
        let ink = Color::srgb_u8(60, 45, 20);
        vec![
            shadow(30.0, 70.0, -34.0, ink.alpha(0.55)),
            shadow(2.0, 6.0, 0.0, ink.alpha(0.08)),
        ]
    } else {
        vec![
            shadow(40.0, 90.0, -36.0, Color::BLACK.alpha(0.9)),
            shadow(0.0, 0.0, 1.0, Color::srgb_u8(255, 200, 130).alpha(0.04)),
            shadow(0.0, 90.0, -30.0, Color::srgb_u8(233, 180, 76).alpha(0.18)),
        ]
    }
}

pub(super) fn auto_bubble(bubble: El) -> El {
    // The bubble sits over the flat page ground, so a backdrop blur changes nothing visible and
    // would force the whole transcript scroller to repaint on every scroll frame.
    bubble
        .fill(color(INK).alpha(0.66))
        .box_shadow(rune::Shadow {
            inset: true,
            ..shadow(0.0, 0.0, 1.0, color(RING_2))
        })
}

pub(super) fn glass_edge() -> rune::Shadow {
    rune::Shadow {
        inset: true,
        ..shadow(
            1.0,
            0.0,
            0.0,
            Color::WHITE.alpha(if light_mode() { 0.8 } else { 0.04 }),
        )
    }
}

pub(super) fn glass_rim() -> rune::Shadow {
    shadow(
        0.0,
        0.0,
        1.0,
        color(Tone::rgba(0x000000, 0.03, 0xffffff, 0.07)),
    )
}

pub(super) fn glass_shadow() -> rune::Shadow {
    if light_mode() {
        shadow(12.0, 30.0, -24.0, Color::BLACK.alpha(0.22))
    } else {
        shadow(16.0, 34.0, -24.0, Color::BLACK.alpha(0.7))
    }
}

pub(super) fn color(tone: Tone) -> Color {
    tone.resolve(light_mode())
}

pub(super) fn raven_kit(light: bool) -> Kit {
    let mut kit = Kit::neutral(!light);
    kit.c.text_base = TEXT.resolve(light);
    kit.c.text_muted = MUTED.resolve(light);
    kit.c.text_accent = LINK.resolve(light);
    kit.c.bg_base = INK.resolve(light);
    kit.c.layer_01 = SURFACE.resolve(light);
    kit.radius.md = CTL_R;
    kit.radius.lg = POPOVER_R;
    kit.radius.xl = MODAL_R;
    kit.elevation.raised = elevation(light);
    kit.elevation.md = vec![popover_shadow(light)];
    kit.elevation.floating = floating(light);
    kit.elevation.overlay = modal_shadow(light);
    kit.c.border_focus = FOCUS_WARM.resolve(light);
    kit.metrics.focus_ring = Some(rune_kit::FocusRingMetrics {
        width: 2.0,
        offset: 1.0,
    });
    kit
}

pub(super) fn button_colors(primary: bool, enabled: bool) -> (Tone, Tone, Tone) {
    match (primary, enabled) {
        (true, true) => (GO, GO_HOVER, GO_INK),
        (false, true) => (SURFACE, HOVER, TEXT),
        _ => (RAISED, RAISED, FAINT),
    }
}

pub(super) fn overlay_bar() -> ScrollBarStyle {
    ScrollBarStyle::table_overlay(color(FAINT).alpha(0.6), color(MUTED))
        .inside()
        .width(6.0)
        .hover_width(6.0)
        .min_thumb(26.0)
}

pub(super) fn prose(kit: &Kit) -> MarkdownStyle {
    use rune_kit::syntax::Syntax;
    MarkdownStyle::from_kit(kit)
        .text(color(CHAT_INK))
        .heading_color(color(CHAT_INK))
        .heading_font(1, TextStyle::new(FS_HEAD, 600.0).lh(22.0))
        .heading_margin(1, 20.0, 12.0)
        .body_font(TextStyle::new(FS_BODY, 400.0).lh(BODY_LINE))
        .paragraph_margin(0.0, 8.0)
        .heading_font(2, TextStyle::new(FS_HEAD, 600.0).lh(22.0))
        .heading_font(3, TextStyle::new(FS_BODY, 600.0).lh(22.0))
        .heading_margin(2, 20.0, 12.0)
        .heading_margin(3, 16.0, 8.0)
        .strong_weight(650.0)
        .list(18.0, 4.0)
        .list_margin(8.0, 8.0)
        .list_nested_indent(16.0, 16.0)
        .list_nested_margin(3.0, 1.0)
        .list_bullet_color(color(FAINT))
        .list_number_color(color(FAINT))
        .list_item_line_height(BODY_LINE)
        .link(color(LINK))
        .link_underline(color(LINK).alpha(0.45))
        .quote(color(LINE), 2.0, 13.0, color(MUTED))
        .quote_margin(10.0, 10.0)
        .rule(Color::TRANSPARENT)
        .rule_margin(14.0, 14.0)
        .inline_code_font(FS_CODE / FS_BODY, 400.0)
        .inline_code_bg(color(RAISED))
        .inline_code_pad(5.0)
        .code_block_font(TextStyle::new(FS_DENSE, 400.0).mono().lh(25.2))
        .code_block(color(CHAT_HEAD), color(CHAT_RULE))
        .code_block_text(color(CHAT_INK))
        .code_margin(16.0, 16.0)
        .code_block_radius(CARD_R)
        .code_block_padding(16.0, 10.0)
        .code_scroll_bar(overlay_bar().horizontal())
        .syntax(Syntax::Keyword, color(CODE_KEYWORD))
        .syntax(Syntax::Property, color(CODE_PROPERTY))
        .syntax(Syntax::String, color(CODE_STRING))
        .syntax(Syntax::Function, color(CODE_TAG))
        .syntax(Syntax::Comment, color(CODE_COMMENT))
        .syntax(Syntax::Deleted, color(CODE_DELETED))
        .table_font(TextStyle::new(FS_DENSE, 400.0).lh(26.0))
        .table_header_fill(color(CHAT_HEAD))
        .table_header_text(color(CHAT_HEAD_INK))
        .table_header_weight(400.0)
        .table_rules(color(CHAT_RULE))
        .table_column_rules(Some(color(CHAT_RULE)))
        .table_outline(Some(color(CHAT_RULE)))
        .table_cell_padding(16.0, 7.0)
        .table_full_width(true)
        .table_margin(16.0, 16.0)
        .table_radius(CARD_R)
}

pub(super) fn mono_label(value: impl Into<String>, size: f32, weight: f32, ink: Tone) -> El {
    label(value, size, weight, ink).font(TextStyle::new(size, weight).mono().lh(size + 6.0))
}

pub(super) fn group_label(title: &str) -> El {
    let title = crate::i18n::localize(title.to_owned()).to_uppercase();
    text(title).color(color(FAINT)).font(
        TextStyle::new(10.5, 600.0)
            .mono()
            .lh(16.0)
            .tracking(10.5 * 0.14),
    )
}

pub(super) fn wash(layout: Layout) -> El {
    let mut ground = el().absolute(0.0, 0.0).w_full().h_full().gradient(
        color(Tone::pair(0xf6f5f0, 0x16130f)),
        color(Tone::pair(0xf1f0ea, 0x110f0c)),
    );
    for (center, rx, ry, tint) in [
        (
            [0.70, 0.90],
            0.40,
            0.45,
            Tone::rgba(0xefe2c8, 0.55, 0x644820, 0.22),
        ),
        (
            [0.20, 1.00],
            0.55,
            0.50,
            Tone::rgba(0xf4e6c8, 0.80, 0x7e581e, 0.34),
        ),
        (
            [0.85, 0.00],
            0.60,
            0.55,
            Tone::rgba(0xc3d4ed, 0.62, 0x3e547a, 0.42),
        ),
    ] {
        ground = ground.child(el().absolute(0.0, 0.0).w_full().h_full().radial_gradient(
            center,
            [rx * layout.width, ry * layout.height],
            [(0.0, color(tint)), (0.7, Color::TRANSPARENT)],
        ));
    }
    ground
}

pub(super) fn header_glass() -> El {
    el().absolute(0.0, 0.0)
        .w_full()
        .h_full()
        .backdrop_blur(rune::BackdropBlur::new(16.0).saturate(1.4))
        .mask_linear(
            std::f32::consts::PI,
            [
                (0.0, 1.0),
                (0.30, 0.92),
                (0.58, 0.8),
                (0.8, 0.55),
                (1.0, 0.0),
            ],
        )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn controls_use_raven_focus_metrics_and_theme_pairs() {
        for (light, focus, go, ink, clay, error) in [
            (
                true,
                "#cf7e00ff",
                "#2b2620ff",
                "#ffffffff",
                "#b4402fff",
                "#b4402fff",
            ),
            (
                false,
                "#f0b94dff",
                "#f0b94dff",
                "#241b0cff",
                "#d96a5bff",
                "#e0775eff",
            ),
        ] {
            let kit = raven_kit(light);
            assert_eq!(kit.c.border_focus.hex(), focus);
            let ring = kit.metrics.focus_ring.unwrap();
            assert_eq!((ring.width, ring.offset), (2.0, 1.0));
            let (fill, _, label) = button_colors(true, true);
            assert_eq!(fill.resolve(light).hex(), go);
            assert_eq!(label.resolve(light).hex(), ink);
            assert_eq!(CLAY.resolve(light).hex(), clay);
            assert_eq!(ERROR.resolve(light).hex(), error);
        }
    }

    #[test]
    fn shell_insets_do_not_shorten_the_header_when_the_keyboard_opens() {
        let phone = Layout::new(639.0, 745.0, [22.0, 0.0, 12.0, 0.0], 0.0);
        assert!(phone.narrow());
        assert!(
            !Layout {
                width: 640.0,
                ..phone
            }
            .narrow()
        );
        let typing = Layout {
            keyboard: 200.0,
            ..phone
        };
        assert_eq!(typing.topbar(), phone.topbar());
        assert_eq!(typing.topbar(), TOPBAR_HEIGHT + 22.0);
        assert_eq!(typing.bottom_inset(), 206.0);
    }
}
