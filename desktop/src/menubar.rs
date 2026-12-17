use crate::{MINI, Machine, PRIMARY, SHARED};
use std::sync::{
    OnceLock,
    atomic::{AtomicBool, Ordering},
};

static WAKE: OnceLock<cpui::Waker> = OnceLock::new();
static OPEN: AtomicBool = AtomicBool::new(false);
const PRIMARY_NAME: &str = "MacBook";
const MINI_NAME: &str = "Mini";
const SHARED_NAME: &str = "Techcoop";
const SEPARATOR: &str = "   ·   ";
const PREFIX: &str = "FM";
const WAIT: &str = "…";
const WARNING: &str = "⚠";
const READY: &str = "✓";
const CHECKING: &str = "Đang đọc";
const STALE: &str = "Dữ liệu cũ";
const OFFLINE: &str = "Mất kết nối";
const COORDINATOR: &str = "Điều phối";
const BLOCKED: &str = "Tạm chặn";
const AVAILABLE: &str = "Sẵn sàng";

pub fn reopen(waker: cpui::Waker) -> bool {
    WAKE.get_or_init(|| waker);
    OPEN.swap(false, Ordering::Relaxed)
}

#[derive(PartialEq)]
struct Menu {
    title: String,
    rows: Vec<String>,
}

fn menu(machines: &[Machine]) -> Menu {
    let mut online = 0;
    let mut warning = false;
    let mut checking = machines.is_empty();
    let mut rows = Vec::with_capacity(machines.len());
    for machine in machines {
        let name = match machine.home.as_str() {
            PRIMARY => PRIMARY_NAME,
            MINI => MINI_NAME,
            SHARED => SHARED_NAME,
            other => other,
        };
        let state = if machine.checked == 0 {
            checking = true;
            CHECKING
        } else if !machine.online {
            warning = true;
            OFFLINE
        } else if machine.stale() {
            warning = true;
            STALE
        } else {
            online += 1;
            if machine.maintenance {
                warning = true;
                crate::maintenance::BADGE
            } else if machine.home == PRIMARY {
                COORDINATOR
            } else if machine.verdict.admit {
                AVAILABLE
            } else {
                warning = true;
                BLOCKED
            }
        };
        let mut row = format!("{name}{SEPARATOR}{state}");
        if machine.maintenance && state != crate::maintenance::BADGE {
            row.push_str(&format!("{SEPARATOR}{}", crate::maintenance::BADGE));
        }
        if matches!(state, AVAILABLE | BLOCKED | COORDINATOR) {
            if state == AVAILABLE
                && let Some(free) = machine.verdict.free_lanes
            {
                row.push_str(&format!("{SEPARATOR}{free} chỗ trống"));
            }
            if let Some(ram) = machine.pressure.avail_gb {
                row.push_str(&format!("   ·   {ram:.1} GB RAM trống"));
            }
        }
        rows.push(row);
    }
    let signal = if warning {
        WARNING
    } else if checking {
        WAIT
    } else {
        READY
    };
    let title = format!("{PREFIX} {online}/{} {signal}", machines.len());
    Menu { title, rows }
}

pub fn sync(machines: &[Machine]) {
    let menu = menu(machines);
    #[cfg(all(target_os = "macos", not(test)))]
    native::sync(menu);
    #[cfg(any(not(target_os = "macos"), test))]
    drop(menu);
}

#[cfg(all(target_os = "macos", not(test)))]
mod native {
    use super::*;
    use std::{
        cell::RefCell,
        ffi::{CString, c_char},
    };
    const NUL: char = '\0';
    thread_local! {
        static LAST: RefCell<Option<Menu>> = const { RefCell::new(None) };
    }

    unsafe extern "C" {
        fn firstmate_sync_status(
            title: *const c_char,
            rows: *const *const c_char,
            count: usize,
            open: extern "C" fn(),
        );
    }

    extern "C" fn open() {
        OPEN.store(true, Ordering::Relaxed);
        if let Some(waker) = WAKE.get() {
            waker.wake();
        }
    }

    pub fn sync(menu: Menu) {
        if LAST.with_borrow(|last| last.as_ref() == Some(&menu)) {
            return;
        }
        let title = CString::new(menu.title.as_str()).unwrap();
        let rows: Vec<_> = menu
            .rows
            .iter()
            .map(|row| CString::new(row.replace(NUL, "")).unwrap())
            .collect();
        let pointers: Vec<_> = rows.iter().map(|row| row.as_ptr()).collect();
        unsafe { firstmate_sync_status(title.as_ptr(), pointers.as_ptr(), pointers.len(), open) }
        LAST.set(Some(menu));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn status_counts_fresh_hosts_and_hides_unconfirmed_capacity() {
        let mut mini = Machine {
            home: MINI.into(),
            ..Machine::default()
        };
        let summary = |m: &Machine| menu(std::slice::from_ref(m));
        assert_eq!(summary(&mini).title, "FM 0/1 …");
        mini.checked = crate::fleet::now();
        assert!(summary(&mini).rows[0].contains(OFFLINE));
        mini.online = true;
        mini.verdict.free_lanes = Some(2);
        assert_eq!(summary(&mini).title, "FM 1/1 ⚠");
        assert!(summary(&mini).rows[0].contains(BLOCKED));
        mini.verdict.admit = true;
        assert_eq!(summary(&mini).title, "FM 1/1 ✓");
        assert!(summary(&mini).rows[0].contains("2 chỗ trống"));
        mini.checked = 1;
        let stale = summary(&mini);
        assert_eq!(stale.title, "FM 0/1 ⚠");
        assert!(stale.rows[0].contains(STALE));
        assert!(!stale.rows[0].contains("chỗ trống"));
    }
}
