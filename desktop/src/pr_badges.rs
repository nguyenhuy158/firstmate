use crate::{REFRESH, SMALL, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    collections::{HashMap, HashSet},
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
    time::Instant,
};

const SCRIPT: &str = "pr_badges.py";
const GITHUB: &str = "https://github.com/";
const BATCH: usize = 10;
const UNKNOWN: &str = "?";

#[derive(Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
enum Checks {
    Success,
    Pending,
    Expected,
    Failure,
    Error,
    None,
    #[serde(other)]
    Unknown,
}
#[derive(Deserialize)]
#[serde(rename_all = "SCREAMING_SNAKE_CASE")]
enum Merge {
    Ready,
    Merged,
    Closed,
    Draft,
    Conflicting,
    Dirty,
    Behind,
    Blocked,
    HasHooks,
    ChangesRequested,
    ReviewRequired,
    Discussion,
    Checks,
    Unstable,
    NoWrite,
    OldReview,
    #[serde(other)]
    Unknown,
}

#[derive(Deserialize)]
struct Summary {
    head: String,
    ci: Checks,
    threads: Option<usize>,
    approvals: Option<usize>,
    merge: Merge,
}

enum Tone {
    Good,
    Bad,
    Wait,
    Info,
    Neutral,
}

fn tag(ui: &mut Ui<'_>, label: &str, tone: Tone) {
    let badge = ui.badge(label);
    match tone {
        Tone::Good => {
            badge.success();
        }
        Tone::Bad => {
            badge.danger();
        }
        Tone::Wait => {
            badge.warning();
        }
        Tone::Info => {
            badge.primary();
        }
        Tone::Neutral => drop(badge),
    }
}

impl Summary {
    fn draw(&self, ui: &mut Ui<'_>) {
        let (ci, tone) = match self.ci {
            Checks::Success => ("CI đạt", Tone::Good),
            Checks::Failure | Checks::Error => ("CI lỗi", Tone::Bad),
            Checks::Pending | Checks::Expected => ("CI đang chờ", Tone::Wait),
            Checks::None => ("Không có CI", Tone::Neutral),
            Checks::Unknown => ("CI chưa rõ", Tone::Wait),
        };
        tag(ui, ci, tone);
        let count = |n: Option<usize>| n.map_or_else(|| UNKNOWN.to_string(), |n| n.to_string());
        tag(
            ui,
            &format!("{} luồng chưa xử lý", count(self.threads)),
            if self.threads == Some(0) {
                Tone::Neutral
            } else {
                Tone::Wait
            },
        );
        tag(
            ui,
            &format!("{} người duyệt", count(self.approvals)),
            if self.approvals.is_some_and(|n| n > 0) {
                Tone::Info
            } else {
                Tone::Neutral
            },
        );
        let (label, tone) = match self.merge {
            Merge::Ready => ("Có thể merge", Tone::Good),
            Merge::Merged => ("Đã merge", Tone::Info),
            Merge::Closed => ("Đã đóng", Tone::Neutral),
            Merge::Draft => ("Bản nháp", Tone::Neutral),
            Merge::Conflicting | Merge::Dirty => ("Xung đột", Tone::Bad),
            Merge::Behind => ("Cần cập nhật nhánh", Tone::Wait),
            Merge::Blocked => ("GitHub chặn merge", Tone::Wait),
            Merge::HasHooks => ("Chờ kiểm tra khi merge", Tone::Wait),
            Merge::ChangesRequested => ("Cần sửa", Tone::Bad),
            Merge::ReviewRequired => ("Thiếu duyệt", Tone::Wait),
            Merge::Discussion => ("Cần xử lý review", Tone::Wait),
            Merge::Checks | Merge::Unstable => ("Kiểm tra CI", Tone::Wait),
            Merge::NoWrite => ("Thiếu quyền ghi", Tone::Wait),
            Merge::OldReview => ("Duyệt trên commit cũ", Tone::Wait),
            Merge::Unknown => ("Chưa rõ khả năng merge", Tone::Wait),
        };
        tag(ui, label, tone);
        ui.spacer();
        ui.text(&self.head).muted().text_sm();
    }
}

type Results = HashMap<String, Summary>;
struct Entry {
    read: Instant,
    value: Option<Summary>,
}
struct Batch {
    urls: Vec<String>,
    rx: Receiver<Results>,
}
#[derive(Default)]
pub struct Cache {
    entries: HashMap<String, Entry>,
    pending: Option<Batch>,
}

impl Cache {
    pub fn ready_to_merge(&self, url: &str) -> bool {
        self.entries
            .get(url)
            .and_then(|entry| entry.value.as_ref())
            .is_some_and(|summary| matches!(summary.merge, Merge::Ready))
    }

    pub fn head(&self, url: &str) -> &str {
        self.entries
            .get(url)
            .and_then(|entry| entry.value.as_ref())
            .map_or("", |data| data.head.as_str())
    }

    pub fn invalidate(&mut self) {
        self.pending = None;
        self.entries.clear();
    }
    fn receive(&mut self) {
        let Some(batch) = self.pending.as_ref() else {
            return;
        };
        let mut results = match batch.rx.try_recv() {
            Ok(data) => data,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => Results::default(),
        };
        for url in &batch.urls {
            self.entries.insert(
                url.clone(),
                Entry {
                    read: Instant::now(),
                    value: results.remove(url),
                },
            );
        }
        self.pending = None;
    }

    pub fn update<'a>(&mut self, ui: &Ui<'_>, urls: impl Iterator<Item = &'a str>) {
        self.receive();
        self.entries
            .retain(|_, entry| entry.read.elapsed() < REFRESH);
        if self.pending.is_some() {
            return;
        }
        let mut seen = HashSet::new();
        let urls: Vec<_> = urls
            .filter(|url| {
                url.starts_with(GITHUB) && !self.entries.contains_key(*url) && seen.insert(*url)
            })
            .take(BATCH)
            .map(str::to_owned)
            .collect();
        if urls.is_empty() {
            return;
        }
        let (tx, rx) = mpsc::channel();
        let waker = ui.waker();
        self.pending = Some(Batch {
            urls: urls.clone(),
            rx,
        });
        thread::spawn(move || {
            let data = python(SCRIPT)
                .args(urls)
                .output()
                .ok()
                .filter(|result| result.status.success())
                .and_then(|result| serde_json::from_slice(&result.stdout).ok())
                .unwrap_or_default();
            let _ = tx.send(data);
            waker.wake();
        });
    }

    pub fn show(&self, ui: &mut Ui<'_>, url: &str) {
        if !url.starts_with(GITHUB) {
            return;
        }
        ui.row()
            .w_fill()
            .gap(SMALL)
            .items_center()
            .children(|ui| match self.entries.get(url) {
                Some(Entry {
                    value: Some(data),
                    read,
                }) => {
                    data.draw(ui);
                    ui.text(format!("·  {}s", read.elapsed().as_secs()))
                        .text_sm()
                        .muted();
                }
                Some(_) => {
                    ui.badge("Chưa xác minh được trên GitHub").warning();
                }
                None => {
                    ui.text("Đang đọc GitHub…").text_sm().muted();
                }
            });
    }
}

#[cfg(test)]
pub fn fixture() -> Cache {
    let examples = [
        (
            "https://github.com/example/catalog/pull/128",
            Checks::Failure,
            2,
            1,
            Merge::ChangesRequested,
            "bc13aa83c9",
        ),
        (
            "https://github.com/example/mobile/pull/86",
            Checks::Success,
            0,
            2,
            Merge::Ready,
            "9e8e761227",
        ),
        (
            "https://github.com/example/docs/pull/25",
            Checks::Pending,
            0,
            0,
            Merge::ReviewRequired,
            "bdca098732",
        ),
    ];
    let mut cache = Cache::default();
    for (url, ci, threads, approvals, merge, head) in examples {
        cache.entries.insert(
            url.into(),
            Entry {
                read: Instant::now(),
                value: Some(Summary {
                    head: head.into(),
                    ci,
                    threads: Some(threads),
                    approvals: Some(approvals),
                    merge,
                }),
            },
        );
    }
    cache
}
