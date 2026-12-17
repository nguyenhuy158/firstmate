use crate::{CARD_SIZE, GAP, Machine, SMALL, tool_path};
use cpui::{FileDialog, FileDialogOutcome, Ui};
use serde::Deserialize;
use std::{
    env,
    fs::{self, DirBuilder, File, OpenOptions},
    io::{self, Write},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    sync::mpsc::{self, Receiver, TryRecvError},
    thread,
};

const OVERRIDE: &str = "FM_HOME";
const DEFAULT_HOME: &str = "Documents/firstmate";
const LEGACY: &str = "Library/Application Support/Firstmate/home";
const ROOT: &str = ".config/firstmate";
const PREFERENCE: &str = ".config/firstmate/home";
const SCRIPT: &str = "pr_reader.py";
const USAGE: &str = "--usage";
const PRIVATE_DIRECTORY: u32 = 0o700;
const PUBLIC_BITS: u32 = 0o077;
const KIB: u64 = 1024;
const MIB: u64 = KIB * KIB;
const STORAGE_ERROR: &str = "Không đọc được cache. Kiểm tra quyền truy cập ~/.config/firstmate.";
const PICK_HOME: &str = "choose-firstmate-home";
const PRIMARY: &str = "main";
const TOOLS: &[&str] = &["python3", "git", "jq", "ssh", "wrangler"];
const SCRIPTS: &[&str] = &["bin/fm-capacity.sh", "bin/fm-on.sh"];
const SUMMARY: &str = "state/home-summary.json";
const EXECUTABLE: u32 = 0o111;
const PRIVATE: u32 = 0o600;
const INVALID_FOLDER: &str =
    "Chọn thư mục gốc Firstmate có quyền đọc và chạy bin/fm-capacity.sh, bin/fm-on.sh.";

fn executable(path: &Path) -> bool {
    path.metadata()
        .is_ok_and(|m| m.is_file() && m.permissions().mode() & EXECUTABLE != 0)
}

fn validate(path: &Path) -> bool {
    SCRIPTS.iter().all(|name| {
        let script = path.join(name);
        executable(&script) && File::open(script).is_ok()
    })
}

#[derive(Deserialize)]
struct Usage {
    size: u64,
    count: usize,
    limit: u64,
}

fn bytes(value: u64) -> String {
    if value >= MIB && value.is_multiple_of(MIB) {
        format!("{} MiB", value / MIB)
    } else if value >= MIB {
        format!("{:.2} MiB", value as f64 / MIB as f64)
    } else if value >= KIB {
        format!("{:.1} KiB", value as f64 / KIB as f64)
    } else {
        format!("{value} B")
    }
}

fn usage() -> Option<Usage> {
    let output = crate::python(SCRIPT).arg(USAGE).output().ok()?;
    serde_json::from_slice(&output.stdout).ok()
}

fn ensure_private(file: &Path) -> io::Result<()> {
    let folder = file.parent().ok_or(io::ErrorKind::InvalidInput)?;
    let config = folder.parent().ok_or(io::ErrorKind::InvalidInput)?;
    if config.is_symlink() || folder.is_symlink() || file.is_symlink() {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    DirBuilder::new()
        .recursive(true)
        .mode(PRIVATE_DIRECTORY)
        .create(folder)?;
    if folder.metadata()?.permissions().mode() & PUBLIC_BITS != 0 {
        return Err(io::ErrorKind::PermissionDenied.into());
    }
    Ok(())
}

fn preference_home(user: &Path, file: &Path) -> Option<PathBuf> {
    let legacy = user.join(LEGACY);
    let migrating = !file.try_exists().ok()?;
    let source = if migrating { legacy.as_path() } else { file };
    if !source.is_file() || source.is_symlink() || source.canonicalize().ok()? != source {
        return None;
    }
    let home = PathBuf::from(fs::read_to_string(source).ok()?);
    if !home.is_absolute() {
        return None;
    }
    if migrating {
        let _ = save(file, &home);
    }
    Some(home)
}

fn save(file: &Path, path: &Path) -> io::Result<()> {
    save_private(file, path.as_os_str().as_encoded_bytes())
}

pub fn save_private(file: &Path, bytes: &[u8]) -> io::Result<()> {
    ensure_private(file)?;
    let pending = file.with_extension(format!("tmp-{}", std::process::id()));
    let mut output = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(PRIVATE)
        .open(&pending)?;
    let result = output
        .write_all(bytes)
        .and_then(|_| output.sync_all())
        .and_then(|_| fs::rename(&pending, file));
    if result.is_err() {
        let _ = fs::remove_file(pending);
    }
    result
}

struct Check {
    usage: Option<Usage>,
    selected: Option<PathBuf>,
    warnings: Vec<String>,
}

fn check(home: PathBuf, destination: Option<PathBuf>) -> Result<Check, &'static str> {
    let mut warnings = Vec::new();
    let selected = if let Some(file) = destination {
        if !home.is_absolute() || home.to_str().is_none() || !validate(&home) {
            return Err(INVALID_FOLDER);
        }
        save(&file, &home)
            .map_err(|_| "Không lưu được cài đặt. Kiểm tra quyền ghi ~/.config/firstmate.")?;
        Some(home.clone())
    } else {
        if !validate(&home) {
            warnings.push(INVALID_FOLDER.to_owned());
        }
        None
    };
    let directories: Vec<_> = env::split_paths(&tool_path())
        .filter(|dir| dir.is_absolute())
        .collect();
    for name in TOOLS {
        if !directories.iter().any(|dir| executable(&dir.join(name))) {
            warnings.push(format!(
                "Không tìm thấy {name}. Kiểm tra cài đặt và PATH của ứng dụng."
            ));
        }
    }
    let summary = home.join(SUMMARY);
    if !summary.is_file() || File::open(summary).is_err() {
        warnings.push(format!(
            "Mở Firstmate và kiểm tra quyền đọc {SUMMARY} để xem phiên."
        ));
    }
    Ok(Check {
        selected,
        warnings,
        usage: None,
    })
}

pub struct Settings {
    storage: PathBuf,
    usage: Option<Usage>,
    home: PathBuf,
    preference: Option<PathBuf>,
    candidate: Option<PathBuf>,
    warnings: Vec<String>,
    error: Option<&'static str>,
    pending: Option<Receiver<Result<Check, &'static str>>>,
    checked: bool,
}

impl Default for Settings {
    fn default() -> Self {
        Self::load(
            &env::home_dir().unwrap_or_default(),
            env::var_os(OVERRIDE).map(PathBuf::from),
        )
    }
}

impl Settings {
    fn load(user: &Path, forced: Option<PathBuf>) -> Self {
        let preference = forced.is_none().then(|| user.join(PREFERENCE));
        let home = forced
            .or_else(|| preference_home(user, preference.as_ref()?))
            .unwrap_or_else(|| user.join(DEFAULT_HOME));
        Self {
            storage: user.join(ROOT),
            usage: None,
            home,
            preference,
            candidate: None,
            warnings: Vec::new(),
            error: None,
            pending: None,
            checked: false,
        }
    }

    pub fn invalidate_usage(&mut self) {
        self.checked = false;
    }

    pub fn storage(&self) -> &Path {
        &self.storage
    }

    pub fn home(&self) -> PathBuf {
        self.home.clone()
    }

    fn start(&mut self, ui: &Ui<'_>, choice: Option<PathBuf>) {
        let destination = choice.as_ref().and(self.preference.clone());
        let home = choice.unwrap_or_else(|| self.home());
        let (send, receive) = mpsc::channel();
        let waker = ui.waker();
        self.pending = Some(receive);
        self.error = None;
        thread::spawn(move || {
            let result = check(home, destination).map(|mut report| {
                report.usage = usage();
                report
            });
            let _ = send.send(result);
            waker.wake();
        });
    }

    pub fn show(&mut self, ui: &mut Ui<'_>, machines: &[Machine], d1_ok: bool) -> bool {
        let mut refresh = false;
        if !self.checked && self.pending.is_none() {
            self.checked = true;
            self.start(ui, None);
        }
        if let Some(pending) = &self.pending {
            match pending.try_recv() {
                Ok(Ok(check)) => {
                    if let Some(home) = check.selected {
                        self.home = home;
                        refresh = true;
                    }
                    self.usage = check.usage;
                    self.warnings = check.warnings;
                    self.pending = None;
                }
                Err(TryRecvError::Empty) => {}
                failure => {
                    self.error = Some(match failure {
                        Ok(Err(message)) => message,
                        _ => "Kiểm tra bị gián đoạn. Hãy thử lại.",
                    });
                    self.pending = None;
                }
            }
        }
        match ui.file_dialog_outcome(PICK_HOME) {
            Some(FileDialogOutcome::Chosen([path])) => self.candidate = Some(path.clone()),
            Some(FileDialogOutcome::Unavailable) => {
                self.error = Some("Không mở được hộp chọn thư mục. Hãy thử lại từ Finder.")
            }
            _ => {}
        }
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().items_center().children(|ui| {
                ui.text("Thư mục Firstmate").font_semibold().text_size(CARD_SIZE);
                ui.spacer();
                if self.preference.is_some() && self.candidate.is_none() && ui.button("Chọn thư mục…").outline().disabled(self.pending.is_some()).clicked() {
                    ui.show_file_dialog(PICK_HOME, FileDialog::open_folder().title("Chọn thư mục Firstmate"));
                }
            });
            ui.text(self.home.display()).mono().selectable();
            if self.preference.is_none() {
                ui.text("Đang dùng FM_HOME. Bỏ biến này và mở lại ứng dụng để chọn thư mục khác.").muted();
            }
            if let Some(path) = &self.candidate {
                ui.alert("Ứng dụng sẽ chạy script trong thư mục này bằng quyền của bạn. Chỉ tiếp tục nếu tin tưởng nguồn.").warning();
                ui.text(path.display()).mono().selectable();
                ui.row().gap(SMALL).children(|ui| {
                    if ui.button("Tin tưởng và sử dụng").primary().clicked() {
                        let choice = self.candidate.take();
                        self.start(ui, choice);
                    }
                    if ui.button("Hủy").outline().clicked() {
                        self.candidate = None;
                    }
                });
            }
            if let Some(message) = self.error {
                ui.alert(message).danger();
            }
        });
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().items_center().children(|ui| {
                ui.text("Cache PR").font_semibold().text_size(CARD_SIZE);
                ui.spacer();
                if ui
                    .button("Đo lại")
                    .outline()
                    .disabled(self.pending.is_some())
                    .clicked()
                {
                    self.start(ui, None);
                }
            });
            if let Some(usage) = &self.usage {
                ui.row().items_center().gap(SMALL).children(|ui| {
                    ui.text(bytes(usage.size))
                        .font_semibold()
                        .text_size(CARD_SIZE);
                    ui.text(format!("/ {}  ·  {} tệp", bytes(usage.limit), usage.count))
                        .muted();
                });
            } else if self.pending.is_none() {
                ui.alert(STORAGE_ERROR).warning();
            }
            if self.pending.is_some() {
                ui.text("Đang đo dung lượng…").muted();
            }
            ui.text(format!("Dữ liệu ứng dụng  ·  {}", self.storage.display()))
                .mono()
                .selectable();
        });
        ui.card().w_fill().gap(GAP).children(|ui| {
            ui.row().w_fill().items_center().children(|ui| {
                ui.text("Kiểm tra kết nối").font_semibold().text_size(CARD_SIZE);
                ui.spacer();
                if ui.button("Kiểm tra lại").outline().disabled(self.pending.is_some() || self.candidate.is_some()).clicked() {
                    self.start(ui, None);
                    refresh = true;
                }
            });
            if self.pending.is_some() {
                ui.text("Đang kiểm tra thư mục và công cụ…").muted();
            } else if self.warnings.is_empty() {
                ui.badge("Đọc được thư mục và tìm thấy các công cụ").success();
            }
            for issue in &self.warnings {
                ui.alert(issue).warning();
            }
            if d1_ok {
                ui.badge("Cloudflare D1 đã kết nối").success();
            } else {
                ui.alert("Không đọc được D1. Kiểm tra đăng nhập Wrangler và quyền truy cập database, rồi kiểm tra lại. Các phiên vẫn đọc từ Firstmate.").warning();
            }
            let mut remotes = machines.iter().filter(|m| m.home != PRIMARY).peekable();
            if remotes.peek().is_none() {
                ui.text("Chưa có dữ liệu SSH. Kiểm tra đăng ký máy trong data/secondmates.md.").muted();
            }
            for remote in remotes {
                ui.row().w_fill().gap(SMALL).items_center().children(|ui| {
                    ui.text(&remote.home).font_medium();
                    if remote.online {
                        ui.badge("SSH đã kết nối").success();
                    } else {
                        ui.badge("Chưa kết nối").warning();
                        ui.text("Kiểm tra SSH và phiên Firstmate trên máy đích, rồi thử lại.").muted();
                    }
                });
            }
        });
        refresh
    }
}

#[cfg(test)]
pub fn fixture() -> Settings {
    let mut settings = Settings::load(Path::new("/Users/demo"), None);
    settings.checked = true;
    settings.usage = Some(Usage {
        size: 3_768_320,
        limit: 24 * MIB,
        count: 8,
    });
    settings
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formats_empty_small_and_large_cache_sizes() {
        assert_eq!(bytes(0), "0 B");
        assert_eq!(bytes(1536), "1.5 KiB");
        assert_eq!(bytes(1024 * 1024), "1 MiB");
    }

    #[test]
    fn copies_existing_preference_once_and_rejects_symlinks() {
        let base = env::temp_dir().join(format!("fm-legacy-settings-{}", std::process::id()));
        fs::create_dir(&base).unwrap();
        let base = base.canonicalize().unwrap();
        let old = base.join(LEGACY);
        fs::create_dir_all(old.parent().unwrap()).unwrap();
        fs::write(&old, "/first").unwrap();
        let current = base.join(PREFERENCE);
        assert_eq!(Settings::load(&base, None).home(), Path::new("/first"));
        assert_eq!(fs::read_to_string(&current).unwrap(), "/first");
        fs::write(&old, "/second").unwrap();
        assert_eq!(Settings::load(&base, None).home(), Path::new("/first"));
        fs::remove_file(&current).unwrap();
        std::os::unix::fs::symlink(&old, &current).unwrap();
        assert!(save(&current, Path::new("/other")).is_err());
        assert_eq!(fs::read_to_string(old).unwrap(), "/second");
        fs::remove_dir_all(base).unwrap();
    }

    #[test]
    fn only_valid_home_is_saved_and_override_wins() {
        let base = env::temp_dir().join(format!("firstmate-settings-{}", std::process::id()));
        fs::create_dir(&base).unwrap();
        let base = base.canonicalize().unwrap();
        let file = base.join(PREFERENCE);
        let home = base.join("home with spaces");
        assert_eq!(Settings::load(&base, None).home(), base.join(DEFAULT_HOME));
        assert!(check(home.clone(), Some(file.clone())).is_err());
        assert!(!file.exists());
        fs::create_dir_all(home.join("bin")).unwrap();
        for name in SCRIPTS {
            let path = home.join(name);
            fs::write(&path, "").unwrap();
            fs::set_permissions(path, fs::Permissions::from_mode(0o700)).unwrap();
        }
        check(home.clone(), Some(file.clone())).unwrap();
        assert_eq!(Settings::load(&base, None).home(), home);
        assert_eq!(
            file.metadata().unwrap().permissions().mode() & 0o777,
            PRIVATE
        );
        let other = base.join("override");
        assert_eq!(Settings::load(&base, Some(other.clone())).home(), other);
        assert!(check(base.join("missing"), Some(file)).is_err());
        assert_eq!(Settings::load(&base, None).home(), home);
        fs::remove_dir_all(base).unwrap();
    }
}
