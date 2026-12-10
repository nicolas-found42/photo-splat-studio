"use strict";

const get = (id) => document.getElementById(id);
const invoke = window.__TAURI__?.core?.invoke;
const composer = get("composer");
const picker = get("pick-media");
const submitButton = get("submit-job");
const notice = get("notice");
const thumbnails = new Map();
const pendingThumbnails = new Set();
const pendingJobs = new Set();
const blenderNeedsLocation = new Set();
const activeStatuses = new Set(["queued", "running"]);
const videoSuffix = /\.(?:mp4|mov|m4v|webm|mkv|avi)$/i;
const dateFormat = new Intl.DateTimeFormat(undefined, { year: "numeric", month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });

let media = [];
let jobs = [];
let studioJobId = null;
let historyJobId = null;
let page = "studio";
let loadingPicker = false;
let submitting = false;
let pendingRequest = null;
let refreshSequence = 0;
let refreshTimer;
let listError = "";
let listLoaded = !invoke;
let lastJobView = "";
let lastHistory = "";

function element(tag, className, ...contents) {
  const result = document.createElement(tag);
  if (className) result.className = className;
  result.append(...contents);
  return result;
}

function icon(name) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const use = document.createElementNS(ns, "use");
  svg.setAttribute("class", "icon");
  svg.setAttribute("aria-hidden", "true");
  use.setAttribute("href", "#i-" + name);
  svg.append(use);
  return svg;
}

function actionButton(text, glyph, handler, className = "secondary") {
  const button = element("button", "button " + className, icon(glyph), text);
  button.type = "button";
  button.dataset.action = text;
  button.addEventListener("click", handler);
  return button;
}

function errorText(error) {
  return error instanceof Error ? error.message
    : typeof error === "string" ? error
      : typeof error?.message === "string" ? error.message
        : "The operation could not be completed.";
}

function showNotice(message, error = false) {
  notice.textContent = message;
  notice.classList.toggle("is-error", error);
  notice.hidden = !message;
}

function desktop(command, args) {
  if (!invoke) throw new Error("Open Photo Splat Studio on your desktop to choose files and run reconstruction.");
  return invoke(command, args);
}

function worker(action, payload = {}) {
  return desktop("worker", { action, payload });
}

function fileName(path) {
  return path.split(/[\\/]/).filter(Boolean).pop() || path;
}

function requestId() {
  if (globalThis.crypto.randomUUID) return globalThis.crypto.randomUUID();
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 15) | 64;
  bytes[8] = (bytes[8] & 63) | 128;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

function countLabel(count, singular) {
  return count > 0 ? count + " " + singular + (count === 1 ? "" : "s") : "";
}

function mediaSummary(photoCount, videoCount) {
  return [countLabel(photoCount, "photo"), countLabel(videoCount, "video")].filter(Boolean).join(", ");
}

function captureAdvice(photoCount, videoCount) {
  if (videoCount) return "Move slowly through the scene or around the subject. Keep the camera steady and avoid zooming. Extra photos should overlap the video views.";
  if (photoCount === 1) return "One photo creates a limited-view preview. Add overlapping angles to reconstruct more of the scene.";
  if (photoCount === 2) return "Move the camera to a different position between shots. Two overlapping photos can build a limited 3D view.";
  if (photoCount > 2) return "Keep details visible in neighboring photos. Move to new positions and include every area you want to reconstruct.";
  return "Add overlapping photos or a steady video captured from different positions. One photo creates a limited-view preview.";
}

function renderForm() {
  const videoCount = media.filter((path) => videoSuffix.test(path)).length;
  const photoCount = media.length - videoCount;
  const singlePhoto = photoCount === 1 && !videoCount;
  picker.disabled = loadingPicker || submitting;
  submitButton.disabled = !media.length || submitting || loadingPicker;
  get("media-count").textContent = mediaSummary(photoCount, videoCount);
  get("media-count").hidden = !media.length;
  get("picker-label").textContent = loadingPicker ? "Opening file picker…" : media.length ? "Add files" : "Choose files";
  get("submit-label").textContent = submitting ? "Starting…" : singlePhoto ? "Create preview" : "Create splat";

  const capture = get("capture-note");
  capture.classList.toggle("limited", !videoCount && (photoCount === 1 || photoCount === 2));
  capture.textContent = captureAdvice(photoCount, videoCount);

  const list = get("media-list");
  list.hidden = !media.length;
  list.replaceChildren(...media.map((path, index) => {
    const filename = fileName(path);
    const type = videoSuffix.test(path) ? "Video" : "Photo";
    const name = element("span", "", filename);
    name.title = path;
    const remove = element("button", "icon-button", icon("close"));
    remove.type = "button";
    remove.disabled = submitting;
    remove.setAttribute("aria-label", "Remove " + filename);
    remove.addEventListener("click", () => {
      media.splice(index, 1);
      renderForm();
      (list.querySelectorAll("button")[index] || list.lastElementChild?.lastElementChild || picker).focus();
    });
    return element("li", "", name, element("small", "", type), remove);
  }));
}

async function addViews(job = null) {
  if (loadingPicker || submitting) return;
  loadingPicker = true;
  renderForm();
  showNotice("");
  try {
    const picked = await desktop("pick_media");
    if (Array.isArray(picked) && picked.length) {
      const original = job ? (await worker("sources", { id: job.id })).media : [];
      const combined = new Set([...(job ? original : media), ...picked.filter((path) => typeof path === "string" && path.length)]);
      if (job && media.some((path) => !combined.has(path))) {
        const dialog = get("replace-selection");
        dialog.returnValue = "keep";
        const confirmed = new Promise((resolve) => dialog.addEventListener("close", () => resolve(dialog.returnValue === "replace"), { once: true }));
        dialog.showModal();
        if (!await confirmed) return;
      }
      if (job) composer.elements.quality.value = job.quality;
      media = [...combined];
      if (job) selectPage("studio");
    }
  } catch (error) {
    showNotice(errorText(error), true);
  } finally {
    loadingPicker = false;
    renderForm();
    if (page === "studio") picker.focus();
  }
}

picker.addEventListener("click", () => addViews());

composer.addEventListener("change", () => renderForm());
composer.addEventListener("submit", async (event) => {
  event.preventDefault();
  if (submitting || !media.length) return;
  showNotice("");
  const data = new FormData(composer);
  const mediaKey = media.some((path) => videoSuffix.test(path)) ? "media" : "photos";
  const input = { [mediaKey]: [...media], quality: data.get("quality") };
  const signature = JSON.stringify(input);
  if (pendingRequest?.signature !== signature) pendingRequest = { signature, id: requestId() };
  const payload = { ...input, request_id: pendingRequest.id };
  submitting = true;
  renderForm();
  try {
    const result = await worker("submit", payload);
    if (!result?.job) throw new Error("The reconstruction worker did not return a job.");
    pendingRequest = null;
    media = [];
    studioJobId = result.job.id;
    historyJobId = result.job.id;
    rememberJob(result.job);
    get("job-preview").focus();
    void refresh();
  } catch (error) {
    showNotice(errorText(error), true);
  } finally {
    submitting = false;
    renderForm();
  }
});

const comparison = get("image-comparison");
const slider = get("comparison-slider");
slider.addEventListener("input", () => comparison.style.setProperty("--split", slider.value + "%"));

document.querySelectorAll("[data-example]").forEach((button) => {
  button.addEventListener("click", () => {
    comparison.dataset.mode = button.dataset.example;
    document.querySelectorAll("[data-example]").forEach((option) => {
      option.setAttribute("aria-pressed", String(option === button));
    });
  });
});

function selectPage(next, focusTitle = false) {
  page = next;
  const studio = page === "studio";
  get("studio-page").hidden = !studio;
  get("history-page").hidden = studio;
  for (const name of ["studio", "history"]) {
    const button = get("nav-" + name);
    if (name === page) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  showNotice("");
  renderJobs();
  if (focusTitle) {
    const title = get(page + "-title");
    title.tabIndex = -1;
    title.focus();
  }
  if (!studio) void refresh();
}

get("nav-studio").addEventListener("click", () => selectPage("studio"));
get("nav-history").addEventListener("click", () => selectPage("history"));
get("new-splat").addEventListener("click", () => {
  studioJobId = null;
  selectPage("studio", true);
});

function isVideoJob(job) {
  return job.video_count > 0 || job.input_mode === "video" || job.input_mode === "mixed";
}

function isSinglePhotoJob(job) {
  return job.input_mode ? job.input_mode === "single_photo" : !isVideoJob(job) && job.input_count === 1;
}

function jobTitle(job) {
  if (job.subject === "object" || job.subject === "room") {
    const subject = job.subject === "room" ? "Room" : "Object";
    return subject + (isSinglePhotoJob(job) ? " preview" : " splat");
  }
  return isSinglePhotoJob(job) ? "Photo preview" : "3D splat";
}

function jobMeta(job) {
  const photoCount = job.photo_count ?? (isVideoJob(job) ? 0 : job.input_count);
  const amount = mediaSummary(photoCount, job.video_count);
  const quality = job.quality === "high" ? "High quality" : job.quality === "standard" ? "Standard quality" : "";
  return [amount, quality].filter(Boolean).join(" · ");
}

const statusLabels = {
  queued: ["Queued", "clock"],
  running: ["Processing", "clock"],
  succeeded: ["Complete", "check"],
  failed: ["Failed", "alert"],
  cancelled: ["Cancelled", "close"],
};

function statusLabel(job) {
  const [label, glyph] = statusLabels[job.status] || ["Unknown", "alert"];
  return element("span", "job-status " + job.status, icon(glyph), label);
}

function scheduleRefresh() {
  clearTimeout(refreshTimer);
  if (invoke && jobs.some((job) => activeStatuses.has(job.status))) {
    refreshTimer = setTimeout(refresh, 1600);
  }
}

async function refresh() {
  if (!invoke) return;
  const sequence = ++refreshSequence;
  try {
    const response = await worker("list");
    if (sequence !== refreshSequence) return;
    if (!Array.isArray(response?.jobs)) throw new Error("The reconstruction worker did not return its job list.");
    listError = "";
    listLoaded = true;
    jobs = response.jobs;
    if (!historyJobId || !jobs.some((job) => job.id === historyJobId)) historyJobId = jobs[0]?.id ?? null;
    renderJobs();
  } catch (error) {
    if (sequence !== refreshSequence) return;
    listError = errorText(error);
    listLoaded = true;
    renderJobs();
  } finally {
    if (sequence === refreshSequence) scheduleRefresh();
  }
}

function rememberJob(job) {
  refreshSequence++;
  const index = jobs.findIndex((item) => item.id === job.id);
  if (index === -1) jobs = [job, ...jobs];
  else jobs = jobs.map((item, offset) => offset === index ? job : item);
  listLoaded = true;
  renderJobs();
  scheduleRefresh();
}

async function changeJob(action, job) {
  if (pendingJobs.has(job.id)) return;
  showNotice("");
  pendingJobs.add(job.id);
  renderJobs();
  try {
    const result = await worker(action, { id: job.id });
    if (result?.job) {
      if (action === "retry") {
        if (page === "studio" && studioJobId === job.id) studioJobId = result.job.id;
        if (historyJobId === job.id) historyJobId = result.job.id;
      }
      rememberJob(result.job);
    }
    await refresh();
  } catch (error) {
    showNotice(errorText(error), true);
  } finally {
    pendingJobs.delete(job.id);
    renderJobs();
  }
}

async function outputAction(command, job) {
  showNotice("");
  try {
    await desktop(command, { id: job.id });
    if (command === "open_blender") blenderNeedsLocation.delete(job.id);
  } catch (error) {
    if (command === "open_blender") blenderNeedsLocation.add(job.id);
    showNotice(errorText(error), true);
  }
  renderJobs();
}

async function selectBlender(job) {
  try {
    const blender = await desktop("select_blender");
    if (blender) {
      blenderNeedsLocation.delete(job.id);
        await outputAction("open_blender", job);
    }
  } catch (error) {
    showNotice(errorText(error), true);
  } finally {
    renderJobs();
  }
}

function loadThumbnail(job) {
  if (thumbnails.has(job.id) || pendingThumbnails.has(job.id)) return;
  pendingThumbnails.add(job.id);
  desktop("thumbnail", { id: job.id }).then((url) => {
    thumbnails.set(job.id, typeof url === "string" && /^data:image\/(png|jpeg|webp);base64,/i.test(url) ? url : null);
    renderJobs();
  }).catch(() => {}).finally(() => pendingThumbnails.delete(job.id));
}

const stageNames = new Map([
  ["queued", "Waiting to start"],
  ["cancelling", "Cancelling job…"],
  ["Sampling video frames", "Selecting frames from video"],
  ["Preparing photos", "Preparing views"],
  ["Registering cameras", "Matching views and finding camera positions"],
  ["Training Gaussian splat", "Building the 3D splat"],
]);

function progressFor(job) {
  const progress = Number.isFinite(job.progress) ? Math.min(1, Math.max(0, job.progress)) : 0;
  const percent = Math.floor(100 * progress);
  const label = typeof job.stage === "string" && job.stage.trim()
    ? stageNames.get(job.stage) || job.stage
    : job.status === "queued" ? "Waiting to start" : "Preparing reconstruction";
  const meter = element("progress");
  meter.max = 100;
  meter.value = percent;
  meter.setAttribute("aria-label", "Reconstruction progress");
  return element("div", "job-progress", element("div", "job-step", element("span", "", label), element("span", "", percent + "%")), meter);
}

function renderJob(job) {
  const details = element("div", "job-details");
  const heading = element("div", "workbench-header", element("div", "", element("h2", "", jobTitle(job)), element("p", "", jobMeta(job))), statusLabel(job));
  details.append(heading);
  const description = element("div", "job-description");
  const actions = element("div", "job-actions");

  if (activeStatuses.has(job.status)) {
    description.append(progressFor(job));
    const cancelling = pendingJobs.has(job.id) || job.stage === "cancelling";
    const cancel = actionButton(cancelling ? "Cancelling…" : "Cancel job", "close", () => changeJob("cancel", job));
    cancel.disabled = cancelling;
    actions.append(cancel);
  } else if (job.status === "succeeded") {
    if (job.thumbnail_path) {
      const url = thumbnails.get(job.id);
      if (url) {
        const image = element("img", "job-thumbnail");
        image.src = url;
        const caption = isVideoJob(job) ? "Source view" : "Source photo";
        image.alt = caption + " from this reconstruction";
        details.append(element("figure", "job-image", image, element("figcaption", "", caption)));
      } else {
        loadThumbnail(job);
      }
    }
    description.append(element("p", "", isSinglePhotoJob(job)
      ? "Limited-view preview. Add overlapping views to reconstruct more of the scene."
      : "Your splat is ready to inspect in Blender."));
    if (isVideoJob(job) && Number.isInteger(job.frame_count) && job.frame_count > 0) {
      description.append(element("p", "", "Selected " + countLabel(job.frame_count, "video frame") + " for camera matching."));
    }
    if (job.output_path) {
      actions.append(
        actionButton("Open in Blender", "external", () => outputAction("open_blender", job), "primary"),
        actionButton("Show output", "folder", () => outputAction("show_output", job)),
      );
      if (blenderNeedsLocation.has(job.id)) {
        actions.append(actionButton("Choose Blender location", "folder", () => selectBlender(job)));
      }
    }
  } else if (job.status === "failed" || job.status === "cancelled") {
    if (job.status === "failed") {
      description.append(element("div", "job-note error-note", job.error ? errorText(job.error) : "Reconstruction stopped before an output was created."));
    } else {
      description.append(element("p", "", "This reconstruction was cancelled. Retry to run it from the same files."));
    }
    const retry = actionButton(pendingJobs.has(job.id) ? "Retrying…" : "Retry", "retry", () => changeJob("retry", job), "primary");
    retry.disabled = pendingJobs.has(job.id);
    actions.append(retry);
  }

  if (["succeeded", "failed", "cancelled"].includes(job.status)) {
    actions.append(actionButton("Add more views", "plus", () => addViews(job)));
  }

  if (Array.isArray(job.warnings) && job.warnings.length) {
    const warnings = element("ul", "job-warnings");
    for (const warning of job.warnings) warnings.append(element("li", "job-note", errorText(warning)));
    description.append(warnings);
  }
  if (description.childElementCount) details.append(description);
  if (actions.childElementCount) details.append(actions);
  return details;
}

function jobFingerprint(job) {
  if (!job) return "";
  return JSON.stringify([job, pendingJobs.has(job.id), thumbnails.get(job.id), blenderNeedsLocation.has(job.id)]);
}

function updateJobPanel(panel, job) {
  const active = document.activeElement;
  const focusedAction = panel.contains(active) ? active.dataset.action : null;
  panel.replaceChildren(...(job ? [renderJob(job)] : []));
  if (focusedAction) {
    const sameControl = Array.from(panel.querySelectorAll("button")).find((button) => button.dataset.action === focusedAction && !button.disabled);
    (sameControl || panel).focus({ preventScroll: true });
  }
}

function renderJobs() {
  const count = get("history-count");
  count.hidden = !jobs.length;
  count.textContent = String(jobs.length);

  const studioJob = jobs.find((job) => job.id === studioJobId);
  const studio = get("job-preview");
  get("capture-example").hidden = Boolean(studioJob);
  studio.hidden = !studioJob;
  studio.tabIndex = -1;
  const studioKey = jobFingerprint(studioJob);
  if (lastJobView !== studioKey) {
    updateJobPanel(studio, studioJob);
    lastJobView = studioKey;
  }

  const current = jobs.find((job) => job.id === historyJobId);
  const list = get("history-list");
  const preview = get("history-preview");
  const summary = jobs.map((job) => [job.id, job.status, jobTitle(job), jobMeta(job), job.created_at]);
  const historyKey = JSON.stringify([summary, historyJobId, listError, listLoaded]);
  if (list.dataset.key !== historyKey) {
    const priorFocus = document.activeElement?.dataset?.jobId;
    list.dataset.key = historyKey;
    if (!jobs.length) {
      const empty = element("div", "history-empty");
      if (listError) {
        empty.append(element("h2", "", "History unavailable"), element("p", "", listError), actionButton("Refresh history", "retry", refresh));
      } else if (!listLoaded) {
        empty.append(element("h2", "", "Loading history…"));
      } else {
        empty.append(element("h2", "", "No reconstructions yet"), element("p", "", "Your reconstructions will appear here after you create a splat."));
      }
      list.replaceChildren(empty);
    } else {
      list.replaceChildren(...jobs.map((job) => {
        const title = element("span", "", element("strong", "", jobTitle(job)), element("small", "", jobMeta(job)));
        if (typeof job.created_at === "string") {
          const timestamp = new Date(job.created_at);
          if (Number.isFinite(timestamp.getTime())) {
            const time = element("time", "", dateFormat.format(timestamp));
            time.dateTime = job.created_at;
            title.append(time);
          }
        }
        const status = element("span", "", statusLabel(job));
        const entry = element("button", "job-row", element("span", "job-row-icon", icon("image")), title, status);
        entry.type = "button";
        entry.dataset.jobId = job.id;
        entry.setAttribute("aria-pressed", String(job.id === historyJobId));
        entry.addEventListener("click", () => {
          historyJobId = job.id;
          renderJobs();
        });
        return entry;
      }));
      if (priorFocus) Array.from(list.children).find((entry) => entry.dataset.jobId === priorFocus)?.focus();
    }
  }
  preview.hidden = !current;
  preview.tabIndex = -1;
  const historyDetailKey = jobFingerprint(current);
  if (lastHistory !== historyDetailKey) {
    updateJobPanel(preview, current);
    lastHistory = historyDetailKey;
  }
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) void refresh();
});
renderForm();
renderJobs();
void refresh();
