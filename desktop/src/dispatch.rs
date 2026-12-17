use crate::{CARD_SIZE, GAP, Machine, PRIMARY, SMALL, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    fs::File,
    io::{Read, Write},
    path::{Path, PathBuf},
    process::Stdio,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const RESUME: &str = "--resume";
const SCRIPT: &str = "dispatch.py";
const RECEIPTS_ARG: &str = "--receipts";
const CHECK_RECEIPT_ARG: &str = "--check-receipt";
const RANDOM: &str = "/dev/urandom";
const HOME: &str = "FM_HOME";
const INPUT_ROWS: u32 = 6;
const MAX_BYTES: usize = 16 * 1024;
const NOT_CONFIRMED: &str =
    "Chưa xác nhận được lần gửi này. Thử lại với cùng mã để tránh tạo hai yêu cầu.";

#[derive(Clone, Copy, Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
enum State {
    Sent,
    Held,
    Uncertain,
    Blocked,
}

#[derive(Deserialize)]
struct Receipt {
    state: State,
    message: String,
}

#[derive(Clone, Deserialize, PartialEq)]
struct HistoryEntry {
    id: String,
    machine: String,
    state: State,
}

#[derive(Default, Deserialize)]
struct History {
    receipts: Vec<HistoryEntry>,
    error: String,
}

fn read_history(home: PathBuf) -> History {
    let result = python(SCRIPT)
        .env(HOME, home)
        .arg(RECEIPTS_ARG)
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()
        .filter(|output| output.status.success())
        .and_then(|output| serde_json::from_slice(&output.stdout).ok());
    result.unwrap_or_else(|| History {
        error: "Không đọc được biên nhận gửi.".into(),
        ..History::default()
    })
}

#[derive(Deserialize)]
#[serde(rename_all = "lowercase")]
enum RemoteReceipt {
    Mailbox,
    Acknowledged,
    Unknown,
    Unavailable,
}

impl RemoteReceipt {
    fn label(&self) -> &str {
        match self {
            Self::Mailbox => "VM xác nhận đã vào hộp thư",
            Self::Acknowledged => "Secondmate đã xác nhận đọc",
            Self::Unknown => "VM chưa thấy biên nhận",
            Self::Unavailable => "Chưa kiểm tra được biên nhận trên VM",
        }
    }
}

#[derive(Deserialize)]
struct RemoteReply {
    state: RemoteReceipt,
}

fn read_remote_receipt(home: PathBuf, id: &str) -> RemoteReceipt {
    python(SCRIPT)
        .env(HOME, home)
        .args([CHECK_RECEIPT_ARG, id])
        .stdin(Stdio::null())
        .stderr(Stdio::null())
        .output()
        .ok()
        .filter(|output| output.status.success())
        .and_then(|output| serde_json::from_slice::<RemoteReply>(&output.stdout).ok())
        .map_or(RemoteReceipt::Unavailable, |reply| reply.state)
}

fn request_id() -> std::io::Result<String> {
    let mut bytes = [0; size_of::<u64>()];
    File::open(RANDOM)?.read_exact(&mut bytes)?;
    Ok(format!("{:016x}", u64::from_ne_bytes(bytes)))
}

fn submit(home: PathBuf, worker: String, id: String, body: String) -> Option<Receipt> {
    let mut child = python(SCRIPT)
        .env(HOME, home)
        .args(body.is_empty().then_some(RESUME))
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
    machine.home != PRIMARY
        && !machine.maintenance
        && machine.online
        && !machine.stale()
        && machine.verdict.admit
}

enum RemoteCheck {
    Pending(Receiver<RemoteReceipt>),
    Ready(RemoteReceipt),
}

#[derive(Default)]
pub struct Dispatch {
    worker: String,
    body: String,
    id: Option<String>,
    pending: Option<Receiver<Option<Receipt>>>,
    receipt: Option<Receipt>,
    history_home: Option<PathBuf>,
    history_pending: Option<Receiver<History>>,
    history: History,
    refresh_history: bool,
    remote: Option<(HistoryEntry, RemoteCheck)>,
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
        if let Some((_, check)) = &mut self.remote
            && let RemoteCheck::Pending(rx) = check
        {
            match rx.try_recv() {
                Ok(reply) => *check = RemoteCheck::Ready(reply),
                Err(TryRecvError::Disconnected) => self.remote = None,
                Err(TryRecvError::Empty) => {}
            }
        }
        if let Some(history) = &self.history_pending {
            match history.try_recv() {
                Ok(updated) => {
                    if let Some((entry, _)) = &self.remote
                        && !updated.receipts.contains(entry)
                    {
                        self.remote = None;
                    }
                    self.history = updated;
                    self.history_pending = None;
                }
                Err(TryRecvError::Disconnected) => {
                    self.history.error = "Không đọc được biên nhận gửi.".into();
                    self.history_pending = None;
                }
                Err(TryRecvError::Empty) => {}
            }
        }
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
        if matches!(result.state, State::Sent | State::Held) {
            self.body.clear();
        }
        if result.state != State::Uncertain {
            self.id = None;
        }
        self.pending = None;
        self.receipt = Some(result);
        self.refresh_history = true;
    }
    fn sending_to(&self, machine: &str) -> bool {
        self.pending.is_some() && self.worker == machine
    }

    fn begin_send(&mut self, id: String, rx: Receiver<Option<Receipt>>) {
        self.id = Some(id);
        self.pending = Some(rx);
        self.receipt = None;
        if let Some((entry, _)) = &self.remote
            && self.sending_to(&entry.machine)
        {
            self.remote = None;
        }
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
        let body = self.body.trim().to_owned();
        let worker = self.worker.clone();
        let waker = ui.waker();
        let (tx, rx) = mpsc::channel();
        self.begin_send(id.clone(), rx);
        thread::spawn(move || {
            let result = submit(home, worker, id, body);
            let _ = tx.send(result);
            waker.wake();
        });
    }
    fn load_history(&mut self, ui: &Ui<'_>, home: PathBuf) {
        let (sender, receiver) = mpsc::channel();
        let waker = ui.waker();
        self.history_pending = Some(receiver);
        self.history_home = Some(home.clone());
        self.refresh_history = false;
        thread::spawn(move || {
            let _ = sender.send(read_history(home));
            waker.wake();
        });
    }

    fn show_history(&mut self, ui: &mut Ui<'_>, home: &Path) {
        if self.history_home.as_deref() != Some(home) {
            self.history = History::default();
            self.remote = None;
            self.load_history(ui, home.to_path_buf());
        } else if self.refresh_history && self.history_pending.is_none() {
            self.load_history(ui, home.to_path_buf());
        }
        let mut check = None;
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().items_center().gap(GAP).children(|ui| {
                ui.text("Biên nhận gửi")
                    .font_semibold()
                    .text_size(CARD_SIZE);
                if ui
                    .button("Đọc lại biên nhận")
                    .outline()
                    .disabled(self.history_pending.is_some())
                    .clicked()
                {
                    self.load_history(ui, home.to_path_buf());
                }
            });
            if !self.history.error.is_empty() {
                ui.alert(&self.history.error).warning();
            } else if self.history.receipts.is_empty() {
                let status = if self.history_pending.is_some() {
                    "Đang đọc…"
                } else {
                    "Chưa có biên nhận."
                };
                ui.text(status).muted();
            }
            let mut resume = None;
            let checking = matches!(self.remote, Some((_, RemoteCheck::Pending(_))));
            for receipt in &self.history.receipts {
                let sending = self.sending_to(&receipt.machine);
                ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                    ui.text(&receipt.id).selectable();
                    ui.text(if receipt.machine.is_empty() {
                        "Chưa rõ máy"
                    } else {
                        &receipt.machine
                    });
                    match receipt.state {
                        State::Held => {
                            if ui
                                .button("Gửi lại việc đang chờ")
                                .outline()
                                .disabled(self.busy() || !self.body.is_empty())
                                .clicked()
                            {
                                resume = Some((receipt.machine.clone(), receipt.id.clone()));
                            }
                        }
                        State::Sent => {
                            ui.badge("Đã vào hộp thư").success();
                        }
                        State::Uncertain => {
                            ui.badge("Chưa xác định").warning();
                        }
                        State::Blocked => {
                            ui.badge("Bị chặn").warning();
                        }
                    }
                    if receipt.state != State::Held
                        && !receipt.machine.is_empty()
                        && ui
                            .button("Kiểm tra VM")
                            .small()
                            .outline()
                            .disabled(checking || sending)
                            .clicked()
                    {
                        check = Some(receipt.clone());
                    }
                    if let Some((entry, RemoteCheck::Ready(remote))) = &self.remote
                        && entry == receipt
                    {
                        ui.text(remote.label()).text_sm();
                    }
                });
            }
            if let Some((worker, id)) = resume {
                self.worker = worker;
                self.id = Some(id);
                self.send(ui, home.to_path_buf());
            }
        });
        if let Some(entry) = check {
            let id = entry.id.clone();
            let (send, receive) = mpsc::channel();
            let waker = ui.waker();
            let home = home.to_path_buf();
            self.remote = Some((entry, RemoteCheck::Pending(receive)));
            thread::spawn(move || {
                let receipt = read_remote_receipt(home, &id);
                let _ = send.send(receipt);
                waker.wake();
            });
        }
    }

    pub fn show(&mut self, ui: &mut Ui<'_>, home: PathBuf, machines: &[Machine]) {
        self.show_history(ui, &home);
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
                    let button = ui
                        .button(&m.home)
                        .disabled(locked || (!ready(m) && !m.maintenance));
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
                    if m.maintenance {
                        ui.badge(crate::maintenance::BADGE).warning();
                    } else if ready(m) {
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
            if let Some(m) = machines.iter().find(|m| m.home == self.worker)
                && let Some(message) = crate::quota::warning(m, crate::quota::DEFAULT)
            {
                ui.alert(message).warning();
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
            let held = machines.iter().any(|m|m.home==self.worker && m.maintenance);
            let available = held || machines.iter().any(|m|m.home==self.worker && ready(m));
            let action = if self.pending.is_some() {
                "Đang kiểm tra và gửi…".into()
            } else if held {
                format!("Xếp hàng cho {}", self.worker)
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
    Dispatch {
        worker: "vm-mini".into(),
        body: "Dự án catalog\nKiểm tra bộ lọc tìm kiếm và báo kết quả kiểm thử. Không thay đổi dữ liệu.".into(),
        history_home: Some(PathBuf::from("/Users/demo/Documents/firstmate")),
        history: History {
            receipts: vec![
                HistoryEntry {
                    id: "0123456789abcdef".into(),
                    machine: "vm-mini".into(),
                    state: State::Sent,
                },
                HistoryEntry {
                    id: "abcdef0123456789".into(),
                    machine: "vm-techcoop".into(),
                    state: State::Uncertain,
                },
            ],
            error: String::new(),
        },
        ..Default::default()
    }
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

#[test]
fn history_change_discards_completed_and_pending_checks() {
    for completed in [false, true] {
        let mut dispatch = fixture();
        let mut entry = dispatch.history.receipts[1].clone();
        let (reply, pending) = mpsc::channel();
        dispatch.remote = Some((entry.clone(), RemoteCheck::Pending(pending)));
        if completed {
            assert!(reply.send(RemoteReceipt::Unknown).is_ok());
            dispatch.poll();
            assert!(matches!(dispatch.remote, Some((_, RemoteCheck::Ready(_)))));
        }
        entry.state = State::Sent;
        let (history, refresh) = mpsc::channel();
        dispatch.history_pending = Some(refresh);
        let updated = History {
            receipts: vec![entry],
            ..History::default()
        };
        assert!(history.send(updated).is_ok());
        dispatch.poll();
        assert!(dispatch.remote.is_none());
        assert!(reply.send(RemoteReceipt::Unknown).is_err());
    }
}

#[test]
fn reopened_retry_invalidates_checks_until_send_finishes() {
    for completed in [false, true] {
        let mut dispatch = fixture();
        let entry = dispatch.history.receipts[1].clone();
        dispatch.worker = entry.machine.clone();
        let (reply, pending) = mpsc::channel();
        dispatch.remote = Some((entry.clone(), RemoteCheck::Pending(pending)));
        if completed {
            assert!(reply.send(RemoteReceipt::Unknown).is_ok());
            dispatch.poll();
        }
        let (sender, receiver) = mpsc::channel();
        dispatch.begin_send("1111111111111111".into(), receiver);
        assert!(dispatch.sending_to(&entry.machine));
        assert!(!dispatch.sending_to("vm-mini"));
        assert!(reply.send(RemoteReceipt::Unknown).is_err());
        assert!(sender.send(None).is_ok());
        dispatch.poll();
        assert!(!dispatch.sending_to(&entry.machine));
        assert!(dispatch.remote.is_none());
    }
}
