use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::OnceLock,
};

use serde_json::{json, Value};

const ACTIONS: &[&str] = &[
    "info", "health", "list", "submit", "get", "cancel", "retry", "sources",
];
const WORKER_PROTOCOL: u64 = 1;
const MAX_REQUEST_BYTES: usize = 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 32 * 1024 * 1024;

pub struct Worker {
    resources: PathBuf,
    data_root: OnceLock<PathBuf>,
    #[cfg(target_os = "linux")]
    persistent_resources: OnceLock<Result<PathBuf, String>>,
}

impl Worker {
    pub fn new(resources: PathBuf) -> Self {
        Self {
            resources,
            data_root: OnceLock::new(),
            #[cfg(target_os = "linux")]
            persistent_resources: OnceLock::new(),
        }
    }

    pub fn resource(&self, relative: &str) -> Result<PathBuf, String> {
        #[cfg(target_os = "linux")]
        let resources = self
            .persistent_resources
            .get_or_init(|| {
                crate::appimage::persistent_resources(&self.resources)
                    .map_err(|error| format!("Could not prepare local app resources. {error}"))
            })
            .as_ref()
            .map_err(Clone::clone)?;
        #[cfg(not(target_os = "linux"))]
        let resources = &self.resources;
        let root = resources
            .canonicalize()
            .map_err(|_| "App resources are missing. Reinstall Photo Splat Studio.".to_owned())?;
        let path = root.join(relative).canonicalize().map_err(|_| {
            "A required app resource is missing. Reinstall Photo Splat Studio.".to_owned()
        })?;
        if !path.starts_with(root) || !path.is_file() {
            return Err("The required resource is outside the installed app.".into());
        }
        Ok(path)
    }

    pub fn binary(&self) -> Result<PathBuf, String> {
        const NAME: &str = if cfg!(windows) {
            "runtime/photo-splat-worker.exe"
        } else {
            "runtime/photo-splat-worker"
        };
        self.resource(NAME).map_err(|_| {
            "The reconstruction worker is missing. Reinstall Photo Splat Studio.".to_owned()
        })
    }

    pub fn execute(&self, action: &str, payload: Value) -> Result<Value, String> {
        if !ACTIONS.contains(&action) {
            return Err("Unknown worker action.".into());
        }
        if !payload.is_object() {
            return Err("Worker requests must contain a JSON object.".into());
        }
        let request = serde_json::to_vec(&payload).map_err(|error| error.to_string())?;
        if request.len() > MAX_REQUEST_BYTES {
            return Err("The reconstruction request is too large.".into());
        }

        let binary = self.binary()?;
        let mut command = Command::new(&binary);
        command
            .arg(action)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x08000000;
            command.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = command
            .spawn()
            .map_err(|error| format!("Could not start the reconstruction worker. {error}"))?;
        let input_result = child
            .stdin
            .take()
            .ok_or_else(|| "Could not open the worker input.".to_owned())
            .and_then(|mut stdin| stdin.write_all(&request).map_err(|error| error.to_string()));
        let output = child
            .wait_with_output()
            .map_err(|error| format!("Could not read the worker response. {error}"))?;

        if output.stdout.len() > MAX_RESPONSE_BYTES {
            return Err("The reconstruction worker returned too much data.".into());
        }
        let response: Value = serde_json::from_slice(&output.stdout)
            .map_err(|_| "The reconstruction worker did not return valid JSON.".to_owned())?;
        if let Some(error) = response.get("error").and_then(Value::as_str) {
            return Err(error.to_owned());
        }
        if !output.status.success() {
            return Err("The reconstruction worker stopped unexpectedly.".into());
        }
        input_result?;
        if action == "info" {
            if response.get("protocol").and_then(Value::as_u64) != Some(WORKER_PROTOCOL) {
                return Err(
                    "The worker version does not match this app. Reinstall Photo Splat Studio."
                        .into(),
                );
            }
            let value = response
                .get("data_root")
                .and_then(Value::as_str)
                .ok_or_else(|| "The worker did not identify its local library.".to_owned())?;
            let path = canonical_absolute(Path::new(value))?;
            if !path.is_dir() {
                return Err("The worker library is unavailable.".into());
            }
            let _ = self.data_root.set(path);
        }
        Ok(response)
    }

    pub fn completed_job(&self, id: &str) -> Result<Value, String> {
        let response = self.execute("get", json!({ "id": id }))?;
        let job = response
            .get("job")
            .ok_or_else(|| "The worker did not return a job.".to_owned())?;
        if job.get("id").and_then(Value::as_str) != Some(id) {
            return Err("The worker returned a different job.".into());
        }
        if job.get("status").and_then(Value::as_str) != Some("succeeded") {
            return Err("Wait for the reconstruction to finish.".into());
        }
        Ok(job.clone())
    }

    pub fn job_file(&self, id: &str, value: &str) -> Result<PathBuf, String> {
        if id.len() != 36 || !id.bytes().all(|b| b.is_ascii_hexdigit() || b == b'-') {
            return Err("Invalid job ID.".into());
        }
        if self.data_root.get().is_none() {
            self.execute("info", json!({}))?;
        }
        let root = self
            .data_root
            .get()
            .ok_or_else(|| "The worker library is unavailable.".to_owned())?;
        let expected = root.join("jobs").join(id);
        let job = expected
            .canonicalize()
            .map_err(|_| "The job folder is unavailable.".to_owned())?;
        let file = canonical_absolute(Path::new(value))?;
        if job != expected || !file.starts_with(job) || !file.is_file() {
            return Err("The file is outside this job's result folder.".into());
        }
        Ok(file)
    }
}

fn canonical_absolute(path: &Path) -> Result<PathBuf, String> {
    if !path.is_absolute() {
        return Err("The worker returned a relative path.".into());
    }
    fs::canonicalize(path).map_err(|_| "The worker file is no longer available.".into())
}
