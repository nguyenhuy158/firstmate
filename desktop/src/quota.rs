use crate::{Machine, fleet};
use cpui::Ui;
use serde::Deserialize;

pub const DEFAULT: &str = "default";
const CLAUDE: &str = "claude";
const CODEX: &str = "codex";
const FRESH: &str = "fresh";
const STALE: &str = "stale";
const SIGN_IN: &str = "login";
const UNSUPPORTED: &str = "unsupported";
const EXHAUSTED: &str = "exhausted";
const AGE_LIMIT: u64 = 15 * 60;
const NO_DATA: &str = "Chưa xác minh hạn mức";
const OLD: &str = "Dữ liệu cũ";

#[derive(Deserialize, Default)]
#[serde(default)]
pub struct Quota {
    provider: String,
    status: String,
    remaining: Option<f32>,
    checked: u64,
    observed: String,
    reset: String,
    group: String,
}

impl Quota {
    fn name(&self) -> &'static str {
        match self.provider.as_str() {
            CLAUDE => "Claude",
            CODEX => "Codex",
            _ => "Agent",
        }
    }
    fn caution(&self) -> Option<&'static str> {
        match self.status.as_str() {
            SIGN_IN => Some("Chưa đăng nhập"),
            UNSUPPORTED => Some("Không hỗ trợ"),
            STALE => Some(OLD),
            EXHAUSTED | FRESH if fleet::now().saturating_sub(self.checked) > AGE_LIMIT => Some(OLD),
            EXHAUSTED => Some("Hết hạn mức"),
            FRESH if self.remaining.is_some() => None,
            _ => Some(NO_DATA),
        }
    }
}

pub fn warning(machine: &Machine, agent: &str) -> Option<String> {
    let mut warnings = Vec::new();
    let mut found = false;
    for q in &machine.quota {
        if agent == DEFAULT || q.provider == agent {
            found = true;
            if let Some(message) = q.caution() {
                warnings.push(format!("{} · {message}", q.name()));
            }
        }
    }
    if !found {
        return Some(NO_DATA.into());
    }
    (!warnings.is_empty()).then(|| warnings.join("   ·   "))
}

pub fn show(ui: &mut Ui<'_>, machine: &Machine, machines: &[Machine]) {
    if machine.quota.is_empty() {
        ui.text(warning(machine, DEFAULT).unwrap_or_default())
            .text_sm()
            .muted();
        return;
    }
    for q in &machine.quota {
        let shared = !q.group.is_empty()
            && machines.iter().any(|other| {
                other.home != machine.home
                    && other
                        .quota
                        .iter()
                        .any(|row| row.provider == q.provider && row.group == q.group)
            });
        let mut label = match q.caution() {
            Some(note) => format!("{} · {note}", q.name()),
            None => format!("{} · Còn {}%", q.name(), q.remaining.unwrap_or_default()),
        };
        if shared {
            label.push_str(" · Dùng chung");
        }
        ui.text(label).text_sm().font_medium().w_fill();
        if !q.observed.is_empty() {
            let mut times = format!("Đọc {}", q.observed);
            if !q.reset.is_empty() {
                times.push_str(&format!(" · Đặt lại {}", q.reset));
            }
            ui.text(times).muted().text_sm().w_fill();
        }
    }
}

#[cfg(test)]
pub fn fixture(home: &str) -> Vec<Quota> {
    let shared = home != crate::PRIMARY;
    let now = fleet::now();
    vec![
        Quota {
            provider: CLAUDE.into(),
            status: FRESH.into(),
            remaining: Some(if shared { 36.0 } else { 70.0 }),
            checked: now,
            observed: "17:10 16/12".into(),
            reset: "19:00 16/12".into(),
            group: if shared {
                "same".into()
            } else {
                "other".into()
            },
        },
        Quota {
            provider: CODEX.into(),
            status: if home == crate::SHARED {
                EXHAUSTED.into()
            } else {
                FRESH.into()
            },
            remaining: Some(if home == crate::SHARED { 0.0 } else { 82.0 }),
            checked: now,
            observed: "17:10 16/12".into(),
            reset: "18:00 16/12".into(),
            ..Default::default()
        },
    ]
}

#[test]
fn warnings_follow_the_selected_provider() {
    let machine = Machine {
        quota: fixture(crate::SHARED),
        ..Default::default()
    };
    assert!(warning(&machine, CLAUDE).is_none());
    assert!(warning(&machine, CODEX).unwrap().contains("Hết hạn mức"));
    assert!(warning(&machine, DEFAULT).is_some());
}
