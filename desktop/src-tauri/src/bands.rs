//! Band aggregation — the menu-bar's single source of truth.
//!
//! This module is deliberately PURE (no Tauri, no IO): it turns the two pieces
//! of server truth the desktop subscribes to —
//!   * `/api/data`   → which cards exist + their titles (keyed by session_id)
//!   * `/api/events` → live per-session status (the `live_snapshot` dict)
//! — into a [`BandState`]: the counts that drive the tray title (`⚠N` / `◐M` /
//! quiet) and the "等你" card list the popover shows.
//!
//! ## Why server-status, not a Rust port of cockpit's `bandFor`
//! The cockpit's `bandFor` (JS) layers richer concerns on top of the live
//! status — manual park, 7-day staleness, sub-card roll-up, done_unread rank.
//! Re-implementing that in Rust would duplicate complex logic and invite drift
//! (the design's explicit "绝不叠屎山"). Slice 1 instead consumes the SAME
//! server truth `bandFor` consumes — `live_snapshot`'s inferred `status`, which
//! already resolves the hard cases (pane-waiting → needs_you, stale → idle) in
//! ONE place in `serve.py`. The semantics line up; the extra `bandFor` nuance
//! can later be pushed down into serve as a shared endpoint (design open
//! question #4) and the tray upgrades with zero code change here.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

/// A live status record as it arrives from `/api/events` / `/api/live`.
/// We only need a couple of fields; everything else is ignored.
#[derive(Debug, Clone, Deserialize)]
pub struct LiveRecord {
    pub status: Option<String>,
    pub reason: Option<String>,
}

/// The live map: session_id → record (the shape `live_snapshot()` returns).
pub type LiveMap = BTreeMap<String, LiveRecord>;

// ---- /api/data (dashboard) minimal shapes -----------------------------------

#[derive(Debug, Clone, Default, Deserialize)]
pub struct Dashboard {
    #[serde(default)]
    pub workspaces: Vec<Workspace>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Workspace {
    #[serde(default)]
    pub initiatives: Vec<Initiative>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct Initiative {
    #[serde(default)]
    pub name: String,
    #[serde(default)]
    pub sessions: Vec<String>,
}

// ---- output -----------------------------------------------------------------

/// One card that is waiting on the user — the popover's row + jump target.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct NeedsCard {
    /// session_id — also the deep-link target (`#focus=<sid>`).
    pub sid: String,
    pub title: String,
    pub reason: String,
}

/// The visual tone the tray should adopt. macOS renders the status-item title
/// in the system menu-bar color and will not honor an arbitrary text color, so
/// urgency is carried by the GLYPH (`⚠`/`◐`/plain). `tone` is exposed anyway so
/// a future colored-icon variant can use it without re-deriving.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Tone {
    /// needs_you > 0 — warm / loud.
    Needs,
    /// needs_you == 0 && running > 0 — dim / soft.
    Running,
    /// all quiet — plain glyph.
    Quiet,
}

/// Aggregated menu-bar state. Serializable so the popover can read it verbatim
/// via a Tauri command.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct BandState {
    pub needs: u32,
    pub running: u32,
    pub idle: u32,
    pub needs_cards: Vec<NeedsCard>,
}

impl BandState {
    /// The visual tone the tray adopts. Presentation (which colored icon + the
    /// count title) lives in [`crate::tray::apply_state`]; this stays the single
    /// source of the **running > needs > quiet** precedence.
    ///
    /// The menu-bar item is a glanceable *liveness* cue: if anything is actively
    /// running show that (teal ring + count); else if cards wait on you show that
    /// (warm disc + count); else go quiet. (Attention triage — 等你 first — lives
    /// in the island/cockpit, not this one-glyph badge.)
    pub fn tone(&self) -> Tone {
        if self.running > 0 {
            Tone::Running
        } else if self.needs > 0 {
            Tone::Needs
        } else {
            Tone::Quiet
        }
    }
}

/// The band a single card falls into, derived from its sessions' live statuses.
/// needs_you dominates running dominates everything else (mirrors cockpit's
/// need > run precedence).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum CardBand {
    Needs,
    Running,
    Other,
}

fn card_band(sessions: &[String], live: &LiveMap) -> (CardBand, Option<String>) {
    let mut band = CardBand::Other;
    let mut reason = None;
    for sid in sessions {
        if let Some(rec) = live.get(sid) {
            match rec.status.as_deref() {
                Some("needs_you") => {
                    // needs_you wins outright — capture its reason and stop.
                    return (CardBand::Needs, rec.reason.clone());
                }
                Some("running") => {
                    band = CardBand::Running;
                    if reason.is_none() {
                        reason = rec.reason.clone();
                    }
                }
                _ => {}
            }
        }
    }
    (band, reason)
}

/// Fold dashboard cards + live statuses into the menu-bar [`BandState`].
pub fn aggregate(dashboard: &Dashboard, live: &LiveMap) -> BandState {
    let mut needs = 0u32;
    let mut running = 0u32;
    let mut idle = 0u32;
    let mut needs_cards = Vec::new();

    for ws in &dashboard.workspaces {
        for init in &ws.initiatives {
            let (band, reason) = card_band(&init.sessions, live);
            match band {
                CardBand::Needs => {
                    needs += 1;
                    let sid = init.sessions.first().cloned().unwrap_or_default();
                    needs_cards.push(NeedsCard {
                        sid,
                        title: init.name.clone(),
                        reason: reason.unwrap_or_else(|| "等你确认下一步".to_string()),
                    });
                }
                CardBand::Running => running += 1,
                CardBand::Other => idle += 1,
            }
        }
    }

    BandState {
        needs,
        running,
        idle,
        needs_cards,
    }
}

/// Parse a raw `/api/events` SSE `data:` payload (the bare `live_snapshot` dict)
/// into a [`LiveMap`]. Returns an empty map on malformed input rather than
/// erroring — a single bad frame must not kill the feed.
pub fn parse_live_payload(raw: &str) -> LiveMap {
    serde_json::from_str(raw).unwrap_or_default()
}

/// Parse a `/api/live` response (`{"live": {...}}`) into a [`LiveMap`].
pub fn parse_live_response(raw: &str) -> LiveMap {
    #[derive(Deserialize)]
    struct Wrap {
        #[serde(default)]
        live: LiveMap,
    }
    serde_json::from_str::<Wrap>(raw)
        .map(|w| w.live)
        .unwrap_or_default()
}

/// Parse a `/api/data` response into a [`Dashboard`] (lenient).
///
/// serve wraps the board under a `mindmap` key (`{"mindmap": {"workspaces":[…]}}`)
/// alongside config/sync/etc. We dig that out; as a fallback we also accept a
/// bare `{"workspaces":[…]}` (what the raw `dashboard.json` file contains), so
/// the same parser works against either source.
pub fn parse_dashboard(raw: &str) -> Dashboard {
    #[derive(Deserialize)]
    struct Envelope {
        mindmap: Option<Dashboard>,
    }
    if let Ok(env) = serde_json::from_str::<Envelope>(raw) {
        if let Some(d) = env.mindmap {
            return d;
        }
    }
    serde_json::from_str(raw).unwrap_or_default()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn live(pairs: &[(&str, &str, Option<&str>)]) -> LiveMap {
        pairs
            .iter()
            .map(|(sid, status, reason)| {
                (
                    sid.to_string(),
                    LiveRecord {
                        status: Some(status.to_string()),
                        reason: reason.map(|s| s.to_string()),
                    },
                )
            })
            .collect()
    }

    fn dash(cards: &[(&str, &[&str])]) -> Dashboard {
        Dashboard {
            workspaces: vec![Workspace {
                initiatives: cards
                    .iter()
                    .map(|(name, sids)| Initiative {
                        name: name.to_string(),
                        sessions: sids.iter().map(|s| s.to_string()).collect(),
                    })
                    .collect(),
            }],
        }
    }

    #[test]
    fn all_quiet_yields_no_title() {
        let d = dash(&[("A", &["s1"])]);
        let l = live(&[("s1", "idle", None)]);
        let st = aggregate(&d, &l);
        assert_eq!(st.needs, 0);
        assert_eq!(st.running, 0);
        assert_eq!(st.idle, 1);
        assert_eq!(st.tone(), Tone::Quiet);
    }

    #[test]
    fn running_only_shows_soft_count() {
        let d = dash(&[("A", &["s1"]), ("B", &["s2"]), ("C", &["s3"])]);
        let l = live(&[
            ("s1", "running", None),
            ("s2", "running", None),
            ("s3", "idle", None),
        ]);
        let st = aggregate(&d, &l);
        assert_eq!(st.running, 2);
        assert_eq!(st.needs, 0);
        assert_eq!(st.tone(), Tone::Running);
    }

    #[test]
    fn running_takes_the_tone_over_needs_but_both_counted() {
        let d = dash(&[("A", &["s1"]), ("B", &["s2"])]);
        let l = live(&[
            ("s1", "needs_you", Some("等你确认合并")),
            ("s2", "running", None),
        ]);
        let st = aggregate(&d, &l);
        assert_eq!(st.needs, 1);
        assert_eq!(st.running, 1);
        // running drives the glanceable tone (liveness) even though a card waits;
        // the needs count is still tracked (and surfaced in the island/cockpit).
        assert_eq!(st.tone(), Tone::Running);
        assert_eq!(st.needs_cards.len(), 1);
        assert_eq!(st.needs_cards[0].sid, "s1");
        assert_eq!(st.needs_cards[0].title, "A");
        assert_eq!(st.needs_cards[0].reason, "等你确认合并");
    }

    #[test]
    fn needs_tone_only_when_nothing_running() {
        let d = dash(&[("A", &["s1"])]);
        let l = live(&[("s1", "needs_you", Some("等你"))]);
        let st = aggregate(&d, &l);
        assert_eq!(st.tone(), Tone::Needs);
    }

    #[test]
    fn needs_card_falls_back_to_generic_reason() {
        let d = dash(&[("A", &["s1"])]);
        let l = live(&[("s1", "needs_you", None)]);
        let st = aggregate(&d, &l);
        assert_eq!(st.needs_cards[0].reason, "等你确认下一步");
    }

    #[test]
    fn needs_within_a_card_beats_its_own_running_session() {
        // a card with two sessions: one running, one waiting → card is needs_you
        let d = dash(&[("multi", &["run", "wait"])]);
        let l = live(&[("run", "running", None), ("wait", "needs_you", Some("等你"))]);
        let st = aggregate(&d, &l);
        assert_eq!(st.needs, 1);
        assert_eq!(st.running, 0);
        assert_eq!(st.needs_cards[0].title, "multi");
    }

    #[test]
    fn card_with_no_live_record_is_idle() {
        let d = dash(&[("ghost", &["nope"])]);
        let l = live(&[]);
        let st = aggregate(&d, &l);
        assert_eq!(st.idle, 1);
        assert_eq!(st.tone(), Tone::Quiet);
    }

    #[test]
    fn parse_live_payload_is_lenient() {
        assert!(parse_live_payload("not json").is_empty());
        let m = parse_live_payload(r#"{"s1":{"status":"running"}}"#);
        assert_eq!(m.get("s1").unwrap().status.as_deref(), Some("running"));
    }

    #[test]
    fn parse_live_response_unwraps_live_key() {
        let m = parse_live_response(r#"{"live":{"s1":{"status":"needs_you","reason":"x"}}}"#);
        assert_eq!(m.get("s1").unwrap().reason.as_deref(), Some("x"));
    }

    #[test]
    fn parse_dashboard_is_lenient() {
        assert!(parse_dashboard("garbage").workspaces.is_empty());
        // bare dashboard.json shape
        let d = parse_dashboard(
            r#"{"workspaces":[{"initiatives":[{"name":"X","sessions":["a"]}]}]}"#,
        );
        assert_eq!(d.workspaces[0].initiatives[0].name, "X");
    }

    #[test]
    fn parse_dashboard_digs_out_api_data_envelope() {
        // what /api/data actually returns: board nested under "mindmap"
        let d = parse_dashboard(
            r#"{"config":{},"sync":{},"mindmap":{"workspaces":[
                {"initiatives":[{"name":"Y","sessions":["s1"]}]}]}}"#,
        );
        assert_eq!(d.workspaces[0].initiatives[0].name, "Y");
    }
}
