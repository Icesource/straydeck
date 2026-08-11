//! Band aggregation — the menu-bar's single source of truth.
//!
//! This module is deliberately PURE (no Tauri, no IO): it folds the DD-059
//! CardView returned by `/api/data` into the counts that drive the tray title.
//! The lifecycle reducer is the only status owner. Rust never joins Session ids
//! to `/api/live`, rolls child state into a parent, or guesses from time/process
//! observations.

use serde::{Deserialize, Serialize};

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
    pub work_state: Option<String>,
    pub agent_activity: Option<String>,
    pub deleted_at: Option<String>,
}

// ---- output -----------------------------------------------------------------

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

/// Aggregated menu-bar state: the counts that drive the tray glyph + title.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct BandState {
    pub needs: u32,
    pub running: u32,
    pub idle: u32,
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

/// The band a single active Card falls into. Snoozed/archived/deleted Cards do
/// not participate in attention counts at all.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum CardBand {
    Needs,
    Running,
    Idle,
    Excluded,
}

fn card_band(card: &Initiative) -> CardBand {
    if card.deleted_at.is_some() || card.work_state.as_deref() != Some("active") {
        return CardBand::Excluded;
    }
    match card.agent_activity.as_deref() {
        Some("needs_user") | Some("done_unread") => CardBand::Needs,
        Some("running") => CardBand::Running,
        Some("idle") => CardBand::Idle,
        // A v11 active Card always has one activity. If a malformed/legacy
        // projection slips through, exclude it instead of inventing a status.
        _ => CardBand::Excluded,
    }
}

/// Fold authoritative Card projections into the menu-bar [`BandState`] counts.
pub fn aggregate(dashboard: &Dashboard) -> BandState {
    let mut needs = 0u32;
    let mut running = 0u32;
    let mut idle = 0u32;

    for ws in &dashboard.workspaces {
        for init in &ws.initiatives {
            match card_band(init) {
                CardBand::Needs => needs += 1,
                CardBand::Running => running += 1,
                CardBand::Idle => idle += 1,
                CardBand::Excluded => {}
            }
        }
    }

    BandState {
        needs,
        running,
        idle,
    }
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

    fn dash(cards: &[(&str, &str, Option<&str>)]) -> Dashboard {
        Dashboard {
            workspaces: vec![Workspace {
                initiatives: cards
                    .iter()
                    .map(|(name, work_state, activity)| Initiative {
                        name: name.to_string(),
                        sessions: Vec::new(),
                        work_state: Some(work_state.to_string()),
                        agent_activity: activity.map(|value| value.to_string()),
                        deleted_at: None,
                    })
                    .collect(),
            }],
        }
    }

    #[test]
    fn all_quiet_yields_no_title() {
        let d = dash(&[("A", "active", Some("idle"))]);
        let st = aggregate(&d);
        assert_eq!(st.needs, 0);
        assert_eq!(st.running, 0);
        assert_eq!(st.idle, 1);
        assert_eq!(st.tone(), Tone::Quiet);
    }

    #[test]
    fn running_only_shows_soft_count() {
        let d = dash(&[
            ("A", "active", Some("running")),
            ("B", "active", Some("running")),
            ("C", "active", Some("idle")),
        ]);
        let st = aggregate(&d);
        assert_eq!(st.running, 2);
        assert_eq!(st.needs, 0);
        assert_eq!(st.tone(), Tone::Running);
    }

    #[test]
    fn running_takes_the_tone_over_needs_but_both_counted() {
        let d = dash(&[
            ("A", "active", Some("needs_user")),
            ("B", "active", Some("running")),
        ]);
        let st = aggregate(&d);
        assert_eq!(st.needs, 1);
        assert_eq!(st.running, 1);
        // running drives the glanceable tone (liveness) even though a card waits;
        // the needs count is still tracked (and surfaced in the island/cockpit).
        assert_eq!(st.tone(), Tone::Running);
    }

    #[test]
    fn needs_tone_only_when_nothing_running() {
        let d = dash(&[("A", "active", Some("needs_user"))]);
        let st = aggregate(&d);
        assert_eq!(st.tone(), Tone::Needs);
    }

    #[test]
    fn one_card_has_exactly_one_authoritative_activity() {
        let d = dash(&[("multi", "active", Some("done_unread"))]);
        let st = aggregate(&d);
        assert_eq!(st.needs, 1);
        assert_eq!(st.running, 0);
    }

    #[test]
    fn non_active_or_malformed_card_is_not_an_attention_card() {
        let d = dash(&[
            ("snoozed", "snoozed", None),
            ("archived", "archived", None),
            ("malformed", "active", None),
        ]);
        let st = aggregate(&d);
        assert_eq!(st.idle, 0);
        assert_eq!(st.tone(), Tone::Quiet);
    }

    #[test]
    fn parse_dashboard_is_lenient() {
        assert!(parse_dashboard("garbage").workspaces.is_empty());
        // bare dashboard.json shape
        let d = parse_dashboard(
            r#"{"workspaces":[{"initiatives":[{"name":"X","work_state":"active","agent_activity":"idle"}]}]}"#,
        );
        assert_eq!(d.workspaces[0].initiatives[0].name, "X");
    }

    #[test]
    fn parse_dashboard_digs_out_api_data_envelope() {
        // what /api/data actually returns: board nested under "mindmap"
        let d = parse_dashboard(
            r#"{"config":{},"sync":{},"mindmap":{"workspaces":[
                {"initiatives":[{"name":"Y","work_state":"active","agent_activity":"running"}]}]}}"#,
        );
        assert_eq!(d.workspaces[0].initiatives[0].name, "Y");
    }
}
