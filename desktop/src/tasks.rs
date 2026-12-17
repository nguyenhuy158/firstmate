use cpui::{Date, IconName, Key, Shortcut, Ui};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
};

const GAP: i32 = 10;
const ICON: i32 = 18;
const HEADING: i32 = 18;
const FILTER_WIDTH: i32 = 155;
const MACHINE_WIDTH: i32 = 118;
const TASK_WIDTH: i32 = 248;
const PROJECT_WIDTH: i32 = 154;
const UNKNOWN: &str = "Chưa xác định";
const DECISION: &str = "needs-decision";
const WORKING: &str = "working";
const DONE: &str = "done";
const BLOCKED: &str = "blocked";
const QUEUED: &str = "queued";
const FAILED: &str = "failed";
const PAUSED: &str = "paused";
const RESOLVED: &str = "resolved";
const CREATED: &str = "created";
const ASSIGNED: &str = "assigned";
const RECEIVED: &str = "received";
const RETRY: &str = "retry";
const PROGRESS: &str = "progress";
const FILTERS: &str = "desktop-task-filters.json";
pub const SEARCH: char = 'f';
const BACK: char = '[';

const SEP: &str = " · ";
const SECONDS_PER_MINUTE: u64 = 60;
const EVENT_WIDTH: i32 = 182;
const LANE_PADDING: i32 = 8;
const DATE_BOUNDS: usize = 2;
const HISTORY_PAGE: usize = 30;
const PARKED: &str = "parked";

pub fn back(ui: &Ui<'_>) -> bool {
    ui.shortcut_pressed(Shortcut::command(BACK)) || ui.key_pressed(Key::Escape)
}

#[derive(Deserialize)]
pub struct Task {
    #[serde(default)]
    worker: String,
    #[serde(default)]
    epoch: u64,
    #[serde(default)]
    alert: String,
    #[serde(default)]
    contact: String,
    #[serde(default)]
    progress: String,
    id: String,
    machine: String,
    state: String,
    project: String,
    title: String,
    updated: String,
    observed: String,
    branch: String,
    pr: String,
    event: String,
    #[serde(default)]
    stale: bool,
    #[serde(default)]
    unverified: bool,
}

fn display(value: &str) -> &str {
    if value.is_empty() { UNKNOWN } else { value }
}

fn state_label(state: &str) -> &'static str {
    match state {
        CREATED => "Tạo việc",
        ASSIGNED => "Đã giao",
        RECEIVED => "Đã nhận",
        RETRY => "Thử lại",
        PROGRESS => "Báo tiến độ",
        WORKING => "Đang chạy",
        BLOCKED => "Bị chặn",
        DECISION => "Chờ quyết định",
        DONE => "Đã xong",
        QUEUED => "Đang chờ",
        PAUSED => "Tạm dừng",
        PARKED => "Đang giữ",
        RESOLVED => "Đã giải quyết",
        FAILED => "Thất bại",
        _ => UNKNOWN,
    }
}

impl Task {
    pub fn pending_for_maintenance(&self) -> Option<&str> {
        (!self.confirmed() || !matches!(self.state.as_str(), DONE | RESOLVED | FAILED | QUEUED))
            .then_some(self.id.as_str())
    }

    pub fn id(&self) -> &str {
        &self.id
    }
    pub fn machine(&self) -> &str {
        &self.machine
    }
    pub fn confirmed(&self) -> bool {
        !self.stale && !self.unverified
    }
    pub fn working(&self) -> bool {
        self.confirmed() && self.state == WORKING
    }

    fn status(&self) -> &str {
        if self.stale {
            "Dữ liệu cũ"
        } else if self.unverified {
            "Chưa xác minh"
        } else {
            state_label(&self.state)
        }
    }

    fn details(&self, ui: &mut Ui<'_>) {
        let next = match self.state.as_str() {
            DECISION => "Mở phiên để trả lời yêu cầu đang chờ.",
            WORKING => "Theo dõi báo cáo tiếp theo của worker.",
            BLOCKED | FAILED => "Kiểm tra nguyên nhân trong phiên trước khi thử lại.",
            QUEUED => "Chờ đến lượt thực hiện.",
            PAUSED | PARKED => "Kiểm tra điều kiện tiếp tục trong phiên.",
            DONE => "Đối chiếu kết quả bàn giao.",
            _ if self.event == DECISION => {
                "Mở phiên để kiểm tra yêu cầu còn chờ trả lời hay không."
            }
            _ if self.event == DONE => "Đối chiếu báo cáo hoàn thành với nhánh Git và PR.",
            _ if self.event == BLOCKED => "Kiểm tra trong phiên xem vướng mắc đã được xử lý chưa.",
            _ => "Kiểm tra lại trạng thái trên máy nguồn.",
        };
        let log = if self.event.is_empty() {
            UNKNOWN.to_owned()
        } else {
            format!("{}  ·  {}", self.event, state_label(&self.event))
        };
        ui.column()
            .w_fill()
            .p(GAP)
            .gap(GAP)
            .bg_muted()
            .rounded_md()
            .children(|ui| {
                if self.stale || self.unverified {
                    ui.text("Chưa xác định trạng thái hiện tại. Bản tổng hợp đã cũ hoặc chưa được xác minh.").muted();
                }
                if !self.title.is_empty() {
                    ui.text(&self.title).font_semibold().selectable();
                }
                for (label, value) in [
                    ("Tác vụ", self.id.as_str()),
                    ("Worker",display(&self.worker)),
                    ("Liên lạc gần nhất",display(&self.contact)),
                    ("Tiến độ gần nhất",display(&self.progress)),
                    ("Dự án", display(&self.project)),
                    ("Nhánh Git", display(&self.branch)),
                    ("Pull request", display(&self.pr)),
                    ("Cập nhật cuối", display(&self.updated)),
                    ("Bản ghi nguồn", display(&self.observed)),
                    ("Nhật ký đã lọc", log.as_str()),
                    ("Bước gợi ý", next),
                ] {
                    ui.row().w_fill().gap(GAP).children(|ui| {
                        ui.text(label).w(PROJECT_WIDTH).muted();
                        ui.text(value).w_fill().selectable();
                    });
                }
            });
    }
}

#[derive(Default)]
pub struct TaskView {
    mode: Mode,
    preferences: Option<(PathBuf, PathBuf)>,
    pr: Option<String>,
    history_task: Option<String>,
    refresh: bool,
    dates: [Option<Date>; DATE_BOUNDS],
    offset: usize,
    query: String,
    machine: String,
    project: String,
    state: String,
    open: Option<(String, String)>,
}

fn options<'a>(
    label: &'a str,
    items: impl Iterator<Item = &'a str>,
    selected: &str,
) -> Vec<(String, String)> {
    let mut names: Vec<_> = items.map(str::to_owned).collect();
    names.sort_unstable();
    names.dedup();
    if !names.iter().any(|item| item == selected) && !selected.is_empty() {
        names.push(selected.to_owned());
    }
    let mut options = vec![(String::new(), label.to_owned())];
    options.extend(names.into_iter().map(|name| (name.clone(), name)));
    options
}

impl TaskView {
    #[cfg(test)]
    pub fn fixture() -> Self {
        Self {
            open: Some(("main".into(), "docs-preview".into())),
            ..Self::default()
        }
    }

    fn matches(&self, task: &Task, query: &str) -> bool {
        self.includes(task)
            && (self.machine.is_empty() || self.machine == task.machine)
            && (self.state.is_empty() || self.state == task.status())
            && (query.is_empty()
                || [
                    &task.id,
                    &task.title,
                    &task.project,
                    &task.branch,
                    &task.machine,
                    &task.pr,
                ]
                .iter()
                .any(|v| v.to_lowercase().contains(query)))
    }

    fn list(&mut self, ui: &mut Ui<'_>, rows: Vec<&Task>) {
        for t in rows {
            ui.separator();
            let key = (&t.machine, &t.id);
            let expanded = self
                .open
                .as_ref()
                .is_some_and(|(machine, id)| (machine, id) == key);
            ui.row().w_fill().gap(GAP).items_center().children(|ui| {
                ui.column().w(TASK_WIDTH).children(|ui| {
                    ui.text(&t.id).w(TASK_WIDTH).font_medium().truncate();
                    if !t.alert.is_empty() {
                        ui.text(&t.alert).w(TASK_WIDTH).text_sm().muted().truncate();
                    } else if state_label(&t.state) == UNKNOWN && !t.event.is_empty() {
                        ui.text(format!("Nhật ký cuối · {}", state_label(&t.event)))
                            .w(TASK_WIDTH)
                            .text_sm()
                            .muted()
                            .truncate();
                    }
                });
                ui.text(display(&t.project))
                    .w(PROJECT_WIDTH)
                    .text_sm()
                    .muted()
                    .truncate();
                ui.text(t.machine()).w(MACHINE_WIDTH).text_sm().truncate();
                {
                    let badge = ui.badge(t.status());
                    match t.state.as_str() {
                        DECISION | BLOCKED => {
                            badge.warning();
                        }
                        FAILED => {
                            badge.danger();
                        }
                        WORKING => {
                            badge.primary();
                        }
                        DONE => {
                            badge.success();
                        }
                        _ => {}
                    }
                }
                ui.spacer();
                if ui
                    .button(if expanded { "Thu gọn" } else { "Chi tiết" })
                    .outline()
                    .small()
                    .clicked()
                {
                    self.open = (!expanded).then(|| (t.machine.clone(), t.id.clone()));
                }
            });
            if expanded {
                self.details(ui, t);
            }
        }
    }
}

#[cfg(test)]
pub fn fixture() -> Vec<Task> {
    [
        ("catalog-search", "catalog", "vm-mini", WORKING),
        ("docs-preview", "docs", "main", DECISION),
        ("catalog-import", "catalog", "vm-techcoop", BLOCKED),
        ("release-notes", "catalog", "vm-techcoop", DONE),
    ]
    .into_iter()
    .map(|(id, project, machine, state)| Task {
        worker: id.into(),
        contact: "2026-12-16 09:01 UTC".into(),
        progress: "2026-12-16 09:00 UTC".into(),
        epoch: 0,
        alert: String::new(),
        id: id.into(),
        project: project.into(),
        machine: machine.into(),
        state: state.into(),
        title: "Kiểm tra bản xem trước".into(),
        branch: format!("feat/{id}"),
        pr: format!("https://github.com/example/{project}/pull/12"),
        updated: "2026-12-16 09:00 UTC".into(),
        observed: "2026-12-16 09:01 UTC".into(),
        event: state.into(),
        stale: false,
        unverified: false,
    })
    .collect()
}

#[test]
fn filters_and_running_count() {
    let rows = fixture();
    let mut view = TaskView {
        machine: "vm-mini".into(),
        project: "catalog".into(),
        state: state_label(WORKING).into(),
        ..TaskView::default()
    };
    let filtered: Vec<_> = rows
        .iter()
        .filter(|task| view.matches(task, "search"))
        .collect();
    assert_eq!(filtered.len(), 1);
    assert!(filtered[0].working());
    assert_eq!(filtered[0].machine(), "vm-mini");
    view.state = state_label(DECISION).into();
    assert!(!rows.iter().any(|task| view.matches(task, "")));
    assert!(
        rows.iter()
            .filter(|task| task.state == DECISION)
            .all(|task| !task.working())
    );
}

#[derive(Clone, Copy, Default, Serialize, Deserialize, PartialEq)]
enum Mode {
    #[default]
    List,
    Board,
    History,
}

#[derive(Deserialize)]
pub struct TaskJournal {
    pub cards: Vec<Task>,
    events: Vec<Milestone>,
    threshold: u64,
}

#[derive(Deserialize)]
struct Milestone {
    id: String,
    machine: String,
    worker: String,
    project: String,
    pr: String,
    state: String,
    at: String,
    attempt: usize,
    measured: bool,
    waiting: bool,
    duration: Option<u64>,
}

#[derive(Clone, Copy, PartialEq)]
enum Lane {
    Queue,
    Work,
    Approval,
    Hold,
    Done,
    Unknown,
}

const COLUMNS: [(Lane, &str); 5] = [
    (Lane::Queue, "Chờ giao"),
    (Lane::Work, "Đang chạy"),
    (Lane::Approval, "Chờ quyết định"),
    (Lane::Hold, "Bị chặn"),
    (Lane::Done, "Đã xong"),
];

impl Task {
    fn lane(&self) -> Lane {
        if !self.confirmed() {
            return Lane::Unknown;
        }
        match self.state.as_str() {
            QUEUED => Lane::Queue,
            WORKING => Lane::Work,
            DECISION => Lane::Approval,
            BLOCKED | FAILED | PAUSED | PARKED => Lane::Hold,
            DONE => Lane::Done,
            _ => Lane::Unknown,
        }
    }
}

impl TaskJournal {
    #[cfg(test)]
    pub fn fixture() -> Self {
        let mut cards = fixture();
        for task in &mut cards {
            if matches!(task.state.as_str(), DECISION | BLOCKED) {
                task.alert = state_label(&task.state).into();
            }
            if task.state == BLOCKED {
                task.machine = "main".into();
            }
        }
        let mut queued = fixture().remove(0);
        queued.id = "price-check".into();
        queued.worker = "Chưa giao".into();
        queued.state = QUEUED.into();
        cards.push(queued);
        let mut offline = fixture().remove(0);
        offline.id = "index-docs".into();
        offline.machine = "vm-techcoop".into();
        offline.worker = "index-docs".into();
        offline.alert = "VM mất kết nối".into();
        offline.unverified = true;
        cards.push(offline);
        let events = [
            (DONE, "10:15", None),
            (WORKING, "10:00", Some(900)),
            (BLOCKED, "09:30", Some(1800)),
            (WORKING, "09:15", Some(900)),
            (ASSIGNED, "09:00", Some(900)),
        ]
        .into_iter()
        .map(|(state, time, duration)| Milestone {
            id: "release-notes".into(),
            machine: "vm-techcoop".into(),
            worker: "release-notes".into(),
            project: "catalog".into(),
            pr: "https://github.com/example/catalog/pull/12".into(),
            state: state.into(),
            at: format!("2026-12-16 {time} UTC"),
            attempt: 1,
            measured: true,
            waiting: state != WORKING,
            duration,
        })
        .collect();
        Self {
            cards,
            events,
            threshold: 900,
        }
    }
}

fn duration(seconds: u64) -> String {
    let minutes = seconds / SECONDS_PER_MINUTE;
    let rest = seconds % SECONDS_PER_MINUTE;
    if minutes == 0 {
        format!("{rest} giây")
    } else if rest == 0 {
        format!("{minutes} phút")
    } else {
        format!("{minutes} phút {rest} giây")
    }
}

type Filters = (Mode, String, String, String);

impl TaskView {
    #[cfg(test)]
    pub fn board_fixture(history: bool) -> Self {
        Self {
            mode: if history { Mode::History } else { Mode::Board },
            ..Self::default()
        }
    }

    #[cfg(test)]
    pub fn scoped_fixture() -> Self {
        Self {
            project: "catalog".into(),
            ..Self::board_fixture(false)
        }
    }

    pub fn inspecting_history(&self) -> bool {
        self.history_task.is_some()
    }

    fn filters(&self) -> Filters {
        (
            self.mode,
            self.machine.clone(),
            self.project.clone(),
            self.state.clone(),
        )
    }

    fn saved(file: &Path) -> std::io::Result<BTreeMap<PathBuf, Filters>> {
        if file.is_symlink() {
            return Err(std::io::ErrorKind::InvalidInput.into());
        }
        if !file.try_exists()? {
            return Ok(BTreeMap::new());
        }
        Ok(serde_json::from_slice(&fs::read(file)?)?)
    }

    pub fn bind(&mut self, home: &Path, storage: &Path) {
        let key = (home.to_owned(), storage.join(FILTERS));
        if self.preferences.as_ref() == Some(&key) {
            return;
        }
        if self.preferences.is_some() {
            *self = Self::default();
        }
        if let Ok(mut saved) = Self::saved(&key.1)
            && let Some((mode, machine, project, state)) = saved.remove(home)
        {
            self.mode = mode;
            self.machine = machine;
            self.project = project;
            self.state = state;
        }
        self.preferences = Some(key);
    }

    fn save(&self) -> std::io::Result<()> {
        if let Some((home, file)) = &self.preferences {
            let mut saved = Self::saved(file)?;
            saved.insert(home.clone(), self.filters());
            crate::settings::save_private(file, &serde_json::to_vec(&saved)?)?;
        }
        Ok(())
    }

    pub fn project(&self) -> &str {
        &self.project
    }

    pub fn includes(&self, task: &Task) -> bool {
        self.project.is_empty() || self.project.eq_ignore_ascii_case(display(&task.project))
    }

    pub fn project_filter<'a>(
        &mut self,
        ui: &mut Ui<'_>,
        data: &'a crate::Snapshot,
        reviews: impl Iterator<Item = &'a str>,
    ) {
        let projects = options(
            "Tất cả dự án",
            data.cards()
                .iter()
                .map(|task| display(&task.project))
                .chain(
                    data.journal
                        .iter()
                        .flat_map(|j| &j.events)
                        .map(|e| display(&e.project)),
                )
                .chain(reviews),
            &self.project,
        );
        let previous = self.project.clone();
        ui.row().items_center().gap(GAP).children(|ui| {
            ui.text("Dự án").muted();
            ui.select(&mut self.project, &projects).w(TASK_WIDTH);
            if !self.project.is_empty() && ui.button("Bỏ lọc dự án").ghost().small().clicked()
            {
                self.project.clear();
            }
        });
        if previous != self.project {
            self.open = None;
            self.history_task = None;
            self.offset = 0;
            if self.save().is_err() {
                ui.text("Không lưu được bộ lọc.").muted();
            }
        }
    }

    pub fn selected(&self) -> Option<(&str, &str)> {
        self.open
            .as_ref()
            .map(|(machine, id)| (machine.as_str(), id.as_str()))
    }

    pub fn select(&mut self, machine: &str, id: &str) {
        self.open = Some((machine.to_owned(), id.to_owned()));
    }

    pub fn take_pr(&mut self) -> Option<String> {
        self.pr.take()
    }

    pub fn take_refresh(&mut self) -> bool {
        std::mem::take(&mut self.refresh)
    }

    fn clear(&mut self) {
        self.query.clear();
        self.history_task = None;
        self.machine.clear();
        self.state.clear();
        self.dates = Default::default();
        self.offset = 0;
    }

    fn details(&mut self, ui: &mut Ui<'_>, task: &Task) {
        ui.row().w_fill().gap(GAP).items_center().children(|ui| {
            if !task.alert.is_empty() {
                ui.badge(&task.alert).warning();
            }
            if !task.pr.is_empty() && ui.button("Đọc PR").small().primary().clicked() {
                self.pr = Some(task.pr.clone());
            }
            if ui.button("Kiểm tra lại").small().outline().clicked() {
                self.refresh = true;
            }
            if ui.button("Lịch sử").small().ghost().clicked() {
                self.history_task = Some(task.id.clone());
                self.offset = 0;
            }
            ui.spacer();
            if ui.button("Đóng").small().ghost().clicked() {
                self.open = None;
            }
        });
        task.details(ui);
    }

    fn card(&mut self, ui: &mut Ui<'_>, task: &Task) {
        ui.column()
            .w_fill()
            .gap(LANE_PADDING)
            .p(LANE_PADDING)
            .bg_muted()
            .rounded_md()
            .children(|ui| {
                ui.text(&task.id).w_fill().font_semibold().truncate();
                ui.text(display(&task.project))
                    .text_sm()
                    .w_fill()
                    .muted()
                    .truncate();
                ui.text(format!("{}{SEP}{}", task.machine, display(&task.worker)))
                    .text_sm()
                    .w_fill()
                    .truncate();
                if !task.alert.is_empty() {
                    ui.badge(&task.alert).warning();
                } else if task.working() {
                    ui.badge(task.status()).primary();
                } else if task.state == DONE {
                    ui.badge(task.status()).success();
                } else {
                    ui.badge(task.status());
                }

                ui.row().gap(LANE_PADDING).children(|ui| {
                    if ui.button("Chi tiết").small().ghost().clicked() {
                        self.select(task.machine(), task.id());
                    }
                });
            });
    }

    fn board(&mut self, ui: &mut Ui<'_>, rows: &[&Task]) {
        if let Some(task) = rows
            .iter()
            .find(|t| self.selected() == Some((t.machine(), t.id())))
        {
            self.details(ui, task);
        }
        ui.row().w_fill().items_start().gap(GAP).children(|ui| {
            for (lane, label) in COLUMNS {
                let cards = rows.iter().filter(|task| task.lane() == lane);
                ui.column().w_fill().gap(GAP).children(|ui| {
                    ui.text(format!("{label}  {}", cards.clone().count()))
                        .text_sm()
                        .font_semibold();
                    for task in cards {
                        self.card(ui, task);
                    }
                });
            }
        });
        let unresolved = rows.iter().filter(|task| task.lane() == Lane::Unknown);
        let count = unresolved.clone().count();
        if count > 0 {
            ui.separator();
            ui.text(format!("Chưa xác minh  {count} · Lần đọc cuối (UTC)"))
                .font_semibold();
            for task in unresolved {
                ui.row().w_fill().gap(GAP).items_center().children(|ui| {
                    ui.text(task.id()).w(PROJECT_WIDTH).truncate();
                    ui.text(display(&task.project)).w(MACHINE_WIDTH).truncate();
                    ui.text(format!("{}{SEP}{}", task.machine, display(&task.worker)))
                        .text_sm()
                        .w(EVENT_WIDTH)
                        .truncate();
                    ui.text(display(&task.observed)).text_sm().muted();
                    if !task.alert.is_empty() {
                        ui.badge(&task.alert).warning();
                    }
                    ui.spacer();
                    if ui.button("Chi tiết").small().ghost().clicked() {
                        self.select(task.machine(), task.id());
                    }
                });
            }
        }
    }

    fn history(&mut self, ui: &mut Ui<'_>, events: &[Milestone], query: &str) {
        ui.row().items_center().gap(GAP).children(|ui| {
            ui.text("Từ").text_sm();
            ui.date_picker(&mut self.dates[0])
                .placeholder("Ngày bắt đầu");
            ui.text("đến").text_sm();
            ui.date_picker(&mut self.dates[1])
                .placeholder("Ngày kết thúc");
            ui.text("UTC").text_sm().muted();
        });
        let [start, end] = self.dates.map(|d| d.map(|date| date.to_string()));
        let rows: Vec<_> = events
            .iter()
            .filter(|e| {
                let day = e.at.split_whitespace().next().unwrap_or_default();
                if let Some(id) = &self.history_task {
                    return &e.id == id
                        && (self.project.is_empty()
                            || self.project.eq_ignore_ascii_case(display(&e.project)))
                        && start.as_deref().is_none_or(|date| day >= date)
                        && end.as_deref().is_none_or(|date| day <= date);
                }
                (self.machine.is_empty() || self.machine == e.machine)
                    && (self.project.is_empty()
                        || self.project.eq_ignore_ascii_case(display(&e.project)))
                    && (self.state.is_empty() || self.state == state_label(&e.state))
                    && start.as_deref().is_none_or(|date| day >= date)
                    && end.as_deref().is_none_or(|date| day <= date)
                    && [&e.id, &e.machine, &e.worker, &e.pr, &e.project]
                        .iter()
                        .any(|v| v.to_lowercase().contains(query))
            })
            .collect();
        if self.offset >= rows.len() {
            self.offset = 0;
        }
        let total = |waiting: bool| {
            let mut values = rows
                .iter()
                .filter(|e| e.waiting == waiting)
                .filter_map(|e| e.duration)
                .peekable();
            if values.peek().is_some() {
                duration(values.sum())
            } else {
                UNKNOWN.to_owned()
            }
        };
        ui.row().w_fill().gap(GAP).items_center().children(|ui| {
            ui.text(format!(
                "{} mốc{SEP}Chạy {}{SEP}Chờ {}",
                rows.len(),
                total(false),
                total(true)
            ))
            .font_medium();
            ui.spacer();
            if ui
                .button("Trước")
                .small()
                .disabled(self.offset == 0)
                .clicked()
            {
                self.offset = self.offset.saturating_sub(HISTORY_PAGE);
            }
            if ui
                .button("Sau")
                .small()
                .disabled(self.offset + HISTORY_PAGE >= rows.len())
                .clicked()
            {
                self.offset += HISTORY_PAGE;
            }
        });
        ui.text("Chỉ cộng các khoảng có đủ hai mốc. Giờ quan sát có thể khác giờ sự kiện.")
            .text_sm()
            .muted();
        for event in rows.into_iter().skip(self.offset).take(HISTORY_PAGE) {
            ui.separator();
            ui.row().gap(GAP).w_fill().items_center().children(|ui| {
                ui.column().w(EVENT_WIDTH).gap(LANE_PADDING).children(|ui| {
                    ui.text(display(&event.at)).text_sm();
                    ui.text(if event.measured {
                        "Nhật ký"
                    } else {
                        "Quan sát"
                    })
                    .text_sm()
                    .muted();
                });
                ui.column().w(EVENT_WIDTH).gap(LANE_PADDING).children(|ui| {
                    ui.text(&event.id).w_fill().truncate().font_medium();
                    ui.text(display(&event.project)).muted().text_sm();
                });
                ui.column().w(EVENT_WIDTH).gap(LANE_PADDING).children(|ui| {
                    ui.text(format!("Lượt {}{SEP}{}", event.attempt, event.machine))
                        .text_sm();
                    ui.text(&event.worker).w_fill().text_sm().muted().truncate();
                });
                ui.badge(state_label(&event.state));
                ui.spacer();
                ui.text(
                    event
                        .duration
                        .map(duration)
                        .unwrap_or_else(|| UNKNOWN.into()),
                )
                .text_sm()
                .muted();
                if !event.pr.is_empty() && ui.button("Đọc PR").small().outline().clicked() {
                    self.pr = Some(event.pr.clone());
                }
            });
            if !event.pr.is_empty() {
                ui.text(&event.pr).selectable().text_sm().muted();
            }
        }
    }

    pub fn scoped<'a>(&self, data: &'a crate::Snapshot) -> Vec<&'a Task> {
        let mut tasks: Vec<_> = data.cards().iter().collect();
        if data.journal.is_none() {
            tasks.sort_by_key(|t| (&t.id, std::cmp::Reverse(t.epoch), t.state != DONE));
            tasks.dedup_by(|a, b| a.id == b.id);
        }
        tasks.retain(|task| self.includes(task));
        tasks
    }

    pub fn show(&mut self, ui: &mut Ui<'_>, tasks: Vec<&Task>, journal: Option<&TaskJournal>) {
        let events = journal.map_or(&[][..], |data| data.events.as_slice());
        if back(ui) {
            if self.history_task.take().is_none() {
                self.open = None;
            }
            ui.clear_focus();
        }
        if let Some(id) = self.history_task.clone() {
            ui.card().w_fill().gap(GAP).children(|ui| {
                if ui.button(format!("Quay lại · {id}")).outline().clicked() {
                    self.history_task = None;
                } else {
                    self.history(ui, events, "");
                }
            });
            return;
        }
        let before = self.filters();
        let alerts = tasks.iter().filter(|t| !t.alert.is_empty()).count();
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().gap(GAP).items_center().children(|ui| {
                ui.icon(IconName::Layers).size(ICON);
                ui.text("Công việc").font_semibold().text_size(HEADING);
                ui.badge(tasks.len());
                if alerts > 0 {
                    ui.badge(format!("{alerts} cần xem")).warning();
                }
                ui.tabs(
                    &mut self.mode,
                    &[
                        (Mode::List, "Danh sách"),
                        (Mode::Board, "Kanban"),
                        (Mode::History, "Lịch sử"),
                    ],
                );
                ui.spacer();
                let input = ui
                    .text_input(&mut self.query)
                    .w(TASK_WIDTH)
                    .placeholder("Tìm tác vụ, nhánh hoặc PR")
                    .response();
                if ui.shortcut_pressed(Shortcut::command(SEARCH)) {
                    ui.focus(&input);
                    ui.scroll_into_view(&input);
                }
            });
            ui.row().w_fill().gap(GAP).items_center().children(|ui| {
                let machines = options(
                    "Tất cả máy",
                    tasks
                        .iter()
                        .map(|t| t.machine())
                        .chain(events.iter().map(|e| e.machine.as_str())),
                    &self.machine,
                );
                let states = options(
                    "Mọi trạng thái",
                    tasks
                        .iter()
                        .map(|t| t.status())
                        .chain(events.iter().map(|e| state_label(&e.state))),
                    &self.state,
                );
                ui.select(&mut self.machine, &machines).w(FILTER_WIDTH);
                ui.select(&mut self.state, &states).w(FILTER_WIDTH);
                if ui.button("Xóa lọc").ghost().clicked() {
                    self.clear();
                }
                ui.spacer();
                if let Some(report) = journal {
                    ui.text(format!("Ngưỡng im lặng{SEP}{}", duration(report.threshold)))
                        .muted()
                        .text_sm();
                }
            });
            let query = self.query.trim().to_lowercase();
            if self.mode == Mode::History {
                if journal.is_none() {
                    ui.text("Chưa đọc được lịch sử.").muted();
                } else {
                    self.history(ui, events, &query);
                }
                return;
            }
            let mut rows: Vec<_> = tasks
                .into_iter()
                .filter(|t| self.matches(t, &query))
                .collect();
            rows.sort_by_key(|t| {
                (
                    t.alert.is_empty(),
                    t.state != DECISION,
                    !matches!(t.state.as_str(), BLOCKED | FAILED),
                    t.state == DONE,
                )
            });
            if rows.is_empty() {
                ui.text("Không có công việc khớp bộ lọc.").muted();
            } else if self.mode == Mode::Board {
                self.board(ui, &rows);
            } else {
                self.list(ui, rows);
            }
        });
        if before != self.filters() && self.save().is_err() {
            ui.text("Không lưu được bộ lọc.").muted();
        }
    }
}

#[test]
fn every_card_has_one_lane_and_routes_to_the_exact_machine() {
    let journal = TaskJournal::fixture();
    let total = COLUMNS
        .iter()
        .map(|(lane, _)| journal.cards.iter().filter(|t| t.lane() == *lane).count())
        .sum::<usize>()
        + journal
            .cards
            .iter()
            .filter(|t| t.lane() == Lane::Unknown)
            .count();
    assert_eq!(total, journal.cards.len());
    let mut view = TaskView::default();
    for task in &journal.cards {
        view.select(task.machine(), task.id());
        assert_eq!(view.selected(), Some((task.machine(), task.id())));
    }
}

#[test]
fn filters_survive_restart_without_persisting_search() {
    let home = std::env::temp_dir().join(format!("fm37-{}", std::process::id()));
    let storage = home.join("private");
    let file = storage.join(FILTERS);
    let mut view = TaskView::default();
    view.bind(&home, &storage);
    view.mode = Mode::Board;
    view.query = "private".into();
    view.machine = "vm-mini".into();
    view.project = "catalog".into();
    view.state = state_label(WORKING).into();
    view.save().unwrap();
    let mut next = TaskView::default();
    next.bind(&home, &storage);
    assert!(next.filters() == view.filters());
    assert!(next.query.is_empty());
    assert!(!fs::read_to_string(&file).unwrap().contains("private"));
    next.bind(&home.join("second"), &storage);
    assert!(next.project().is_empty());
    next.bind(&home, &storage);
    assert_eq!(next.project(), "catalog");
    fs::remove_file(&file).unwrap();
    fs::remove_dir(file.parent().unwrap()).unwrap();
    fs::remove_dir(home).unwrap();
}

#[test]
fn keyboard_search_and_back_keep_the_selected_project() {
    let mut app = crate::Dashboard {
        settings: crate::settings::fixture(),
        updated: Some(std::time::Instant::now()),
        tasks: TaskView::scoped_fixture(),
        ..Default::default()
    };
    app.data.machines.push(crate::Machine::default());
    app.data.journal = Some(TaskJournal::fixture());
    app.tasks.select("vm-mini", "catalog-search");
    let mut frame = cpui::Offscreen::new(990., 580., 1.).unwrap();
    let mut context = cpui::Context::new(cpui::Theme::dark());
    context.frame(&mut frame, &mut app);
    context.input.push_shortcut(Shortcut::command(SEARCH));
    context.frame(&mut frame, &mut app);
    context.input.text.push_str("catalog");
    context.frame(&mut frame, &mut app);
    assert_eq!(app.tasks.query, "catalog");
    app.page = crate::Page::Health;
    app.return_to_tasks = true;
    app.badges = crate::pr_badges::fixture();
    app.health.reader = crate::pr_reader::fixture(false, false);
    context.input.push_shortcut(Shortcut::command(BACK));
    context.frame(&mut frame, &mut app);
    assert!(app.page == crate::Page::Fleet);
    assert_eq!(app.tasks.selected(), Some(("vm-mini", "catalog-search")));
    app.tasks.history_task = Some("catalog-search".into());
    context.input.push_shortcut(Shortcut::command(BACK));
    context.frame(&mut frame, &mut app);
    assert!(!app.tasks.inspecting_history());
    assert!(app.tasks.selected().is_some());
    context.input.push_key(Key::Escape);
    context.frame(&mut frame, &mut app);
    assert!(app.tasks.selected().is_none());
    assert_eq!(app.tasks.project(), "catalog");
    assert_eq!(app.tasks.query, "catalog");
}
