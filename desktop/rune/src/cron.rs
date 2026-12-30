//! Schedules in words: a five-field expression read as a sentence, and the
//! controls a stored job reads back into.
//!
//! The raw expression stays in the editor for whoever writes one, but nobody
//! should have to read it: a job says when it runs in words, and only the
//! editor shows the expression that says it.

use crate::clock;
use crate::i18n;
use crate::protocol::CronJob;

/// The frequency a schedule is written in.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Freq {
    Hour,
    Day,
    Week,
    Month,
    Once,
    Cron,
}

/// The controls a stored job reads back into.
#[derive(Clone, Debug)]
pub struct Draft {
    pub freq: Freq,
    pub every_ms: u64,
    pub at: String,
    pub at_local: String,
    pub wd: u32,
    pub dom: u32,
    pub expr: String,
}

/// The mark between two items of a list, which is a word of the language like
/// the items themselves: an ideographic comma reads as Chinese whatever it
/// holds together.
fn sep() -> String {
    i18n::tr(", ")
}

/// The name of a weekday, as the seven-day week numbers it.
fn dow_name(day: &str) -> &'static str {
    match day {
        "0" => "Sun",
        "1" => "Mon",
        "2" => "Tue",
        "3" => "Wed",
        "4" => "Thu",
        "5" => "Fri",
        _ => "Sat",
    }
}

fn all_digits(text: &str) -> bool {
    !text.is_empty() && text.bytes().all(|byte| byte.is_ascii_digit())
}

fn one_or_two_digits(text: &str) -> bool {
    text.len() <= 2 && all_digits(text)
}

fn number(text: &str) -> u32 {
    text.parse().unwrap_or(0)
}

fn pad2(value: u32) -> String {
    format!("{value:02}")
}

/// The two ends of a range field: `13-17`.
fn number_range(text: &str) -> Option<(u32, u32)> {
    let (from, to) = text.split_once('-')?;
    if !all_digits(from) || !all_digits(to) {
        return None;
    }
    Some((number(from), number(to)))
}

/// The step of a `*/5` field.
fn step_number(text: &str) -> Option<u32> {
    let step = text.strip_prefix("*/")?;
    if !all_digits(step) {
        return None;
    }
    Some(number(step))
}

/// The values of a list field: `5,10`.
fn number_list(text: &str) -> Option<Vec<u32>> {
    if !text.contains(',') {
        return None;
    }
    let items: Vec<&str> = text.split(',').collect();
    if items.len() < 2 || !items.iter().all(|item| all_digits(item)) {
        return None;
    }
    Some(items.iter().map(|item| number(item)).collect())
}

/// The weekdays of a list field: `1,2,3`.
fn dow_list(text: &str) -> Option<Vec<&str>> {
    let items: Vec<&str> = text.split(',').collect();
    let known = items.iter().all(|item| {
        item.len() == 1 && item.as_bytes()[0].is_ascii_digit() && item.as_bytes()[0] <= b'6'
    });
    if !known {
        return None;
    }
    Some(items)
}

/// What a schedule means, in words.
pub fn expr_human(expr: &str) -> String {
    let parts: Vec<&str> = expr.split_whitespace().collect();
    let raw = format!("cron {expr}");
    if parts.len() != 5 {
        return raw;
    }
    let (minute, hour, dom, month, dow) = (parts[0], parts[1], parts[2], parts[3], parts[4]);
    if month != "*" {
        return raw;
    }
    // A day of the month is the one shape the rest of this reader cannot
    // word: everything below is a weekday-and-time sentence.
    if dom != "*" {
        if dow != "*" || !one_or_two_digits(dom) || !all_digits(minute) || !all_digits(hour) {
            return raw;
        }
        let hm = format!("{}:{}", pad2(number(hour)), pad2(number(minute)));
        return i18n::fill("Day {d} of each month, {hm}", &[("d", dom), ("hm", &hm)]);
    }
    let day = if dow == "*" {
        i18n::tr("Every day")
    } else if dow == "1-5" {
        i18n::tr("Weekdays")
    } else if dow == "0,6" || dow == "6,0" {
        i18n::tr("Weekends")
    } else if let Some(days) = dow_list(dow) {
        days.iter()
            .map(|day| i18n::tr(dow_name(day)))
            .collect::<Vec<_>>()
            .join(&sep())
    } else {
        return raw;
    };
    let minute_number = all_digits(minute);
    let hour_number = all_digits(hour);
    let hour_range = number_range(hour);
    let minute_step = step_number(minute);
    let hour_step = step_number(hour);
    let minute_list = number_list(minute);
    let hour_list = number_list(hour);
    let time = if minute_number && hour_number {
        format!("{}:{}", pad2(number(hour)), pad2(number(minute)))
    } else if minute_number && hour_list.is_some() {
        hour_list
            .unwrap_or_default()
            .iter()
            .map(|value| format!("{}:{}", pad2(*value), pad2(number(minute))))
            .collect::<Vec<_>>()
            .join(&sep())
    } else if let (Some(step), true) = (hour_step, minute_number) {
        i18n::fill("every {n} h", &[("n", &step.to_string())])
    } else if let (Some(step), true) = (minute_step, hour == "*") {
        i18n::fill("every {n} min", &[("n", &step.to_string())])
    } else {
        let span = if let Some((from, to)) = hour_range {
            format!("{}:00\u{2013}{}:59", pad2(from), pad2(to))
        } else if hour == "*" {
            i18n::tr("all day")
        } else {
            return raw;
        };
        let mm = if let Some(list) = minute_list {
            if list.len() == 2 && list[0] == 0 && list[1] == 30 {
                i18n::tr("every half hour")
            } else {
                let text = list
                    .iter()
                    .map(|value| pad2(*value))
                    .collect::<Vec<_>>()
                    .join("/");
                i18n::fill("at :{m}", &[("m", &text)])
            }
        } else if let Some(step) = minute_step {
            i18n::fill("every {n} min", &[("n", &step.to_string())])
        } else if minute_number && hour_range.is_some() {
            i18n::fill("at :{m}", &[("m", &pad2(number(minute)))])
        } else {
            return raw;
        };
        format!("{span} {mm}")
    };
    format!("{day} {time}")
}

/// An expression read back as the frequency that wrote it.
///
/// Every schedule but "every N hours" and "once" is stored as a cron job, so
/// the editor sent `30 9 * * 3` for "every Wednesday 09:30" and got a row
/// back saying `cron`: reopening the job showed a raw expression in a box
/// nobody had asked to see, and saving from there rewrote a weekly job as a
/// custom one. The three shapes the editor can write are the three read back
/// here, and anything else is genuinely custom.
pub fn expr_shape(expr: &str) -> (Freq, String, Option<u32>, Option<u32>) {
    let text = expr.trim();
    let parts: Vec<&str> = text.split_whitespace().collect();
    if parts.len() != 5 {
        return (Freq::Cron, text.to_owned(), None, None);
    }
    let (minute, hour, dom, month, dow) = (parts[0], parts[1], parts[2], parts[3], parts[4]);
    if month != "*" || !one_or_two_digits(minute) || !one_or_two_digits(hour) {
        return (Freq::Cron, text.to_owned(), None, None);
    }
    let mins = number(minute);
    let hrs = number(hour);
    if mins > 59 || hrs > 23 {
        return (Freq::Cron, text.to_owned(), None, None);
    }
    let at = format!("{}:{}", pad2(hrs), pad2(mins));
    if dom == "*" && dow == "*" {
        return (Freq::Day, at, None, None);
    }
    if dom == "*"
        && dow.len() == 1
        && dow.as_bytes()[0].is_ascii_digit()
        && dow.as_bytes()[0] <= b'6'
    {
        return (Freq::Week, at, Some(number(dow)), None);
    }
    if dow == "*" && one_or_two_digits(dom) {
        let day = number(dom);
        if (1..=31).contains(&day) {
            return (Freq::Month, at, None, Some(day));
        }
    }
    (Freq::Cron, text.to_owned(), None, None)
}

/// A span, in the largest whole unit it divides into.
pub fn every_words(ms: u64) -> String {
    if ms % 3_600_000 == 0 {
        i18n::fill("{n}h", &[("n", &(ms / 3_600_000).to_string())])
    } else if ms % 60_000 == 0 {
        i18n::fill("{n}m", &[("n", &(ms / 60_000).to_string())])
    } else {
        let seconds = (ms as f64 / 1000.0).round() as u64;
        i18n::fill("{n}s", &[("n", &seconds.to_string())])
    }
}

/// An instant, worded against today.
pub fn instant_words(ms: Option<u64>) -> String {
    match ms {
        Some(ms) => clock::instant_label(ms, &clock::now()),
        None => "\u{2014}".into(),
    }
}

/// What a job says when it runs.
pub fn schedule_words(job: &CronJob) -> String {
    match job.kind.as_str() {
        "cron" => expr_human(&job.expr),
        "every" => i18n::shared_fill(
            "gui.cron.every",
            &[("every", &every_words(job.every_ms.unwrap_or(0)))],
        ),
        "at" => i18n::fill("once at {at}", &[("at", &instant_words(job.at_ms))]),
        other => other.to_owned(),
    }
}

/// The controls a stored job reads back into.
pub fn job_draft(job: &CronJob) -> Draft {
    let (freq, at, wd, dom) = match job.kind.as_str() {
        "cron" => {
            let (freq, at, wd, dom) = expr_shape(&job.expr);
            (freq, at, wd.unwrap_or(1), dom.unwrap_or(1))
        }
        "every" => (Freq::Hour, String::new(), 1, 1),
        _ => (Freq::Once, String::new(), 1, 1),
    };
    Draft {
        freq,
        every_ms: job.every_ms.unwrap_or(3_600_000),
        at: if at.is_empty() { "09:00".into() } else { at },
        at_local: local_iso(job.at_ms),
        wd,
        dom,
        expr: job.expr.clone(),
    }
}

/// An instant on the reader's own clock, as the editor writes it.
pub fn local_iso(ms: Option<u64>) -> String {
    let Some(ms) = ms else {
        return String::new();
    };
    let Some(when) = clock::from_epoch(ms as f64 / 1000.0) else {
        return String::new();
    };
    format!(
        "{:04}-{:02}-{:02}T{:02}:{:02}",
        when.year, when.month, when.day, when.hour, when.minute
    )
}

/// An instant the editor writes, read back as its parts.
pub fn parse_iso(text: &str) -> Option<(i32, u32, u32, u32, u32)> {
    let text = text.trim();
    let (date, time) = text.split_once(['T', ' '])?;
    let mut date_parts = date.split('-');
    let year: i32 = date_parts.next()?.parse().ok()?;
    let month: u32 = date_parts.next()?.parse().ok()?;
    let day: u32 = date_parts.next()?.parse().ok()?;
    if date_parts.next().is_some() || !(1..=12).contains(&month) || !(1..=31).contains(&day) {
        return None;
    }
    let mut time_parts = time.split(':');
    let hour: u32 = time_parts.next()?.parse().ok()?;
    let minute: u32 = time_parts.next()?.parse().ok()?;
    if hour > 23 || minute > 59 {
        return None;
    }
    Some((year, month, day, hour, minute))
}

/// The clock of a day, read back as its parts.
pub fn parse_clock(text: &str) -> Option<(u32, u32)> {
    let (hour, minute) = text.trim().split_once(':')?;
    if !all_digits(hour) || !all_digits(minute) {
        return None;
    }
    let hour: u32 = hour.parse().ok()?;
    let minute: u32 = minute.parse().ok()?;
    if hour > 23 || minute > 59 {
        return None;
    }
    Some((hour, minute))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn job(kind: &str, expr: &str) -> CronJob {
        CronJob {
            id: "job".into(),
            name: "Digest".into(),
            enabled: true,
            kind: kind.into(),
            expr: expr.into(),
            every_ms: None,
            at_ms: None,
            tz: String::new(),
            message: "Write the digest.".into(),
            next_run_at_ms: None,
            last_run_at_ms: None,
            last_status: None,
            last_error: None,
        }
    }

    #[test]
    fn a_daily_schedule_reads_in_words() {
        crate::i18n::set_language("en");
        assert_eq!(expr_human("30 9 * * *"), "Every day 09:30");
        assert_eq!(expr_human("0 8 * * 1"), "Mon 08:00");
        assert_eq!(expr_human("15 6 * * 1-5"), "Weekdays 06:15");
        assert_eq!(expr_human("15 6 * * 0,6"), "Weekends 06:15");
        assert_eq!(expr_human("0 0 12 * *"), "Day 12 of each month, 00:00");
    }

    #[test]
    fn an_expression_nobody_can_word_stays_an_expression() {
        crate::i18n::set_language("en");
        assert_eq!(expr_human("0 8 * *"), "cron 0 8 * *");
        assert_eq!(expr_human("0 8 * 3 *"), "cron 0 8 * 3 *");
        assert_eq!(expr_human("*/5 * * * *"), "Every day every 5 min");
    }

    #[test]
    fn an_expression_reads_back_as_the_frequency_that_wrote_it() {
        assert_eq!(expr_shape("30 9 * * *").0, Freq::Day);
        assert_eq!(expr_shape("30 9 * * 3").0, Freq::Week);
        assert_eq!(expr_shape("30 9 * * 3").2, Some(3));
        assert_eq!(expr_shape("30 9 12 * *").0, Freq::Month);
        assert_eq!(expr_shape("30 9 12 * *").3, Some(12));
        assert_eq!(expr_shape("*/5 * * * *").0, Freq::Cron);
    }

    #[test]
    fn a_schedule_says_when_it_runs() {
        crate::i18n::set_language("en");
        assert_eq!(
            schedule_words(&job("cron", "30 9 * * *")),
            "Every day 09:30"
        );
        let mut hourly = job("every", "");
        hourly.every_ms = Some(7_200_000);
        assert_eq!(schedule_words(&hourly), "every 2h");
    }

    #[test]
    fn a_clock_is_read_back_as_its_parts() {
        assert_eq!(parse_clock("09:30"), Some((9, 30)));
        assert_eq!(parse_clock("9:5"), Some((9, 5)));
        assert_eq!(parse_clock("24:00"), None);
        assert_eq!(parse_clock("nine"), None);
    }

    #[test]
    fn an_instant_is_read_back_as_its_parts() {
        assert_eq!(parse_iso("2026-12-24T09:30"), Some((2026, 12, 24, 9, 30)));
        assert_eq!(parse_iso("2026-12-24 09:30"), Some((2026, 12, 24, 9, 30)));
        assert_eq!(parse_iso("2026-13-24T09:30"), None);
        assert_eq!(parse_iso("tomorrow"), None);
    }
}
