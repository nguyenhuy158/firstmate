use cpui::{IconName, Ui};
use serde::Deserialize;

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
const PARKED: &str = "parked";

#[derive(Deserialize)]
pub struct Task {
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
    query: String,
    machine: String,
    project: String,
    state: String,
    open: Option<(String, String)>,
}

fn options<'a>(
    label: &'a str,
    items: impl Iterator<Item = &'a str>,
    selected: &mut String,
) -> Vec<(String, &'a str)> {
    let mut names: Vec<_> = items.collect();
    names.sort_unstable();
    names.dedup();
    if !names.contains(&selected.as_str()) {
        selected.clear();
    }
    let mut options = vec![(String::new(), label)];
    options.extend(names.into_iter().map(|name| (name.to_owned(), name)));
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
        (self.project.is_empty() || self.project == display(&task.project))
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

    pub fn show(&mut self, ui: &mut Ui<'_>, tasks: &[Task]) {
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().gap(GAP).items_center().children(|ui| {
                ui.icon(IconName::Layers).size(ICON);
                ui.text("Công việc").font_semibold().text_size(HEADING);
                ui.badge(tasks.len());
                let decisions = tasks.iter().filter(|t| t.state == DECISION).count();
                if decisions > 0 {
                    ui.badge(format!("{decisions} chờ quyết định")).warning();
                }
                ui.spacer();
                ui.text_input(&mut self.query)
                    .w(TASK_WIDTH)
                    .placeholder("Tìm tác vụ, nhánh hoặc PR");
            });
            if tasks.is_empty() {
                ui.text("Chưa có công việc trong dữ liệu đã đọc.").muted();
                return;
            }
            ui.row().w_fill().gap(GAP).items_center().children(|ui| {
                let machines = options(
                    "Tất cả máy",
                    tasks.iter().map(Task::machine),
                    &mut self.machine,
                );
                let projects = options(
                    "Tất cả dự án",
                    tasks.iter().map(|t| display(&t.project)),
                    &mut self.project,
                );
                let states = options(
                    "Mọi trạng thái",
                    tasks.iter().map(Task::status),
                    &mut self.state,
                );
                ui.select(&mut self.machine, &machines).w(FILTER_WIDTH);
                ui.select(&mut self.project, &projects).w(FILTER_WIDTH);
                ui.select(&mut self.state, &states).w(FILTER_WIDTH);
                if ui.button("Xóa lọc").ghost().clicked() {
                    *self = Self::default();
                }
            });
            let query = self.query.trim().to_lowercase();
            let mut rows: Vec<_> = tasks.iter().filter(|t| self.matches(t, &query)).collect();
            rows.sort_by_key(|t| {
                (
                    t.state != DECISION,
                    !matches!(t.state.as_str(), BLOCKED | FAILED),
                    t.state == DONE,
                )
            });
            if rows.is_empty() {
                ui.text("Không có công việc khớp bộ lọc.").muted();
            }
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
                        if state_label(&t.state) == UNKNOWN && !t.event.is_empty() {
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
                    t.details(ui);
                }
            }
        });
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
        id: id.into(),
        project: project.into(),
        machine: machine.into(),
        state: state.into(),
        title: "Kiểm tra bản xem trước".into(),
        branch: format!("feat/{id}"),
        pr: "https://github.com/example/docs/pull/12".into(),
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
