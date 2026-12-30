//! Tests for composer behavior.

use super::{Moment, composer_slash_rows, date_line, orbs_that_fit};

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
fn slash_palette_matches_command_prefixes() {
    assert_eq!(composer_slash_rows("/").len(), 2);
    assert_eq!(composer_slash_rows("/c").len(), 2);
    assert_eq!(composer_slash_rows("/co").len(), 1);
    assert_eq!(composer_slash_rows("/compress")[0].0, "/compress");
    assert!(composer_slash_rows("/compress focus").is_empty());
    assert!(composer_slash_rows("hello /clear").is_empty());
    assert!(composer_slash_rows("/zzz").is_empty());
}

#[test]
fn a_question_close_to_the_last_one_gets_no_date_line() {
    let now = moment(2026, 10, 30, 18, 0);
    let earlier = moment(2026, 10, 30, 17, 40);
    assert!(date_line(Some(earlier), Some(&moment(2026, 10, 30, 17, 35)), &now).is_none());
    assert!(date_line(Some(earlier), None, &now).is_none());
    assert!(date_line(None, Some(&moment(2026, 10, 30, 9, 0)), &now).is_none());
}

#[test]
fn a_question_after_a_long_gap_says_when_the_reader_came_back() {
    let now = moment(2026, 10, 30, 18, 0);
    let earlier = moment(2026, 10, 30, 17, 40);
    assert_eq!(
        date_line(Some(earlier), Some(&moment(2026, 10, 30, 9, 0)), &now),
        Some("Today 17:40".to_owned())
    );
    assert_eq!(
        date_line(
            Some(moment(2026, 10, 29, 17, 40)),
            Some(&moment(2026, 10, 28, 9, 0)),
            &now
        ),
        Some("Yesterday 17:40".to_owned())
    );
    assert_eq!(
        date_line(
            Some(moment(2026, 10, 20, 17, 40)),
            Some(&moment(2026, 10, 19, 9, 0)),
            &now
        ),
        Some("10-20 17:40".to_owned())
    );
    assert_eq!(
        date_line(
            Some(moment(2025, 10, 20, 17, 40)),
            Some(&moment(2025, 10, 19, 9, 0)),
            &now
        ),
        Some("2025-10-20 17:40".to_owned())
    );
}

#[test]
fn orb_fit_matches_the_web_stack_geometry() {
    assert_eq!(orbs_that_fit(7, 200.0), 7);
    assert_eq!(orbs_that_fit(5, 114.0), 5);
    assert_eq!(orbs_that_fit(5, 113.0), 3);
    assert_eq!(orbs_that_fit(7, 120.0), 3);
    assert_eq!(orbs_that_fit(4, 10.0), 1);
    assert_eq!(orbs_that_fit(0, 100.0), 0);
}
