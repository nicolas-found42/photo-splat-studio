#![cfg_attr(all(windows, not(debug_assertions)), windows_subsystem = "windows")]

#[cfg(target_os = "linux")]
mod appimage;
mod blender;
mod worker;

use std::{
    fs::File,
    io::{self, Read},
    sync::Arc,
};

use base64::{engine::general_purpose::STANDARD, Engine as _};
use serde_json::{json, Value};
use tauri::Manager;
use worker::Worker;

const MAX_THUMBNAIL_BYTES: u64 = 12 * 1024 * 1024;

#[tauri::command]
async fn worker(
    engine: tauri::State<'_, Arc<Worker>>,
    action: String,
    payload: Value,
) -> Result<Value, String> {
    let engine = Arc::clone(engine.inner());
    run_blocking(move || engine.execute(&action, payload)).await
}

#[tauri::command]
async fn pick_media(window: tauri::WebviewWindow) -> Result<Vec<String>, String> {
    let files = rfd::AsyncFileDialog::new()
        .set_title("Choose photos and videos")
        .set_parent(&window)
        .add_filter(
            "Photos and videos",
            &[
                "jpg", "jpeg", "png", "webp", "tif", "tiff", "bmp", "mp4", "mov", "m4v", "webm",
                "mkv", "avi",
            ],
        )
        .pick_files()
        .await
        .unwrap_or_default();

    files
        .iter()
        .map(|file| {
            let path = file.path();
            if !path.is_absolute() || !path.is_file() {
                return Err("A selected file is unavailable.".to_owned());
            }
            path.to_str()
                .map(str::to_owned)
                .ok_or_else(|| "A selected name cannot be represented as text.".to_owned())
        })
        .collect()
}

#[tauri::command]
async fn select_blender(window: tauri::WebviewWindow) -> Result<Option<String>, String> {
    let dialog = rfd::AsyncFileDialog::new()
        .set_title("Choose the Blender application")
        .set_parent(&window);
    #[cfg(target_os = "macos")]
    let dialog = dialog.set_directory("/Applications");
    #[cfg(windows)]
    let dialog = dialog.add_filter("Applications", &["exe"]);

    let Some(selected) = dialog.pick_file().await else {
        return Ok(None);
    };
    let config = window
        .path()
        .app_config_dir()
        .map_err(|error| error.to_string())?;
    run_blocking(move || blender::save_selection(&config, selected.path()))
        .await
        .map(Some)
}

#[tauri::command]
async fn open_blender(
    app: tauri::AppHandle,
    engine: tauri::State<'_, Arc<Worker>>,
    id: String,
) -> Result<(), String> {
    let config = app
        .path()
        .app_config_dir()
        .map_err(|error| error.to_string())?;
    let engine = Arc::clone(engine.inner());

    run_blocking(move || {
        let job = engine.completed_job(&id)?;
        let result = job
            .get("output_path")
            .and_then(Value::as_str)
            .ok_or_else(|| "This reconstruction has no result to import.".to_owned())?;
        engine.job_file(&id, result)?;
        let blender = blender::selected(&config)?;
        let script = engine.resource("blender_extension/open_job.py")?;
        engine.resource("blender_extension/job_bridge.py")?;
        blender::open(&blender, &script, &engine.binary()?, &id)
    })
    .await
}

#[tauri::command]
async fn show_output(engine: tauri::State<'_, Arc<Worker>>, id: String) -> Result<(), String> {
    let engine = Arc::clone(engine.inner());
    run_blocking(move || {
        let job = engine.completed_job(&id)?;
        let result = job
            .get("output_path")
            .and_then(Value::as_str)
            .ok_or_else(|| "This reconstruction has no result folder.".to_owned())?;
        let path = engine.job_file(&id, result)?;
        let directory = path
            .parent()
            .ok_or_else(|| "This reconstruction has no result folder.".to_owned())?;
        blender::show_directory(directory)
    })
    .await
}

#[tauri::command]
async fn thumbnail(
    engine: tauri::State<'_, Arc<Worker>>,
    id: String,
) -> Result<Option<String>, String> {
    let engine = Arc::clone(engine.inner());
    run_blocking(move || thumbnail_data(&engine, &id)).await
}

fn thumbnail_data(engine: &Worker, id: &str) -> Result<Option<String>, String> {
    let job = engine.completed_job(id)?;
    let Some(location) = job.get("thumbnail_path").and_then(Value::as_str) else {
        return Ok(None);
    };
    let path = engine.job_file(id, location)?;
    let mut bytes = Vec::new();
    File::open(path)
        .and_then(|file| file.take(MAX_THUMBNAIL_BYTES + 1).read_to_end(&mut bytes))
        .map_err(|_| "The preview image is unavailable.".to_owned())?;
    if bytes.len() as u64 > MAX_THUMBNAIL_BYTES {
        return Err("The preview image is too large.".into());
    }
    let mime = if bytes.starts_with(b"\x89PNG\r\n\x1a\n") {
        "image/png"
    } else if bytes.starts_with(b"\xff\xd8\xff") {
        "image/jpeg"
    } else if bytes.starts_with(b"RIFF") && bytes.get(8..12) == Some(b"WEBP") {
        "image/webp"
    } else {
        return Err("The preview image format is unsupported.".into());
    };
    Ok(Some(format!(
        "data:{mime};base64,{}",
        STANDARD.encode(bytes)
    )))
}

async fn run_blocking<T, F>(operation: F) -> Result<T, String>
where
    T: Send + 'static,
    F: FnOnce() -> Result<T, String> + Send + 'static,
{
    tauri::async_runtime::spawn_blocking(operation)
        .await
        .map_err(|error| error.to_string())?
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let context = tauri::generate_context!();
    let mut arguments = std::env::args().skip(1);
    if arguments.next().as_deref() == Some("--smoke") {
        let resources =
            tauri::utils::platform::resource_dir(context.package_info(), &Default::default())?;
        let engine = Worker::new(resources);
        let action = arguments.next();
        let result = if let Some(action) = action {
            let mut request = String::new();
            io::stdin().read_to_string(&mut request)?;
            let payload = if request.trim().is_empty() {
                json!({})
            } else {
                serde_json::from_str(&request)?
            };
            if action == "thumbnail" {
                let id = payload
                    .get("id")
                    .and_then(Value::as_str)
                    .ok_or("Missing job ID.")?;
                json!({ "thumbnail": thumbnail_data(&engine, id)? })
            } else {
                engine.execute(&action, payload)?
            }
        } else {
            engine.resource("blender_extension/open_job.py")?;
            engine.resource("blender_extension/job_bridge.py")?;
            engine.execute("info", json!({}))?
        };
        println!("{}", serde_json::to_string(&result)?);
        return Ok(());
    }

    tauri::Builder::default()
        .setup(|app| {
            let engine = Arc::new(Worker::new(app.path().resource_dir()?));
            app.manage(Arc::clone(&engine));
            tauri::async_runtime::spawn_blocking(move || {
                if let Err(error) = engine.execute("info", json!({})) {
                    eprintln!("Worker initialization failed: {error}");
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            worker,
            pick_media,
            select_blender,
            open_blender,
            show_output,
            thumbnail,
        ])
        .run(context)?;

    Ok(())
}
