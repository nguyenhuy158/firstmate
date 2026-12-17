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
    merge: crate::pr_merge::Merge,
    url: String,
    pending: Option<Receiver<Option<Response>>>,
    response: Response,
    section: Section,
    selected: usize,
    page: usize,
    layout: Layout,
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

const DIFF_COLUMNS: u32 = 2;
const ROW_GAP: i32 = 2;
const GUTTER: i32 = 50;
const LINE_MARK: char = '\\';
const RANGE_SEPARATOR: char = ',';

#[derive(Clone, Copy, Default, PartialEq)]
enum Layout {
    #[default]
    Stacked,
    Split,
}

const LAYOUTS: [(Layout, &str); 2] = [(Layout::Stacked, "Xếp chồng"), (Layout::Split, "Song song")];

#[derive(Clone, Copy, Debug, PartialEq)]
struct Line<'a> {
    number: Option<usize>,
    text: &'a str,
}

#[derive(Debug, PartialEq)]
enum Pair<'a> {
    Header(&'a str),
    Sides(Option<Line<'a>>, Option<Line<'a>>),
}

fn start_of_range(value: Option<&str>, sign: char) -> Option<usize> {
    value?
        .strip_prefix(sign)?
        .split(RANGE_SEPARATOR)
        .next()?
        .parse()
        .ok()
}

fn numbered<'a>(number: &mut Option<usize>, text: &'a str) -> Line<'a> {
    let line = Line {
        number: *number,
        text,
    };
    *number = number.and_then(|n| n.checked_add(1));
    line
}

fn align<'a>(output: &mut Vec<Pair<'a>>, old: &mut Vec<Line<'a>>, new: &mut Vec<Line<'a>>) {
    for index in 0..old.len().max(new.len()) {
        output.push(Pair::Sides(
            old.get(index).copied(),
            new.get(index).copied(),
        ));
    }
    old.clear();
    new.clear();
}

fn split_rows(patch: &str) -> Vec<Pair<'_>> {
    let (mut left, mut right) = (None, None);
    let (mut old, mut new, mut rows) = (Vec::new(), Vec::new(), Vec::new());
    for text in patch.lines() {
        if text.starts_with(DELETE) {
            if !new.is_empty() {
                align(&mut rows, &mut old, &mut new);
            }
            old.push(numbered(&mut left, text));
        } else if text.starts_with(ADD) {
            new.push(numbered(&mut right, text));
        } else if text.starts_with(LINE_MARK) {
            let note = Line { number: None, text };
            if !new.is_empty() {
                new.push(note);
            } else if !old.is_empty() {
                old.push(note);
            } else {
                rows.push(Pair::Sides(Some(note), Some(note)));
            }
        } else {
            align(&mut rows, &mut old, &mut new);
            if let Some(hunk) = text.strip_prefix(HUNK) {
                let mut fields = hunk.split_whitespace();
                left = start_of_range(fields.next(), DELETE);
                right = start_of_range(fields.next(), ADD);
                rows.push(Pair::Header(text));
            } else {
                rows.push(Pair::Sides(
                    Some(numbered(&mut left, text)),
                    Some(numbered(&mut right, text)),
                ));
            }
        }
    }
    align(&mut rows, &mut old, &mut new);
    rows
}

fn code(ui: &mut Ui<'_>, line: &str) {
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

fn side(ui: &mut Ui<'_>, line: Option<Line<'_>>) {
    ui.row().w_fill().gap(SMALL).children(|ui| {
        if let Some(line) = line {
            ui.text(line.number.map(|n| n.to_string()).unwrap_or_default())
                .w(GUTTER)
                .mono()
                .text_sm()
                .muted();
            code(ui, line.text);
        }
    });
}

fn draw_split(ui: &mut Ui<'_>, rows: &[Pair<'_>], page: usize) {
    ui.grid_cols(DIFF_COLUMNS).w_fill().gap(GAP).children(|ui| {
        ui.text("Bản cũ").font_semibold().text_sm();
        ui.text("Bản mới").font_semibold().text_sm();
    });
    for row in rows.iter().skip(page * PAGE_LINES).take(PAGE_LINES) {
        match row {
            Pair::Header(line) => code(ui, line),
            Pair::Sides(old, new) => {
                ui.grid_cols(DIFF_COLUMNS).w_fill().gap(GAP).children(|ui| {
                    side(ui, *old);
                    side(ui, *new);
                });
            }
        }
    }
}
fn diff(ui: &mut Ui<'_>, pull: &Pull, selected: &mut usize, page: &mut usize, layout: &mut Layout) {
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
    let previous = *layout;
    ui.tabs(layout, &LAYOUTS).line();
    if previous != *layout {
        *page = 0;
    }
    let rows = (*layout == Layout::Split).then(|| split_rows(&file.patch));
    let pages = rows
        .as_ref()
        .map_or_else(|| file.patch.lines().count(), Vec::len)
        .div_ceil(PAGE_LINES);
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
    ui.column().w_fill().gap(ROW_GAP).children(|ui| {
        if let Some(rows) = rows {
            draw_split(ui, &rows, *page);
        } else {
            for line in file.patch.lines().skip(*page * PAGE_LINES).take(PAGE_LINES) {
                code(ui, line);
            }
        }
    });
}

impl Reader {
    pub fn can_open(&self) -> bool {
        !self.merge.busy()
    }

    pub fn active(&self) -> bool {
        !self.url.is_empty()
    }

    pub fn open(&mut self, url: &str) {
        *self = Self {
            layout: self.layout,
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
        self.merge.poll(badges);
        badges.update(ui, std::iter::once(self.url.as_str()));
        let head = badges.head(&self.url);
        if self.pending.is_none() && self.response.data.is_none() && self.response.error.is_empty()
        {
            self.start(ui, home, head, READ);
        }
        let mut back = false;
        let mut refresh = false;
        let mut check_merge = false;
        let ready = badges.ready_to_merge(&self.url);
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().items_center().gap(SMALL).w_fill().children(|ui| {
                back = (!self.merge.busy() && crate::tasks::back(ui))
                    || ui
                        .button("Quay lại")
                        .small()
                        .outline()
                        .disabled(self.merge.busy())
                        .clicked();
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
                if let Some(data) = &self.response.data
                    && self.merge.available()
                {
                    check_merge = ui
                        .button("Merge PR")
                        .primary()
                        .small()
                        .disabled(self.pending.is_some() || !ready || !data.head.starts_with(head))
                        .clicked();
                }
                refresh = ui
                    .button("Đọc lại")
                    .outline()
                    .small()
                    .disabled(self.pending.is_some() || self.merge.busy())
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
            let changed = !head.is_empty() && !pull.head.starts_with(head);
            if changed {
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
            badges.show(ui, &self.url);
            if check_merge && ready && !back && !refresh && !changed {
                self.merge.start(ui, &self.url, &pull.head);
            }
            self.merge.show(
                ui,
                &self.url,
                &pull.head,
                !ready || changed || self.pending.is_some() || refresh || back,
            );
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.tabs(&mut self.section, &SECTIONS).line();
                ui.spacer();
                if head.is_empty() || changed {
                    ui.text(pull.head.get(..SHORT_SHA).unwrap_or(&pull.head))
                        .text_sm()
                        .mono()
                        .muted();
                }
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
                Section::Diff => diff(
                    ui,
                    pull,
                    &mut self.selected,
                    &mut self.page,
                    &mut self.layout,
                ),
            }
        });
        if back {
            *self = Self {
                layout: self.layout,
                ..Default::default()
            };
        } else if refresh {
            self.merge = Default::default();
            self.start(ui, home, head, REFRESH);
            badges.invalidate();
        }
        true
    }
}

#[cfg(test)]
pub fn merge_fixture() -> Reader {
    let mut reader = fixture(false, false);
    reader.url = "https://github.com/example/mobile/pull/86".into();
    reader.response.data.as_mut().unwrap().head = "9e8e761227".into();
    reader.merge = crate::pr_merge::fixture();
    reader
}

#[cfg(test)]
pub fn fixture(show_diff: bool, split: bool) -> Reader {
    let data=serde_json::from_value(serde_json::json!({
        "title":"Giữ bộ lọc khi chuyển trang danh mục",
        "body":"Khi quay lại từ trang chi tiết, danh mục giữ nguyên bộ lọc và vị trí đang xem.\n\nĐã kiểm tra\n• Lọc theo nhóm sản phẩm rồi chuyển trang.\n• Xóa bộ lọc và tải lại danh mục.\n• Quay lại từ một sản phẩm đã ngừng bán.",
        "head":"bc13aa83c9", "fetched":fleet::now()-120, "changed_files":2, "additions":5,"deletions":1,
        "changes":[{"filename":"src/catalog/filters.ts","patch":"@@ -21,5 +21,7 @@ export function filters() {\n   const route = useRoute()\n-  const category = ref('')\n+  const category = ref(route.query.category ?? '')\n+  const page = ref(Number(route.query.page ?? 1))\n+  watch(category, () => page.value = 1)\n   return { category, page }\n }","additions":3,"deletions":1,"clipped":false},
        {"filename":"tests/catalog.spec.ts","patch":"@@ -1 +1,3 @@\n+assert.equal(category, 'tea')\n+assert.equal(page, 2)","additions":2,"deletions":0,"clipped":false}]
    })).unwrap();
    Reader {
        layout: if split {
            Layout::Split
        } else {
            Layout::Stacked
        },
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
    let mut reader = fixture(true, false);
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

#[test]
fn split_pairs_replacements_without_crossing_context_or_hunks() {
    let rows = split_rows("@@ -2,4 +7,3 @@ title\n a\n-b\n-c\n+B\n d\n@@ -13 +15,2 @@\n-x\n+y\n+z");
    assert_eq!(rows.len(), 8);
    let at = |n, text| {
        Some(Line {
            number: Some(n),
            text,
        })
    };
    assert_eq!(rows[1], Pair::Sides(at(2, " a"), at(7, " a")));
    assert_eq!(rows[2], Pair::Sides(at(3, "-b"), at(8, "+B")));
    assert_eq!(rows[3], Pair::Sides(at(4, "-c"), None));
    assert_eq!(rows[4], Pair::Sides(at(5, " d"), at(9, " d")));
    assert_eq!(rows[6], Pair::Sides(at(13, "-x"), at(15, "+y")));
    assert_eq!(rows[7], Pair::Sides(None, at(16, "+z")));
}

#[test]
fn split_keeps_one_sided_lines_and_final_newline_notes() {
    let rows =
        split_rows("@@ -0,0 +1 @@\n+first\n\\ No newline at end of file\n@@ -9 +10,0 @@\n-last");
    assert_eq!(
        rows[1],
        Pair::Sides(
            None,
            Some(Line {
                number: Some(1),
                text: "+first"
            })
        )
    );
    assert!(matches!(
        rows[2],
        Pair::Sides(None, Some(Line { number: None, .. }))
    ));
    assert_eq!(
        rows[4],
        Pair::Sides(
            Some(Line {
                number: Some(9),
                text: "-last"
            }),
            None
        )
    );
}
