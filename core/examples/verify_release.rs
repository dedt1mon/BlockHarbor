use std::path::PathBuf;
fn main() -> Result<(), String> {
    let mut args = std::env::args_os().skip(1).map(PathBuf::from);
    let folder = args
        .next()
        .ok_or("Missing directory")?
        .canonicalize()
        .map_err(bh_core::disk)?;
    let bundle = args
        .next()
        .ok_or("Missing bundle")?
        .canonicalize()
        .map_err(bh_core::disk)?;
    bh_core::maintenance::verify_distribution(&folder, &bundle)?;
    println!("Tauri signatures and executable inventory OK");
    Ok(())
}
