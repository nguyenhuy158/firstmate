use crate::{CARD_SIZE, GAP, PRIMARY, SMALL, python};
use cpui::{IconName, Ui};
use serde::Deserialize;
use std::{
    collections::HashMap,
    path::Path,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const SCRIPT: &str = "healthcheck.py";
const HOME: &str = "FM_HOME";
const NAME_WIDTH: i32 = 142;
const VERSION_WIDTH: i32 = 112;
const STATUS_WIDTH: i32 = 154;
const CATEGORY_WIDTH: i32 = 113;
const READ_ERROR: &str =
    "Không đọc được kết quả. Kiểm tra Python và thư mục Firstmate rồi thử lại.";

#[derive(Deserialize)]
struct Tool {
    tool: String,
    version: String,
    required: bool,
    ok: bool,
    status: String,
    hint: String,
}

#[derive(Deserialize)]
struct Report {
    label: String,
    hint: String,
    checked: String,
    rows: Vec<Tool>,
}

impl Report {
    fn show(&self, ui: &mut Ui<'_>) {
        if !self.hint.is_empty() {
            ui.text(&self.hint).w_fill();
        }
        for tool in &self.rows {
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.text(&tool.tool).w(NAME_WIDTH).font_medium();
                ui.text(if tool.required {
                    "Bắt buộc"
                } else {
                    "Tùy chọn"
                })
                .w(CATEGORY_WIDTH)
                .text_sm()
                .muted();
                ui.text(&tool.version)
                    .w(VERSION_WIDTH)
                    .text_sm()
                    .selectable();
                ui.column().w(STATUS_WIDTH).children(|ui| {
                    if tool.ok {
                        ui.badge(&tool.status).success();
                    } else if tool.required {
                        ui.badge(&tool.status).danger();
                    } else {
                        ui.badge(&tool.status).warning();
                    }
                });
                ui.text(&tool.hint).w_fill().text_sm().muted();
            });
        }
    }
}

#[derive(Default)]
struct Probe {
    pending: Option<Receiver<Option<Report>>>,
    last: Option<Report>,
    failed: bool,
}

impl Probe {
    fn poll(&mut self) {
        let Some(receiver) = &self.pending else {
            return;
        };
        self.last = match receiver.try_recv() {
            Ok(report) => report,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => None,
        };
        self.pending = None;
        self.failed = self.last.is_none();
    }

    fn start(&mut self, home: &Path, machine: &str, waker: cpui::Waker) {
        let (send, receive) = mpsc::channel();
        self.pending = Some(receive);
        self.failed = false;
        let home = home.to_owned();
        let machine = machine.to_owned();
        thread::spawn(move || {
            let report = python(SCRIPT)
                .env(HOME, home)
                .arg(machine)
                .output()
                .ok()
                .filter(|out| out.status.success())
                .and_then(|out| serde_json::from_slice(&out.stdout).ok());
            let _ = send.send(report);
            waker.wake();
        });
    }
}

#[derive(Default)]
pub struct Checks {
    probes: HashMap<String, Probe>,
    selected: Option<String>,
}

impl Checks {
    pub fn button(&mut self, ui: &mut Ui<'_>, home: &Path, machine: &str) {
        if machine == PRIMARY {
            return;
        }
        let probe = self.probes.entry(machine.to_owned()).or_default();
        probe.poll();
        ui.row().w_fill().gap(SMALL).items_center().children(|ui| {
            if ui
                .button(if probe.pending.is_some() {
                    "Đang kiểm tra…"
                } else {
                    "Healthcheck"
                })
                .small()
                .outline()
                .icon(IconName::Refresh)
                .disabled(probe.pending.is_some())
                .clicked()
            {
                self.selected = Some(machine.to_owned());
                probe.start(home, machine, ui.waker());
            }
            if let Some(report) = &probe.last {
                if ui.button(&report.label).small().ghost().clicked() {
                    self.selected = Some(machine.to_owned());
                }
            } else if probe.failed {
                ui.badge("Lỗi đọc").danger();
            }
        });
        if let Some(report) = &probe.last {
            ui.text(format!("Lần kiểm tra cuối  ·  {}", report.checked))
                .text_sm()
                .muted();
        }
    }

    pub fn details(&mut self, ui: &mut Ui<'_>, machines: &[crate::Machine]) {
        self.probes
            .retain(|id, _| machines.iter().any(|m| m.home == *id));
        let Some(name) = self.selected.as_ref() else {
            return;
        };
        let Some(probe) = self.probes.get(name) else {
            self.selected = None;
            return;
        };
        let mut close = false;
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().gap(SMALL).items_center().children(|ui| {
                ui.text(format!("Healthcheck  ·  {name}"))
                    .text_size(CARD_SIZE)
                    .font_semibold();
                if probe.pending.is_some() {
                    ui.badge("Đang kiểm tra…").primary();
                } else if let Some(report) = &probe.last {
                    ui.text(&report.checked).muted().text_sm();
                }
                ui.spacer();
                close = ui.button("Thu gọn").small().ghost().clicked();
            });
            if probe.failed {
                ui.text(READ_ERROR).w_fill();
            } else if probe.pending.is_none()
                && let Some(report) = &probe.last
            {
                report.show(ui);
            }
        });
        if close {
            self.selected = None;
        }
    }
}

#[cfg(test)]
pub fn fixture() -> Checks {
    let mut checks = Checks {
        selected: Some(crate::MINI.into()),
        ..Default::default()
    };
    for machine in [crate::MINI, crate::SHARED] {
        let missing = machine == crate::MINI;
        let rows = [
            ("git", "2.48.0"),
            ("jq", "1.7.1"),
            ("rex", "api-5"),
            ("tasks-axi", "0.2.6"),
            ("treehouse", "0.5.1"),
            ("codex", "0.67.0"),
            ("tmux", "3.5a"),
            ("no-mistakes", "0.6.0"),
            ("gh", "2.76.0"),
        ]
        .into_iter()
        .map(|(name, version)| {
            let ok = !missing || name != "jq";
            Tool {
                tool: name.into(),
                version: if ok { version } else { "-" }.into(),
                required: !matches!(name, "gh" | "tmux" | "no-mistakes"),
                ok,
                status: if ok { "Sẵn sàng" } else { "Còn thiếu" }.into(),
                hint: if ok {
                    ""
                } else {
                    "Bổ sung công cụ vào PATH của worker."
                }
                .into(),
            }
        })
        .collect();
        checks.probes.entry(machine.into()).or_default().last = Some(Report {
            label: if missing {
                "Cần xử lý"
            } else {
                "Đủ công cụ"
            }
            .into(),
            hint: String::new(),
            checked: "09:41:37 · 16/12".into(),
            rows,
        });
    }
    checks
}

#[test]
fn a_slow_machine_does_not_block_the_other_machine() {
    let mut state = fixture();
    let (held, waiting) = mpsc::channel();
    let (fast, ready) = mpsc::channel();
    let slow = state.probes.get_mut(crate::MINI).unwrap();
    slow.pending = Some(waiting);
    slow.poll();
    assert!(slow.pending.is_some());
    let other = state.probes.get_mut(crate::SHARED).unwrap();
    other.pending = Some(ready);
    fast.send(other.last.take()).unwrap();
    other.poll();
    assert!(other.pending.is_none() && other.last.is_some());
    let slow = state.probes.get_mut(crate::MINI).unwrap();
    held.send(None).unwrap();
    slow.poll();
    assert!(slow.failed && slow.last.is_none());
}
