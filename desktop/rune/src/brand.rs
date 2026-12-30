//! Brand assets shared with the web client: provider marks, agent marks and
//! the animated avatar drawings, embedded byte for byte.

use std::sync::OnceLock;

use rune::{ImageCache, Pixels};

use crate::app::{AvatarStyle, Connection, State};

const ICONS: &[(&str, &str)] = &[
    ("ai302", "ai302"),
    ("aihubmix", "aihubmix"),
    ("radeon_cloud", "amd"),
    ("aionly", "aionly"),
    ("alayanew", "alayanew"),
    ("anthropic", "anthropic"),
    ("azure_openai", "azureai"),
    ("baichuan", "baichuan"),
    ("bigmodel", "zhipu"),
    ("gpustack", "gpustack"),
    ("lanyun", "lanyun"),
    ("ocoolai", "ocoolai"),
    ("ovms", "ovms"),
    ("ph8", "ph8"),
    ("xirang", "xirang"),
    ("zhipu", "zhipu"),
    ("baidu_cloud", "baiducloud"),
    ("burncloud", "burncloud"),
    ("cerebras", "cerebras"),
    ("dashscope", "alibabacloud"),
    ("deepseek", "deepseek"),
    ("dmxapi", "dmxapi"),
    ("doc2x", "doc2x"),
    ("fireworks_ai", "fireworks"),
    ("gemini", "gemini"),
    ("github_copilot", "githubcopilot"),
    ("groq", "groq"),
    ("hosted_vllm", "vllm"),
    ("huggingface", "huggingface"),
    ("lm_studio", "lmstudio"),
    ("longcat", "longcat"),
    ("minimax", "minimax"),
    ("minimax_cn_api", "minimax"),
    ("minimax_cn", "minimax"),
    ("minimax_global", "minimax"),
    ("mineru", "mineru"),
    ("mistral", "mistral"),
    ("modelscope", "modelscope"),
    ("moonshot", "moonshot"),
    ("nvidia_nim", "nvidia"),
    ("ollama", "ollama"),
    ("ollama_chat", "ollama"),
    ("openai", "openai"),
    ("openai_codex", "codex"),
    ("openrouter", "openrouter"),
    ("opper", "opper"),
    ("paddleocr", "paddleocr"),
    ("perplexity", "perplexity"),
    ("poe", "poe"),
    ("ppio", "ppio"),
    ("qiniu", "qiniu"),
    ("siliconflow", "siliconcloud"),
    ("sophnet", "sophnet"),
    ("splash", "splash"),
    ("stepfun", "stepfun"),
    ("together_ai", "together"),
    ("tokenhub", "tencentcloud"),
    ("volcengine", "volcengine"),
    ("xai", "xai"),
    ("xiaomi_mimo", "xiaomimimo"),
    ("zai", "zai"),
];

const DARK_PAIRED: &[&str] = &[
    "cerebras",
    "codex",
    "githubcopilot",
    "grok",
    "kimi",
    "longcat",
    "minimax",
    "moonshot",
    "ocoolai",
    "ollama",
    "openai",
    "openrouter",
    "poe",
    "xai",
    "xiaomimimo",
    "zai",
    "zhipu",
];

const MARKS: &[(&str, &str)] = &[
    ("antigravity", "antigravity-color"),
    ("claude_code", "claudecode-color"),
    ("codebuddy", "codebuddy-color"),
    ("codex", "codex-color"),
    ("dsh", "dsh"),
    ("github_copilot", "copilot-color"),
    ("grok", "grok"),
    ("hermes", "hermesagent"),
    ("kimi_code", "kimi"),
    ("kiro", "kiro"),
    ("minimax_code", "minimax-code"),
    ("mirothinker", "miromind"),
    ("openclaw", "openclaw-color"),
    ("opencode", "opencode"),
    ("pi", "pi"),
    ("qoder", "qoder-color"),
    ("qwen_code", "qwen-color"),
];

const MIRASIM_MARKS: &[(&str, &str)] = &[
    ("antigravity", "antigravity-color"),
    ("claude", "claudecode-color"),
    ("codebuddy", "codebuddy-color"),
    ("codex", "codex-color"),
    ("dsh", "dsh"),
    ("grok", "grok"),
    ("kimi", "kimi"),
    ("minimax", "minimax-code"),
    ("opencode", "opencode"),
    ("pi", "pi"),
    ("qwen", "qwen-color"),
    ("zcode", "zai"),
    ("acp-raven-code", "raven-code"),
];

const OWN_MARKS: &[(&str, &str)] = &[
    ("raven-research", "raven-research"),
    ("raven-code", "raven-code"),
    ("raven-design", "raven-design"),
    ("raven-oncall", "raven-oncall"),
];

const MIRASIM_GROUP: &str = "mirasim";
const OWN_FALLBACK: &str = "raven";

fn lookup(table: &'static [(&'static str, &'static str)], key: &str) -> Option<&'static str> {
    table
        .iter()
        .find(|(name, _)| *name == key)
        .map(|(_, file)| *file)
}

pub fn provider_icon(slug: &str, dark: bool) -> Option<&'static [u8]> {
    let icon = lookup(ICONS, slug)?;
    if dark && DARK_PAIRED.contains(&icon) {
        let paired = format!("{icon}-dark");
        if let Some(bytes) = provider_bytes(&paired) {
            return Some(bytes);
        }
    }
    provider_bytes(icon)
}

pub fn own_mark_file(agent: Option<&str>) -> &'static str {
    let Some(agent) = agent else {
        return OWN_FALLBACK;
    };
    let lowered = agent.trim().to_lowercase();
    let mut word = String::new();
    let mut last_dash = false;
    for ch in lowered.chars() {
        if ch.is_ascii_alphanumeric() {
            word.push(ch);
            last_dash = false;
        } else if !last_dash && !word.is_empty() {
            word.push('-');
            last_dash = true;
        }
    }
    while word.ends_with('-') {
        word.pop();
    }
    let trimmed = word.trim_end_matches(|c: char| c.is_ascii_digit());
    let trimmed = trimmed.trim_end_matches('-');
    lookup(OWN_MARKS, &word)
        .or_else(|| lookup(OWN_MARKS, trimmed))
        .unwrap_or(OWN_FALLBACK)
}

pub fn mark_file(preset: Option<&str>, own: bool, agent: Option<&str>) -> Option<&'static str> {
    if own {
        return Some(own_mark_file(agent));
    }
    let preset = preset?;
    if preset == MIRASIM_GROUP {
        return Some(MIRASIM_GROUP);
    }
    if let Some(id) = preset.strip_prefix("mirasim_") {
        return Some(lookup(MIRASIM_MARKS, id).unwrap_or(MIRASIM_GROUP));
    }
    lookup(MARKS, preset)
}

pub fn agent_svg(file: &str) -> Option<&'static [u8]> {
    match file {
        "antigravity-color" => Some(include_bytes!("../assets/agents/antigravity-color.svg")),
        "claudecode-color" => Some(include_bytes!("../assets/agents/claudecode-color.svg")),
        "codebuddy-color" => Some(include_bytes!("../assets/agents/codebuddy-color.svg")),
        "codex-color" => Some(include_bytes!("../assets/agents/codex-color.svg")),
        "copilot-color" => Some(include_bytes!("../assets/agents/copilot-color.svg")),
        "dsh" => Some(include_bytes!("../assets/agents/dsh.svg")),
        "grok" => Some(include_bytes!("../assets/agents/grok.svg")),
        "hermesagent" => Some(include_bytes!("../assets/agents/hermesagent.svg")),
        "kimi" => Some(include_bytes!("../assets/agents/kimi.svg")),
        "kiro" => Some(include_bytes!("../assets/agents/kiro.svg")),
        "minimax-code" => Some(include_bytes!("../assets/agents/minimax-code.svg")),
        "mirasim" => Some(include_bytes!("../assets/agents/mirasim.svg")),
        "miromind" => Some(include_bytes!("../assets/agents/miromind.svg")),
        "openclaw-color" => Some(include_bytes!("../assets/agents/openclaw-color.svg")),
        "opencode" => Some(include_bytes!("../assets/agents/opencode.svg")),
        "pi" => Some(include_bytes!("../assets/agents/pi.svg")),
        "qoder-color" => Some(include_bytes!("../assets/agents/qoder-color.svg")),
        "qwen-color" => Some(include_bytes!("../assets/agents/qwen-color.svg")),
        "raven" => Some(include_bytes!("../assets/agents/raven.svg")),
        "raven-code" => Some(include_bytes!("../assets/agents/raven-code.svg")),
        "raven-design" => Some(include_bytes!("../assets/agents/raven-design.svg")),
        "raven-oncall" => Some(include_bytes!("../assets/agents/raven-oncall.svg")),
        "raven-research" => Some(include_bytes!("../assets/agents/raven-research.svg")),
        "zai" => Some(include_bytes!("../assets/agents/zai.svg")),
        _ => None,
    }
}

pub fn avatar_still(file: &str) -> Option<&'static [u8]> {
    match file {
        "raven" => Some(include_bytes!("../assets/avatars/raven-still.webp")),
        "raven-code" => Some(include_bytes!("../assets/avatars/raven-code-still.webp")),
        "raven-design" => Some(include_bytes!("../assets/avatars/raven-design-still.webp")),
        "raven-oncall" => Some(include_bytes!("../assets/avatars/raven-oncall-still.webp")),
        "raven-research" => Some(include_bytes!(
            "../assets/avatars/raven-research-still.webp"
        )),
        _ => None,
    }
}

pub fn avatar_moving(file: &str) -> Option<&'static [u8]> {
    match file {
        "raven" => Some(include_bytes!("../assets/avatars/raven.webp")),
        "raven-code" => Some(include_bytes!("../assets/avatars/raven-code.webp")),
        "raven-design" => Some(include_bytes!("../assets/avatars/raven-design.webp")),
        "raven-oncall" => Some(include_bytes!("../assets/avatars/raven-oncall.webp")),
        "raven-research" => Some(include_bytes!("../assets/avatars/raven-research.webp")),
        _ => None,
    }
}

pub fn flat_moving(file: &str) -> Option<&'static [u8]> {
    match file {
        "raven" => Some(include_bytes!("../assets/avatars/raven-flat.webp")),
        "raven-code" => Some(include_bytes!("../assets/avatars/raven-code-flat.webp")),
        "raven-design" => Some(include_bytes!("../assets/avatars/raven-design-flat.webp")),
        "raven-oncall" => Some(include_bytes!("../assets/avatars/raven-oncall-flat.webp")),
        "raven-research" => Some(include_bytes!("../assets/avatars/raven-research-flat.webp")),
        _ => None,
    }
}

fn provider_bytes(icon: &str) -> Option<&'static [u8]> {
    match icon {
        "ai302" => Some(include_bytes!("../assets/providers/ai302.svg")),
        "aihubmix" => Some(include_bytes!("../assets/providers/aihubmix.svg")),
        "aionly" => Some(include_bytes!("../assets/providers/aionly.svg")),
        "alayanew" => Some(include_bytes!("../assets/providers/alayanew.svg")),
        "alibabacloud" => Some(include_bytes!("../assets/providers/alibabacloud.svg")),
        "amd" => Some(include_bytes!("../assets/providers/amd.svg")),
        "anthropic" => Some(include_bytes!("../assets/providers/anthropic.svg")),
        "azureai" => Some(include_bytes!("../assets/providers/azureai.svg")),
        "baichuan" => Some(include_bytes!("../assets/providers/baichuan.svg")),
        "baiducloud" => Some(include_bytes!("../assets/providers/baiducloud.svg")),
        "burncloud" => Some(include_bytes!("../assets/providers/burncloud.svg")),
        "cerebras" => Some(include_bytes!("../assets/providers/cerebras.svg")),
        "cerebras-dark" => Some(include_bytes!("../assets/providers/cerebras-dark.svg")),
        "codex" => Some(include_bytes!("../assets/providers/codex.svg")),
        "codex-dark" => Some(include_bytes!("../assets/providers/codex-dark.svg")),
        "deepseek" => Some(include_bytes!("../assets/providers/deepseek.svg")),
        "dmxapi" => Some(include_bytes!("../assets/providers/dmxapi.svg")),
        "doc2x" => Some(include_bytes!("../assets/providers/doc2x.svg")),
        "fireworks" => Some(include_bytes!("../assets/providers/fireworks.svg")),
        "gemini" => Some(include_bytes!("../assets/providers/gemini.svg")),
        "githubcopilot" => Some(include_bytes!("../assets/providers/githubcopilot.svg")),
        "githubcopilot-dark" => Some(include_bytes!("../assets/providers/githubcopilot-dark.svg")),
        "gpustack" => Some(include_bytes!("../assets/providers/gpustack.svg")),
        "grok" => Some(include_bytes!("../assets/providers/grok.svg")),
        "grok-dark" => Some(include_bytes!("../assets/providers/grok-dark.svg")),
        "groq" => Some(include_bytes!("../assets/providers/groq.svg")),
        "huggingface" => Some(include_bytes!("../assets/providers/huggingface.svg")),
        "kimi" => Some(include_bytes!("../assets/providers/kimi.svg")),
        "kimi-dark" => Some(include_bytes!("../assets/providers/kimi-dark.svg")),
        "lanyun" => Some(include_bytes!("../assets/providers/lanyun.svg")),
        "lmstudio" => Some(include_bytes!("../assets/providers/lmstudio.svg")),
        "longcat" => Some(include_bytes!("../assets/providers/longcat.svg")),
        "longcat-dark" => Some(include_bytes!("../assets/providers/longcat-dark.svg")),
        "mineru" => Some(include_bytes!("../assets/providers/mineru.svg")),
        "minimax" => Some(include_bytes!("../assets/providers/minimax.svg")),
        "minimax-dark" => Some(include_bytes!("../assets/providers/minimax-dark.svg")),
        "mistral" => Some(include_bytes!("../assets/providers/mistral.svg")),
        "modelscope" => Some(include_bytes!("../assets/providers/modelscope.svg")),
        "moonshot" => Some(include_bytes!("../assets/providers/moonshot.svg")),
        "moonshot-dark" => Some(include_bytes!("../assets/providers/moonshot-dark.svg")),
        "nvidia" => Some(include_bytes!("../assets/providers/nvidia.svg")),
        "ocoolai" => Some(include_bytes!("../assets/providers/ocoolai.svg")),
        "ocoolai-dark" => Some(include_bytes!("../assets/providers/ocoolai-dark.svg")),
        "ollama" => Some(include_bytes!("../assets/providers/ollama.svg")),
        "ollama-dark" => Some(include_bytes!("../assets/providers/ollama-dark.svg")),
        "openai" => Some(include_bytes!("../assets/providers/openai.svg")),
        "openai-dark" => Some(include_bytes!("../assets/providers/openai-dark.svg")),
        "openrouter" => Some(include_bytes!("../assets/providers/openrouter.svg")),
        "openrouter-dark" => Some(include_bytes!("../assets/providers/openrouter-dark.svg")),
        "opper" => Some(include_bytes!("../assets/providers/opper.svg")),
        "ovms" => Some(include_bytes!("../assets/providers/ovms.svg")),
        "paddleocr" => Some(include_bytes!("../assets/providers/paddleocr.svg")),
        "perplexity" => Some(include_bytes!("../assets/providers/perplexity.svg")),
        "ph8" => Some(include_bytes!("../assets/providers/ph8.svg")),
        "poe" => Some(include_bytes!("../assets/providers/poe.svg")),
        "poe-dark" => Some(include_bytes!("../assets/providers/poe-dark.svg")),
        "ppio" => Some(include_bytes!("../assets/providers/ppio.svg")),
        "qiniu" => Some(include_bytes!("../assets/providers/qiniu.svg")),
        "siliconcloud" => Some(include_bytes!("../assets/providers/siliconcloud.svg")),
        "sophnet" => Some(include_bytes!("../assets/providers/sophnet.svg")),
        "splash" => Some(include_bytes!("../assets/providers/splash.svg")),
        "stepfun" => Some(include_bytes!("../assets/providers/stepfun.svg")),
        "tencentcloud" => Some(include_bytes!("../assets/providers/tencentcloud.svg")),
        "together" => Some(include_bytes!("../assets/providers/together.svg")),
        "vllm" => Some(include_bytes!("../assets/providers/vllm.svg")),
        "volcengine" => Some(include_bytes!("../assets/providers/volcengine.svg")),
        "xai" => Some(include_bytes!("../assets/providers/xai.svg")),
        "xai-dark" => Some(include_bytes!("../assets/providers/xai-dark.svg")),
        "xiaomimimo" => Some(include_bytes!("../assets/providers/xiaomimimo.svg")),
        "xiaomimimo-dark" => Some(include_bytes!("../assets/providers/xiaomimimo-dark.svg")),
        "xirang" => Some(include_bytes!("../assets/providers/xirang.svg")),
        "zai" => Some(include_bytes!("../assets/providers/zai.svg")),
        "zai-dark" => Some(include_bytes!("../assets/providers/zai-dark.svg")),
        "zhipu" => Some(include_bytes!("../assets/providers/zhipu.svg")),
        "zhipu-dark" => Some(include_bytes!("../assets/providers/zhipu-dark.svg")),
        _ => None,
    }
}

fn fallback_cache() -> &'static ImageCache {
    static CACHE: OnceLock<ImageCache> = OnceLock::new();
    CACHE.get_or_init(|| ImageCache::new(std::sync::Arc::new(|| {})))
}

/// Demo scenes wait for their embedded fixtures so the first snapshot is deterministic.
/// Interactive windows repaint when the cache worker finishes decoding.
/// The brand mark of a channel entrance: the file name and whether the mark
/// sits inset on a plate rather than filling the frame.
pub fn channel_mark(id: &str) -> Option<(&'static str, bool)> {
    Some(match id {
        "dingtalk" => ("dingtalk.png", false),
        "discord" => ("discord.png", false),
        "feishu" => ("feishu.png", false),
        "matrix" => ("matrix.svg", true),
        "mochat" => ("mochat.svg", false),
        "qq" => ("qq.png", false),
        "slack" => ("slack.png", false),
        "telegram" => ("telegram.png", false),
        "wecom" => ("wecom.png", false),
        "weixin" => ("weixin.png", false),
        "whatsapp" => ("whatsapp.png", false),
        _ => return None,
    })
}

pub fn channel_asset(file: &str) -> Option<&'static [u8]> {
    match file {
        "dingtalk.png" => Some(include_bytes!("../assets/channels/dingtalk.png")),
        "discord.png" => Some(include_bytes!("../assets/channels/discord.png")),
        "feishu.png" => Some(include_bytes!("../assets/channels/feishu.png")),
        "matrix.svg" => Some(include_bytes!("../assets/channels/matrix.svg")),
        "mochat.svg" => Some(include_bytes!("../assets/channels/mochat.svg")),
        "qq.png" => Some(include_bytes!("../assets/channels/qq.png")),
        "slack.png" => Some(include_bytes!("../assets/channels/slack.png")),
        "telegram.png" => Some(include_bytes!("../assets/channels/telegram.png")),
        "wecom.png" => Some(include_bytes!("../assets/channels/wecom.png")),
        "weixin.png" => Some(include_bytes!("../assets/channels/weixin.png")),
        "whatsapp.png" => Some(include_bytes!("../assets/channels/whatsapp.png")),
        _ => None,
    }
}

pub fn channel_pixels(state: &State, id: &str, size: f32) -> Option<Pixels> {
    let (file, inset) = channel_mark(id)?;
    let bytes = channel_asset(file)?;
    let inner = if inset { size * 0.58 } else { size };
    let key = format!("channel:{id}:{size:.1}:{}", light_mode(state));
    let svg_pt = file.ends_with(".svg").then_some(inner);
    cached_pixels(state, &key, bytes, svg_pt)
}

fn light_mode(state: &State) -> bool {
    matches!(state.theme, crate::app::Theme::Light)
}

pub fn cached_pixels(
    state: &State,
    key: &str,
    bytes: &'static [u8],
    svg_pt: Option<f32>,
) -> Option<Pixels> {
    if let Ok(assets) = state.assets.lock()
        && let Some(image) = assets.get(key)
    {
        return image.is_ready().then(|| image.pixels().clone());
    }
    let cache = state.images.as_ref().unwrap_or_else(|| fallback_cache());
    let image = match svg_pt {
        Some(pt) => cache.svg(bytes, pt, 2.0),
        None => cache.load(bytes),
    };
    if state.images.is_none() || state.connection == Connection::Demo {
        let _ = image.wait();
    }
    let pixels = image.is_ready().then(|| image.pixels().clone());
    if let Ok(mut assets) = state.assets.lock() {
        assets.insert(key.to_owned(), image);
    }
    pixels
}

pub fn avatar_image(
    state: &State,
    file: &str,
    style: AvatarStyle,
    moving: bool,
    size: f32,
) -> Option<Pixels> {
    if style == AvatarStyle::Flat {
        if moving && let Some(bytes) = flat_moving(file) {
            let key = format!("flat:{file}:move");
            if let Some(pixels) = cached_pixels(state, &key, bytes, None) {
                return Some(pixels);
            }
        }
        let bytes = agent_svg(file)?;
        let key = format!("svg:{file}:{size:.1}");
        return cached_pixels(state, &key, bytes, Some(size));
    }
    let still = cached_pixels(
        state,
        &format!("avatar:{file}:still"),
        avatar_still(file)?,
        None,
    )?;
    if moving && let Some(bytes) = avatar_moving(file) {
        let key = format!("avatar:{file}:move");
        if let Some(pixels) = cached_pixels(state, &key, bytes, None) {
            return Some(pixels);
        }
    }
    Some(still)
}

pub fn mark_image(state: &State, file: &str, size: f32) -> Option<Pixels> {
    let bytes = agent_svg(file)?;
    let key = format!("svg:{file}:{size:.1}");
    cached_pixels(state, &key, bytes, Some(size))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn provider_marks_follow_the_shared_id_table() {
        assert!(provider_icon("anthropic", false).is_some());
        assert!(provider_icon("radeon_cloud", false).is_some());
        assert!(provider_icon("openai", true).is_some());
        assert_ne!(
            provider_icon("openai", false),
            provider_icon("openai", true)
        );
        assert!(provider_icon("not-a-vendor", false).is_none());
    }

    #[test]
    fn agent_marks_resolve_presets_and_own_names() {
        assert_eq!(mark_file(Some("codex"), false, None), Some("codex-color"));
        assert_eq!(
            mark_file(Some("mirasim_claude"), false, None),
            Some("claudecode-color")
        );
        assert_eq!(
            mark_file(Some("mirasim_unknown"), false, None),
            Some("mirasim")
        );
        assert_eq!(
            mark_file(None, true, Some("Raven-Design-1")),
            Some("raven-design")
        );
        assert_eq!(mark_file(None, true, Some("Raven-PPT")), Some("raven"));
        assert_eq!(
            mark_file(Some("codex"), true, Some("Raven-Code")),
            Some("raven-code")
        );
        assert_eq!(mark_file(None, false, None), None);
    }

    #[test]
    fn every_team_avatar_ships_still_moving_and_flat_drawings() {
        let state = State::default();
        for file in [
            "raven",
            "raven-code",
            "raven-design",
            "raven-oncall",
            "raven-research",
        ] {
            assert!(avatar_still(file).is_some(), "no still for {file}");
            assert!(
                avatar_moving(file).is_some(),
                "no moving drawing for {file}"
            );
            assert!(agent_svg(file).is_some(), "no flat drawing for {file}");
            assert!(
                flat_moving(file).is_some(),
                "no flat moving drawing for {file}"
            );
            assert!(avatar_image(&state, file, AvatarStyle::Flat, true, 32.0).is_some());
            assert!(avatar_image(&state, file, AvatarStyle::Flat, false, 32.0).is_some());
            assert!(avatar_image(&state, file, AvatarStyle::Material, true, 32.0).is_some());
            let assets = state.assets.lock().unwrap();
            assert!(
                !assets[&format!("avatar:{file}:still")].is_animated(),
                "{file}"
            );
            assert!(
                assets[&format!("avatar:{file}:move")].is_animated(),
                "{file}"
            );
            assert!(assets[&format!("flat:{file}:move")].is_animated(), "{file}");
            assert!(!assets[&format!("svg:{file}:32.0")].is_animated(), "{file}");
        }
    }
}
