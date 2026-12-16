use crate::{CARD_SIZE, GAP, Machine, PRIMARY, SMALL, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    fs::File,
    io::{Read, Write},
    path::PathBuf,
    process::Stdio,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const SCRIPT: &str = "dispatch.py";
const RANDOM: &str = "/dev/urandom";
const HOME: &str = "FM_HOME";
const INPUT_ROWS: u32 = 6;
const MAX_BYTES: usize = 16 * 1024;
const NOT_CONFIRMED: &str =
    "Chưa xác nhận được lần gửi này. Thử lại với cùng mã để tránh tạo hai yêu cầu.";

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
enum State {
    Sent,
    Uncertain,
    Blocked,
}

#[derive(Deserialize)]
struct Receipt {
    state: State,
    message: String,
}

fn request_id() -> std::io::Result<String> {
    let mut bytes = [0; size_of::<u64>()];
    File::open(RANDOM)?.read_exact(&mut bytes)?;
    Ok(format!("{:016x}", u64::from_ne_bytes(bytes)))
}

fn submit(home: PathBuf, worker: String, id: String, body: String) -> Option<Receipt> {
    let mut child = python(SCRIPT)
        .env(HOME, home)
        .args([worker, id])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .ok()?;
    let written = child.stdin.take()?.write_all(body.as_bytes());
    let output = child.wait_with_output().ok()?;
    written.ok()?;
    serde_json::from_slice(&output.stdout).ok()
}

fn ready(machine: &Machine) -> bool {
    machine.home != PRIMARY && machine.online && !machine.stale() && machine.verdict.admit
}

#[derive(Default)]
pub struct Dispatch {
    worker: String,
    body: String,
    id: Option<String>,
    pending: Option<Receiver<Option<Receipt>>>,
    receipt: Option<Receipt>,
}

impl Dispatch {
    pub fn busy(&self) -> bool {
        self.pending.is_some()
            || self
                .receipt
                .as_ref()
                .is_some_and(|r| r.state == State::Uncertain)
    }
    pub fn poll(&mut self) {
        let Some(rx) = &self.pending else { return };
        let result = match rx.try_recv() {
            Ok(r) => r,
            Err(TryRecvError::Disconnected) => None,
            Err(TryRecvError::Empty) => return,
        }
        .unwrap_or_else(|| Receipt {
            state: State::Uncertain,
            message: NOT_CONFIRMED.into(),
        });
        if result.state == State::Sent {
            self.body.clear();
        }
        if result.state != State::Uncertain {
            self.id = None;
        }
        self.pending = None;
        self.receipt = Some(result);
    }
    fn send(&mut self, ui: &Ui<'_>, home: PathBuf) {
        if self.pending.is_some() {
            return;
        }
        let Some(id) = self.id.clone().or_else(|| request_id().ok()) else {
            self.receipt = Some(Receipt {
                state: State::Blocked,
                message: "Không tạo được mã yêu cầu.".into(),
            });
            return;
        };
        self.id = Some(id.clone());
        let body = self.body.trim().to_owned();
        let worker = self.worker.clone();
        let waker = ui.waker();
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        self.receipt = None;
        thread::spawn(move || {
            let result = submit(home, worker, id, body);
            let _ = tx.send(result);
            waker.wake();
        });
    }
    pub fn show(&mut self, ui: &mut Ui<'_>, home: PathBuf, machines: &[Machine]) {
        self.poll();
        let locked = self.busy();
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.text("Giao trực tiếp cho worker")
                .font_semibold()
                .text_size(CARD_SIZE);
            ui.text(
                "Chọn máy nhận việc. Bạn có thể gửi ngay cả khi phiên Firstmate chính đang bận.",
            )
            .muted();
            let mut any = false;
            for m in machines.iter().filter(|m| m.home != PRIMARY) {
                any = true;
                ui.row().w_fill().items_center().gap(GAP).children(|ui| {
                    let selected = self.worker == m.home;
                    let button = ui.button(&m.home).disabled(locked || !ready(m));
                    if (if selected {
                        button.primary()
                    } else {
                        button.outline()
                    })
                    .clicked()
                    {
                        self.worker = m.home.clone();
                        self.receipt = None;
                    }
                    if ready(m) {
                        ui.badge("Sẵn sàng").success();
                        if let Some(count) = m.verdict.free_lanes {
                            ui.text(format!("{count} chỗ trống")).muted();
                        }
                    } else if !m.online {
                        ui.badge("Chưa kết nối").warning();
                        ui.text(&m.error).muted();
                    } else if m.stale() {
                        ui.badge("Dữ liệu cũ").warning();
                    } else {
                        ui.badge("Tạm chờ").warning();
                        if let Some(reason) = m.verdict.reasons.first() {
                            ui.text(reason).muted();
                        }
                    }
                });
            }
            if !any {
                ui.text("Chưa có máy từ xa. Kiểm tra đăng ký máy trong Cài đặt.")
                    .muted();
            }
        });
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.text("Yêu cầu").font_semibold().text_size(CARD_SIZE);
            if locked {
                ui.text(&self.body).w_fill().selectable();
            } else if ui.textarea(&mut self.body)
                .multiline(INPUT_ROWS)
                .placeholder("Nêu dự án, việc cần làm và điều kiện hoàn thành…")
                .changed() {
                self.receipt=None;
            }
            let oversize = self.body.len() > MAX_BYTES;
            if oversize {
                ui.alert("Nội dung vượt giới hạn 16 KiB. Hãy rút gọn trước khi gửi.").warning();
            }
            let available = machines.iter().any(|m|m.home==self.worker && ready(m));
            let action = if self.pending.is_some() {
                "Đang kiểm tra và gửi…".into()
            } else if self.id.is_some() {
                format!("Thử lại với {}",self.worker)
            } else if self.worker.is_empty() {
                "Chọn máy để gửi".into()
            } else {
                format!("Gửi đến {}",self.worker)
            };
            let disabled=self.pending.is_some() || !available || self.body.trim().is_empty() || oversize;
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                if ui.button(action).primary().disabled(disabled).clicked(){
                    self.send(ui,home);
                }
                ui.text("Chỉ gửi công việc được phép chạy trên máy đã chọn. Không nhập mật khẩu hoặc khóa riêng.").text_sm().muted();
            });
            if let Some(receipt)=&self.receipt{
                if receipt.state==State::Sent {ui.alert(&receipt.message).success();}
                else {ui.alert(&receipt.message).warning();}
                if receipt.state==State::Uncertain && ui.button("Soạn việc khác, giữ mã gửi cũ").outline().clicked() {
                    *self=Self::default();
                }
            }
        });
    }
}

#[cfg(test)]
pub fn fixture() -> Dispatch {
    Dispatch{worker:"vm-mini".into(),body:"Dự án catalog\nKiểm tra bộ lọc tìm kiếm và báo kết quả kiểm thử. Không thay đổi dữ liệu.".into(),..Default::default()}
}

#[test]
fn retry_preserves_original_request_and_receipt_clears_body() {
    let mut d = fixture();
    let id = request_id().unwrap();
    assert_eq!(id.len(), 16);
    d.id = Some(id.clone());
    for reply in [
        None,
        Some(Receipt {
            state: State::Sent,
            message: "sent".into(),
        }),
    ] {
        let (tx, rx) = mpsc::channel();
        d.pending = Some(rx);
        tx.send(reply).unwrap();
        d.poll();
        if d.busy() {
            assert_eq!(d.id.as_ref(), Some(&id));
            assert!(!d.body.is_empty());
        }
    }
    assert!(!d.busy());
    assert!(d.body.is_empty());
    assert!(d.id.is_none());
}
