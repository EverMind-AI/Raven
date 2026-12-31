//! The reader's own clock, and the moments a transcript carries.
//!
//! A stored message names the moment it was written in the server's own
//! wall clock, with no zone attached: `2026-10-30T09:28:33.706973`. A
//! transcript reads that moment the way the web transcript reads it -- as a
//! clock for today, a date and a clock for this year, and the full date for
//! anything older.

/// A moment on a wall clock: the parts a transcript shows.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Moment {
    pub year: i32,
    pub month: u32,
    pub day: u32,
    pub hour: u32,
    pub minute: u32,
}

impl Moment {
    /// Whether this moment falls on the same day as another.
    pub fn same_day(&self, other: &Moment) -> bool {
        self.year == other.year && self.month == other.month && self.day == other.day
    }

    /// The days between two moments, counted on the calendar.
    pub fn days_since(&self, earlier: &Moment) -> i64 {
        days_from_civil(self.year, self.month, self.day)
            - days_from_civil(earlier.year, earlier.month, earlier.day)
    }

    /// The minutes between two moments.
    pub fn minutes_since(&self, earlier: &Moment) -> i64 {
        self.days_since(earlier) * 24 * 60
            + (self.hour as i64 - earlier.hour as i64) * 60
            + (self.minute as i64 - earlier.minute as i64)
    }

    /// The same moment, some days earlier.
    pub fn days_ago(self, days: i64) -> Moment {
        let (year, month, day) =
            civil_from_days(days_from_civil(self.year, self.month, self.day) - days);
        Moment {
            year,
            month,
            day,
            hour: self.hour,
            minute: self.minute,
        }
    }
}

/// The moment now, on the reader's own clock.
pub fn now() -> Moment {
    #[cfg(target_arch = "wasm32")]
    {
        browser_now()
    }
    #[cfg(all(unix, not(target_arch = "wasm32")))]
    {
        system_now()
    }
    #[cfg(not(any(unix, target_arch = "wasm32")))]
    {
        utc_now()
    }
}

/// Read a moment off an ISO-8601 timestamp.
///
/// The zone the stamp was written in is not carried, and the wall clock it
/// names is read as it stands: the server writes the reader's own clock, so
/// reading it straight is what keeps the two in step.
pub fn parse(value: &str) -> Option<Moment> {
    let value = value.trim();
    let (date, rest) = value.split_once(['T', ' '])?;
    let mut date_parts = date.split('-');
    let year: i32 = date_parts.next()?.parse().ok()?;
    let month: u32 = date_parts.next()?.parse().ok()?;
    let day: u32 = date_parts.next()?.parse().ok()?;
    if date_parts.next().is_some() || !(1..=12).contains(&month) || !(1..=31).contains(&day) {
        return None;
    }
    let mut time_parts = rest.split(':');
    let hour: u32 = time_parts.next()?.parse().ok()?;
    let minute: u32 = time_parts.next()?.parse().ok()?;
    if hour > 23 || minute > 59 {
        return None;
    }
    Some(Moment {
        year,
        month,
        day,
        hour,
        minute,
    })
}

/// Read a trajectory timestamp on one timeline. Older, zone-less stamps use UTC.
pub fn parse_ms(value: &str) -> Option<i64> {
    let value = value.trim();
    let date = parse(value)?;
    if !(1..=9999).contains(&date.year) {
        return None;
    }
    let days = days_from_civil(date.year, date.month, date.day);
    if civil_from_days(days) != (date.year, date.month, date.day) {
        return None;
    }
    let (_, time) = value.split_once(['T', ' '])?;
    let (clock, offset) = if let Some(at) = time.find(['+', '-']) {
        let zone = &time[at + 1..];
        let (h, m) = zone.split_once(':').or_else(|| zone.split_at_checked(2))?;
        let hour: u8 = h.parse().ok()?;
        let minute: u8 = if m.is_empty() { 0 } else { m.parse().ok()? };
        if hour > 23 || minute > 59 {
            return None;
        }
        let sign = if time.as_bytes()[at] == b'+' { 1 } else { -1 };
        (&time[..at], sign * (hour as i64 * 60 + minute as i64))
    } else {
        (time.trim_end_matches(['Z', 'z']), 0)
    };
    let seconds = clock.splitn(3, ':').nth(2).unwrap_or("0");
    let (whole, fraction) = seconds.split_once('.').unwrap_or((seconds, ""));
    let seconds: u8 = whole.parse().ok()?;
    if seconds > 59 || !fraction.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    let millis = fraction
        .bytes()
        .chain(std::iter::repeat(b'0'))
        .take(3)
        .fold(0i64, |n, digit| 10 * n + i64::from(digit - b'0'));
    let minutes = days * 1440 + date.hour as i64 * 60 + date.minute as i64 - offset;
    Some(minutes * 60_000 + seconds as i64 * 1000 + millis)
}

/// When a moment reads: today needs only a clock, older needs the date.
pub fn stamp(when: &Moment, now: &Moment) -> String {
    let clock = format!("{:02}:{:02}", when.hour, when.minute);
    if when.same_day(now) {
        return clock;
    }
    let dated = format!("{:02}-{:02} {clock}", when.month, when.day);
    if when.year == now.year {
        dated
    } else {
        format!("{}-{}", when.year, dated)
    }
}

/// When a moment reads beside a row: the clock today, a word for the last two
/// days, and only the date beyond that.
pub fn when_text(when: &Moment, now: &Moment) -> String {
    if when.same_day(now) {
        return format!("{:02}:{:02}", when.hour, when.minute);
    }
    let days = now.days_since(when);
    if days == 1 {
        return crate::i18n::shared("gui.time.yest").unwrap_or_else(|| "yesterday".into());
    }
    if days == 2 {
        return crate::i18n::shared("gui.time.dbyest").unwrap_or_else(|| "2 days ago".into());
    }
    let month = when.month.to_string();
    let day = when.day.to_string();
    if when.year == now.year {
        crate::i18n::shared_fill("gui.time.md", &[("m", &month), ("d", &day)])
    } else {
        let year = when.year.to_string();
        crate::i18n::shared_fill("gui.time.ymd", &[("y", &year), ("m", &month), ("d", &day)])
    }
}

/// The moment a Unix timestamp (in seconds, fractions allowed) falls on, on
/// the reader's own clock.
#[cfg(all(unix, not(target_arch = "wasm32")))]
#[allow(unsafe_code)]
pub fn from_epoch(seconds: f64) -> Option<Moment> {
    if !seconds.is_finite() {
        return None;
    }
    let stamp = seconds as libc::time_t;
    let mut broken: libc::tm = unsafe { std::mem::zeroed() };
    if unsafe { libc::localtime_r(&stamp, &mut broken) }.is_null() {
        return None;
    }
    Some(Moment {
        year: broken.tm_year as i32 + 1900,
        month: broken.tm_mon as u32 + 1,
        day: broken.tm_mday as u32,
        hour: broken.tm_hour as u32,
        minute: broken.tm_min as u32,
    })
}

#[cfg(target_arch = "wasm32")]
pub fn from_epoch(seconds: f64) -> Option<Moment> {
    if !seconds.is_finite() {
        return None;
    }
    let date = js_sys::Date::new(&wasm_bindgen::JsValue::from_f64(seconds * 1000.0));
    Some(Moment {
        year: date.get_full_year() as i32,
        month: date.get_month() as u32 + 1,
        day: date.get_date() as u32,
        hour: date.get_hours() as u32,
        minute: date.get_minutes() as u32,
    })
}

#[cfg(not(any(unix, target_arch = "wasm32")))]
pub fn from_epoch(seconds: f64) -> Option<Moment> {
    if !seconds.is_finite() {
        return None;
    }
    let whole = seconds.floor() as i64;
    let days = whole.div_euclid(86_400);
    let rest = whole.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    Some(Moment {
        year,
        month,
        day,
        hour: (rest / 3_600) as u32,
        minute: ((rest % 3_600) / 60) as u32,
    })
}

/// An instant worded against today: today, yesterday, tomorrow, or a date.
pub fn instant_label(ms: u64, now: &Moment) -> String {
    let Some(when) = from_epoch(ms as f64 / 1000.0) else {
        return String::new();
    };
    let clock = format!("{:02}:{:02}", when.hour, when.minute);
    if when.same_day(now) {
        return crate::i18n::fill("today {hm}", &[("hm", &clock)]);
    }
    let days = now.days_since(&when);
    if days == 1 {
        return crate::i18n::fill("yesterday {hm}", &[("hm", &clock)]);
    }
    if days == -1 {
        return crate::i18n::fill("tomorrow {hm}", &[("hm", &clock)]);
    }
    crate::i18n::fill(
        "{m}/{d} {hm}",
        &[
            ("m", &when.month.to_string()),
            ("d", &when.day.to_string()),
            ("hm", &clock),
        ],
    )
}

/// The current instant in milliseconds since the epoch.
pub fn now_ms() -> u64 {
    #[cfg(target_arch = "wasm32")]
    {
        js_sys::Date::now() as u64
    }
    #[cfg(not(target_arch = "wasm32"))]
    {
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|since| since.as_millis() as u64)
            .unwrap_or(0)
    }
}

/// A duration in one compact spelling: whole seconds under a minute, minutes
/// and seconds past it, hours and minutes past an hour.
pub fn duration_text(ms: u64) -> String {
    let total = ms / 1000;
    let hours = total / 3600;
    let minutes = (total % 3600) / 60;
    let seconds = total % 60;
    if hours > 0 {
        format!("{hours}h {minutes}m")
    } else if minutes > 0 {
        format!("{minutes}m {seconds}s")
    } else {
        format!("{seconds}s")
    }
}

/// A Unix timestamp read beside a row, or nothing when none was measured.
pub fn when_label(epoch_s: f64, now: &Moment) -> String {
    if !epoch_s.is_finite() || epoch_s <= 0.0 {
        return String::new();
    }
    from_epoch(epoch_s)
        .map(|when| when_text(&when, now))
        .unwrap_or_default()
}

/// A moment on the reader's wall clock with seconds and milliseconds, for
/// the trajectory page's ruler, playhead and window labels.
#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub struct Instant {
    pub year: i32,
    pub month: u32,
    pub day: u32,
    pub hour: u32,
    pub minute: u32,
    pub second: u32,
    pub millis: u32,
}

impl Instant {
    /// The weekday, Sunday is 0.
    pub fn weekday(&self) -> usize {
        (days_from_civil(self.year, self.month, self.day) + 4).rem_euclid(7) as usize
    }
}

/// The instant a Unix millisecond stamp falls on, on the reader's own clock.
pub fn from_epoch_ms(ms: i64) -> Option<Instant> {
    from_epoch_ms_impl(ms)
}

/// The Unix milliseconds a local wall-clock moment names.
pub fn local_time_ms(year: i32, month: u32, day: u32, hour: i32) -> Option<i64> {
    local_time_ms_impl(year, month, day, hour)
}

/// The first instant of the local day that holds `ms`.
pub fn local_day_start_ms(ms: i64) -> i64 {
    let Some(at) = from_epoch_ms(ms) else {
        return ms - ms.rem_euclid(86_400_000);
    };
    local_time_ms(at.year, at.month, at.day, 0).unwrap_or_else(|| {
        let days = days_from_civil(at.year, at.month, at.day);
        days * 86_400_000
    })
}

#[cfg(all(unix, not(target_arch = "wasm32")))]
#[allow(unsafe_code)]
fn from_epoch_ms_impl(ms: i64) -> Option<Instant> {
    let seconds = ms.div_euclid(1000) as libc::time_t;
    let mut broken: libc::tm = unsafe { std::mem::zeroed() };
    if unsafe { libc::localtime_r(&seconds, &mut broken) }.is_null() {
        return None;
    }
    Some(Instant {
        year: broken.tm_year as i32 + 1900,
        month: broken.tm_mon as u32 + 1,
        day: broken.tm_mday as u32,
        hour: broken.tm_hour as u32,
        minute: broken.tm_min as u32,
        second: broken.tm_sec as u32,
        millis: ms.rem_euclid(1000) as u32,
    })
}

#[cfg(target_arch = "wasm32")]
fn from_epoch_ms_impl(ms: i64) -> Option<Instant> {
    let date = js_sys::Date::new(&wasm_bindgen::JsValue::from_f64(ms as f64));
    Some(Instant {
        year: date.get_full_year() as i32,
        month: date.get_month() as u32 + 1,
        day: date.get_date() as u32,
        hour: date.get_hours() as u32,
        minute: date.get_minutes() as u32,
        second: date.get_seconds() as u32,
        millis: date.get_milliseconds() as u32,
    })
}

#[cfg(not(any(unix, target_arch = "wasm32")))]
fn from_epoch_ms_impl(ms: i64) -> Option<Instant> {
    let days = ms.div_euclid(86_400_000);
    let rest = ms.rem_euclid(86_400_000);
    let (year, month, day) = civil_from_days(days);
    Some(Instant {
        year,
        month,
        day,
        hour: (rest / 3_600_000) as u32,
        minute: ((rest % 3_600_000) / 60_000) as u32,
        second: ((rest % 60_000) / 1_000) as u32,
        millis: (rest % 1_000) as u32,
    })
}

#[cfg(all(unix, not(target_arch = "wasm32")))]
#[allow(unsafe_code)]
fn local_time_ms_impl(year: i32, month: u32, day: u32, hour: i32) -> Option<i64> {
    let mut broken: libc::tm = unsafe { std::mem::zeroed() };
    broken.tm_year = year - 1900;
    broken.tm_mon = month as i32 - 1;
    broken.tm_mday = day as i32;
    broken.tm_hour = hour;
    broken.tm_isdst = -1;
    let seconds = unsafe { libc::mktime(&mut broken) };
    (seconds != -1).then(|| seconds as i64 * 1000)
}

#[cfg(target_arch = "wasm32")]
fn local_time_ms_impl(year: i32, month: u32, day: u32, hour: i32) -> Option<i64> {
    let date = js_sys::Date::new_with_year_month_day_hr_min_sec(
        year as u32,
        month.saturating_sub(1) as i32,
        day as i32,
        hour,
        0,
        0,
    );
    Some(date.get_time() as i64)
}

#[cfg(not(any(unix, target_arch = "wasm32")))]
fn local_time_ms_impl(year: i32, month: u32, day: u32, hour: i32) -> Option<i64> {
    let days = days_from_civil(year, month, day);
    Some(days * 86_400_000 + hour as i64 * 3_600_000)
}

#[cfg(target_arch = "wasm32")]
fn browser_now() -> Moment {
    let date = js_sys::Date::new_0();
    Moment {
        year: date.get_full_year() as i32,
        month: date.get_month() as u32 + 1,
        day: date.get_date() as u32,
        hour: date.get_hours() as u32,
        minute: date.get_minutes() as u32,
    }
}

#[cfg(all(unix, not(target_arch = "wasm32")))]
#[allow(unsafe_code)]
fn system_now() -> Moment {
    let seconds = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|since| since.as_secs() as libc::time_t)
        .unwrap_or(0);
    let mut broken: libc::tm = unsafe { std::mem::zeroed() };
    unsafe { libc::localtime_r(&seconds, &mut broken) };
    Moment {
        year: broken.tm_year as i32 + 1900,
        month: broken.tm_mon as u32 + 1,
        day: broken.tm_mday as u32,
        hour: broken.tm_hour as u32,
        minute: broken.tm_min as u32,
    }
}

#[cfg(not(any(unix, target_arch = "wasm32")))]
fn utc_now() -> Moment {
    let seconds = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|since| since.as_secs() as i64)
        .unwrap_or(0);
    let days = seconds.div_euclid(86_400);
    let rest = seconds.rem_euclid(86_400);
    let (year, month, day) = civil_from_days(days);
    Moment {
        year,
        month,
        day,
        hour: (rest / 3_600) as u32,
        minute: ((rest % 3_600) / 60) as u32,
    }
}

/// The calendar date a count of days since the epoch falls on.
fn civil_from_days(days: i64) -> (i32, u32, u32) {
    let shifted = days + 719_468;
    let era = if shifted >= 0 {
        shifted
    } else {
        shifted - 146_096
    } / 146_097;
    let day_of_era = (shifted - era * 146_097) as u64;
    let year_of_era =
        (day_of_era - day_of_era / 1_460 + day_of_era / 36_524 - day_of_era / 146_096) / 365;
    let year = year_of_era as i64 + era * 400;
    let day_of_year = day_of_era - (365 * year_of_era + year_of_era / 4 - year_of_era / 100);
    let month_of_year = (5 * day_of_year + 2) / 153;
    let day = (day_of_year - (153 * month_of_year + 2) / 5 + 1) as u32;
    let month = if month_of_year < 10 {
        month_of_year + 3
    } else {
        month_of_year - 9
    } as u32;
    (if month <= 2 { year + 1 } else { year } as i32, month, day)
}

/// The count of days since the epoch a calendar date falls on.
fn days_from_civil(year: i32, month: u32, day: u32) -> i64 {
    let shifted = year as i64 - i64::from(month <= 2);
    let era = if shifted >= 0 { shifted } else { shifted - 399 } / 400;
    let year_of_era = (shifted - era * 400) as u64;
    let month = month as u64;
    let day_of_year =
        (153 * (if month > 2 { month - 3 } else { month + 9 }) + 2) / 5 + day as u64 - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    era * 146_097 + day_of_era as i64 - 719_468
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_duration_is_spelled_in_one_way() {
        assert_eq!(super::duration_text(45_000), "45s");
        assert_eq!(super::duration_text(200_000), "3m 20s");
        assert_eq!(super::duration_text(7_500_000), "2h 5m");
        assert_eq!(super::duration_text(0), "0s");
    }

    fn moment(year: i32, month: u32, day: u32, hour: u32, minute: u32) -> Moment {
        Moment {
            year,
            month,
            day,
            hour,
            minute,
        }
    }

    #[test]
    fn reads_a_stamp_the_server_wrote() {
        let read = parse("2026-10-30T09:28:33.706973").expect("the stamp is there");
        assert_eq!(read, moment(2026, 10, 30, 9, 28));
        assert_eq!(
            parse("2026-10-30 09:28").expect("the stamp is there"),
            moment(2026, 10, 30, 9, 28)
        );
    }

    #[test]
    fn reads_a_timestamp_in_milliseconds() {
        assert_eq!(parse_ms("1970-01-01T00:00:00Z"), Some(0));
        assert_eq!(
            parse_ms("2026-10-28T10:00:01.250Z"),
            Some(1_793_181_601_250)
        );
        assert_eq!(
            parse_ms("2026-10-28T12:00:00+02:00"),
            parse_ms("2026-10-28T10:00:00Z")
        );
        assert_eq!(parse_ms("1970-01-01T00:00:00.123456-0130"), Some(5_400_123));
        assert!(parse_ms("1970-02-30T00:00:00Z").is_none());
        assert!(parse_ms("1970-01-01T00:00:00+99:99").is_none());
        assert!(parse_ms("not a time").is_none());
    }

    #[test]
    fn reads_nothing_from_a_stamp_it_cannot_place() {
        assert!(parse("").is_none());
        assert!(parse("yesterday").is_none());
        assert!(parse("2026-10-30").is_none());
        assert!(parse("2026-13-30T09:28").is_none());
        assert!(parse("2026-10-30T25:28").is_none());
    }

    #[test]
    fn today_needs_only_a_clock() {
        let now = moment(2026, 10, 30, 18, 0);
        assert_eq!(stamp(&moment(2026, 10, 30, 9, 28), &now), "09:28");
    }

    #[test]
    fn the_gap_between_two_moments_is_counted() {
        let first = moment(2026, 10, 30, 9, 20);
        let second = moment(2026, 10, 30, 9, 50);
        assert_eq!(second.minutes_since(&first), 30);
        assert_eq!(
            moment(2026, 11, 1, 9, 20).minutes_since(&first),
            2 * 24 * 60
        );
        assert_eq!(second.days_since(&first), 0);
        assert_eq!(moment(2026, 10, 31, 0, 0).days_since(&first), 1);
    }

    #[test]
    fn days_ago_walks_the_calendar_back() {
        let start = moment(2026, 3, 1, 9, 28);
        assert_eq!(start.days_ago(1), moment(2026, 2, 28, 9, 28));
        assert_eq!(start.days_ago(365), moment(2025, 3, 1, 9, 28));
        assert_eq!(
            moment(2026, 1, 1, 0, 0).days_ago(1),
            moment(2025, 12, 31, 0, 0)
        );
    }

    #[test]
    fn older_needs_the_date() {
        let now = moment(2026, 10, 30, 18, 0);
        assert_eq!(stamp(&moment(2026, 10, 29, 9, 28), &now), "10-29 09:28");
        assert_eq!(
            stamp(&moment(2025, 10, 29, 9, 28), &now),
            "2025-10-29 09:28"
        );
    }

    #[test]
    fn a_moment_beside_a_row_reads_as_a_clock_word_or_date() {
        crate::i18n::set_language("en");
        let now = moment(2026, 12, 22, 12, 0);
        assert_eq!(when_text(&moment(2026, 12, 22, 9, 5), &now), "09:05");
        assert_eq!(when_text(&moment(2026, 12, 21, 9, 5), &now), "yesterday");
        assert_eq!(when_text(&moment(2026, 12, 20, 9, 5), &now), "2 days ago");
        assert_eq!(when_text(&moment(2026, 12, 10, 9, 5), &now), "12/10");
        assert_eq!(when_text(&moment(2025, 12, 10, 9, 5), &now), "2025/12/10");
    }

    #[test]
    fn an_instant_is_worded_against_today() {
        crate::i18n::set_language("en");
        let ms = 1_767_000_000_000_u64;
        let now = from_epoch(ms as f64 / 1000.0).expect("the instant is here");
        let yesterday = now.days_ago(-1);
        let tomorrow = now.days_ago(1);
        assert_eq!(
            instant_label(ms, &now),
            format!("today {:02}:{:02}", now.hour, now.minute)
        );
        assert_eq!(
            instant_label(ms, &yesterday),
            format!("yesterday {:02}:{:02}", now.hour, now.minute)
        );
        assert_eq!(
            instant_label(ms, &tomorrow),
            format!("tomorrow {:02}:{:02}", now.hour, now.minute)
        );
    }

    #[test]
    fn a_timestamp_becomes_a_moment_and_an_empty_one_says_nothing() {
        assert!(from_epoch(1_700_000_000.0).is_some());
        assert!(from_epoch(f64::NAN).is_none());
        let now = moment(2026, 12, 22, 12, 0);
        assert_eq!(when_label(0.0, &now), "");
    }
}
