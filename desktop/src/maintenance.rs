use crate::{Machine, PRIMARY, Snapshot, python, tasks::Task};
use cpui::Ui;
use serde::Deserialize;
use std::{
    path::PathBuf,
    process::Stdio,
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const SCRIPT: &str = "maintenance.py";
const HOME: &str = "FM_HOME";
const PAUSE: &str = "pause";
const RESUME: &str = "resume";
pub const BADGE: &str = "Bảo trì";
const UNVERIFIED: &str = "Chưa xác nhận máy đã hết việc.";
const DRAINED: &str = "Đã xác nhận hết việc";
const FAILED: &str = "Chưa xác nhận thay đổi. Làm mới để kiểm tra.";
const SEPARATOR: &str = ", ";

#[derive(Deserialize)]
struct Reply {
    ok: bool,
    message: String,
}

#[derive(Default)]
pub struct Maintenance {
    worker: String,
    pending: Option<Receiver<Option<Reply>>>,
    target: bool,
    result: Option<Reply>,
}

fn progress(machine: &Machine, tasks: &[Task]) -> String {
    let mut pending: Vec<&str> = tasks
        .iter()
        .filter(|task| task.machine() == machine.home)
        .filter_map(Task::pending_for_maintenance)
        .chain(machine.in_flight.iter().map(String::as_str))
        .collect();
    pending.sort_unstable();
    pending.dedup();
    let verified = machine.online
        && machine.checked > 0
        && !machine.stale()
        && !machine.maintenance_error
        && machine.since.is_some()
        && machine.tasks_ok == Some(true);
    if !pending.is_empty() {
        return format!("Đang chạy hoặc chưa xác nhận · {}", pending.join(SEPARATOR));
    }
    if !verified {
        return UNVERIFIED.into();
    }
    if machine.lanes.count > 0 {
        return format!("Còn {} slot đang dùng", machine.lanes.count);
    }
    DRAINED.into()
}

impl Maintenance {
    pub fn busy(&self) -> bool {
        self.pending.is_some()
    }

    fn toggle(&mut self, ui: &Ui<'_>, home: PathBuf, machine: &Machine) {
        let (tx, rx) = mpsc::channel();
        self.pending = Some(rx);
        self.result = None;
        self.worker = machine.home.clone();
        self.target = !machine.maintenance;
        let action = if self.target { PAUSE } else { RESUME };
        let worker = self.worker.clone();
        let waker = ui.waker();
        thread::spawn(move || {
            let result = python(SCRIPT)
                .env(HOME, home)
                .args([&worker, action])
                .stderr(Stdio::null())
                .output()
                .ok()
                .filter(|o| o.status.success())
                .and_then(|o| serde_json::from_slice(&o.stdout).ok());
            let _ = tx.send(result);
            waker.wake();
        });
    }

    pub fn poll(&mut self, data: &mut Snapshot) -> bool {
        let Some(receiver) = &self.pending else {
            return false;
        };
        let reply = match receiver.try_recv() {
            Err(TryRecvError::Empty) => return false,
            Err(TryRecvError::Disconnected) => None,
            Ok(value) => value,
        }
        .unwrap_or_else(|| Reply {
            ok: false,
            message: FAILED.into(),
        });
        self.pending = None;
        if let Some(m) = data.machines.iter_mut().find(|m| m.home == self.worker) {
            if reply.ok {
                m.maintenance = self.target;
            }
            m.tasks_ok = None;
            m.since = None;
        }
        self.result = Some(reply);
        true
    }

    pub fn show(&mut self, ui: &mut Ui<'_>, machine: &Machine, tasks: &[Task], home: PathBuf) {
        if machine.home == PRIMARY {
            return;
        }
        if machine.maintenance {
            ui.text(progress(machine, tasks)).text_sm().w_fill();
        }
        let selected = self.worker == machine.home;
        let label = if selected && self.busy() {
            if self.target {
                "Đang ngừng nhận việc…"
            } else {
                "Đang chạy Healthcheck…"
            }
        } else if machine.maintenance {
            "Kiểm tra và nhận việc lại"
        } else {
            "Bật bảo trì"
        };
        if ui.button(label).outline().disabled(self.busy()).clicked() {
            self.toggle(ui, home, machine);
        }
        if selected && let Some(reply) = &self.result {
            ui.text(&reply.message).text_sm().w_fill().muted();
        }
    }
}

#[test]
fn only_fresh_confirmed_absence_is_idle() {
    let mut m = Machine {
        home: crate::MINI.into(),
        maintenance: true,
        online: true,
        checked: crate::fleet::now(),
        ..Default::default()
    };
    assert_eq!(progress(&m, &[]), UNVERIFIED);
    m.since = Some(m.checked);
    m.tasks_ok = Some(true);
    assert_eq!(progress(&m, &[]), DRAINED);
    m.in_flight.push("job-1".into());
    assert!(progress(&m, &[]).contains("job-1"));
    m.in_flight.clear();
    assert_ne!(progress(&m, &crate::tasks::fixture()), DRAINED);
    m.online = false;
    assert_eq!(progress(&m, &[]), UNVERIFIED);
}
