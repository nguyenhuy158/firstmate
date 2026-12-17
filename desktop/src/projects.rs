use crate::{CARD_SIZE, GAP, REFRESH, SMALL, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    io::Write,
    path::PathBuf,
    process::Stdio,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
    time::Instant,
};

const SCRIPT: &str = "projects.py";
const HOME: &str = "FM_HOME";
const LIST: &str = "list";
const CREATE: &str = "create";
const UPDATE: &str = "update";
const LOCAL: &str = "local-only";
const MODE: &str = "no-mistakes-prod-only";
const DIRECT: &str = "direct-PR";
const GATED: &str = "no-mistakes";
const REMOTE: &str = "github";
const IMPORT: &str = "existing";
const NEW: &str = "local";
const MODES: [&str; 4] = [MODE, DIRECT, GATED, LOCAL];
const FIELD: i32 = 268;
const NAME: i32 = 215;
const ERROR: &str = "Chưa xác minh được thay đổi. Bấm Hủy rồi mở lại trước khi thử lại.";
const OWNER: &str = "Chỉ đăng ký tại đây nếu dự án thuộc máy chính. Không tự cấp quyền cho VM.";
const METHOD: &str = "Mặc định không bật +yolo. Chế độ no-mistakes sẽ chạy init và doctor.";
const SOURCE: [(&str, &str); 3] = [
    (REMOTE, "Clone GitHub"),
    (IMPORT, "Repo có sẵn"),
    (NEW, "Git cục bộ mới"),
];

#[derive(Default, Deserialize)]
#[serde(default)]
struct Catalog {
    rows: Vec<Project>,
    revision: String,
    scopes: Vec<String>,
    available: Vec<String>,
    skipped: usize,
    error: String,
}
#[derive(Clone, Default, Deserialize)]
struct Project {
    name: String,
    desc: String,
    mode: String,
    flags: String,
    added: String,
    repo: String,
    branch: String,
    valid: bool,
}

impl Project {
    fn contains(&self, q: &str) -> bool {
        [&self.name, &self.desc, &self.repo, &self.mode]
            .iter()
            .any(|s| s.to_lowercase().contains(q))
    }
    fn source(&self) -> String {
        if !self.valid {
            return "Thiếu checkout".into();
        }
        let mut parts = vec![];
        if !self.repo.is_empty() {
            parts.push(self.repo.as_str());
        }
        if !self.branch.is_empty() {
            parts.push(self.branch.as_str());
        }
        if parts.is_empty() {
            "Git cục bộ".into()
        } else {
            parts.join("   ·   ")
        }
    }
}

struct Editor {
    source: String,
    project: Project,
    previous: Option<Project>,
    preview: bool,
}
impl Editor {
    fn new(previous: Option<Project>) -> Self {
        let project = previous.clone().unwrap_or_else(|| Project {
            mode: MODE.into(),
            ..Default::default()
        });
        Self {
            project,
            previous,
            source: REMOTE.into(),
            preview: false,
        }
    }
    fn request<'a>(&'a self, data: &'a Catalog) -> Vec<&'a str> {
        let action = if self.previous.is_some() {
            UPDATE
        } else {
            CREATE
        };
        let p = &self.project;
        vec![
            action,
            &data.revision,
            &p.name,
            &p.desc,
            &p.mode,
            &self.source,
            &p.repo,
        ]
    }
    fn form(&mut self, ui: &mut Ui<'_>, data: &Catalog) {
        let p = &mut self.project;
        if let Some(old) = &self.previous {
            ui.text(format!(
                "{}   ·   {}   ·   {}",
                p.name,
                old.source(),
                old.added
            ))
            .font_semibold();
            if !p.flags.is_empty() {
                ui.text(format!("Giữ nguyên tùy chọn   {}", p.flags))
                    .muted();
            }
        } else {
            let old = self.source.clone();
            ui.tabs(
                &mut self.source,
                &SOURCE.map(|(s, label)| (s.to_string(), label)),
            );
            if self.source != old {
                p.name.clear();
                p.repo.clear();
                p.mode = if self.source == REMOTE { MODE } else { LOCAL }.into();
            }
            if self.source == REMOTE {
                ui.text("Repo GitHub").text_sm();
                ui.text_input(&mut p.repo)
                    .w_fill()
                    .placeholder("owner/repo hoặc URL GitHub");
                if p.name.is_empty() && ui.button("Dùng tên repo").small().outline().clicked() {
                    p.name = p
                        .repo
                        .trim()
                        .trim_end_matches('/')
                        .rsplit('/')
                        .next()
                        .unwrap_or_default()
                        .trim_end_matches(".git")
                        .to_string();
                }
            }
            if self.source == IMPORT {
                if data.available.is_empty() {
                    ui.text("Chưa có repo Git chưa đăng ký trong projects/.")
                        .muted();
                } else {
                    let choices: Vec<_> = data
                        .available
                        .iter()
                        .map(|s| (s.clone(), s.as_str()))
                        .collect();
                    if p.name.is_empty() {
                        p.name = choices[0].0.clone();
                    }
                    ui.select(&mut p.name, &choices).w(FIELD);
                }
            } else {
                ui.text("Tên thư mục dự án").text_sm();
                ui.text_input(&mut p.name)
                    .w_fill()
                    .placeholder("catalog-service");
            }
        }
        ui.text("Mô tả").text_sm();
        ui.text_input(&mut p.desc)
            .w_fill()
            .placeholder("Dự án này dùng để làm gì?");
        ui.text("Chế độ bàn giao").text_sm();
        if self.source == NEW {
            ui.text("local-only   ·   Repo mới cần commit đầu tiên trước khi giao việc.")
                .muted();
        } else {
            ui.select(&mut p.mode, &MODES.map(|s| (s.to_string(), s)))
                .w(FIELD);
            let explanation = match p.mode.as_str() {
                LOCAL => "Giữ thay đổi tại máy này, không tạo PR.",
                DIRECT => "Mở PR trực tiếp, bỏ qua quy trình no-mistakes.",
                GATED => "Chạy đầy đủ kiểm tra no-mistakes trước khi mở PR.",
                _ => "Kiểm tra đầy đủ với thay đổi sản phẩm, mở PR trực tiếp cho công việc nội bộ.",
            };
            ui.text(explanation).muted().text_sm();
        }
    }
    fn confirm(&self, ui: &mut Ui<'_>, data: &Catalog) {
        let p = &self.project;
        let source = if self.previous.is_some() {
            p.source()
        } else if self.source == REMOTE {
            p.repo.clone()
        } else if self.source == NEW {
            "Khởi tạo Git cục bộ".into()
        } else {
            "Đăng ký repo có sẵn".into()
        };
        ui.text(format!("{}    →    projects/{}", source, p.name))
            .w_fill()
            .font_semibold();
        ui.text(&p.desc).w_fill();
        let mode = self.previous.as_ref().map_or_else(
            || p.mode.clone(),
            |old| format!("{}   →   {}", old.mode, p.mode),
        );
        ui.text(format!("Chế độ    {mode}   {}", p.flags)).w_fill();
        if self.previous.is_none() {
            ui.text(METHOD).muted().text_sm();
            for scope in &data.scopes {
                ui.text(scope).w_fill().muted().text_sm();
            }
            ui.text(OWNER).w_fill().text_sm();
        } else if matches!(p.mode.as_str(), MODE | GATED) {
            ui.text("Nếu chuyển sang no-mistakes, app sẽ chạy init và doctor.")
                .muted()
                .text_sm();
        }
    }
}

#[derive(Default)]
pub struct Projects {
    data: Catalog,
    pending: Option<Receiver<Option<Catalog>>>,
    editor: Option<Editor>,
    filter: String,
    loaded: Option<Instant>,
    error: String,
    saved: String,
    expanded: String,
}
impl Projects {
    pub fn busy(&self) -> bool {
        self.pending.is_some() && self.editor.is_some()
    }
    pub fn refresh(&mut self) {
        self.loaded = None;
    }
    fn run(&mut self, ui: &Ui<'_>, home: PathBuf) {
        let args = self
            .editor
            .as_ref()
            .map_or_else(|| vec![LIST], |e| e.request(&self.data));
        let payload = serde_json::to_vec(&args).unwrap_or_default();
        self.error.clear();
        self.saved.clear();
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        let waker = ui.waker();
        thread::spawn(move || {
            let run = || {
                let mut child = python(SCRIPT)
                    .env(HOME, home)
                    .stdin(Stdio::piped())
                    .stdout(Stdio::piped())
                    .stderr(Stdio::null())
                    .spawn()
                    .ok()?;
                let written = child.stdin.take()?.write_all(&payload);
                let out = child.wait_with_output().ok()?;
                written.ok()?;
                serde_json::from_slice(&out.stdout).ok()
            };
            let _ = tx.send(run());
            waker.wake();
        });
    }
    pub fn poll(&mut self) {
        let Some(rx) = &self.pending else { return };
        let result = match rx.try_recv() {
            Ok(v) => v,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => None,
        };
        self.pending = None;
        self.loaded = Some(Instant::now());
        match result {
            Some(data) if !data.revision.is_empty() => {
                if let Some(editor) = self.editor.take() {
                    self.saved = format!("Đã lưu {}", editor.project.name);
                    self.filter.clear();
                    self.expanded = editor.project.name;
                }
                self.data = data;
            }
            Some(data) if !data.error.is_empty() => self.error = data.error,
            _ => self.error = ERROR.into(),
        }
    }
    pub fn show(&mut self, ui: &mut Ui<'_>, home: PathBuf) {
        self.poll();
        if self.pending.is_none()
            && self.editor.is_none()
            && self.loaded.is_none_or(|t| t.elapsed() >= REFRESH)
        {
            self.run(ui, home.clone());
        }
        ui.card().w_fill().gap(GAP).children(|ui| {
            if !self.error.is_empty() {
                ui.alert(&self.error).warning();
            }
            if !self.saved.is_empty() {
                ui.badge(&self.saved).success();
            }
            if self.pending.is_some() {
                ui.text(if self.editor.is_some() {
                    "Đang lưu và kiểm tra lại…"
                } else {
                    "Đang đọc danh sách dự án…"
                })
                .muted();
                if self.editor.is_some() {
                    return;
                }
            }
            if let Some(editor) = &mut self.editor {
                let title = if editor.preview {
                    "Xác nhận đăng ký"
                } else if editor.previous.is_some() {
                    "Chỉnh sửa dự án"
                } else {
                    "Thêm dự án"
                };
                ui.text(title).font_semibold().text_size(CARD_SIZE);
                if editor.preview {
                    editor.confirm(ui, &self.data);
                } else {
                    editor.form(ui, &self.data);
                }
                ui.separator();
                let disabled = editor.project.name.trim().is_empty()
                    || editor.project.desc.trim().is_empty()
                    || (editor.previous.is_none()
                        && editor.source == REMOTE
                        && editor.project.repo.trim().is_empty());
                let mut save = false;
                let mut cancel = false;
                ui.row().gap(SMALL).children(|ui| {
                    if ui
                        .button(if editor.preview {
                            "Xác nhận lưu"
                        } else {
                            "Xem trước"
                        })
                        .primary()
                        .disabled(disabled)
                        .clicked()
                    {
                        save = editor.preview;
                        editor.preview = true;
                    }
                    if editor.preview && ui.button("Quay lại").outline().clicked() {
                        editor.preview = false;
                    }
                    cancel = ui.button("Hủy").ghost().clicked();
                });
                if cancel {
                    self.editor = None;
                    self.error.clear();
                    self.refresh();
                }
                if save {
                    self.run(ui, home);
                }
                return;
            }
            let busy = self.pending.is_some();
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.text("Dự án").font_semibold().text_size(CARD_SIZE);
                ui.badge(self.data.rows.len());
                ui.spacer();
                ui.text_input(&mut self.filter)
                    .w(FIELD)
                    .placeholder("Tìm tên, repo hoặc mô tả");
                if ui.button("Đọc lại").outline().disabled(busy).clicked() {
                    self.refresh();
                }
                if ui
                    .button("Thêm dự án")
                    .primary()
                    .disabled(busy || self.data.revision.is_empty())
                    .clicked()
                {
                    self.editor = Some(Editor::new(None));
                    self.saved.clear();
                }
            });
            ui.text(home.join("data/projects.md").display().to_string())
                .text_sm()
                .muted();
            if self.data.skipped > 0 {
                ui.text(format!(
                    "Có {} dòng chưa nhận dạng, app giữ nguyên khi lưu.",
                    self.data.skipped
                ))
                .muted();
            }
            let q = self.filter.trim().to_lowercase();
            let mut found = false;
            for p in self.data.rows.iter().filter(|p| p.contains(&q)) {
                found = true;
                ui.separator();
                ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                    ui.text(&p.name).w(NAME).truncate().font_semibold();
                    ui.badge(&p.mode).primary();
                    if !p.flags.is_empty() {
                        ui.badge(&p.flags);
                    }
                    ui.spacer();
                    if !p.valid {
                        ui.badge("Thiếu checkout").warning();
                    }
                    if ui
                        .button(if self.expanded == p.name {
                            "Thu gọn"
                        } else {
                            "Chi tiết"
                        })
                        .outline()
                        .small()
                        .clicked()
                    {
                        if self.expanded == p.name {
                            self.expanded.clear();
                        } else {
                            self.expanded = p.name.clone();
                        }
                    }
                    if ui
                        .button("Sửa")
                        .small()
                        .outline()
                        .disabled(!p.valid || busy)
                        .clicked()
                    {
                        self.editor = Some(Editor::new(Some(p.clone())));
                        self.saved.clear();
                    }
                });
                ui.text(&p.desc).w_fill().text_sm().muted();
                if self.expanded == p.name {
                    ui.text(format!("{}   ·   Thêm ngày {}", p.source(), p.added))
                        .text_sm();
                    ui.text(home.join("projects").join(&p.name).display().to_string())
                        .selectable();
                }
            }
            if !found && !busy {
                ui.text("Không có dự án phù hợp.").muted();
            }
        });
    }
}

#[cfg(test)]
pub fn fixture(edit: bool) -> Projects {
    let mut projects = Projects {
        loaded: Some(Instant::now()),
        expanded: "catalog".into(),
        ..Default::default()
    };
    projects.data.revision = "example".into();
    for (name, mode, desc) in [
        ("catalog", DIRECT, "Dịch vụ tìm kiếm và quản lý danh mục"),
        ("mobile", MODE, "Ứng dụng di động"),
        ("notes", LOCAL, "Ghi chú nội bộ"),
    ] {
        projects.data.rows.push(Project {
            name: name.into(),
            mode: mode.into(),
            desc: desc.into(),
            repo: if mode == LOCAL {
                String::new()
            } else {
                format!("example/{name}")
            },
            branch: "main".into(),
            added: "2026-12-16".into(),
            valid: true,
            ..Default::default()
        });
    }
    if edit {
        let mut editor = Editor::new(None);
        editor.project.name = "docs".into();
        editor.project.repo = "example/docs".into();
        editor.project.desc = "Tài liệu hướng dẫn sử dụng".into();
        projects.editor = Some(editor);
    }
    projects
}
