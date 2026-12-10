use std::{
    fs, io,
    path::{Path, PathBuf},
    time::UNIX_EPOCH,
};

pub fn persistent_resources(resources: &Path) -> io::Result<PathBuf> {
    let image = std::env::var_os("APPIMAGE").map(PathBuf::from);
    if image.is_none()
        && tauri::utils::platform::bundle_type() != Some(tauri::utils::config::BundleType::AppImage)
    {
        return Ok(resources.to_path_buf());
    }

    let data = std::env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .filter(|path| path.is_absolute())
        .or_else(|| std::env::var_os("HOME").map(|home| PathBuf::from(home).join(".local/share")))
        .ok_or_else(|| io::Error::other("No local application data folder is available."))?;
    let base = data.join("PhotoSplatStudio").join("installed-resources");
    fs::create_dir_all(&base)?;
    let version = env!("CARGO_PKG_VERSION");
    let revision = image
        .and_then(|path| fs::metadata(path).ok())
        .and_then(|metadata| {
            let modified = metadata.modified().ok()?.duration_since(UNIX_EPOCH).ok()?;
            Some(format!(
                "{version}-{}-{}",
                metadata.len(),
                modified.as_nanos()
            ))
        })
        .unwrap_or_else(|| version.to_owned());
    let destination = base.join(revision);
    if destination.is_dir() {
        return Ok(destination);
    }

    let staging = tempfile::Builder::new()
        .prefix(".install-")
        .tempdir_in(base)?;
    let root = resources.canonicalize()?;
    for name in ["runtime", "blender_extension"] {
        copy_tree(&root, &root.join(name), &staging.path().join(name))?;
    }
    match fs::rename(staging.path(), &destination) {
        Ok(()) => Ok(destination),
        Err(_) if destination.is_dir() => Ok(destination),
        Err(error) => Err(error),
    }
}

fn copy_tree(root: &Path, source: &Path, destination: &Path) -> io::Result<()> {
    let kind = fs::symlink_metadata(source)?.file_type();
    if kind.is_symlink() {
        let link = fs::read_link(source)?;
        if link.is_absolute() || !source.canonicalize()?.starts_with(root) {
            return Err(io::Error::other(
                "The bundled runtime contains an unsafe link.",
            ));
        }
        return std::os::unix::fs::symlink(link, destination);
    }
    if kind.is_file() {
        fs::copy(source, destination)?;
        return Ok(());
    }
    if !kind.is_dir() {
        return Err(io::Error::other(
            "The bundled runtime contains an unexpected file.",
        ));
    }
    fs::create_dir(destination)?;
    for entry in fs::read_dir(source)? {
        let entry = entry?;
        copy_tree(root, &entry.path(), &destination.join(entry.file_name()))?;
    }
    Ok(())
}
