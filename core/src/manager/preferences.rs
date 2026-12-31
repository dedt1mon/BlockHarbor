use super::*;
use uuid::Builder;

const PLAYER: &str = "bh4:player";
#[derive(Deserialize, Serialize, Clone)]
#[serde(rename_all = "camelCase")]
pub(super) struct Player {
    pub nickname: String,
    pub memory_mb: u32,
}

// Dev 18 reads these same settings and rejects zero, fractional GiB and
// values over 8 GiB. Keep an immediately usable memoryMb in the same JSON
// record. Only a newer launcher reads the optional request (zero = auto).
// Saving from Dev 18 naturally drops the request and wins on re-upgrade.
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase")]
struct StoredPlayer {
    #[serde(flatten)]
    player: Player,
    #[serde(skip_serializing_if = "Option::is_none")]
    requested_memory_mb: Option<u32>,
}

// Windows reports SMBIOS installed KiB separately from usable memory.
// Keep the selector stable across starts and across unrelated workloads.
// Leave room for rounding when persisting legacy preferences.
pub(super) const MAX_MB: u32 = (u32::MAX / 1024 - 1) * 1024;
fn ceiling(physical: u64) -> u32 {
    let gib = physical.saturating_add(1 << 29) >> 30;
    gib.clamp(1, u64::from(MAX_MB / 1024)) as u32 * 1024
}
pub(crate) fn maximum() -> u32 {
    static CAP: std::sync::OnceLock<u32> = std::sync::OnceLock::new();
    *CAP.get_or_init(detect_maximum)
}
fn detect_maximum() -> u32 {
    #[cfg(windows)]
    {
        use windows_sys::Win32::System::SystemInformation::{
            GetPhysicallyInstalledSystemMemory, GlobalMemoryStatusEx, MEMORYSTATUSEX,
        };
        let mut kib = 0u64;
        // SAFETY: a non-null writable u64 for the duration of the call.
        if unsafe { GetPhysicallyInstalledSystemMemory(&mut kib) } != 0 && kib > 0 {
            return ceiling(kib.saturating_mul(1024));
        }
        // SAFETY: this is an output-only C struct except for the required size.
        let mut info = MEMORYSTATUSEX {
            dwLength: std::mem::size_of::<MEMORYSTATUSEX>() as u32,
            ..Default::default()
        };
        if unsafe { GlobalMemoryStatusEx(&mut info) } != 0 {
            return ceiling(info.ullTotalPhys);
        }
    }
    #[cfg(target_os = "linux")]
    if let Some(kib) = std::fs::read_to_string("/proc/meminfo").ok().and_then(|s| {
        s.lines().find_map(|line| {
            line.strip_prefix("MemTotal:")?
                .split_whitespace()
                .next()?
                .parse::<u64>()
                .ok()
        })
    }) {
        return ceiling(kib.saturating_mul(1024));
    }
    // Unknown hardware. Do not offer arbitrarily large allocations.
    ceiling(6 << 30)
}
pub(super) fn recommended() -> u32 {
    // Keep at least 1 GiB for Windows on the automatic setting.
    maximum().saturating_sub(1024).clamp(1024, 6144)
}
impl Player {
    pub fn validate(&self, required: bool) -> Result<()> {
        if (required || !self.nickname.is_empty())
            && (!(3..=16).contains(&self.nickname.len())
                || !self
                    .nickname
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || c == b'_'))
        {
            return Err(
                "Для локального профиля введи ник из 3–16 латинских букв, цифр или знаков _."
                    .into(),
            );
        }
        if !(1024..=MAX_MB).contains(&self.memory_mb) || !self.memory_mb.is_multiple_of(256) {
            return Err("Проверь объём оперативной памяти для игры.".into());
        }
        Ok(())
    }
    pub(super) fn preference_json(&self, auto: bool) -> Result<String> {
        self.validate(false)?;
        let compatible = ((self.memory_mb + 512) / 1024).clamp(1, 8) * 1024;
        let requested = if auto { 0 } else { self.memory_mb };
        serde_json::to_string(&StoredPlayer {
            player: Self {
                nickname: self.nickname.clone(),
                memory_mb: compatible,
            },
            requested_memory_mb: (requested != compatible).then_some(requested),
        })
        .map_err(|_| "Не удалось сохранить параметры.".into())
    }
    pub(super) fn parse_preference(raw: &str, default_mb: u32) -> serde_json::Result<(Self, bool)> {
        let StoredPlayer {
            mut player,
            requested_memory_mb,
        } = serde_json::from_str(raw)?;
        let requested = requested_memory_mb.unwrap_or(player.memory_mb);
        let auto = requested == 0;
        player.memory_mb = if auto { default_mb } else { requested };
        Ok((player, auto))
    }
    pub fn read(data: &Path, default_mb: u32) -> Result<Self> {
        Self::resolved(data, default_mb).map(|p| p.0)
    }
    pub(super) fn resolved(data: &Path, default_mb: u32) -> Result<(Self, bool)> {
        Self::resolved_from(&profiles::open(data)?, default_mb)
    }
    pub(super) fn resolved_from(
        db: &rusqlite::Connection,
        default_mb: u32,
    ) -> Result<(Self, bool)> {
        let fallback = Self {
            nickname: String::new(),
            memory_mb: default_mb,
        };
        let Some(raw) = profiles::setting(db, PLAYER)? else {
            return Ok((fallback, true));
        };
        let (mut p, auto) = Self::parse_preference(&raw, default_mb).unwrap_or((fallback, true));
        p.validate(false)?;
        // A portable installation may have moved to a smaller computer.
        // Clamp at use time, without rewriting the original user settings.
        p.memory_mb = p.memory_mb.min(maximum());
        Ok((p, auto))
    }
    pub fn uuid(&self) -> String {
        use md5::{Digest, Md5};
        // Java UUID.nameUUIDFromBytes uses the bytes directly, with no namespace.
        let digest = Md5::digest(format!("OfflinePlayer:{}", self.nickname).as_bytes());
        Builder::from_md5_bytes(digest.into())
            .into_uuid()
            .simple()
            .to_string()
    }
}
/// Retain 3.0.1 overrides only until the user actually changes global RAM.
/// A rename of the player must not discard the imported settings.
pub(super) fn game_memory(data: &Path, id: &str, fallback: u32) -> Result<u32> {
    let value = profiles::load_key(data, &format!("bh4:legacyMemory:{id}"))?;
    Ok(match value.as_deref() {
        Some("auto") => recommended(),
        Some(raw) => raw.parse::<u32>().ok()
            .filter(|n| (1024..=32768).contains(n))
            .map(|n| n.min(maximum()))
            .unwrap_or(fallback),
        None => fallback,
    })
}

impl Manager {
    pub fn preferences(&self, nickname: String, memory_mb: u32) -> Result<Library> {
        if memory_mb > maximum() {
            return Err(format!("Для игры можно выделить до {} МБ.", maximum()));
        }
        let p = Player {
            nickname: nickname.trim().to_owned(),
            memory_mb: if memory_mb == 0 {
                self.recommended_mb
            } else {
                memory_mb
            },
        };
        let settings = p.preference_json(memory_mb == 0)?;
        {
            let job = self.job();
            if job.locks_settings() {
                return Err("Параметры нельзя изменить во время запуска или установки.".into());
            }
            if self.bridge().in_room()
                && p.nickname != Player::read(&self.data, self.recommended_mb)?.nickname
            {
                return Err("Перед сменой ника выйди из лобби Steam.".into());
            }
            let mut db = profiles::open(&self.data)?;
            let tx = db.transaction().map_err(|_| "Не удалось сохранить параметры игрока.")?;
            let (prior, automatic) = Player::resolved_from(&tx, self.recommended_mb)?;
            if automatic != (memory_mb == 0) || (!automatic && memory_mb != prior.memory_mb) {
                tx.execute("DELETE FROM settings WHERE key GLOB 'bh4:legacyMemory:*'", [])
                    .map_err(|_| "Не удалось обновить настройки памяти.")?;
            }
            profiles::set(&tx, PLAYER, &settings)?;
            tx.commit().map_err(|_| "Не удалось сохранить параметры игрока.")?;
        }
        self.library(None)
    }
    pub fn logs(&self, id: &str) -> Result<PathBuf> {
        let _guard = self.job();
        let p = profiles::get(&self.data, id)?;
        let path = self.data.join("instances").join(p.id).join("logs");
        ensure_real(&path)?;
        fs::create_dir_all(&path).map_err(disk)?;
        ensure_real(&path)?;
        Ok(path)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn java_offline_player_compatibility() {
        let mut p = Player {
            nickname: "Steve".into(),
            memory_mb: 2048,
        };
        assert_eq!(p.uuid(), "5627dd98e6be3c21b8a8e92344183641");
        for bad in ["", "а", "0123456789abcdef0", "-Xmx", "a b", "a/b", "abc\n"] {
            p.nickname = bad.into();
            assert!(p.validate(true).is_err())
        }
        p.nickname = "DedTimon_17".into();
        assert!(p.validate(true).is_ok());
        p.memory_mb = 8193;
        assert!(p.validate(false).is_err());
    }
    #[test]
    fn exact_memory_round_trips_with_dev18_compatible_settings() {
        for mb in (1024..=131072).step_by(256) {
            let player = Player {
                nickname: "Steve".into(),
                memory_mb: mb,
            };
            let raw = player.preference_json(false).unwrap();
            let legacy: Player = serde_json::from_str(&raw).unwrap();
            assert_eq!(legacy.nickname, "Steve");
            let expected = (1..=8)
                .rev()
                .map(|n| n * 1024u32)
                .min_by_key(|n| n.abs_diff(mb))
                .unwrap();
            assert_eq!(legacy.memory_mb, expected);
            let (new, auto) = Player::parse_preference(&raw, 1024).unwrap();
            assert!(!auto);
            assert_eq!(new.memory_mb, mb);
        }
    }
    #[test]
    fn auto_memory_recomputes_and_dev18_writes_override_new_preferences() {
        let temp = tempfile::tempdir().unwrap();
        let manager = Manager::open(temp.path().join("BlockHarbor-4")).unwrap();
        let data = &manager.data;
        for requested in [0, 1536, 9984].into_iter().filter(|n| *n <= maximum()) {
            let state = manager.preferences("Beacon".into(), requested).unwrap();
            assert_eq!(state.auto_memory, requested == 0);
            let raw = profiles::load_key(data, PLAYER).unwrap().unwrap();
            let mut legacy: Player = serde_json::from_str(&raw).unwrap();
            assert_eq!(legacy.nickname, "Beacon");
            assert_eq!(
                legacy.memory_mb,
                match requested {
                    0 => manager.recommended_mb,
                    1536 => 2048,
                    _ => 8192,
                }
            );
            let (new, auto) = Player::resolved(data, 3072).unwrap();
            assert_eq!(auto, requested == 0);
            assert_eq!(new.memory_mb, if auto { 3072 } else { requested });
            legacy.memory_mb = 5120;
            profiles::save_key(data, PLAYER, &serde_json::to_string(&legacy).unwrap()).unwrap();
            let (overridden, auto) = Player::resolved(data, 1024).unwrap();
            assert!(!auto);
            assert_eq!(overridden.memory_mb, 5120);
        }
        assert!(manager
            .preferences("Beacon".into(), maximum() + 1024)
            .is_err());
        assert_eq!(Player::read(data, 1024).unwrap().memory_mb, 5120);
    }
    #[test]
    fn recommends_bounded_memory() {
        assert_eq!(ceiling(0), 1024);
        assert_eq!(ceiling(4 << 30), 4096);
        assert_eq!(ceiling((8 << 30) - 1), 8192);
        assert_eq!(ceiling(16 << 30), 16384);
        assert_eq!(ceiling(32 << 30), 32768);
        assert_eq!(ceiling(64 << 30), 65536);
        assert_eq!(ceiling((64 << 30) - (248 << 20)), 65536);
        assert_eq!(ceiling(128 << 30), 131072);
        assert_eq!(ceiling(512 << 30), 524288);
        assert_eq!(ceiling(u64::MAX), MAX_MB);
        assert_eq!(
            recommended(),
            maximum().saturating_sub(1024).clamp(1024, 6144)
        );
    }
    #[test]
    fn new_profile_uses_six_gib_when_available_and_rejects_oversized_heaps() {
        let tmp = tempfile::tempdir().unwrap();
        let manager = Manager::open(tmp.path().join("BlockHarbor-4")).unwrap();
        let state = manager.library(None).unwrap();
        assert!(state.auto_memory);
        assert_eq!(state.memory_mb, recommended());
        assert!(manager
            .preferences("Beacon".into(), state.max_memory_mb + 1024)
            .is_err());
        assert_eq!(manager.library(None).unwrap().nickname, "");
    }
}
