use crate::pr_badges::Cache;
use crate::pr_reader::Reader;
use crate::{CARD_SIZE, GAP, Machine, PRIMARY, REFRESH, SMALL, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    path::PathBuf,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
    time::Instant,
};

const SCRIPT: &str = "reviews.py";
const WATCHER_HEALTHY: &str = "healthy";
const WATCHER_DOWN: &str = "down";
const PARK_MODE: &str = "park";
const HEALTH_MODE: &str = "health";
const HOME: &str = "FM_HOME";
const SEP: &str = "   ·   ";
const FILTER_WIDTH: i32 = 218;
const PR_WIDTH: i32 = 235;
const TASK_WIDTH: i32 = 175;
const HOST_WIDTH: i32 = 142;
const OPEN: &str = "/usr/bin/open";
const MINUTE: u64 = 60;
const HOUR: u64 = 3600;
const UNKNOWN: &str = "Chưa rõ";
const READ_ERROR: &str =
    "Không đọc được dữ liệu. Kiểm tra kết nối và thư mục Firstmate rồi bấm Đọc lại.";
const PARK_RULES: [&str; 4] = [
    "Backend hc chưa hỗ trợ park hoặc khởi động lại worker, kể cả khi đăng ký PR thủ công.",
    "Tạm dừng khi worker rảnh, đã xong hoặc tạm chờ, hộp thư trống, không còn job chạy và có lịch kiểm tra merge. Giữ nguyên worktree.",
    "PR phải mở, sẵn sàng review, không xung đột hay chậm hơn nhánh gốc, CI xanh và hết yêu cầu sửa hoặc thảo luận chưa xử lý. Chờ bot review xong hoặc hết khoảng yên lặng (mặc định 15 phút).",
    "Watcher kiểm tra mỗi đợt (mặc định 5 phút). Đổi commit, CI lỗi, xung đột, yêu cầu sửa, thảo luận chưa xử lý hoặc bình luận mới sẽ khởi động worker mới. Nếu nhánh chỉ chậm hơn nhánh gốc hoặc PR chỉ được duyệt mà không kèm lời nhắn, worker sẽ không chạy lại.",
];
const HEALTH_RULES: [&str; 3] = [
    "Theo dõi PR GitHub đã gắn với task, hồ sơ đóng góp và PR được phát hiện từ nhánh đang làm. Sau khi đóng hoặc merge, PR được đưa vào lịch sử.",
    "Watcher đọc thông báo GitHub, kiểm tra lại PR chưa có kết quả và quét toàn bộ mỗi 15 phút khi hoạt động. Nút Đọc lại tải trạng thái Firstmate và các badge GitHub.",
    "Báo khi tác giả cần xử lý, có xung đột hoặc CI lỗi. Mỗi tín hiệu chỉ báo một lần theo commit và tên check. Khi bật Mọi lỗi CI, cùng lỗi phải lặp ở lần kiểm tra sau. Thiếu duyệt hoặc chờ quyền chạy CI chỉ được ghi nhận.",
];

#[derive(Clone, Copy, PartialEq)]
pub enum Kind {
    Park,
    Health,
}
impl Kind {
    fn script_arg(self) -> &'static str {
        match self {
            Self::Park => PARK_MODE,
            Self::Health => HEALTH_MODE,
        }
    }
    fn title(self) -> &'static str {
        match self {
            Self::Park => "Park on review",
            Self::Health => "PR Health",
        }
    }
}

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "lowercase")]
enum Group {
    Watch,
    History,
    Check,
    Bad,
}

#[derive(Deserialize)]
struct Row {
    task: String,
    url: String,
    name: String,
    label: String,
    group: Group,
    note: String,
    details: Vec<String>,
}

const REPO_SEPARATOR: char = '/';

impl Row {
    fn repository(&self) -> Option<&str> {
        self.name
            .split_whitespace()
            .next()
            .filter(|name| !self.url.is_empty() && name.contains(REPO_SEPARATOR))
    }

    fn in_project(&self, project: &str) -> bool {
        project.is_empty()
            || self.repository().is_some_and(|name| {
                name.eq_ignore_ascii_case(project)
                    || name
                        .rsplit(REPO_SEPARATOR)
                        .next()
                        .is_some_and(|repo| repo.eq_ignore_ascii_case(project))
            })
    }

    fn matches(&self, query: &str, history: bool) -> bool {
        (self.group == Group::History) == history
            && (query.is_empty()
                || [&self.task, &self.name, &self.url, &self.label, &self.note]
                    .into_iter()
                    .chain(self.details.iter())
                    .any(|s| s.to_lowercase().contains(query)))
    }
    fn show(
        &self,
        ui: &mut Ui<'_>,
        expanded: &mut Option<(String, String)>,
        kind: Kind,
        badges: &Cache,
        reader: &mut Reader,
    ) {
        let key = (&self.task, &self.url);
        let open = expanded
            .as_ref()
            .is_some_and(|(task, url)| (task, url) == key);
        ui.separator();
        ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
            ui.text(&self.name).w(PR_WIDTH).font_semibold().truncate();
            ui.text(&self.task)
                .w(TASK_WIDTH)
                .text_sm()
                .muted()
                .truncate();
            let badge = ui.badge(&self.label);
            match self.group {
                Group::Watch => {
                    badge.primary();
                }
                Group::Check => {
                    badge.warning();
                }
                Group::Bad => {
                    badge.danger();
                }
                Group::History => drop(badge),
            }
            ui.spacer();
            if ui
                .button(if open { "Thu gọn" } else { "Chi tiết" })
                .small()
                .outline()
                .clicked()
            {
                *expanded = (!open).then(|| (self.task.clone(), self.url.clone()));
            }
            if !self.url.is_empty() && ui.button("Đọc PR").small().primary().clicked() {
                reader.open(&self.url);
            }
            if !self.url.is_empty() && ui.button("GitHub").small().outline().clicked() {
                let url = self.url.clone();
                thread::spawn(move || {
                    let _ = std::process::Command::new(OPEN).arg(url).status();
                });
            }
        });
        badges.show(ui, &self.url);
        if !self.note.is_empty() {
            let title = if kind == Kind::Health {
                "Đã ghi nhận"
            } else {
                "Thông tin"
            };
            ui.text(format!("{title}  ·  {}", self.note))
                .w_fill()
                .text_sm()
                .muted();
        }
        if open {
            ui.column()
                .w_fill()
                .p(GAP)
                .gap(SMALL)
                .bg_muted()
                .rounded_md()
                .children(|ui| {
                    ui.text(&self.task).selectable();
                    if !self.url.is_empty() {
                        ui.text(&self.url).selectable();
                        if ui.button("Sao chép liên kết").small().outline().clicked() {
                            ui.copy_text(&self.url);
                        }
                    }
                    if !self.details.is_empty() {
                        ui.text("Tối đa 3 bản ghi cuối cho mỗi loại tín hiệu")
                            .text_sm()
                            .muted();
                        for detail in &self.details {
                            ui.text(detail).text_sm().selectable();
                        }
                    }
                });
        }
    }
}

#[derive(Deserialize)]
struct Report {
    enabled: Option<bool>,
    registered: Option<bool>,
    watcher: String,
    beat: Option<u64>,
    updated: Option<u64>,
    sweep: Option<u64>,
    flags: Vec<String>,
    warnings: Vec<String>,
    rows: Vec<Row>,
}

fn age(seconds: u64) -> String {
    if seconds < HOUR {
        if seconds < MINUTE {
            format!("{seconds} giây trước")
        } else {
            format!("{} phút trước", seconds / MINUTE)
        }
    } else {
        format!("{} giờ trước", seconds / HOUR)
    }
}

fn since(timestamp: Option<u64>) -> String {
    timestamp
        .filter(|n| *n > 0)
        .and_then(|at| crate::fleet::now().checked_sub(at))
        .map(age)
        .unwrap_or_else(|| UNKNOWN.into())
}

impl Report {
    fn status(&self, ui: &mut Ui<'_>, kind: Kind, elapsed: u64) {
        ui.row().w_fill().gap(SMALL).items_center().children(|ui| {
            let label = if kind == Kind::Park {
                "Tự park"
            } else {
                "Giám sát"
            };
            match self.enabled {
                Some(true) => {
                    ui.badge(format!("{label} bật")).success();
                }
                Some(false) => {
                    ui.badge(format!("{label} tắt")).warning();
                }
                None => {
                    ui.badge("Chưa rõ cấu hình").warning();
                }
            }
            match self.watcher.as_str() {
                WATCHER_HEALTHY => {
                    ui.badge("Watcher có tín hiệu").success();
                }
                WATCHER_DOWN => {
                    ui.badge("Watcher mất tín hiệu").danger();
                }
                _ => {
                    ui.badge("Chưa xác minh watcher").warning();
                }
            }
            if let Some(beat) = self.beat {
                ui.text(format!("Tín hiệu {}", age(beat.saturating_add(elapsed))))
                    .muted()
                    .text_sm();
            }
            ui.spacer();
            if let Some(at) = self.updated {
                let label = if kind == Kind::Park {
                    "Lượt kiểm tra"
                } else {
                    "Ghi dữ liệu"
                };
                ui.text(format!("{label} {}", since(Some(at))))
                    .text_sm()
                    .muted();
            }
        });
        if self.enabled == Some(true) && self.registered == Some(false) {
            ui.alert("PR Health đã bật nhưng chưa xác minh được đăng ký kiểm tra trên máy.")
                .warning();
        }
        if !self.flags.is_empty() {
            ui.text(self.flags.join(SEP)).w_fill().text_sm().muted();
        }
        if kind == Kind::Health && self.enabled != Some(false) {
            ui.text(format!(
                "Quét toàn bộ gần nhất  ·  {}     |     Tín hiệu đã lưu có thể thuộc commit cũ.",
                since(self.sweep)
            ))
            .text_sm()
            .muted();
        }
        for warning in &self.warnings {
            ui.alert(warning).warning();
        }
    }
}

pub struct Panel {
    pub(crate) reader: Reader,
    address: String,
    machine: String,
    pending: Option<Receiver<Option<Report>>>,
    report: Option<Report>,
    read: Option<Instant>,
    filter: String,
    history: bool,
    explain: bool,
    expanded: Option<(String, String)>,
}

impl Default for Panel {
    fn default() -> Self {
        Self {
            machine: PRIMARY.into(),
            pending: None,
            report: None,
            read: None,
            filter: String::new(),
            history: false,
            explain: false,
            expanded: None,
            reader: Reader::default(),
            address: String::new(),
        }
    }
}

impl Panel {
    pub fn projects(&self) -> impl Iterator<Item = &str> {
        self.report
            .iter()
            .flat_map(|data| &data.rows)
            .filter_map(|row| row.repository()?.rsplit(REPO_SEPARATOR).next())
    }

    pub fn invalidate(&mut self) {
        self.read = None;
    }
    fn load(&mut self, ui: &Ui<'_>, home: PathBuf, kind: Kind) {
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        let machine = self.machine.clone();
        let waker = ui.waker();
        thread::spawn(move || {
            let value = python(SCRIPT)
                .env(HOME, home)
                .arg(machine)
                .arg(kind.script_arg())
                .output()
                .ok()
                .filter(|o| o.status.success())
                .and_then(|o| serde_json::from_slice(&o.stdout).ok());
            let _ = tx.send(value);
            waker.wake();
        });
    }
    fn poll(&mut self) {
        let Some(rx) = &self.pending else { return };
        self.report = match rx.try_recv() {
            Ok(report) => report,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => None,
        };
        self.read = Some(Instant::now());
        self.pending = None;
    }
    pub fn show(
        &mut self,
        ui: &mut Ui<'_>,
        kind: Kind,
        home: PathBuf,
        machines: &[Machine],
        badges: &mut Cache,
        project: &str,
    ) {
        self.poll();
        if self.reader.show(ui, &home, badges) {
            return;
        }
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().gap(SMALL).items_center().children(|ui| {
                ui.text(kind.title()).font_semibold().text_size(CARD_SIZE);
                ui.spacer();
                let mut choices = vec![(PRIMARY.to_string(), "MacBook")];
                choices.extend(
                    machines
                        .iter()
                        .filter(|m| m.home != PRIMARY)
                        .map(|m| (m.home.clone(), m.home.as_str())),
                );
                let previous = self.machine.clone();
                ui.select(&mut self.machine, &choices).w(HOST_WIDTH);
                if previous != self.machine {
                    *self = Self {
                        machine: self.machine.clone(),
                        ..Self::default()
                    };
                }
                let toggle = if self.explain {
                    "Ẩn cơ chế"
                } else {
                    "Cơ chế hoạt động"
                };
                if ui.button(toggle).outline().small().clicked() {
                    self.explain = !self.explain;
                }
                if ui
                    .button("Đọc lại")
                    .small()
                    .outline()
                    .disabled(self.pending.is_some())
                    .clicked()
                {
                    badges.invalidate();
                    self.invalidate();
                }
            });
            if self.pending.is_none() && self.read.is_none_or(|at| at.elapsed() >= REFRESH) {
                self.load(ui, home, kind);
            }
            if self.pending.is_some() {
                ui.text(format!("Đang đọc {}…", self.machine)).muted();
            }
            if let Some(data) = &self.report {
                data.status(
                    ui,
                    kind,
                    self.read.map(|t| t.elapsed().as_secs()).unwrap_or_default(),
                );
            } else if self.pending.is_none() {
                ui.alert(READ_ERROR).warning();
            }
            ui.row().w_fill().gap(SMALL).items_center().children(|ui|{
                ui.text_input(&mut self.address).w_fill().placeholder("Dán liên kết GitHub PR để đọc mà không đăng ký theo dõi");
                if ui.button("Đọc từ liên kết").outline().disabled(self.address.trim().is_empty()).clicked(){
                    self.reader.open(&self.address);
                }
            });
            if self.explain {
                ui.separator();
                ui.text("Badge GitHub dùng commit mới nhất, đếm người duyệt trên commit đó và luồng review chưa xử lý. Dấu ? là thiếu dữ liệu. GitHub kiểm tra lại quyền và quy tắc khi merge.").text_sm().w_fill();
                let rules: &[&str] = match kind {
                    Kind::Park => &PARK_RULES,
                    Kind::Health => &HEALTH_RULES,
                };
                for rule in rules {
                    ui.text(*rule).w_fill().text_sm();
                }
            }
        });
        let Some(data) = &self.report else { return };
        ui.card().w_fill().gap(GAP).children(|ui| {
            let scoped = data.rows.iter().filter(|r| r.in_project(project));
            let past = scoped.clone().filter(|r| r.group == Group::History).count();
            let count = scoped.clone().count() - past;
            let label = if kind == Kind::Health {
                "PR thuộc máy"
            } else {
                "Task có PR"
            };
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.tabs(
                    &mut self.history,
                    &[
                        (false, format!("{label} ({count})")),
                        (true, format!("Đã kết thúc ({past})")),
                    ],
                );
                ui.spacer();
                let input = ui
                    .text_input(&mut self.filter)
                    .w(FILTER_WIDTH)
                    .placeholder("Tìm theo PR hoặc task")
                    .response();
                if ui.shortcut_pressed(cpui::Shortcut::command(crate::tasks::SEARCH)) {
                    ui.focus(&input);
                    ui.scroll_into_view(&input);
                }
            });
            if kind == Kind::Park {
                let parked = data.rows.iter().filter(|r| r.group == Group::Watch).count();
                let hint = "Khi tắt tự park, watcher vẫn theo dõi các task đã park.";
                ui.text(format!("{parked} task đã park{SEP}{hint}"))
                    .muted()
                    .text_sm();
            }
            let query = self.filter.trim().to_lowercase();
            let visible = scoped.filter(|r| r.matches(&query, self.history));
            badges.update(ui, visible.clone().map(|row| row.url.as_str()));
            let mut found = false;
            for row in visible {
                found = true;
                row.show(ui, &mut self.expanded, kind, badges, &mut self.reader);
            }
            if !found {
                ui.text("Không có bản ghi phù hợp trên máy này.").muted();
            }
        });
    }
}

#[cfg(test)]
pub fn fixture(kind: Kind) -> Panel {
    let park = kind == Kind::Park;
    let rows = if park {
        serde_json::json!([
            {"name":"example/catalog #128","task":"catalog-filter","label":"Đã park","group":"watch","note":"bc13aa83c9  ·  2026-12-16 08:23 UTC","details":[],"url":"https://github.com/example/catalog/pull/128"},
            {"name":"example/mobile #86","task":"mobile-layout","label":"Đang dừng","group":"check","note":"9e8e761227  ·  2026-12-16 09:25 UTC","details":[],"url":"https://github.com/example/mobile/pull/86"},
            {"name":"example/docs #25","task":"docs-preview","label":"Chờ xét park","group":"check","note":"","details":[],"url":"https://github.com/example/docs/pull/25"}
        ])
    } else {
        serde_json::json!([
            {"name":"example/catalog #128","task":"catalog-filter","label":"Chờ kiểm tra lại","group":"check","note":"CI lỗi  ·  Chờ duyệt","details":["CI lỗi  ·  bc13aa83c9  ·  lint"],"url":"https://github.com/example/catalog/pull/128"},
            {"name":"example/mobile #86","task":"mobile-layout","label":"Trong danh sách","group":"watch","note":"Đã duyệt + CI xanh","details":[],"url":"https://github.com/example/mobile/pull/86"},
            {"name":"example/docs #25","task":"docs-preview","label":"Đã kết thúc","group":"history","note":"","details":[],"url":"https://github.com/example/docs/pull/25"}
        ])
    };
    Panel {
        read: Some(Instant::now()),
        explain: false,
        report: Some(Report {
            enabled: Some(true),
            registered: Some(true),
            watcher: "healthy".into(),
            beat: Some(10),
            updated: Some(crate::fleet::now() - 49),
            sweep: Some(crate::fleet::now() - 600),
            flags: vec![
                if park {
                    "Dọn sau merge tắt"
                } else {
                    "Mọi lỗi CI   ·   Duyệt + CI xanh   ·   Đóng / merge   ·   Review cũ"
                }
                .into(),
            ],
            rows: serde_json::from_value(rows).unwrap(),
            warnings: vec![],
        }),
        ..Default::default()
    }
}

#[test]
fn separates_closed_and_searches_signals() {
    let rows = fixture(Kind::Health).report.unwrap().rows;
    assert!(rows[0].matches("lint", false));
    assert!(!rows[2].matches("docs", false));
    assert!(rows[2].matches("docs", true));
}

#[test]
fn health_scope_matches_exact_repository_and_counts_history_separately() {
    let panel = fixture(Kind::Health);
    let rows = &panel.report.as_ref().unwrap().rows;
    assert_eq!(
        rows.iter().filter(|row| row.in_project("catalog")).count(),
        1
    );
    assert!(rows[0].in_project("example/catalog"));
    assert!(!rows[0].in_project("another/catalog"));
    assert!(!rows[0].in_project("cat"));
    assert!(rows[2].in_project("docs") && rows[2].matches("", true));
    assert!(rows.iter().all(|row| row.in_project("")));
}
