use crate::{CARD_SIZE, GAP, SHORT_SHA, SMALL, fleet, pr_badges::Cache, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    path::Path,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const SCRIPT: &str = "pr_reader.py";
const HOME: &str = "FM_HOME";
const REFRESH: &str = "refresh";
const READ: &str = "read";
const FAILED: &str = "Không đọc được PR. Kiểm tra gh và thử lại.";
const MINUTE: u64 = 60;
const HOUR: u64 = MINUTE * 60;
const FILE_WIDTH: i32 = 440;
const PAGE_LINES: usize = 80;
const ADD: char = '+';
const DELETE: char = '-';
const HUNK: &str = "@@";
const GITHUB: &str = "https://github.com/";
const PULL: &str = "/pull/";
const URL_SUFFIX: [char; 2] = ['?', '#'];
const PATH_SEPARATOR: char = '/';
const FILES_SUFFIX: &str = "/files";
const ISSUE: &str = " #";

#[derive(Deserialize)]
struct Change {
    filename: String,
    additions: usize,
    deletions: usize,
    patch: String,
    clipped: bool,
}

#[derive(Deserialize)]
struct Pull {
    title: String,
    body: String,
    head: String,
    fetched: u64,
    changed_files: usize,
    additions: usize,
    deletions: usize,
    changes: Vec<Change>,
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct Response {
    data: Option<Pull>,
    cached: bool,
    warning: String,
    error: String,
}

#[derive(Clone, Copy, Default, PartialEq)]
enum Section {
    #[default]
    Description,
    Diff,
}

const SECTIONS: [(Section, &str); 2] = [(Section::Description, "Mô tả"), (Section::Diff, "Diff")];

#[derive(Default)]
pub struct Reader {
    url: String,
    pending: Option<Receiver<Option<Response>>>,
    response: Response,
    section: Section,
    selected: usize,
    page: usize,
}

fn age(seconds: u64) -> String {
    match seconds {
        n if n < MINUTE => "vừa xong".into(),
        n if n < HOUR => format!("{} phút trước", n / MINUTE),
        n => format!("{} giờ trước", n / HOUR),
    }
}

fn summary(ui: &mut Ui<'_>, additions: usize, deletions: usize) {
    ui.badge(format!("+{additions}")).success();
    ui.badge(format!("−{deletions}")).danger();
}

fn diff(ui: &mut Ui<'_>, pull: &Pull, selected: &mut usize, page: &mut usize) {
    if pull.changes.len() < pull.changed_files {
        ui.alert(format!(
            "Đã tải {} / {} tệp. PR vượt giới hạn xem trước hoặc GitHub trả về thiếu dữ liệu.",
            pull.changes.len(),
            pull.changed_files
        ))
        .warning();
    }
    if pull.changes.is_empty() {
        if pull.changed_files == 0 {
            ui.text("PR chưa có thay đổi.").muted();
        }
        return;
    }
    let before = *selected;
    let choices = pull
        .changes
        .iter()
        .enumerate()
        .map(|(index, file)| (index, file.filename.as_str()))
        .collect::<Vec<_>>();
    ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
        ui.select(selected, &choices).w(FILE_WIDTH);
        ui.text(format!("{} / {}", *selected + 1, choices.len()))
            .muted()
            .text_sm();
        if ui
            .button("Tệp trước")
            .small()
            .outline()
            .disabled(*selected == 0)
            .clicked()
        {
            *selected -= 1;
        }
        if ui
            .button("Tệp sau")
            .small()
            .outline()
            .disabled(*selected + 1 >= choices.len())
            .clicked()
        {
            *selected += 1;
        }
        ui.spacer();
        let file = &pull.changes[*selected];
        summary(ui, file.additions, file.deletions);
    });
    if before != *selected {
        *page = 0;
    }
    let file = &pull.changes[*selected];
    ui.text(&file.filename)
        .mono()
        .selectable()
        .text_sm()
        .w_fill();
    if file.patch.is_empty() {
        ui.text("GitHub không trả về diff cho tệp này. Có thể là tệp nhị phân, tệp đổi tên hoặc quá lớn.").muted().w_fill();
        return;
    }
    if file.clipped {
        ui.alert("Diff dài đã được cắt bớt trong bản xem trước.")
            .warning();
    }
    let pages = file.patch.lines().count().div_ceil(PAGE_LINES);
    if pages > 1 {
        ui.row().w_fill().gap(SMALL).items_center().children(|ui| {
            ui.text(format!("Trang {} / {pages}", *page + 1)).muted();
            if ui
                .button("Trang trước")
                .small()
                .outline()
                .disabled(*page == 0)
                .clicked()
            {
                *page -= 1;
            }
            if ui
                .button("Trang sau")
                .small()
                .outline()
                .disabled(*page + 1 >= pages)
                .clicked()
            {
                *page += 1;
            }
        });
    }
    ui.separator();
    ui.column().w_fill().gap(1).children(|ui| {
        for line in file.patch.lines().skip(*page * PAGE_LINES).take(PAGE_LINES) {
            let color = if line.starts_with(ADD) {
                ui.theme().success
            } else if line.starts_with(DELETE) {
                ui.theme().danger
            } else if line.starts_with(HUNK) {
                ui.theme().accent
            } else {
                ui.theme().foreground
            };
            ui.text(line)
                .text_sm()
                .mono()
                .text_color(color)
                .selectable()
                .w_fill();
        }
    });
}

impl Reader {
    pub fn open(&mut self, url: &str) {
        *self = Self {
            url: url
                .trim()
                .split(URL_SUFFIX)
                .next()
                .unwrap_or_default()
                .trim_end_matches(PATH_SEPARATOR)
                .trim_end_matches(FILES_SUFFIX)
                .to_owned(),
            ..Default::default()
        };
    }

    fn start(&mut self, ui: &Ui<'_>, home: &Path, expected: &str, action: &'static str) {
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        let mut command = python(SCRIPT);
        command
            .env(HOME, home)
            .args([self.url.as_str(), action, expected]);
        let waker = ui.waker();
        thread::spawn(move || {
            let response = command
                .output()
                .ok()
                .filter(|out| out.status.success())
                .and_then(|out| serde_json::from_slice(&out.stdout).ok());
            let _ = tx.send(response);
            waker.wake();
        });
    }

    fn poll(&mut self) {
        let Some(rx) = &self.pending else { return };
        let response = match rx.try_recv() {
            Ok(value) => value,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => None,
        };
        self.pending = None;
        self.response = response.unwrap_or_default();
        if self.response.data.is_none() && self.response.error.is_empty() {
            self.response.error = FAILED.into();
        }
        self.selected = 0;
        self.page = 0;
    }

    pub fn show(&mut self, ui: &mut Ui<'_>, home: &Path, badges: &mut Cache) -> bool {
        if self.url.is_empty() {
            return false;
        }
        self.poll();
        badges.update(ui, std::iter::once(self.url.as_str()));
        let head = badges.head(&self.url);
        if self.pending.is_none() && self.response.data.is_none() && self.response.error.is_empty()
        {
            self.start(ui, home, head, READ);
        }
        let mut back = false;
        let mut refresh = false;
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().items_center().gap(SMALL).w_fill().children(|ui| {
                back = ui.button("Quay lại").small().outline().clicked();
                ui.text(self.url.trim_start_matches(GITHUB).replace(PULL, ISSUE))
                    .font_semibold()
                    .truncate();
                ui.spacer();
                if self.pending.is_some() {
                    ui.text("Đang tải PR…").muted().text_sm();
                } else if let Some(data) = &self.response.data {
                    let source = if self.response.cached {
                        "Cache"
                    } else {
                        "GitHub"
                    };
                    ui.text(format!(
                        "{source} · {}",
                        age(fleet::now().saturating_sub(data.fetched))
                    ))
                    .muted()
                    .text_sm();
                }
                refresh = ui
                    .button("Đọc lại")
                    .outline()
                    .small()
                    .disabled(self.pending.is_some())
                    .clicked();
            });
            if !self.response.error.is_empty() {
                ui.alert(&self.response.error).warning();
            }
            if !self.response.warning.is_empty() {
                ui.alert(&self.response.warning).warning();
            }
            let Some(pull) = &self.response.data else {
                return;
            };
            if !head.is_empty() && !pull.head.starts_with(head) {
                ui.alert(
                    "Commit của bản đang xem khác với trạng thái PR. Bấm Đọc lại để cập nhật.",
                )
                .warning();
            }
            ui.text(&pull.title)
                .font_semibold()
                .text_size(CARD_SIZE)
                .w_fill()
                .selectable();
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.tabs(&mut self.section, &SECTIONS).line();
                ui.spacer();
                ui.text(pull.head.get(..SHORT_SHA).unwrap_or(&pull.head))
                    .text_sm()
                    .mono()
                    .muted();
                ui.text(format!("{} tệp", pull.changed_files)).text_sm();
                summary(ui, pull.additions, pull.deletions);
            });
            match self.section {
                Section::Description if pull.body.trim().is_empty() => {
                    ui.text("PR chưa có mô tả.").muted();
                }
                Section::Description => {
                    ui.text(&pull.body).selectable().w_fill();
                }
                Section::Diff => diff(ui, pull, &mut self.selected, &mut self.page),
            }
        });
        if back {
            *self = Self::default();
        } else if refresh {
            self.start(ui, home, head, REFRESH);
            badges.invalidate();
        }
        true
    }
}

#[cfg(test)]
pub fn fixture(show_diff: bool) -> Reader {
    let data=serde_json::from_value(serde_json::json!({
        "title":"Giữ bộ lọc khi chuyển trang danh mục",
        "body":"Khi quay lại từ trang chi tiết, danh mục giữ nguyên bộ lọc và vị trí đang xem.\n\nĐã kiểm tra\n• Lọc theo nhóm sản phẩm rồi chuyển trang.\n• Xóa bộ lọc và tải lại danh mục.\n• Quay lại từ một sản phẩm đã ngừng bán.",
        "head":"bc13aa83c9", "fetched":fleet::now()-120, "changed_files":2, "additions":5,"deletions":1,
        "changes":[{"filename":"src/catalog/filters.ts","patch":"@@ -21,5 +21,7 @@ export function filters() {\n   const route = useRoute()\n-  const category = ref('')\n+  const category = ref(route.query.category ?? '')\n+  const page = ref(Number(route.query.page ?? 1))\n+  watch(category, () => page.value = 1)\n   return { category, page }\n }","additions":3,"deletions":1,"clipped":false},
        {"filename":"tests/catalog.spec.ts","patch":"@@ -1 +1,3 @@\n+assert.equal(category, 'tea')\n+assert.equal(page, 2)","additions":2,"deletions":0,"clipped":false}]
    })).unwrap();
    Reader {
        url: "https://github.com/example/catalog/pull/128".into(),
        response: Response {
            data: Some(data),
            cached: true,
            ..Default::default()
        },
        section: if show_diff {
            Section::Diff
        } else {
            Section::Description
        },
        ..Default::default()
    }
}

#[test]
fn switching_pull_discards_inflight_response() {
    let mut reader = fixture(true);
    let (sender, receiver) = mpsc::channel();
    reader.pending = Some(receiver);
    reader.open("https://github.com/example/catalog/pull/129");
    assert!(sender.send(None).is_err());
    assert!(reader.response.data.is_none());
    assert!(reader.section == Section::Description);
}

#[test]
fn accepts_github_files_link_without_query_or_anchor() {
    let mut reader = Reader::default();
    reader.open(" https://github.com/example/catalog/pull/129/files?foo=bar#diff-1 ");
    assert_eq!(reader.url, "https://github.com/example/catalog/pull/129");
}
