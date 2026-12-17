use crate::{CARD_SIZE, GAP, Machine, PRIMARY, SMALL, Snapshot, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    path::PathBuf,
    process::Stdio,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const SCRIPT: &str = "slots.py";
const HOME: &str = "FM_HOME";
const AUTO: &str = "auto";
const OK: &str = "ok";
const NONE: &str = "none";
const AUTOMATIC: &str = "Tự động";
const ABSENT: &str = "Chưa đăng ký";
const BROKEN: &str = "Lỗi cấu hình";
const UNKNOWN: &str = "Chưa xác minh được kết quả. Đọc lại trước khi thử tiếp.";
const GUIDANCE: &str = "0 ngừng nhận việc mới. Các tác vụ đang chạy vẫn tiếp tục. Chế độ tự động xét tài nguyên trên VM.";
const NUMBER_WIDTH: i32 = 104;
const MODE_WIDTH: i32 = 172;
const MAX_DIGITS: usize = 9;
const MODES: [(bool, &str); 2] = [(false, "Cố định"), (true, "Theo tài nguyên")];

#[derive(Default, Deserialize, PartialEq, Clone)]
#[serde(default)]
pub struct Cap {
    status: String,
    mode: String,
    target: Option<u64>,
}

impl Cap {
    pub fn missing(&self) -> bool {
        self.mode != AUTO && self.status == NONE
    }

    fn label(&self) -> String {
        match (self.status.as_str(), self.mode.as_str(), self.target) {
            (OK, AUTO, Some(n)) => format!("Tự động ≤ {n}"),
            (NONE, AUTO, _) => AUTOMATIC.into(),
            (OK, _, Some(n)) => n.to_string(),
            (NONE, _, _) => ABSENT.into(),
            _ => BROKEN.into(),
        }
    }
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Reply {
    Read {
        token: String,
        machine: Box<Machine>,
    },
    Error {
        error: String,
    },
}

#[derive(Default)]
pub struct Slots {
    worker: String,
    pending: Option<Receiver<Option<Reply>>>,
    preview: Option<(String, Cap)>,
    automatic: bool,
    number: String,
    saving: bool,
    error: Option<String>,
    saved: Option<String>,
}

impl Slots {
    pub fn busy(&self) -> bool {
        self.pending.is_some()
    }

    fn start(&mut self, ui: &Ui<'_>, home: PathBuf, change: Option<(String, String)>) {
        self.saving = change.is_some();
        self.error = None;
        self.saved = None;
        self.preview = None;
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        let worker = self.worker.clone();
        let waker = ui.waker();
        thread::spawn(move || {
            let mut cmd = python(SCRIPT);
            cmd.env(HOME, home).arg(worker).stderr(Stdio::null());
            if let Some((token, target)) = change {
                cmd.args([token, target]);
            }
            let result = cmd
                .output()
                .ok()
                .filter(|o| o.status.success())
                .and_then(|o| serde_json::from_slice(&o.stdout).ok());
            let _ = tx.send(result);
            waker.wake();
        });
    }

    pub fn poll(&mut self, data: &mut Snapshot) -> bool {
        let Some(rx) = &self.pending else {
            return false;
        };
        let reply = match rx.try_recv() {
            Err(TryRecvError::Empty) => return false,
            Err(TryRecvError::Disconnected) => None,
            Ok(reply) => reply,
        };
        self.pending = None;
        let saved = std::mem::take(&mut self.saving);
        let Some(entry) = data.machines.iter_mut().find(|m| m.home == self.worker) else {
            self.error = Some("Máy không còn trong danh sách. Kiểm tra lại đăng ký VM.".into());
            return true;
        };
        match reply {
            Some(Reply::Read { token, machine })
                if machine.home == self.worker && machine.online && !token.is_empty() =>
            {
                if saved {
                    self.saved = Some(machine.cap.label());
                } else {
                    self.automatic = machine.cap.mode == AUTO;
                    self.number = machine
                        .cap
                        .target
                        .map(|n| n.to_string())
                        .unwrap_or_default();
                    self.preview = Some((token, machine.cap.clone()));
                }
                entry.lanes = machine.lanes;
                entry.cap = machine.cap;
                entry.verdict = machine.verdict;
                entry.pressure = machine.pressure;
                entry.checked = crate::fleet::now();
            }
            other => {
                self.error = Some(match other {
                    Some(Reply::Error { error }) => error,
                    _ => UNKNOWN.into(),
                });
                if saved {
                    entry.verdict = Default::default();
                    entry.checked = 0;
                }
            }
        }
        saved
    }

    pub fn card(&mut self, ui: &mut Ui<'_>, machine: &Machine, home: PathBuf) {
        if machine.home == PRIMARY {
            return;
        }
        let cap = &machine.cap;
        let label = cap.label();
        let free = machine
            .verdict
            .free_lanes
            .map_or_else(|| crate::EMPTY.to_owned(), |n| n.to_string());
        let used = machine.lanes.count;
        let detail = if cap.missing() || label == BROKEN {
            format!("{label}   ·   {used} slot đang dùng")
        } else {
            format!("Slot   {used} / {label}   ·   Còn {free}")
        };
        ui.text(detail).font_medium().text_sm();
        if label == BROKEN {
            ui.text("Kiểm tra config/lane-capacity trên VM.")
                .text_sm()
                .muted();
            return;
        }
        let title = if cap.missing() {
            "Đăng ký slot worker"
        } else {
            "Chỉnh số slot"
        };
        if ui
            .button(title)
            .outline()
            .disabled(self.busy() || machine.stale() || machine.checked == 0)
            .clicked()
        {
            self.worker = machine.home.clone();
            self.start(ui, home, None);
        }
    }

    fn target(&self) -> Option<String> {
        if self.automatic {
            return Some(AUTO.into());
        }
        let value = self.number.trim();
        if value.is_empty()
            || value.len() > MAX_DIGITS
            || !value.bytes().all(|c| c.is_ascii_digit())
        {
            return None;
        }
        value.parse::<u64>().ok().map(|n| n.to_string())
    }

    fn edit(&mut self, ui: &mut Ui<'_>, old: &Cap, sending: bool) -> Option<String> {
        let mut save = None;
        ui.row().w_fill().gap(GAP).items_center().children(|ui| {
            ui.select(&mut self.automatic, &MODES).w(MODE_WIDTH);
            if !self.automatic {
                ui.text_input(&mut self.number)
                    .placeholder("Số slot")
                    .w(NUMBER_WIDTH);
            }
            let value = self.target();
            let new = if self.automatic {
                AUTOMATIC
            } else {
                value.as_deref().unwrap_or(crate::EMPTY)
            };
            ui.text(format!("{}   →   {new}", old.label()))
                .font_medium();
            ui.spacer();
            let unchanged = if self.automatic {
                old.mode == AUTO
            } else {
                old.mode != AUTO && old.label() == new
            };
            if ui
                .button("Lưu và xác minh")
                .primary()
                .disabled(sending || unchanged || value.is_none())
                .clicked()
            {
                save = value;
            }
        });
        ui.text(GUIDANCE).text_sm().muted();
        if sending {
            ui.text("Chờ xác nhận giao việc trước khi lưu.").text_sm();
        } else if self.target().is_none() && !self.number.is_empty() {
            ui.text(format!(
                "Nhập số nguyên không âm, tối đa {MAX_DIGITS} chữ số."
            ))
            .text_sm();
        }
        save
    }

    pub fn show(&mut self, ui: &mut Ui<'_>, home: PathBuf, machines: &[Machine], sending: bool) {
        if self.worker.is_empty() {
            return;
        }
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.text(format!("Slot worker   ·   {}", self.worker))
                    .font_semibold()
                    .text_size(CARD_SIZE);
                ui.spacer();
                if !self.busy() && ui.button("Đóng").outline().clicked() {
                    *self = Self::default();
                }
            });
            if self.worker.is_empty() {
                return;
            }
            if self.busy() {
                ui.text(if self.saving {
                    "Đang lưu và đọc lại trên VM…"
                } else {
                    "Đang đọc cấu hình trên VM…"
                })
                .muted();
                return;
            }
            if let Some(label) = &self.saved {
                ui.alert(format!(
                    "Đã xác minh trên {} · Giới hạn mới {label}",
                    self.worker
                ))
                .success();
                return;
            }
            let live = machines
                .iter()
                .find(|m| m.home == self.worker && m.online && !m.stale() && m.checked > 0);
            if let Some(error) = &self.error {
                ui.alert(error).warning();
            } else if let Some((token, old)) = self.preview.clone()
                && let Some(m) = live
                && m.cap == old
            {
                if let Some(target) = self.edit(ui, &old, sending) {
                    self.start(ui, home, Some((token, target)));
                }
                return;
            } else {
                ui.alert("Máy mất kết nối hoặc giới hạn đã thay đổi. Đọc lại trước khi lưu.")
                    .warning();
            }
            if ui.button("Đọc lại từ VM").outline().clicked() {
                self.start(ui, home, None);
            }
        });
    }
}

#[cfg(test)]
pub fn fixture() -> Slots {
    Slots {
        worker: crate::MINI.into(),
        preview: Some((
            "fixture".into(),
            Cap {
                status: OK.into(),
                target: Some(2),
                ..Default::default()
            },
        )),
        number: "4".into(),
        ..Default::default()
    }
}

#[test]
fn only_numeric_limits_or_auto() {
    let mut slots = fixture();
    for value in ["0", "8", "999999999"] {
        slots.number = value.into();
        assert_eq!(slots.target().as_deref(), Some(value));
    }
    for value in ["", "-1", "+1", "1.5", "1000000000", "a"] {
        slots.number = value.into();
        assert_eq!(slots.target(), None);
    }
    slots.automatic = true;
    assert_eq!(slots.target().as_deref(), Some(AUTO));
}

#[test]
fn unverified_write_cannot_leave_a_worker_available() {
    let mut slots = fixture();
    let mut data = Snapshot::default();
    let mut machine = Machine {
        home: crate::MINI.into(),
        online: true,
        checked: crate::fleet::now(),
        ..Default::default()
    };
    machine.verdict.admit = true;
    data.machines.push(machine);
    let (tx, rx) = mpsc::channel();
    slots.saving = true;
    slots.pending = Some(rx);
    tx.send(None).unwrap();
    assert!(slots.poll(&mut data));
    assert!(!data.machines[0].verdict.admit);
    assert!(slots.saved.is_none());
    assert!(slots.error.is_some());
}
