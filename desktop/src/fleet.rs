use crate::{
    python,
    tasks::{Task, TaskJournal},
};
use serde::Deserialize;
use std::{
    io::{BufRead, BufReader},
    path::PathBuf,
    process::Stdio,
    sync::mpsc::Sender,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

pub const PRIMARY: &str = "main";
const COLLECTOR: &str = "fleet.py";
const STREAM: &str = "--stream";
const HOME: &str = "FM_HOME";
const STALE: Duration = Duration::from_secs(120);

pub fn now() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs()
}

#[derive(Default)]
pub struct Snapshot {
    pub machines: Vec<Machine>,
    pub tasks: Vec<Task>,
    pub journal: Option<TaskJournal>,
    pub history: Option<Vec<Drill>>,
    pub history_at: Option<Instant>,
}

#[derive(Default, Deserialize)]
#[serde(default)]
pub struct Machine {
    pub home: String,
    pub online: bool,
    pub error: String,
    pub checked: u64,
    pub maintenance: bool,
    pub maintenance_error: bool,
    pub since: Option<u64>,
    pub in_flight: Vec<String>,
    #[serde(skip)]
    pub quota: Vec<crate::quota::Quota>,
    pub lanes: Lanes,
    pub cap: crate::slots::Cap,
    pub pressure: Pressure,
    pub verdict: Verdict,
    #[serde(skip)]
    pub last_success: Option<u64>,
    #[serde(skip)]
    pub tasks_ok: Option<bool>,
}

impl Machine {
    pub fn stale(&self) -> bool {
        self.checked > 0 && now().saturating_sub(self.checked) >= STALE.as_secs()
    }
}

#[derive(Default, Deserialize)]
pub struct Lanes {
    pub count: u64,
}
#[derive(Default, Deserialize)]
pub struct Pressure {
    pub load1: Option<f32>,
    pub avail_gb: Option<f32>,
    pub total_gb: Option<f32>,
    pub disks: Vec<Disk>,
}
#[derive(Deserialize)]
pub struct Disk {
    pub free_gb: Option<f32>,
}
#[derive(Default, Deserialize)]
pub struct Verdict {
    pub admit: bool,
    pub free_lanes: Option<u64>,
    pub reasons: Vec<String>,
}
#[derive(Deserialize)]
pub struct Drill {
    pub task: String,
    pub owner: String,
    pub generation: u64,
    pub checkpoint: Option<String>,
    pub done: u64,
    pub remaining: u64,
}

#[derive(Deserialize)]
#[serde(tag = "kind", rename_all = "lowercase")]
pub enum Event {
    Registry {
        value: Vec<String>,
    },
    Machine {
        home: String,
        value: serde_json::Value,
    },
    Quota {
        home: String,
        value: Option<Vec<crate::quota::Quota>>,
    },
    Tasks {
        home: String,
        value: Option<Vec<Task>>,
    },
    Journal {
        value: Option<TaskJournal>,
    },
    History {
        value: Option<Vec<Drill>>,
    },
    #[serde(skip)]
    Finished(bool),
}

impl Snapshot {
    pub fn cards(&self) -> &[Task] {
        self.journal.as_ref().map_or(&self.tasks, |j| &j.cards)
    }

    pub fn accept(&mut self, event: Event) {
        match event {
            Event::Registry { value } => {
                self.tasks
                    .retain(|t| value.iter().any(|h| h == t.machine()));
                let mut prior = std::mem::take(&mut self.machines);
                self.machines = value
                    .into_iter()
                    .map(|home| {
                        prior
                            .iter()
                            .position(|m| m.home == home)
                            .map(|i| prior.swap_remove(i))
                            .unwrap_or_else(|| Machine {
                                home,
                                ..Default::default()
                            })
                    })
                    .collect();
            }
            Event::Machine { home, value } => {
                if let Some(entry) = self.machines.iter_mut().find(|m| m.home == home) {
                    let mut machine: Machine =
                        serde_json::from_value(value).unwrap_or_else(|_| Machine {
                            checked: now(),
                            error: "Không đọc được dữ liệu máy.".into(),
                            ..Default::default()
                        });
                    if machine.online {
                        machine.last_success = Some(machine.checked);
                    } else {
                        machine.last_success = entry.last_success;
                        self.tasks.retain(|t| t.machine() != home);
                    }
                    machine.home = home;
                    *entry = machine;
                }
            }
            Event::Quota { home, value } => {
                if let Some(entry) = self.machines.iter_mut().find(|m| m.home == home) {
                    entry.quota = value.unwrap_or_default();
                }
            }
            Event::Tasks { home, value } => {
                if let Some(entry) = self.machines.iter_mut().find(|m| m.home == home) {
                    entry.tasks_ok = Some(value.is_some());
                    self.tasks.retain(|t| t.machine() != home);
                    self.tasks.extend(value.unwrap_or_default());
                    self.tasks.sort_by(|a, b| a.machine().cmp(b.machine()));
                }
            }
            Event::Journal { value } => self.journal = value,
            Event::History { value } => {
                self.history = value;
                self.history_at = Some(Instant::now());
            }
            Event::Finished(_) => {}
        }
    }
}

pub fn collect(home: PathBuf, send: &Sender<Event>, wake: impl Fn()) -> bool {
    let Ok(mut child) = python(COLLECTOR)
        .arg(STREAM)
        .env(HOME, home)
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
    else {
        return false;
    };
    let mut valid = true;
    for line in BufReader::new(child.stdout.take().unwrap()).lines() {
        let Ok(line) = line else {
            valid = false;
            break;
        };
        let Ok(event) = serde_json::from_str(&line) else {
            valid = false;
            continue;
        };
        if send.send(event).is_err() {
            let _ = child.kill();
            break;
        }
        wake();
    }
    child.wait().is_ok_and(|s| s.success()) && valid
}
