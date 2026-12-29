//! The Rust port of `twiceshy/rulecore.py`: refund policy, intent key and the two state tables.
//!
//! Pure functions: no I/O, no clock, no state of their own. The reason texts are part of the behaviour,
//! because the case page and the event log show them. `rust-anything diff` checks this file against what
//! the Python version recorded.

#![forbid(unsafe_code)]

use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::fmt::Write;

/// Port of `policy_decision` (`twiceshy/rulecore.py:11`), that is `policy.decide_refund`.
/// Sums use `i128`: Python integers do not overflow, so amounts near the ends of `i64` must not either.
pub fn policy_decision(
    order_currency: String,
    paid_minor: i64,
    refunded_or_in_flight_minor: i64,
    amount_minor: i64,
    currency: String,
    auto_approve_limit_minor: i64,
    reviewer_approved: bool,
    suspicious: bool,
    auto_approved_today_minor: i64,
    daily_auto_approve_cap_minor: Option<i64>,
    evidence_problems: Vec<String>,
) -> Result<Value, String> {
    let amount = i128::from(amount_minor);
    let refundable = (i128::from(paid_minor) - i128::from(refunded_or_in_flight_minor)).max(0);

    // Reasons a person cannot override: the refund is not possible.
    let mut hard = Vec::new();
    if amount_minor <= 0 {
        hard.push("refund amount must be positive".to_owned());
    }
    if currency != order_currency {
        hard.push(format!(
            "currency {currency} does not match order currency {order_currency}"
        ));
    }
    if amount > refundable {
        hard.push(format!(
            "amount {amount_minor} exceeds refundable {refundable} (paid {paid_minor}, already refunded or \
             in progress {refunded_or_in_flight_minor})"
        ));
    }
    if !hard.is_empty() {
        return Ok(decision("reject", hard, refundable));
    }

    // Reasons for a person to approve it first.
    let mut soft = Vec::new();
    if amount_minor >= auto_approve_limit_minor {
        soft.push(format!(
            "amount {amount_minor} is at or above the auto-approve limit {auto_approve_limit_minor}"
        ));
    }
    if !reviewer_approved {
        soft.push("the reviewer objected".to_owned());
    }
    if suspicious {
        soft.push("the customer message contained instructions aimed at the system".to_owned());
    }
    if !evidence_problems.is_empty() {
        soft.push(format!(
            "the proposal does not match the evidence: {}",
            evidence_problems.join("; ")
        ));
    }
    if let Some(cap) = daily_auto_approve_cap_minor
        && i128::from(auto_approved_today_minor) + amount > i128::from(cap)
    {
        soft.push(format!(
            "refunds approved automatically in the last 24 hours ({auto_approved_today_minor}) plus this one \
             would pass the daily cap {cap}"
        ));
    }
    if !soft.is_empty() {
        return Ok(decision("needs_human", soft, refundable));
    }
    let why = format!(
        "amount {amount_minor} is under the auto-approve limit {auto_approve_limit_minor} and within \
         refundable {refundable}"
    );
    Ok(decision("auto_approve", vec![why], refundable))
}

fn decision(decision: &str, reasons: Vec<String>, refundable: i128) -> Value {
    // The bindings carry a whole number beyond i64 as this marker; Python gets an int either way.
    let refundable = match i64::try_from(refundable) {
        Ok(n) => json!(n),
        Err(_) => json!({ "$int": refundable.to_string() }),
    };
    json!({ "decision": decision, "reasons": reasons, "refundable_minor": refundable })
}

/// Port of `intent_digest` (`twiceshy/rulecore.py:25`), that is `intent.digest`.
/// The caller has already put the fields in their one written form (`intent.fields`), upper case included:
/// Rust's and Python's Unicode tables differ, so upper-casing here could give another key.
/// The hash must equal Python's byte for byte: refunds already made are found again by this key.
pub fn intent_digest(
    shop_id: String,
    order_id: String,
    action_type: String,
    amount_minor: Option<i64>,
    currency: Option<String>,
    case_id: String,
) -> Result<String, String> {
    let material = json!([
        "twiceshy-intent-v1",
        shop_id,
        order_id,
        action_type,
        amount_minor,
        currency,
        case_id
    ]);
    let mut hex = String::with_capacity(64);
    for byte in Sha256::digest(ascii_json(&material).as_bytes()) {
        let _ = write!(hex, "{byte:02x}"); // writing to a String cannot fail
    }
    Ok(hex)
}

/// Compact JSON as Python's `json.dumps` writes it by default: every character after `~` as `\uXXXX`,
/// in two parts (UTF-16) beyond U+FFFF. serde_json escapes the rest the same way.
fn ascii_json(value: &Value) -> String {
    let mut out = String::new();
    for c in value.to_string().chars() {
        if c <= '~' {
            out.push(c);
        } else {
            for unit in c.encode_utf16(&mut [0; 2]) {
                let _ = write!(out, "\\u{unit:04x}"); // writing to a String cannot fail
            }
        }
    }
    out
}

/// Port of `action_step_allowed` (`twiceshy/rulecore.py:32`): `states.TRANSITIONS`, the same table as the
/// database trigger `actions_guard`.
pub fn action_step_allowed(from_state: String, to_state: String) -> Result<bool, String> {
    Ok(matches!(
        (from_state.as_str(), to_state.as_str()),
        ("proposed", "awaiting_approval" | "ready" | "rejected")
            | ("awaiting_approval", "ready" | "rejected")
            | ("ready", "executing" | "rejected" | "awaiting_human")
            | ("executing", "succeeded" | "failed" | "unknown" | "ready")
            | ("unknown", "succeeded" | "ready" | "awaiting_human")
            | ("awaiting_human", "succeeded" | "failed")
    ))
}

/// Port of `case_step_allowed` (`twiceshy/rulecore.py:37`): `states.CASE_TRANSITIONS`, and with `by_person`
/// also `states.PERSON_CASE_TRANSITIONS`.
pub fn case_step_allowed(
    from_status: String,
    to_status: String,
    by_person: bool,
) -> Result<bool, String> {
    let step = (from_status.as_str(), to_status.as_str());
    let anyone = matches!(
        step,
        ("new", "investigating" | "needs_human")
            | ("investigating", "reviewing" | "executing" | "needs_human")
            | (
                "reviewing",
                "awaiting_approval" | "executing" | "needs_human"
            )
            | (
                "awaiting_approval",
                "executing" | "rejected" | "needs_human"
            )
            | ("executing", "resolved" | "needs_human")
            | ("resolved", "needs_human")
    );
    let person = matches!(step, ("needs_human", "executing" | "resolved" | "failed"));
    Ok(anyone || (by_person && person))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy(paid: i64, used: i64, amount: i64, today: i64) -> Value {
        let myr = || "MYR".to_owned();
        policy_decision(
            myr(),
            paid,
            used,
            amount,
            myr(),
            5000,
            true,
            false,
            today,
            Some(20000),
            vec![],
        )
        .expect("the policy never fails")
    }

    #[test]
    fn a_refund_is_never_approved_beyond_what_was_paid() {
        assert_eq!(policy(2500, 0, 2500, 0)["decision"], "auto_approve");
        assert_eq!(policy(2500, 1, 2500, 0)["decision"], "reject");
        assert_eq!(policy(2500, 9999, 1, 0)["refundable_minor"], 0);
    }

    #[test]
    fn limits_are_inclusive_where_python_has_them_inclusive() {
        assert_eq!(policy(12900, 0, 4999, 0)["decision"], "auto_approve");
        assert_eq!(policy(12900, 0, 5000, 0)["decision"], "needs_human");
        assert_eq!(policy(12900, 0, 2500, 17500)["decision"], "auto_approve");
        assert_eq!(policy(12900, 0, 2500, 17501)["decision"], "needs_human");
    }

    #[test]
    fn sums_beyond_i64_do_not_overflow() {
        let out = policy(i64::MAX, i64::MIN, 1, i64::MAX);
        assert_eq!(out["decision"], "needs_human");
        assert_eq!(out["refundable_minor"]["$int"], "18446744073709551615");
    }

    #[test]
    fn json_is_escaped_as_python_escapes_it() {
        assert_eq!(
            ascii_json(&json!(["a\"\\\n\u{8}\u{1f}\u{7f}é/😀", null, 5])),
            r#"["a\"\\\n\b\u001f\u007f\u00e9/\ud83d\ude00",null,5]"#
        );
    }

    #[test]
    fn a_finished_action_never_moves_again() {
        for from in ["succeeded", "failed", "rejected"] {
            for to in ["ready", "executing", "succeeded", "failed", "unknown"] {
                assert_eq!(action_step_allowed(from.into(), to.into()), Ok(false));
            }
        }
    }

    #[test]
    fn only_a_person_moves_a_case_that_waits_for_one() {
        let step = |person| case_step_allowed("needs_human".into(), "executing".into(), person);
        assert_eq!((step(false), step(true)), (Ok(false), Ok(true)));
    }
}
