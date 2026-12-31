//! Opt-in local observation. Never connect, read game data or drive the UI.
use std::time::Duration;
type Result<T> = std::result::Result<T, &'static str>;
type Pair = (u32, u16, u16);

fn single(mut pairs: impl Iterator<Item = Pair>) -> Result<Pair> {
    let pair = pairs.next().ok_or("Нет соединения Minecraft с BlockHarbor Steam. Оба игрока должны уже находиться в одном мире.")?;
    if pairs.next().is_some() {
        return Err("Найдено несколько соединений. Для проверки оставьте в мире одного гостя.");
    }
    Ok(pair)
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum View {
    Open,
    Minimized,
    Hidden,
}
#[derive(Clone, Copy, Debug, PartialEq)]
enum Stage {
    Start,
    Ready,
    Hidden(Duration),
    Return,
    Restored(Duration),
    Passed,
}

impl Stage {
    fn step(self, now: Duration, view: View, same_pair: bool) -> Result<Self> {
        use Stage::*;
        use View::{Minimized, Open};
        if !same_pair {
            return Err("Исходное TCP-соединение исчезло или изменилось. Повтори проверку после входа в мир.");
        }
        Ok(match (self, view) {
            (Start, Open) => Ready,
            (Ready, View::Hidden) => Hidden(now),
            (Hidden(t), View::Hidden) if now.saturating_sub(t) >= Duration::from_secs(10) => Return,
            (Hidden(_), Open | Minimized) => Ready,
            (Return, Open) => Restored(now),
            (Restored(t), Open) if now.saturating_sub(t) >= Duration::from_secs(1) => Passed,
            (Restored(_), View::Hidden | Minimized) => Return,
            _ => self,
        })
    }
}

#[cfg(windows)]
pub(super) use native::run;

#[cfg(windows)]
mod native {
    use super::*;
    use std::{
        os::windows::{
            ffi::OsStringExt,
            io::{AsRawHandle, FromRawHandle, OwnedHandle},
        },
        path::PathBuf,
        time::Instant,
    };
    use windows_sys::Win32::{
        Foundation::{HWND, LPARAM, WAIT_TIMEOUT},
        System::Threading::{
            OpenProcess, QueryFullProcessImageNameW, WaitForSingleObject,
            PROCESS_QUERY_LIMITED_INFORMATION, PROCESS_SYNCHRONIZE,
        },
        UI::WindowsAndMessaging::{
            EnumWindows, GetClassNameW, GetWindowThreadProcessId, IsIconic, IsWindowVisible,
        },
    };
    const QUERY: &str = "Не удалось проверить окно или процесс. Запусти проверку из той же учётной записи Windows, что и лаунчер.";
    const TABLE: &str = "Не удалось прочитать состояние локального TCP-соединения.";
    #[derive(Default)]
    struct Windows {
        apps: Vec<HWND>,
        games: Vec<HWND>,
    }
    unsafe extern "system" fn visit(hwnd: HWND, param: LPARAM) -> i32 {
        // SAFETY: synchronous EnumWindows on the current thread. The buffer
        // has the supplied length and the caller retains the Windows value.
        let mut buf = [0u16; 80];
        let n = unsafe { GetClassNameW(hwnd, buf.as_mut_ptr(), 80) };
        let name = &buf[..n.max(0) as usize];
        let both = unsafe { &mut *(param as *mut Windows) };
        if name
            .iter()
            .copied()
            .eq("BlockHarbor.V4.Main".encode_utf16())
        {
            both.apps.push(hwnd);
        } else if ["GLFW30", "LWJGL"]
            .iter()
            .any(|s| name.iter().copied().eq(s.encode_utf16()))
            && unsafe { IsWindowVisible(hwnd) } != 0
        {
            both.games.push(hwnd);
        }
        1
    }
    fn pid(hwnd: HWND) -> Result<u32> {
        let mut pid = 0;
        // SAFETY: output lives through this synchronous call.
        if unsafe { GetWindowThreadProcessId(hwnd, &mut pid) } == 0 || pid == 0 {
            return Err(QUERY);
        }
        Ok(pid)
    }
    fn image(id: u32) -> Result<(OwnedHandle, PathBuf)> {
        // SAFETY: query and lifetime observation only. Own the non-null
        // handle until the test ends so a new process cannot reuse its PID.
        let raw = unsafe {
            OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_SYNCHRONIZE,
                0,
                id,
            )
        };
        if raw.is_null() {
            return Err(QUERY);
        }
        let handle = unsafe { OwnedHandle::from_raw_handle(raw) };
        let mut path = vec![0u16; 32768];
        let mut n = path.len() as u32;
        // SAFETY: writable UTF-16 buffer; n holds the capacity in code units.
        if unsafe { QueryFullProcessImageNameW(raw, 0, path.as_mut_ptr(), &mut n) } == 0 {
            return Err(QUERY);
        }
        Ok((
            handle,
            std::ffi::OsString::from_wide(&path[..n as usize]).into(),
        ))
    }
    fn view(hwnd: HWND) -> View {
        // SAFETY: borrowed top-level window. Neither query alters it.
        unsafe {
            if IsIconic(hwnd) != 0 {
                View::Minimized
            } else if IsWindowVisible(hwnd) != 0 {
                View::Open
            } else {
                View::Hidden
            }
        }
    }
    pub(crate) fn run() -> Result<()> {
        println!("Проверка локальной связи Minecraft и BlockHarbor Steam. Запустите её на обоих ПК после входа в мир. Оставьте игру открытой.");
        let mut windows = Windows::default();
        // SAFETY: the callback receives a valid mutable pointer synchronously.
        if unsafe { EnumWindows(Some(visit), std::ptr::addr_of_mut!(windows) as LPARAM) } == 0 {
            return Err(QUERY);
        }
        let &[app] = windows.apps.as_slice() else {
            return Err("Нужно одно открытое приложение BlockHarbor 4.");
        };
        let &[game] = windows.games.as_slice() else {
            return Err("Нужно одно запущенное окно Minecraft Java. Закрой другие игры с окнами GLFW или LWJGL.");
        };
        let app_id = pid(app)?;
        let game_id = pid(game)?;
        let (launcher, path) = image(app_id)?;
        let (java, game_path) = image(game_id)?;
        if !path
            .file_name()
            .is_some_and(|name| name.eq_ignore_ascii_case("BlockHarbor.exe"))
            || !game_path.file_name().is_some_and(|name| {
                name.eq_ignore_ascii_case("javaw.exe") || name.eq_ignore_ascii_case("java.exe")
            })
        {
            return Err(QUERY);
        }
        let expected = path.with_file_name("BlockHarbor-Steam.exe");
        let rows = || bh_tunnel::game_loopback_peers(game_id).ok_or(TABLE);
        let initial = single(
            rows()?
                .into_iter()
                .filter(|&(peer, _, _)| image(peer).is_ok_and(|(_, p)| p == expected)),
        )?;
        let (steam, peer_path) = image(initial.0)?;
        if peer_path != expected {
            return Err(QUERY);
        }
        let processes = [launcher, java, steam];
        let start = Instant::now();
        let mut last = start;
        let mut stage = Stage::Start;
        println!("Покажи лаунчер через Ctrl+Shift+B или через значок в трее.");
        while start.elapsed() < Duration::from_secs(120) {
            // SAFETY: these handles have SYNCHRONIZE access and remain owned.
            if pid(app)? != app_id
                || pid(game)? != game_id
                || processes
                    .iter()
                    .any(|p| unsafe { WaitForSingleObject(p.as_raw_handle(), 0) } != WAIT_TIMEOUT)
            {
                return Err("Окно или процесс изменился во время проверки.");
            }
            let pair = single(rows()?.into_iter().filter(|pair| pair.0 == initial.0))?;
            if last.elapsed() > Duration::from_secs(1) {
                return Err("Слишком большой перерыв между замерами. Повтори проверку.");
            }
            last = Instant::now();
            let next = stage.step(start.elapsed(), view(app), pair == initial)?;
            if next != stage {
                match next {
                    Stage::Ready=>println!("Сделай окно лаунчера активным и нажми Ctrl+Shift+B. Оставь его в трее до следующего сообщения."),
                    Stage::Hidden(_)=>println!("Окно скрыто. Подожди 10 секунд и продолжай играть."),
                    Stage::Return=>println!("Верни лаунчер на экран через Ctrl+Shift+B. Оставь его открытым."),
                    Stage::Passed=>{println!("PASS. При каждом замере до скрытия окна, в трее и после возврата сохранилось то же локальное TCP-соединение Minecraft и BlockHarbor Steam. Проверь результат на втором ПК и обмен сообщениями в игре.");return Ok(())}
                    _=>{}
                }
                stage = next;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        Err("Время вышло. Нужно показать окно, скрыть его в трей минимум на 10 секунд и снова показать. Обычное сворачивание не подходит.")
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_one_eligible_connection() {
        let p = (7, 2345, 6789);
        assert!(single(std::iter::empty()).is_err());
        assert_eq!(single([p].into_iter()), Ok(p));
        assert!(single([p, (7, 2345, 6790)].into_iter()).is_err());
    }
    #[test]
    fn only_continuous_hidden_interval_then_restore_passes() {
        let mut stage = Stage::Start;
        for (sec, view, expected) in [
            (0, View::Hidden, Stage::Start),
            (2, View::Open, Stage::Ready),
            (15, View::Minimized, Stage::Ready),
            (16, View::Hidden, Stage::Hidden(Duration::from_secs(16))),
            (24, View::Open, Stage::Ready),
            (25, View::Hidden, Stage::Hidden(Duration::from_secs(25))),
            (34, View::Hidden, Stage::Hidden(Duration::from_secs(25))),
            (35, View::Hidden, Stage::Return),
            (36, View::Minimized, Stage::Return),
            (37, View::Open, Stage::Restored(Duration::from_secs(37))),
            (38, View::Open, Stage::Passed),
        ] {
            stage = stage.step(Duration::from_secs(sec), view, true).unwrap();
            assert_eq!(stage, expected);
        }
    }
    #[test]
    fn replacement_is_never_a_pass() {
        for stage in [
            Stage::Start,
            Stage::Ready,
            Stage::Hidden(Duration::ZERO),
            Stage::Return,
            Stage::Restored(Duration::ZERO),
        ] {
            for view in [View::Open, View::Minimized, View::Hidden] {
                assert!(stage.step(Duration::from_secs(30), view, false).is_err());
            }
        }
    }
}
