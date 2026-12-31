use super::*;

#[test]
fn export_is_new_and_outside_launcher_data() {
    let dir = tempfile::tempdir().unwrap();
    for name in ["name", "name.json", "name.bhsync", "name.bhsync.json"] {
        assert_eq!(
            export_name(dir.path().join(name)),
            dir.path().join("name.bhsync.json")
        );
    }
    let data = dir.path().join("Данные");
    fs::create_dir(&data).unwrap();
    let path = dir.path().join("Вечер с друзьями.bhsync.JSON");
    let payload = br#"{"format":"blockharbor.sync"}"#;
    write_file(payload, &data, &path).unwrap();
    assert!(write_file(b"changed", &data, &path).is_err());
    assert_eq!(read_file(&path).unwrap(), payload);
    assert!(write_file(payload, &data, &data.join("sync.bhsync.json")).is_err());
    assert!(write_file(payload, &data, &dir.path().join("sync.json")).is_err());
    assert!(write_file(payload, &data, &dir.path().join("CON.bhsync.json")).is_err());
    assert!(write_file(payload, &data, Path::new("relative.bhsync.json")).is_err());
    assert!(write_file(
        &vec![0; MAX_BYTES + 1],
        &data,
        &dir.path().join("large.bhsync.json")
    )
    .is_err());
}

#[test]
fn import_honors_extension_and_length_before_reading() {
    let dir = tempfile::tempdir().unwrap();
    let wrong = dir.path().join("private.json");
    fs::write(&wrong, "data").unwrap();
    assert!(read_file(&wrong).is_err());
    let path = dir.path().join("sync.bhsync.json");
    let file = File::create(&path).unwrap();
    assert!(read_file(&path).is_err());
    file.set_len(MAX_BYTES as u64).unwrap();
    assert_eq!(read_file(&path).unwrap().len(), MAX_BYTES);
    file.set_len(MAX_BYTES as u64 + 1).unwrap();
    assert!(read_file(&path).is_err());
}

#[cfg(unix)]
#[test]
fn import_never_follows_links() {
    let dir = tempfile::tempdir().unwrap();
    let private = dir.path().join("private.json");
    fs::write(&private, "private").unwrap();
    let alias = dir.path().join("alias.bhsync.json");
    std::os::unix::fs::symlink(&private, &alias).unwrap();
    assert!(read_file(&alias).is_err());
    fs::remove_file(&alias).unwrap();
    fs::hard_link(&private, &alias).unwrap();
    assert!(read_file(&alias).is_err());
}
