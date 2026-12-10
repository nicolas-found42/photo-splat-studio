use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

const MINIMUM_VERSION: (u32, u32, u32) = (5, 3, 1);
const VERSION_TIMEOUT: Duration = Duration::from_secs(4);

pub fn selected(config_dir: &Path) -> Result<PathBuf, String> {
    if let Ok(preference) = fs::read_to_string(config_dir.join("blender-path.txt")) {
        let binary = executable(Path::new(&preference)).ok_or_else(|| {
            "The saved Blender location is unavailable. Choose Blender again.".to_owned()
        })?;
        return checked(binary);
    }
    find_compatible(installed_candidates())
}

fn find_compatible(candidates: Vec<PathBuf>) -> Result<PathBuf, String> {
    let mut diagnostic = None;
    for candidate in candidates {
        let Some(binary) = executable(&candidate) else {
            continue;
        };
        match checked(binary) {
            Ok(binary) => return Ok(binary),
            Err(error) => {
                diagnostic.get_or_insert(error);
            }
        }
    }
    Err(diagnostic.unwrap_or_else(|| {
        "Blender could not be found. Install Blender 5.3.1 or later, or choose its location.".into()
    }))
}

fn checked(binary: PathBuf) -> Result<PathBuf, String> {
    let output = read_version(&binary).map_err(|error| {
        format!("Could not check the Blender version. {error} Choose a Blender 5.3.1 or later installation.")
    })?;
    let (version, components) = parse_version(&output).ok_or_else(|| {
        "Could not identify the Blender version. Choose Blender 5.3.1 or later.".to_owned()
    })?;
    if components < MINIMUM_VERSION {
        return Err(format!(
            "Found Blender {version}. Photo Splat Studio requires Blender 5.3.1 or later. Choose a compatible Blender location."
        ));
    }
    Ok(binary)
}

fn parse_version(output: &str) -> Option<(&str, (u32, u32, u32))> {
    let version = output.lines().find_map(|line| {
        line.trim()
            .strip_prefix("Blender ")?
            .split_whitespace()
            .next()
    })?;
    let mut numbers = version.split('.');
    let major = numbers.next()?.parse().ok()?;
    let minor = numbers.next()?.parse().ok()?;
    let patch = numbers.next().unwrap_or("0").parse().ok()?;
    Some((version, (major, minor, patch)))
}

fn read_version(binary: &Path) -> std::io::Result<String> {
    let mut command = Command::new(binary);
    command
        .arg("--version")
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x08000000;
        command.creation_flags(CREATE_NO_WINDOW);
    }

    let mut child = command.spawn()?;
    let deadline = Instant::now() + VERSION_TIMEOUT;
    loop {
        if let Some(status) = child.try_wait()? {
            if !status.success() {
                return Err(std::io::Error::other("Blender did not return its version."));
            }
            let output = child.wait_with_output()?;
            return Ok(String::from_utf8_lossy(&output.stdout).into_owned());
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err(std::io::Error::new(
                std::io::ErrorKind::TimedOut,
                "Blender took too long to return its version.",
            ));
        }
        thread::sleep(Duration::from_millis(25));
    }
}

pub fn save_selection(config_dir: &Path, path: &Path) -> Result<String, String> {
    let binary = executable(path)
        .ok_or_else(|| "Choose the Blender application or executable.".to_owned())?;
    let binary = checked(binary)?;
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_numeric_minor_versions_and_lts_labels() {
        assert_eq!(
            parse_version("Blender 5.2.2 LTS\n\tdate: today"),
            Some(("5.2.2", (5, 2, 2)))
        );
        assert_eq!(
            parse_version("notice\nBlender 5.10.0\n"),
            Some(("5.10.0", (5, 10, 0)))
        );
        assert_eq!(
            parse_version("something other than a Blender version"),
            None
        );
    }

    #[cfg(unix)]
    #[test]
    fn discovery_skips_old_blender_and_reports_the_version_when_it_is_the_only_install() {
        use std::os::unix::fs::PermissionsExt;

        let root = tempfile::tempdir().unwrap();
        let write_version = |name: &str, version: &str| {
            let dir = root.path().join(name);
            fs::create_dir(&dir).unwrap();
            let binary = dir.join("Blender");
            fs::write(
                &binary,
                format!("#!/bin/sh\nprintf 'Blender {version}\\n'\n"),
            )
            .unwrap();
            fs::set_permissions(&binary, fs::Permissions::from_mode(0o700)).unwrap();
            binary
        };
        let outdated = write_version("old", "5.3.0");
        let compatible = write_version("current", "5.3.1");
        let diagnostic = find_compatible(vec![outdated.clone()]).unwrap_err();
        assert!(diagnostic.contains("Found Blender 5.3.0"));
        assert!(diagnostic.contains("Choose a compatible Blender location"));
        assert_eq!(
            find_compatible(vec![outdated, compatible.clone()]).unwrap(),
            compatible
        );
    }
}
