use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
};

pub fn selected(config_dir: &Path) -> Result<PathBuf, String> {
    if let Ok(preference) = fs::read_to_string(config_dir.join("blender-path.txt")) {
        return executable(Path::new(&preference)).ok_or_else(|| {
            "The saved Blender location is unavailable. Choose Blender again.".to_owned()
        });
    }

    for path in installed_candidates() {
        if let Some(binary) = executable(&path) {
            return Ok(binary);
        }
    }

    Err("Blender could not be found. Install Blender 5.3 or choose its location.".into())
}

pub fn save_selection(config_dir: &Path, path: &Path) -> Result<String, String> {
    let binary = executable(path)
        .ok_or_else(|| "Choose the Blender application or executable.".to_owned())?;
    let value = binary
        .to_str()
        .ok_or_else(|| "This Blender path cannot be represented as text.".to_owned())?;
    fs::create_dir_all(config_dir)
        .and_then(|()| fs::write(config_dir.join("blender-path.txt"), value))
        .map_err(|error| format!("Could not save the Blender location. {error}"))?;
    Ok(value.to_owned())
}

fn executable(path: &Path) -> Option<PathBuf> {
    #[cfg(target_os = "macos")]
    let candidate = if path.extension().is_some_and(|value| value == "app") {
        path.join("Contents/MacOS/Blender")
    } else {
        path.to_path_buf()
    };
    #[cfg(not(target_os = "macos"))]
    let candidate = path.to_path_buf();

    let name = candidate.file_name()?.to_str()?;
    let valid_name = if cfg!(windows) {
        name.eq_ignore_ascii_case("blender.exe")
    } else {
        name.eq_ignore_ascii_case("blender")
    };
    if !candidate.is_absolute() || !valid_name || !candidate.is_file() {
        return None;
    }
    Some(candidate)
}

#[cfg(target_os = "macos")]
fn installed_candidates() -> Vec<PathBuf> {
    let mut folders = vec![PathBuf::from("/Applications")];
    if let Some(home) = std::env::var_os("HOME") {
        folders.push(PathBuf::from(home).join("Applications"));
    }
    application_candidates(folders, ".app")
}

#[cfg(windows)]
fn installed_candidates() -> Vec<PathBuf> {
    let folders = ["ProgramFiles", "ProgramW6432", "LOCALAPPDATA"]
        .into_iter()
        .filter_map(std::env::var_os)
        .map(|base| PathBuf::from(base).join("Blender Foundation"))
        .collect();
    application_candidates(folders, "")
        .into_iter()
        .map(|directory| directory.join("blender.exe"))
        .collect()
}

#[cfg(any(target_os = "macos", windows))]
fn application_candidates(folders: Vec<PathBuf>, suffix: &str) -> Vec<PathBuf> {
    let mut result = Vec::new();
    for folder in folders {
        result.push(folder.join(format!("Blender{suffix}")));
        let mut versioned: Vec<_> = fs::read_dir(folder)
            .into_iter()
            .flatten()
            .filter_map(Result::ok)
            .filter(|entry| {
                entry
                    .file_name()
                    .to_str()
                    .is_some_and(|name| name.starts_with("Blender ") && name.ends_with(suffix))
            })
            .map(|entry| entry.path())
            .collect();
        versioned.sort_unstable_by(|left, right| right.cmp(left));
        result.extend(versioned);
    }
    result
}

#[cfg(target_os = "linux")]
fn installed_candidates() -> Vec<PathBuf> {
    [
        "/usr/bin/blender",
        "/usr/local/bin/blender",
        "/snap/bin/blender",
    ]
    .into_iter()
    .map(PathBuf::from)
    .collect()
}

pub fn open(binary: &Path, script: &Path, worker: &Path, id: &str) -> Result<(), String> {
    launch(
        Command::new(binary)
            .arg("--python")
            .arg(script)
            .arg("--")
            .arg(worker)
            .arg(id),
    )
    .map_err(|error| format!("Could not open Blender. {error}"))
}

pub fn show_directory(path: &Path) -> Result<(), String> {
    #[cfg(target_os = "macos")]
    let mut command = Command::new("/usr/bin/open");
    #[cfg(target_os = "linux")]
    let mut command = Command::new("xdg-open");
    #[cfg(windows)]
    let mut command = Command::new(
        PathBuf::from(std::env::var_os("WINDIR").unwrap_or_else(|| "C:\\Windows".into()))
            .join("explorer.exe"),
    );
    launch(command.arg(path)).map_err(|error| format!("Could not open the result folder. {error}"))
}

fn launch(command: &mut Command) -> std::io::Result<()> {
    let mut child = command
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(Stdio::null())
        .spawn()?;
    std::thread::spawn(move || {
        let _ = child.wait();
    });
    Ok(())
}
