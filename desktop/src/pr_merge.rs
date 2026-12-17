use crate::{SHORT_SHA, SMALL, pr_badges::Cache, python};
use cpui::Ui;
use serde::Deserialize;
use std::{
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const SCRIPT: &str = "pr_merge.py";
const CHECK: &str = "check";
const CONFIRM: &str = "confirm";
const SQUASH: &str = "SQUASH";
const MERGE: &str = "MERGE";
const REBASE: &str = "REBASE";
const WIDTH: i32 = 185;
const UNKNOWN: &str = "Chưa rõ kết quả. Đọc lại PR để kiểm tra trạng thái trên GitHub.";

#[derive(Deserialize)]
struct Plan {
    node: String,
    base: String,
    viewer: String,
    methods: Vec<String>,
}

#[derive(Default, Deserialize)]
#[serde(default)]
struct Reply {
    plan: Option<Plan>,
    error: String,
    merged: bool,
}

#[derive(Default)]
pub struct Merge {
    reply: Reply,
    method: usize,
    pending: Option<Receiver<Reply>>,
    submitting: bool,
}

impl Merge {
    pub fn available(&self) -> bool {
        !self.busy() && !self.reply.merged && self.reply.plan.is_none()
    }

    pub fn busy(&self) -> bool {
        self.pending.is_some()
    }

    pub fn start(&mut self, ui: &Ui<'_>, url: &str, head: &str) {
        if self.busy() || self.reply.merged {
            return;
        }
        let mut cmd = python(SCRIPT);
        self.submitting = self.reply.plan.is_some();
        if let Some(plan) = &self.reply.plan {
            let Some(method) = plan.methods.get(self.method) else {
                return;
            };
            cmd.args([
                CONFIRM,
                url,
                head,
                &plan.node,
                &plan.base,
                &plan.viewer,
                method,
            ]);
        } else {
            cmd.args([CHECK, url, head]);
        }
        let waker = ui.waker();
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        self.reply = Reply::default();
        self.method = 0;
        thread::spawn(move || {
            if let Some(reply) = cmd
                .output()
                .ok()
                .filter(|out| out.status.success())
                .and_then(|out| serde_json::from_slice(&out.stdout).ok())
            {
                let _ = tx.send(reply);
            }
            waker.wake();
        });
    }

    pub fn poll(&mut self, badges: &mut Cache) {
        let Some(rx) = &self.pending else { return };
        self.reply = match rx.try_recv() {
            Ok(reply) => reply,
            Err(TryRecvError::Empty) => return,
            Err(TryRecvError::Disconnected) => Reply {
                error: UNKNOWN.into(),
                ..Default::default()
            },
        };
        self.pending = None;
        if self.reply.plan.is_none() {
            badges.invalidate();
        }
    }

    pub fn show(&mut self, ui: &mut Ui<'_>, url: &str, head: &str, disabled: bool) {
        if self.reply.merged {
            ui.badge("Đã merge trên GitHub").success();
            return;
        }
        if self.busy() {
            ui.text(if self.submitting {
                "Đang merge trên GitHub…"
            } else {
                "Đang kiểm tra quyền, CI và review…"
            })
            .muted();
            return;
        }
        if !self.reply.error.is_empty() {
            ui.alert(&self.reply.error).warning();
        }
        let mut cancel = false;
        let mut start = false;
        if let Some(plan) = &self.reply.plan {
            let methods = plan
                .methods
                .iter()
                .enumerate()
                .map(|(index, method)| {
                    (
                        index,
                        match method.as_str() {
                            SQUASH => "Squash",
                            REBASE => "Rebase",
                            MERGE => "Merge commit",
                            other => other,
                        },
                    )
                })
                .collect::<Vec<_>>();
            ui.text(format!(
                "{}  →  {}  ·  @{}",
                head.get(..SHORT_SHA).unwrap_or(head),
                plan.base,
                plan.viewer
            ))
            .mono()
            .selectable()
            .w_fill();
            ui.row().w_fill().items_center().gap(SMALL).children(|ui| {
                ui.select(&mut self.method, &methods).w(WIDTH);
                ui.text("Thay đổi trực tiếp nhánh đích.").muted().text_sm();
                ui.spacer();
                cancel = ui.button("Hủy").outline().clicked();
                start = ui
                    .button("Xác nhận merge")
                    .primary()
                    .disabled(disabled || self.method >= methods.len())
                    .clicked();
            });
        }
        if cancel {
            *self = Self::default();
        } else if start && !disabled {
            self.start(ui, url, head);
        }
    }
}

#[cfg(test)]
pub fn fixture() -> Merge {
    let mut state = Merge::default();
    state.reply.plan = Some(Plan {
        node: "sample".into(),
        base: "main".into(),
        viewer: "demo".into(),
        methods: vec![SQUASH.into(), MERGE.into(), REBASE.into()],
    });
    state
}
