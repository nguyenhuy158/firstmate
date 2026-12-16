use crate::{CARD_SIZE, GAP, SMALL, VERSION, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
    time::{Duration, Instant},
};

const STARTUP: Duration = Duration::from_secs(12);
const INTERVAL: Duration = Duration::from_secs(8 * 3600);
const UPDATER: &str = "updater.py";
const CHECK: &str = "check";
const INSTALL: &str = "install";

#[derive(Default, Deserialize)]
pub struct Release {
    pub version: String,
    pub notes: String,
    pub available: bool,
    staged: bool,
    error: String,
}

impl Release {
    fn failed() -> Self {
        Self {
            error: "Không chạy được trình cập nhật. Kiểm tra Python 3 và thử lại.".into(),
            ..Self::default()
        }
    }
}

pub struct Updates {
    pub release: Option<Release>,
    next: Instant,
    installing: bool,
    pending: Option<Receiver<Release>>,
}

impl Default for Updates {
    fn default() -> Self {
        Self {
            next: Instant::now() + STARTUP,
            installing: false,
            pending: None,
            release: None,
        }
    }
}

impl Updates {
    fn begin(&mut self, ui: &Ui<'_>, install: bool) {
        if self.pending.is_some() {
            return;
        }
        let mut command = python(UPDATER);
        if install {
            let Some(version) = self.available() else {
                return;
            };
            command.args([INSTALL, VERSION, &std::process::id().to_string(), version]);
        } else {
            command.args([CHECK, VERSION]);
        }
        self.installing = install;
        let (send, receive) = mpsc::channel();
        self.pending = Some(receive);
        let waker = ui.waker();
        thread::spawn(move || {
            let result = command
                .output()
                .ok()
                .filter(|output| output.status.success())
                .and_then(|output| serde_json::from_slice(&output.stdout).ok())
                .unwrap_or_else(Release::failed);
            let _ = send.send(result);
            waker.wake();
        });
    }

    pub fn tick(&mut self, ui: &mut Ui<'_>) {
        if let Some(rx) = &self.pending {
            let result = match rx.try_recv() {
                Ok(release) => release,
                Err(TryRecvError::Empty) => return,
                Err(TryRecvError::Disconnected) => Release::failed(),
            };
            if self.installing && result.staged && result.error.is_empty() {
                ui.quit();
            }
            self.pending = None;
            self.release = Some(result);
            self.installing = false;
            self.next = Instant::now() + INTERVAL;
        } else if Instant::now() >= self.next {
            self.begin(ui, false);
        }
    }

    pub fn available(&self) -> Option<&str> {
        self.release
            .as_ref()
            .filter(|r| r.available)
            .map(|r| r.version.as_str())
    }

    pub fn show(&mut self, ui: &mut Ui<'_>) {
        ui.card().w_fill().gap(GAP).children(|ui|{
            ui.row().w_fill().items_center().gap(SMALL).children(|ui|{
                ui.text("Firstmate cho macOS").text_size(CARD_SIZE).font_semibold();
                ui.badge(format!("Đang dùng v{VERSION}"));
                ui.spacer();
                if ui.button("Kiểm tra ngay").outline().disabled(self.pending.is_some()).clicked() {
                    self.begin(ui,false);
                }
            });
            ui.text("Tự kiểm tra GitHub Releases khi mở ứng dụng và mỗi 8 giờ. Chỉ cài bản ổn định khi bạn xác nhận.").muted();
            ui.separator();
            if self.installing {
                ui.text("Đang tải và xác minh gói cập nhật…");
                return;
            }
            if self.pending.is_some() {
                ui.text("Đang kiểm tra phiên bản mới…");
                return;
            }
            let Some(r)=&self.release else {
                ui.text("Sắp kiểm tra phiên bản…").muted();
                return
            };
            if !r.error.is_empty() {
                ui.alert(&r.error).warning();
            } else if r.version.is_empty() {
                ui.text("Chưa có bản phát hành ổn định.").muted();
            } else if r.available {
                ui.badge(format!("Có bản mới v{}",r.version)).primary();
                if !r.notes.is_empty() {ui.text(&r.notes).w_fill().selectable();}
                ui.separator();
                ui.text("Firstmate sẽ kiểm tra SHA-256 và gói ứng dụng, sau đó tự mở lại. Cấu hình và các phiên được giữ nguyên.").muted();
                if ui.button("Nâng cấp và mở lại").primary().clicked() {self.begin(ui,true);}
            } else {
                ui.badge("Bạn đang dùng bản mới nhất").success();
            }
        });
    }
}

#[cfg(test)]
pub fn fixture() -> Release {
    Release {
        version: "1.0.1".into(),
        available: true,
        notes: "Cải thiện kết nối lại khi máy từ xa hoạt động trở lại.".into(),
        ..Default::default()
    }
}
