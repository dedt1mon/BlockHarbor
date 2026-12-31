//! Pre-QuickPlay clients store the saved servers in an uncompressed Java NBT
//! list. Accept the vanilla layout only. Splice a new compound without
//! decoding or rewriting existing names, icons, settings or resource policies.
use super::*;

const LIMIT: usize = 4 * 1024 * 1024;
const INVALID: &str =
    "Не удалось безопасно дополнить servers.dat. Добавь сервер вручную в меню сетевой игры.";
const PREFIX: &[u8] = b"\x0a\0\0\x09\0\x07servers";
const EMPTY: &[u8] = b"\x0a\0\0\x09\0\x07servers\x0a\0\0\0\0\0";

fn read(path: &Path) -> Result<Option<Vec<u8>>> {
    ensure_real(path)?;
    match fs::symlink_metadata(path) {
        Ok(meta)
            if meta.is_file() && meta.len() <= LIMIT as u64 && profiles::one_link(path, &meta) =>
        {
            let mut bytes = Vec::new();
            File::open(path)
                .and_then(|f| f.take((LIMIT + 1) as u64).read_to_end(&mut bytes))
                .map_err(disk)?;
            if bytes.len() != meta.len() as usize {
                return Err(INVALID.into());
            }
            Ok(Some(bytes))
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        _ => Err(INVALID.into()),
    }
}

fn string<'a>(input: &mut &'a [u8]) -> Result<&'a [u8]> {
    let mut len = [0u8; 2];
    input.read_exact(&mut len).map_err(|_| INVALID)?;
    input
        .split_off(..u16::from_be_bytes(len) as usize)
        .ok_or_else(|| INVALID.into())
}
fn encode(buf: &mut Vec<u8>, name: &str, value: &str) {
    buf.push(8);
    for text in [name, value] {
        buf.extend((text.len() as u16).to_be_bytes());
        buf.extend(text.as_bytes());
    }
}

fn append(old: &[u8], target: &str) -> Result<Option<Vec<u8>>> {
    let mut input = old.strip_prefix(PREFIX).ok_or(INVALID)?;
    let kind = *input.split_off_first().ok_or(INVALID)?;
    let mut n = [0; 4];
    input.read_exact(&mut n).map_err(|_| INVALID)?;
    let count = u32::from_be_bytes(n);
    if count >= 4096 || !(kind == 10 || kind == 0 && count == 0) {
        return Err(INVALID.into());
    }
    let mut found = false;
    for _ in 0..count {
        let mut has_ip = false;
        loop {
            let tag = *input.split_off_first().ok_or(INVALID)?;
            if tag == 0 {
                break;
            }
            let key = string(&mut input)?;
            if key == b"ip" && (tag != 8 || has_ip) {
                return Err(INVALID.into());
            }
            match tag {
                1..=6 => {
                    input
                        .split_off(..[0, 1, 2, 4, 8, 4, 8][tag as usize])
                        .ok_or(INVALID)?;
                }
                8 => {
                    let value = string(&mut input)?;
                    if key == b"ip" {
                        has_ip = true;
                        found |= value
                            .strip_suffix(b":25565")
                            .unwrap_or(value)
                            .eq_ignore_ascii_case(
                                target.strip_suffix(":25565").unwrap_or(target).as_bytes(),
                            );
                    }
                }
                _ => return Err(INVALID.into()),
            }
        }
        if !has_ip {
            return Err(INVALID.into());
        }
    }
    if input != [0] {
        return Err(INVALID.into());
    }
    if found {
        return Ok(None);
    }
    if !target.is_ascii() || target.len() > 255 {
        return Err(INVALID.into());
    }
    let mut updated = old[..old.len() - 1].to_vec();
    updated[PREFIX.len()] = 10;
    updated[PREFIX.len() + 1..PREFIX.len() + 5].copy_from_slice(&(count + 1).to_be_bytes());
    encode(&mut updated, "name", target);
    encode(&mut updated, "ip", target);
    updated.extend([0, 0]);
    if updated.len() > LIMIT {
        return Err(INVALID.into());
    }
    Ok(Some(updated))
}

// Each previous list is recoverable under a content-addressed, profile-local
// backup. Never replace Minecraft's own servers.dat_old.
fn backup(root: &Path, old: &[u8]) -> Result<()> {
    let dir = root.join(".bh/server-list-backups");
    let path = dir.join(format!(
        "servers-{}.dat",
        hex::encode(sha2::Sha256::digest(old))
    ));
    if let Some(saved) = read(&path)? {
        return if saved == old {
            Ok(())
        } else {
            Err(INVALID.into())
        };
    }
    fs::create_dir_all(&dir).map_err(disk)?;
    let mut file = tempfile::NamedTempFile::new_in(&dir).map_err(disk)?;
    file.write_all(old).map_err(disk)?;
    file.as_file().sync_all().map_err(disk)?;
    file.persist_noclobber(path).map_err(|e| disk(e.error))?;
    Ok(())
}

pub(super) fn add(root: &Path, target: &str) -> Result<()> {
    let path = root.join("servers.dat");
    let old = read(&path)?;
    let Some(new) = append(old.as_deref().unwrap_or(EMPTY), target)? else {
        return Ok(());
    };
    if let Some(bytes) = &old {
        backup(root, bytes)?;
    }
    let mut file = tempfile::NamedTempFile::new_in(root).map_err(disk)?;
    file.write_all(&new).map_err(disk)?;
    file.as_file().sync_all().map_err(disk)?;
    if old != read(&path)? {
        return Err(INVALID.into());
    }
    if old.is_none() {
        file.persist_noclobber(path).map_err(|e| disk(e.error))?;
        Ok(())
    } else {
        crate::publish(file, &path)
    }
}
