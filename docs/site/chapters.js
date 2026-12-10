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
