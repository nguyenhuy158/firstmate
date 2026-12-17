use cpui::{App, Bitmap, IconName, Options, Theme, Ui};
use std::{
    process::Command,
    sync::{LazyLock, mpsc},
    thread,
    time::{Duration, Instant},
};

const TITLE: &str = "Firstmate";
const PYTHON: &str = "python3";
const VERSION: &str = env!("CARGO_PKG_VERSION");
const FLAGS: [&str; 2] = ["-I", "-B"];
const RESOURCES: &str = "Resources";
const PATH: &str = "PATH";
const SYSTEM_PATH: &str = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin";
const USER_PATHS: [&str; 2] = [".local/share/mise/shims", ".local/bin"];
const COLUMNS: usize = 3;
const MINI: &str = "vm-mini";
const SHARED: &str = "vm-techcoop";
const WINDOW: (i32, i32) = (1120, 790);
const MINIMUM: (i32, i32) = (990, 580);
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
const OWNER_WIDTH: i32 = 134;
const TASK_WIDTH: i32 = 243;
const SHA_WIDTH: i32 = 139;
const LEASE_WIDTH: i32 = 93;
const EMPTY: &str = "—";

mod dispatch;
mod fleet;
mod healthcheck;
mod maintenance;
mod menubar;
mod pr_badges;
mod pr_merge;
mod pr_reader;
mod projects;
mod quota;
mod reviews;
mod settings;
mod slots;
mod tasks;
mod updates;
use fleet::{Drill, Event, Machine, PRIMARY, Snapshot};
use std::{env, ffi::OsString, path::PathBuf};

fn tool_path() -> OsString {
    let user = env::home_dir().unwrap_or_default();
    let paths = USER_PATHS.map(|dir| user.join(dir));
    env::join_paths(paths.into_iter().chain(env::split_paths(SYSTEM_PATH)))
        .unwrap_or_else(|_| SYSTEM_PATH.into())
}

fn python(script: &str) -> Command {
    let mut cmd = Command::new(PYTHON);
    let resources = env::current_exe()
        .ok()
        .and_then(|exe| Some(exe.parent()?.parent()?.join(RESOURCES)));
    let mut dir = resources.unwrap_or_default();
    if cfg!(debug_assertions) && !dir.is_dir() {
        dir = PathBuf::from(env!("CARGO_MANIFEST_DIR"));
    }
    cmd.args(FLAGS).arg(dir.join(script)).env(PATH, tool_path());
    cmd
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

#[derive(Default)]
struct Controls {
    maintenance: maintenance::Maintenance,
    slots: slots::Slots,
    checks: healthcheck::Checks,
}

fn machine(
    ui: &mut Ui<'_>,
    m: &Machine,
    tasks: &[&tasks::Task],
    data: &Snapshot,
    controls: &mut Controls,
    home: PathBuf,
) {
    let (title, icon) = match m.home.as_str() {
        PRIMARY => ("MacBook", IconName::Laptop),
        MINI => ("Mini", IconName::Cpu),
        SHARED => ("Techcoop", IconName::Server),
        other => (other, IconName::Server),
    };
    ui.card().w_fill().gap(GAP).children(|ui| {
        ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
            let accent = ui.theme().accent;
            ui.icon(icon).size(ICON).text_color(accent);
            ui.text(title).font_semibold().text_size(CARD_SIZE);
            ui.spacer();
            if m.checked == 0 {
                ui.badge("Đang đọc");
            } else if !m.online {
                ui.badge("Mất kết nối").danger();
            } else if m.stale() {
                ui.badge("Dữ liệu cũ").warning();
            } else if m.home == PRIMARY {
                ui.badge("Điều phối").primary();
            } else if m.maintenance {
                ui.badge(maintenance::BADGE).warning();
            } else if m.verdict.admit {
                ui.badge(
                    m.verdict
                        .free_lanes
                        .map_or_else(|| "Sẵn sàng".into(), |n| format!("{n} chỗ trống")),
                )
                .success();
            } else {
                ui.badge("Tạm chờ").warning();
            }
        });
        if !m.online {
            if m.checked > 0 {
                ui.text(&m.error).w_fill();
                let last = m.last_success.map_or_else(
                    || "Chưa có lần đọc thành công".into(),
                    |t| {
                        format!(
                            "Lần cuối kết nối {} giây trước",
                            fleet::now().saturating_sub(t)
                        )
                    },
                );
                ui.text(last).muted().text_sm();
            }
            controls.checks.button(ui, &home, &m.home);
            if m.maintenance {
                ui.badge(maintenance::BADGE).warning();
            }
            controls.maintenance.show(ui, m, &data.tasks, home);
            return;
        }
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
        let active = match m.tasks_ok {
            Some(true)
                if !m.stale()
                    && !tasks
                        .iter()
                        .any(|t| t.machine() == m.home && !t.confirmed()) =>
            {
                tasks
                    .iter()
                    .filter(|t| t.machine() == m.home && t.working())
                    .count()
                    .to_string()
            }
            _ => EMPTY.into(),
        };
        ui.text(format!(
            "{} phiên đăng ký   ·   {active} đang chạy",
            m.lanes.count
        ))
        .text_sm();
        ui.text(format!(
            "Đã đọc {} giây trước",
            fleet::now().saturating_sub(m.checked)
        ))
        .text_sm()
        .muted();
        if !m.verdict.admit && m.home != PRIMARY {
            for reason in &m.verdict.reasons {
                ui.text(reason).w_fill().text_sm().muted();
            }
        }
        controls.slots.card(ui, m, home.clone());
        controls.checks.button(ui, &home, &m.home);
        quota::show(ui, m, &data.machines);
        controls.maintenance.show(ui, m, &data.tasks, home);
        if m.tasks_ok == Some(false) {
            ui.badge("Thiếu dữ liệu phiên").warning();
        }
    });
}

#[derive(Default, Clone, Copy, PartialEq, Hash)]
enum Page {
    #[default]
    Fleet,
    Projects,
    Dispatch,
    Park,
    Health,
    Drills,
    Settings,
    Updates,
}
const PAGES: [(Page, &str); 8] = [
    (Page::Fleet, "Tổng quan"),
    (Page::Projects, "Dự án"),
    (Page::Dispatch, "Giao việc"),
    (Page::Park, "Park on review"),
    (Page::Health, "PR Health"),
    (Page::Drills, "Lịch sử diễn tập"),
    (Page::Settings, "Cài đặt"),
    (Page::Updates, "Cập nhật"),
];

#[derive(Default)]
struct Dashboard {
    return_to_tasks: bool,
    data: Snapshot,
    receiver: Option<mpsc::Receiver<Event>>,
    updated: Option<Instant>,
    failed: bool,
    page: Page,
    dispatch: dispatch::Dispatch,
    timer_started: bool,
    tasks: tasks::TaskView,
    badges: pr_badges::Cache,
    projects: projects::Projects,
    park: reviews::Panel,
    health: reviews::Panel,
    settings: settings::Settings,
    controls: Controls,
    updates: updates::Updates,
}
impl Dashboard {
    fn refresh(&mut self, waker: cpui::Waker) {
        if self.receiver.is_some() {
            return;
        }
        let (send, receive) = mpsc::channel();
        self.receiver = Some(receive);

        let home = self.settings.home();
        thread::spawn(move || {
            let ok = fleet::collect(home, &send, || {
                waker.wake();
            });
            let _ = send.send(Event::Finished(ok));
            waker.wake();
        });
    }
    fn poll(&mut self) {
        if self.controls.maintenance.poll(&mut self.data) | self.controls.slots.poll(&mut self.data)
        {
            self.receiver = None;
            self.updated = None;
        }
        while let Some(rx) = &self.receiver {
            let ok = match rx.try_recv() {
                Err(mpsc::TryRecvError::Empty) => break,
                Err(mpsc::TryRecvError::Disconnected) => false,
                Ok(Event::Finished(done)) => done,
                Ok(event) => {
                    self.data.accept(event);
                    continue;
                }
            };
            self.failed = !ok;
            self.receiver = None;
            self.updated = Some(Instant::now());
        }
    }
    fn overview(&mut self, ui: &mut Ui<'_>) {
        if self.data.machines.is_empty() {
            if !self.failed {
                ui.text("Đang đọc danh sách máy…").muted();
            }
            return;
        }
        self.controls.slots.show(
            ui,
            self.settings.home(),
            &self.data.machines,
            self.dispatch.busy(),
        );
        self.controls.checks.details(ui, &self.data.machines);
        let scoped = self.tasks.scoped(&self.data);
        for row in self.data.machines.chunks(COLUMNS) {
            ui.row().w_fill().items_stretch().gap(GAP).children(|ui| {
                for m in row {
                    machine(
                        ui,
                        m,
                        &scoped,
                        &self.data,
                        &mut self.controls,
                        self.settings.home(),
                    );
                }
            });
        }
        self.tasks.show(ui, scoped, self.data.journal.as_ref());
        if let Some(url) = self.tasks.take_pr() {
            if !self.health.reader.can_open() {
                ui.alert("Chờ thao tác merge hiện tại hoàn tất trước khi đọc PR khác.")
                    .warning();
                return;
            }
            self.health.reader.open(&url);
            self.page = Page::Health;
            self.return_to_tasks = true;
        }
        if self.tasks.take_refresh() {
            self.refresh(ui.waker());
        }
    }
    fn drills(&self, ui: &mut Ui<'_>) {
        let data = &self.data;
        let age = data.history_at.map(|at| at.elapsed()).unwrap_or_default();
        if data.history_at.is_none() && self.receiver.is_some() {
            ui.text("Đang đọc lịch sử D1…");
            return;
        }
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
    }
}
impl App for Dashboard {
    fn update(&mut self, app: &mut cpui::AppControl<'_>) {
        if !cfg!(target_os = "macos") && app.windows().is_empty() {
            app.quit();
            return;
        }
        if !self.timer_started {
            self.timer_started = true;
            let waker = app.waker();
            thread::spawn(move || {
                loop {
                    thread::sleep(updates::STARTUP);
                    waker.wake();
                }
            });
        }
        if menubar::reopen(app.waker()) || app.reopened() {
            self.page = Page::Fleet;
            app.open_window(cpui::Window::MAIN, options());
        }
        self.poll();
        self.dispatch.poll();
        self.projects.poll();
        if self.updates.tick(app.waker()) {
            app.quit();
            return;
        }
        if self.updated.is_none_or(|at| at.elapsed() >= REFRESH) {
            self.refresh(app.waker());
        }
        menubar::sync(&self.data.machines);
    }
    fn ui(&mut self, ui: &mut Ui<'_>) {
        self.poll();
        if self.updates.tick(ui.waker()) {
            ui.quit();
            return;
        }
        let age = self.updated.map(|t| t.elapsed()).unwrap_or_default();
        if self.updated.is_none() || age >= REFRESH {
            self.refresh(ui.waker());
        }
        ui.request_repaint_after(AGE_TICK);
        ui.column().fill().p(PAD).gap(SECTION).children(|ui| {
            ui.row().items_center().w_fill().gap(GAP).children(|ui| {
                ui.image(&LOGO).size(LOGO_SIZE, LOGO_SIZE).alt(TITLE);
                ui.text(TITLE).text_size(TITLE_SIZE).font_bold();
                ui.badge(format!("v{VERSION}"));
                if let Some(version) = self.updates.available()
                    && ui
                        .button(format!("Có bản mới v{version}"))
                        .outline()
                        .clicked()
                {
                    self.page = Page::Updates;
                }
                ui.spacer();
                if self.receiver.is_some() {
                    ui.text("Đang cập nhật máy…").muted();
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
                    self.projects.refresh();
                    self.badges.invalidate();
                    self.park.invalidate();
                    self.health.invalidate();
                    self.refresh(ui.waker());
                }
            });
            let previous_page = self.page;
            ui.tabs(&mut self.page, &PAGES).line();
            self.tasks.bind(&self.settings.home(), self.settings.storage());
            if previous_page != self.page {
                self.return_to_tasks = false;
            }
            if self.page == Page::Fleet || (self.page == Page::Health && !self.health.reader.active()) {
                self.tasks.project_filter(ui, &self.data, self.health.projects());
            }
            if previous_page == Page::Settings && self.page != previous_page {
                self.settings.invalidate_usage();
            }
            if self.failed {
                ui.alert(
                    "Dữ liệu có thể đã cũ. Kiểm tra Python 3 và thư mục Firstmate trong Cài đặt.",
                )
                .warning();
            }
            let scroll_key = (
                self.page,
                self.tasks.inspecting_history(),
                self.health.reader.active() && self.page == Page::Health,
            );
            ui.key(scroll_key, |ui| ui.scroll()
                .fill()
                .gap(SECTION)
                .children(|ui| match self.page {
                    Page::Fleet => self.overview(ui),
                    Page::Settings | Page::Updates | Page::Dispatch if self.controls.slots.busy() || self.controls.maintenance.busy() => {
                        ui.alert("Chờ xác minh thay đổi trên máy.").warning();
                    }
                    Page::Projects => self.projects.show(ui,self.settings.home()),
                    Page::Settings | Page::Updates | Page::Dispatch if self.projects.busy() => {
                        ui.alert("Chờ lưu dự án trước khi chuyển thao tác.").warning();
                    }
                    Page::Dispatch => {
                        self.dispatch
                            .show(ui, self.settings.home(), &self.data.machines)
                    }
                    Page::Park => self.park.show(
                        ui, reviews::Kind::Park, self.settings.home(),
                        &self.data.machines, &mut self.badges, "",
                    ),
                    Page::Health => {
                        self.health.show(
                            ui, reviews::Kind::Health, self.settings.home(),
                            &self.data.machines, &mut self.badges, self.tasks.project(),
                        );
                        if self.return_to_tasks && !self.health.reader.active() {
                            self.page = Page::Fleet;
                            self.return_to_tasks = false;
                        }
                    }
                    Page::Drills => self.drills(ui),
                    Page::Settings | Page::Updates if self.dispatch.busy() => {
                        ui.alert("Chờ xác nhận gửi hoặc quay lại Giao việc trước khi đổi cài đặt hay nâng cấp.")
                            .warning();
                    }

                    Page::Updates => self.updates.show(ui),
                    Page::Settings => {
                        if self
                            .settings
                            .show(ui, &self.data.machines, self.data.history.is_some())
                        {
                            self.receiver = None;
                            self.data = Snapshot::default();
                            self.controls = Controls::default();
                            self.projects = projects::Projects::default();
                            self.badges = pr_badges::Cache::default();
                            self.park=reviews::Panel::default();
                            self.health=reviews::Panel::default();
                            self.refresh(ui.waker());
                        }
                    }
                }));
        });
    }
}

fn options() -> Options {
    Options::new(TITLE)
        .size(WINDOW.0, WINDOW.1)
        .min_size(MINIMUM.0, MINIMUM.1)
        .theme(Theme::dark())
}
fn main() -> Result<(), cpui::Error> {
    cpui::run(options(), Dashboard::default())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn snapshot() -> Snapshot {
        let mut data = Snapshot::default();
        data.accept(Event::Registry {
            value: vec![PRIMARY.into(), MINI.into(), SHARED.into()],
        });
        for (home, registered, free, memory, ram, load, disk) in [
            (PRIMARY, 3, 0, 12.7, 32, 4.6, 52),
            (MINI, 1, 1, 8.2, 16, 2.4, 41),
            (SHARED, 1, 0, 17.0, 32, 4.2, 18),
        ] {
            let reasons = if home == SHARED {
                vec!["Còn 18 GB trống, cần ít nhất 20 GB"]
            } else {
                vec![]
            };
            data.accept(Event::Machine{home:home.into(),value:json!({
                "online":true,"checked":fleet::now(),"lanes":{"count":registered},
                "cap":{"status":"ok","target":registered + 1},
                "pressure":{"avail_gb":memory,"total_gb":ram,"load1":load,"disks":[{"free_gb":disk}]},
                "verdict":{"free_lanes":free,"admit":free>0,"reasons":reasons}
            })});
            data.accept(Event::Quota {
                home: home.into(),
                value: Some(quota::fixture(home)),
            });
            data.accept(Event::Tasks {
                home: home.into(),
                value: Some(
                    tasks::fixture()
                        .into_iter()
                        .filter(|t| t.machine() == home)
                        .collect(),
                ),
            });
        }
        data.accept(serde_json::from_value(json!({"kind":"history","value":[
            {"task":"drill-b173a2f9125bd781","owner":"vm-techcoop","checkpoint":"abcdef0123456789","generation":2,"done":1,"remaining":0},
            {"task":"drill-19c872038350e4ab","owner":"vm-mini","checkpoint":"b83be9634376","generation":1,"done":0,"remaining":45}
        ]})).unwrap());
        data
    }

    #[test]
    fn disconnect_and_reconnect_are_isolated() {
        let mut data = snapshot();
        let last = data.machines[1].last_success;
        assert!(last.is_some());
        data.accept(Event::Machine {
            home: MINI.into(),
            value: json!({"checked":fleet::now(),"online":false,"error":"timeout"}),
        });
        assert!(!data.machines[1].online);
        assert_eq!(data.machines[1].last_success, last);
        assert!(data.machines[2].online);
        assert_eq!(data.tasks.len(), 3);
        data.accept(Event::History { value: None });
        assert!(data.history.is_none());
        data.accept(Event::Machine {
            home: MINI.into(),
            value: json!({"checked":fleet::now(),"online":true}),
        });
        assert!(data.machines[1].online);
        assert!(data.machines[1].error.is_empty());
        data.accept(Event::Registry {
            value: vec![PRIMARY.into()],
        });
        assert_eq!(data.tasks.len(), 1);
    }

    #[test]
    fn renders_desktop_and_expires_lease() {
        let mut app = Dashboard {
            data: snapshot(),
            updated: Some(Instant::now()),
            settings: settings::fixture(),
            ..Default::default()
        };
        app.dispatch = dispatch::fixture();
        app.badges = pr_badges::fixture();
        app.park = reviews::fixture(reviews::Kind::Park);
        app.health = reviews::fixture(reviews::Kind::Health);
        let history = app.data.history.as_ref().unwrap();
        assert_eq!(history[0].label(Duration::ZERO), "Hoàn tất");
        assert_eq!(history[1].label(Duration::from_secs(45)), "Hết hạn");
        for (name, page) in [
            ("park", Page::Park),
            ("health", Page::Health),
            ("pr-description", Page::Health),
            ("pr-merge", Page::Health),
            ("pr-diff", Page::Health),
            ("pr-split", Page::Health),
            ("projects", Page::Projects),
            ("project-add", Page::Projects),
            ("dispatch", Page::Dispatch),
            ("overview", Page::Fleet),
            ("slots", Page::Fleet),
            ("checks", Page::Fleet),
            ("details", Page::Fleet),
            ("drills", Page::Drills),
            ("settings", Page::Settings),
            ("updates", Page::Updates),
            ("kanban", Page::Fleet),
            ("timeline", Page::Fleet),
            ("scoped", Page::Fleet),
            ("scoped-health", Page::Health),
            ("narrow", Page::Fleet),
        ] {
            app.page = page;
            app.controls = Controls::default();
            if matches!(name, "pr-description" | "pr-diff" | "pr-split") {
                app.health.reader =
                    pr_reader::fixture(name != "pr-description", name == "pr-split");
            }
            if name == "pr-merge" {
                app.health.reader = pr_reader::merge_fixture();
            }
            if page == Page::Projects {
                app.projects = projects::fixture(name == "project-add");
            }
            if matches!(name, "kanban" | "timeline") {
                app.data.accept(Event::Machine {
                    home: SHARED.into(),
                    value: json!({"checked":fleet::now(),"online":false,"error":"Mất kết nối đến VM"}),
                });
                app.data.journal = Some(tasks::TaskJournal::fixture());
                app.tasks = tasks::TaskView::board_fixture(name == "timeline");
            }
            if name == "scoped" {
                app.tasks = tasks::TaskView::scoped_fixture();
                app.health = reviews::fixture(reviews::Kind::Health);
            }
            if name == "narrow" {
                app.tasks = tasks::TaskView::board_fixture(false);
            }
            if name == "details" {
                app.tasks = tasks::TaskView::fixture();
            }

            if name == "overview" || name == "dispatch" {
                for m in &mut app.data.machines {
                    m.maintenance = m.home == SHARED;
                }
            }
            if name == "slots" {
                app.controls.slots = slots::fixture();
            }
            if name == "checks" {
                app.controls.checks = healthcheck::fixture();
            }
            const BOARD_CAPTURE_HEIGHT: i32 = 1360;
            let size = match name {
                "narrow" => MINIMUM,
                "kanban" | "timeline" | "scoped" => (WINDOW.0, BOARD_CAPTURE_HEIGHT),
                _ => WINDOW,
            };
            let mut frame = cpui::Offscreen::new(size.0 as f32, size.1 as f32, 1.0).unwrap();
            let mut context = cpui::Context::new(Theme::dark());
            context.frame(&mut frame, &mut app);
            let pixels = &frame.snapshot().pixels;
            assert!(pixels.iter().any(|p| *p != pixels[0]));
            if let Ok(path) = env::var("FM_CAPTURE") {
                std::fs::write(
                    format!("{path}-{name}.bgra"),
                    pixels
                        .iter()
                        .flat_map(|p| p.to_le_bytes())
                        .collect::<Vec<_>>(),
                )
                .unwrap();
            }
        }
    }
}
