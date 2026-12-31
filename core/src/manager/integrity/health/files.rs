use super::*;
use sha1::Sha1;

#[derive(Default)]
struct Counts {
    missing: usize,
    changed: usize,
    blocked: usize,
    limited: bool,
}

impl Counts {
    fn report(self, audit: &mut Audit<'_>, java: bool) {
        let kind = if java {
            "Java"
        } else {
            "запуска Minecraft"
        };
        if self.missing + self.changed > 0 {
            audit.repair(
                if java {
                    "install.java_files"
                } else {
                    "install.launch_files"
                },
                &format!("Нужно восстановить файлы {kind}"),
                &format!(
                    "Не найдено файлов — {}. Файлов с другим размером или контрольной суммой — {}.",
                    self.missing, self.changed
                ),
            );
        }
        if self.blocked > 0 {
            audit.note(
                if java {
                    "install.java_access"
                } else {
                    "install.launch_access"
                },
                Severity::Error,
                &format!("Не удалось прочитать файлы {kind}"),
                &format!(
                    "Недоступных или перенаправленных файлов — {}.",
                    self.blocked
                ),
                ACCESS,
            );
        }
        if self.limited {
            audit.note(
                if java {
                    "install.java_limit"
                } else {
                    "install.launch_limit"
                },
                Severity::Unknown,
                &format!("Не все файлы {kind} проверены"),
                "Размер данных превышает предел локальной проверки.",
                REINSTALL,
            );
        }
    }
}

enum Failure {
    Missing,
    Changed,
    Blocked,
    Limit,
    Cancelled,
}

impl Audit<'_> {
    /// Hash with bounded memory. Keep the two small version descriptions
    /// only when their checksums match, avoiding a second read of mutable data.
    fn verify<D: Digest>(
        &mut self,
        path: &Path,
        expected: &str,
        size: Option<u64>,
        capture: bool,
    ) -> std::result::Result<Vec<u8>, Failure> {
        let len = regular(path)
            .map_err(|_| Failure::Blocked)?
            .ok_or(Failure::Missing)?;
        if size.is_some_and(|s| s != len) || (capture && len > 16 * 1024 * 1024) {
            return Err(Failure::Changed);
        }
        if len > 512 * 1024 * 1024 || len > self.remaining {
            return Err(Failure::Limit);
        }
        self.remaining -= len;
        let mut file = File::open(path).map_err(|_| Failure::Blocked)?;
        let mut digest = D::new();
        let mut count = 0;
        let mut bytes = Vec::new();
        loop {
            if self.stop.load(Ordering::Acquire) {
                return Err(Failure::Cancelled);
            }
            let n = file.read(&mut self.buffer).map_err(|_| Failure::Blocked)?;
            if n == 0 {
                break;
            }
            count += n as u64;
            if count > len {
                return Err(Failure::Changed);
            }
            digest.update(&self.buffer[..n]);
            if capture {
                bytes.extend_from_slice(&self.buffer[..n]);
            }
        }
        if count != len || hex::encode(digest.finalize()) != expected {
            return Err(Failure::Changed);
        }
        Ok(bytes)
    }

    fn file<D: Digest>(
        &mut self,
        counts: &mut Counts,
        path: &Path,
        hash: &str,
        size: Option<u64>,
        capture: bool,
    ) -> Result<Option<Vec<u8>>> {
        self.running()?;
        let verified = self.verify::<D>(path, hash, size, capture);
        match verified {
            Ok(bytes) => {
                self.checked += 1;
                return Ok(Some(bytes));
            }
            Err(Failure::Missing) => counts.missing += 1,
            Err(Failure::Changed) => {
                counts.changed += 1;
                self.checked += 1;
            }
            Err(Failure::Blocked) => counts.blocked += 1,
            Err(Failure::Limit) => counts.limited = true,
            Err(Failure::Cancelled) => self.running()?,
        }
        Ok(None)
    }

    pub(super) fn launch_files(&mut self, game: &Path, index: &Index) -> Result<()> {
        let r = &index.receipt;
        let base = version_json(&r.game);
        let target = version_json(&r.target);
        let mut meta = None;
        let mut invalid_meta = false;
        let mut counts = Counts::default();
        let total = index.files.len() as u64;
        let stage = "Проверяем файлы запуска";
        for (i, (name, hash)) in index.files.iter().enumerate() {
            (self.stage)(stage, i as u64, total);
            let capture = *name == base || *name == target;
            let Some(bytes) =
                self.file::<Sha256>(&mut counts, &game.join(name), hash, None, capture)?
            else {
                continue;
            };
            if capture {
                let v: Value = serde_json::from_slice(&bytes).unwrap_or_default();
                if *name == base {
                    invalid_meta |= v["id"] != r.game || v.get("inheritsFrom").is_some();
                    meta = Some(v);
                } else {
                    invalid_meta |= v["id"] != r.target
                        || v["inheritsFrom"] != r.game
                        || v.get("jar").is_some_and(|jar| jar != &r.game);
                }
            }
        }
        (self.stage)(stage, total, total);
        self.running()?;
        counts.report(self, false);
        if invalid_meta {
            self.repair(
                "install.metadata",
                "Не совпадают версии игры и загрузчика",
                "Описание клиента повреждено или загрузчик ссылается на другую версию Minecraft.",
            );
        }
        let natives = format!("versions/{}/natives", r.game);
        if !self.directory_ok(&game.join(&natives), |name, dir| {
            !dir && index.files.contains_key(&format!("{natives}/{name}"))
        })? {
            self.note("install.natives", Severity::Error, "Проверь системные библиотеки игры",
                "Каталог natives недоступен или содержит посторонние файлы.",
                "Закрой игру, проверь права и перенеси посторонние файлы из natives в резервную папку. Затем проверь файлы сборки.");
        }
        self.runtime(game, r, meta.as_ref())
    }

    fn runtime(&mut self, game: &Path, r: &Receipt, meta: Option<&Value>) -> Result<()> {
        self.running()?;
        // If the game metadata is damaged, the receipt can still select a
        // pinned component. No path from the receipt is opened directly.
        let fallback = serde_json::json!({"javaVersion": {
            "majorVersion": r.java_major, "component": r.java.split('/').nth(1)
        }});
        let Ok(runtime) = java::offline_runtime(meta.unwrap_or(&fallback)) else {
            self.repair(
                "install.java_version",
                "Не удалось определить Java",
                "Версия среды не поддерживается или нет проверенного описания Java.",
            );
            return Ok(());
        };
        let component = runtime.component;
        let prefix = format!("runtime/{component}/windows-x64/{component}");
        if r.java != format!("{prefix}/bin/java.exe") || r.java_major != runtime.major {
            self.repair(
                "install.java_mismatch",
                "Неверная среда Java",
                "Параметры установленной Java расходятся с требованиями Minecraft.",
            );
            return Ok(());
        }
        let root = game.join(prefix);
        let stage = "Проверяем встроенную Java";
        let total = runtime.files.len() as u64;
        let mut counts = Counts::default();
        for (i, (name, (size, hash))) in runtime.files.iter().enumerate() {
            (self.stage)(stage, i as u64, total);
            self.file::<Sha1>(&mut counts, &root.join(name), hash, Some(*size), false)?;
        }
        counts.report(self, true);
        for dir in &runtime.directories {
            let folder = if dir.is_empty() {
                root.clone()
            } else {
                root.join(dir)
            };
            if !self.directory_ok(&folder, |entry, is_dir| {
                let name = if dir.is_empty() {
                    entry.to_owned()
                } else {
                    format!("{dir}/{entry}")
                };
                if is_dir {
                    runtime.directories.contains(&name)
                } else {
                    runtime.files.contains_key(&name)
                }
            })? {
                self.note("install.java_directory", Severity::Error, "Проверь каталог Java",
                    "В составе Java есть посторонние файлы или нет доступа к каталогу.",
                    "Проверь права доступа. Перенеси посторонние файлы из каталога Java в резервную папку и повтори проверку.");
                break;
            }
        }
        (self.stage)(stage, total, total);
        Ok(())
    }

    // Mirror launcher rejection of unexpected DLLs, without traversing
    // unknown subdirectories or opening arbitrary files in the game tree.
    fn directory_ok(&self, path: &Path, allowed: impl Fn(&str, bool) -> bool) -> Result<bool> {
        self.running()?;
        match directory(path) {
            Ok(false) => return Ok(true),
            Err(()) => return Ok(false),
            Ok(true) => {}
        }
        let Ok(entries) = fs::read_dir(path) else {
            return Ok(false);
        };
        for (i, entry) in entries.enumerate() {
            self.running()?;
            if i >= 4096 {
                return Ok(false);
            }
            let Ok(entry) = entry else { return Ok(false) };
            let Ok(name) = entry.file_name().into_string() else {
                return Ok(false);
            };
            let Ok(m) = entry.metadata() else {
                return Ok(false);
            };
            if linked(&m)
                || !(m.is_dir() || m.is_file())
                || !(allowed(&name, m.is_dir()) || m.is_file() && name.ends_with(".part"))
            {
                return Ok(false);
            }
        }
        Ok(true)
    }
}
