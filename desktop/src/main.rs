use cpui::{App, Bitmap, IconName, Options, Theme, Ui};
use serde::Deserialize;
use std::{
    process::Command,
    sync::{LazyLock, mpsc},
    thread,
    time::{Duration, Instant},
};

const TITLE: &str = "Firstmate";
const PYTHON: &str = "python3";
const SCRIPT: &str = include_str!("../fleet.py");
const ISOLATED: &str = "-I";
const INLINE: &str = "-c";
const WINDOW: (i32, i32) = (1000, 740);
const MINIMUM: (i32, i32) = (900, 580);
const REFRESH: Duration = Duration::from_secs(60);
const AGE_TICK: Duration = Duration::from_secs(1);
const SHORT_SHA: usize = 10;
const PAD: i32 = 24;
const SECTION: i32 = 18;
const GAP: i32 = 12;
const SMALL: i32 = 8;
const LOGO_SIZE: i32 = 38;
static LOGO: LazyLock<Bitmap> = LazyLock::new(|| {
    Bitmap::from_png(include_bytes!("../icons/icon-512.png")).expect("Invalid Firstmate icon")
});
const TITLE_SIZE: i32 = 26;
const CARD_SIZE: i32 = 18;
const ICON: i32 = 20;
const FILTER_WIDTH: i32 = 245;
const OWNER_WIDTH: i32 = 134;
const TASK_WIDTH: i32 = 243;
const SHA_WIDTH: i32 = 139;
const LEASE_WIDTH: i32 = 93;
const EMPTY: &str = "—";

#[derive(Deserialize)]
struct Snapshot {
    main: Option<Machine>,
    #[serde(rename = "vm-mini")]
    mini: Option<Machine>,
    #[serde(rename = "vm-techcoop")]
    shared: Option<Machine>,
    history: Option<Vec<Drill>>,
    summary: Option<Summary>,
}
#[derive(Deserialize)]
struct Machine {
    lanes: Lanes,
    pressure: Pressure,
    verdict: Verdict,
}
#[derive(Deserialize)]
struct Lanes {
    count: u64,
}
#[derive(Deserialize)]
struct Pressure {
    load1: Option<f32>,
    avail_gb: Option<f32>,
    total_gb: Option<f32>,
    disks: Vec<Disk>,
}
#[derive(Deserialize)]
struct Disk {
    free_gb: Option<f32>,
}
#[derive(Deserialize)]
struct Verdict {
    admit: bool,
    free_lanes: Option<u64>,
}
#[derive(Deserialize)]
struct Summary {
    endpoints: Vec<Endpoint>,
    generated: String,
    valid: bool,
}
#[derive(Deserialize)]
struct Endpoint {
    id: String,
    state: String,
}
#[derive(Deserialize)]
struct Drill {
    task: String,
    owner: String,
    generation: u64,
    checkpoint: Option<String>,
    done: u64,
    remaining: u64,
}

impl Drill {
    fn label(&self, age: Duration) -> &'static str {
        if self.done == 1 {
            "Hoàn tất"
        } else if age.as_secs() >= self.remaining {
            "Hết hạn"
        } else {
            "Đang giữ"
        }
    }
}

fn amount(number: Option<f32>) -> String {
    number
        .map(|v| format!("{v:.1}"))
        .unwrap_or_else(|| EMPTY.into())
}

fn machine(ui: &mut Ui<'_>, title: &str, icon: IconName, data: Option<&Machine>, local: bool) {
    ui.card().w_fill().gap(GAP).children(|ui| {
        ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
            let accent = ui.theme().accent;
            ui.icon(icon).size(ICON).text_color(accent);
            ui.text(title).font_semibold().text_size(CARD_SIZE);
            ui.spacer();
            match data {
                None => {
                    ui.badge("Chưa rõ").warning();
                }
                Some(_) if local => {
                    ui.badge("Điều phối").primary();
                }
                Some(m) if m.verdict.admit => {
                    ui.badge(format!(
                        "{} chỗ trống",
                        m.verdict.free_lanes.unwrap_or_default()
                    ))
                    .success();
                }
                Some(_) => {
                    ui.badge("Tạm chờ").warning();
                }
            }
        });
        let Some(m) = data else {
            ui.text("Không đọc được trạng thái máy.").muted();
            return;
        };
        let p = &m.pressure;
        let free = p
            .avail_gb
            .zip(p.total_gb)
            .filter(|(_, t)| *t > 0.0)
            .map(|(a, t)| (a / t).clamp(0.0, 1.0));
        ui.row().w_fill().justify_between().children(|ui| {
            ui.text("RAM khả dụng").muted().text_sm();
            ui.text(format!(
                "{} / {} GB",
                amount(p.avail_gb),
                amount(p.total_gb)
            ))
            .text_sm()
            .font_medium();
        });
        if let Some(ratio) = free {
            ui.progress(f64::from(ratio)).w_fill();
        }
        ui.row().w_fill().justify_between().children(|ui| {
            ui.text(format!("Load 1′   {}", amount(p.load1))).text_sm();
            ui.text(format!(
                "Đĩa trống   {} GB",
                amount(p.disks.first().and_then(|d| d.free_gb))
            ))
            .text_sm();
        });
        ui.text(format!("{} worker đã đăng ký", m.lanes.count))
            .muted()
            .text_sm();
    });
}

#[derive(Default)]
struct Dashboard {
    data: Option<Snapshot>,
    receiver: Option<mpsc::Receiver<Option<Snapshot>>>,
    updated: Option<Instant>,
    search: String,
    failed: bool,
}

impl Dashboard {
    fn refresh(&mut self, ui: &mut Ui<'_>) {
        if self.receiver.is_some() {
            return;
        }
        let (sender, receiver) = mpsc::channel();
        self.receiver = Some(receiver);
        let waker = ui.waker();
        thread::spawn(move || {
            let snapshot = Command::new(PYTHON)
                .args([ISOLATED, INLINE, SCRIPT])
                .output()
                .ok()
                .filter(|o| o.status.success())
                .and_then(|o| serde_json::from_slice(&o.stdout).ok());
            let _ = sender.send(snapshot);
            waker.wake();
        });
    }
    fn view(&mut self, ui: &mut Ui<'_>, age: Duration) {
        let Some(data) = &self.data else {
            ui.text("Đang đọc trạng thái Firstmate…").muted();
            return;
        };
        ui.row().w_fill().gap(GAP).children(|ui| {
            machine(ui, "MacBook", IconName::Laptop, data.main.as_ref(), true);
            machine(ui, "Mini", IconName::Cpu, data.mini.as_ref(), false);
            machine(
                ui,
                "Techcoop",
                IconName::Server,
                data.shared.as_ref(),
                false,
            );
        });
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().items_center().gap(SMALL).children(|ui| {
                ui.icon(IconName::Database).size(ICON);
                ui.text("Chuyển máy thử nghiệm")
                    .text_size(CARD_SIZE)
                    .font_semibold();
                ui.badge("Cloudflare D1");
            });
            let Some(history) = &data.history else {
                ui.text("Không đọc được D1. Kiểm tra đăng nhập Wrangler và bảng fleet_drills.")
                    .muted();
                return;
            };
            if history.is_empty() {
                ui.text("Chưa có lần thử nào.").muted();
                return;
            }
            ui.row().w_fill().gap(GAP).children(|ui| {
                for (name, width) in [
                    ("TÁC VỤ", TASK_WIDTH),
                    ("MÁY GIỮ QUYỀN", OWNER_WIDTH),
                    ("LƯỢT", LEASE_WIDTH),
                    ("CHECKPOINT", SHA_WIDTH),
                ] {
                    ui.text(name).w(width).text_sm().muted().font_medium();
                }
                ui.text("TRẠNG THÁI").text_sm().muted().font_medium();
            });
            for row in history {
                ui.separator();
                ui.row().w_fill().items_center().gap(GAP).children(|ui| {
                    ui.text(&row.task)
                        .w(TASK_WIDTH)
                        .mono()
                        .text_sm()
                        .selectable();
                    ui.text(&row.owner).w(OWNER_WIDTH);
                    ui.text(row.generation.to_string()).w(LEASE_WIDTH);
                    ui.text(
                        row.checkpoint
                            .as_deref()
                            .and_then(|v| v.get(..SHORT_SHA))
                            .unwrap_or(EMPTY),
                    )
                    .w(SHA_WIDTH)
                    .mono()
                    .selectable();
                    if row.done == 1 {
                        ui.badge(row.label(age)).success();
                    } else {
                        ui.badge(row.label(age)).warning();
                    }
                });
            }
        });
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.icon(IconName::Layers).size(ICON);
                ui.text("Phiên Firstmate")
                    .text_size(CARD_SIZE)
                    .font_semibold();
                ui.spacer();
                ui.text_input(&mut self.search)
                    .w(FILTER_WIDTH)
                    .placeholder("Tìm theo tên phiên");
            });
            let Some(summary) = &data.summary else {
                ui.text("Thiếu dữ liệu phiên trên Mac.").muted();
                return;
            };
            ui.row().items_center().gap(SMALL).children(|ui| {
                if !summary.valid {
                    ui.badge("Dữ liệu chưa đầy đủ").warning();
                }
                ui.text(format!("Bản ghi lúc {}", summary.generated))
                    .text_sm()
                    .muted();
            });
            let term = self.search.trim().to_lowercase();
            let mut any = false;
            for row in summary
                .endpoints
                .iter()
                .filter(|r| r.id.to_lowercase().contains(&term))
            {
                any = true;
                ui.separator();
                ui.row().w_fill().items_center().gap(GAP).children(|ui| {
                    ui.icon(IconName::Terminal).size(ICON);
                    ui.text(&row.id).selectable().truncate();
                    ui.spacer();
                    ui.badge(&row.state);
                });
            }
            if !any {
                ui.text("Không có phiên phù hợp.").muted();
            }
        });
    }
}

impl App for Dashboard {
    fn ui(&mut self, ui: &mut Ui<'_>) {
        if let Some(rx) = &self.receiver {
            match rx.try_recv() {
                Ok(value) => {
                    self.failed = value.is_none();
                    self.data = value;
                    self.updated = Some(Instant::now());
                    self.receiver = None;
                }
                Err(mpsc::TryRecvError::Disconnected) => {
                    self.failed = true;
                    self.updated = Some(Instant::now());
                    self.receiver = None;
                }
                Err(mpsc::TryRecvError::Empty) => {}
            }
        }
        let age = self.updated.map(|t| t.elapsed()).unwrap_or_default();
        if self.updated.is_none() || age >= REFRESH {
            self.refresh(ui);
        }
        ui.request_repaint_after(AGE_TICK);
        ui.column().fill().p(PAD).gap(SECTION).children(|ui| {
            ui.row().items_center().w_fill().gap(GAP).children(|ui| {
                ui.image(&LOGO).size(LOGO_SIZE, LOGO_SIZE).alt(TITLE);
                ui.text(TITLE).text_size(TITLE_SIZE).font_bold();
                ui.separator();
                ui.text("Tổng quan").muted();
                ui.spacer();
                if self.receiver.is_some() {
                    ui.text("Đang cập nhật…").muted();
                } else if !self.failed {
                    ui.text(format!("Cập nhật {} giây trước", age.as_secs()))
                        .muted()
                        .text_sm();
                }
                if ui
                    .button("Làm mới")
                    .primary()
                    .icon(IconName::Refresh)
                    .disabled(self.receiver.is_some())
                    .clicked()
                {
                    self.refresh(ui);
                }
            });
            if self.failed {
                ui.text("Không đọc được dữ liệu. Kiểm tra Python, FM_HOME và cấu hình Firstmate.")
                    .muted();
                return;
            }
            ui.scroll()
                .fill()
                .gap(SECTION)
                .children(|ui| self.view(ui, age));
        });
    }
}

fn main() -> Result<(), cpui::Error> {
    cpui::run(
        Options::new(TITLE)
            .size(WINDOW.0, WINDOW.1)
            .min_size(MINIMUM.0, MINIMUM.1)
            .theme(Theme::dark()),
        Dashboard::default(),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn renders_snapshot_and_expires_lease() {
        let host = |registered, free, memory, ram, load, disk| {
            json!({
                "lanes":{"count":registered},"pressure":{"avail_gb":memory,"total_gb":ram,"load1":load,"disks":[{"free_gb":disk}]},
                "verdict":{"free_lanes":free,"admit":true}
            })
        };
        let snapshot: Snapshot=serde_json::from_value(json!({
            "main":host(3,0,12.7,32,4.6,52),
            "vm-mini":host(1,1,8.2,16,2.4,41),
            "vm-techcoop":host(0,1,17.0,32,4.2,28),
            "summary":{"valid":true,"generated":"2026-12-16T09:00:00Z","endpoints":[
                {"id":"catalog-search","state":"working"},{"id":"release-notes","state":"review"},
                {"id":"docs-preview","state":"queued"}]},
            "history":[
                {"task":"drill-b173a2f9125bd781","owner":"vm-techcoop","checkpoint":"abcdef0123456789","generation":2,"done":1,"remaining":0},
                {"task":"drill-19c872038350e4ab","owner":"vm-mini","checkpoint":"b83be9634376","generation":1,"done":0,"remaining":45}]
        })).unwrap();
        let history = snapshot.history.as_ref().unwrap();
        assert_eq!(history[0].label(Duration::ZERO), "Hoàn tất");
        assert_eq!(history[1].label(Duration::from_secs(45)), "Hết hạn");
        let mut app = Dashboard {
            data: Some(snapshot),
            updated: Some(Instant::now()),
            ..Default::default()
        };
        let mut frame = cpui::Offscreen::new(WINDOW.0 as f32, WINDOW.1 as f32, 1.0).unwrap();
        let mut context = cpui::Context::new(Theme::dark());
        context.frame(&mut frame, &mut app);
        let pixels = &frame.snapshot().pixels;
        assert!(pixels.iter().any(|p| *p != pixels[0]));
        if let Some(path) = std::env::var_os("FM_CAPTURE") {
            std::fs::write(
                path,
                pixels
                    .iter()
                    .flat_map(|p| p.to_le_bytes())
                    .collect::<Vec<_>>(),
            )
            .unwrap();
        }
    }
}
