const player = document.getElementById("tutorial");
for (const chapter of document.querySelectorAll("#video-chapters a[data-time]")) {
  chapter.addEventListener("click", (event) => {
    if (event.button || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    event.preventDefault();
    player.currentTime = Number(chapter.dataset.time);
    player.focus();
    player.play().catch(() => {});
  });
}

const transcript = document.getElementById("transcript");
function openTranscript() {
  if (location.hash === "#transcript") transcript.open = true;
}
window.addEventListener("hashchange", openTranscript);
document.querySelector('a[href="#transcript"]').addEventListener("click", () => {
  transcript.open = true;
});
openTranscript();
