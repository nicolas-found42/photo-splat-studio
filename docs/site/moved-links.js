function followMovedLink() {
  let id;
  try {
    id = decodeURIComponent(window.location.hash.slice(1));
  } catch {
    return;
  }
  const link = document.getElementById(id);
  if (link?.hasAttribute("data-moved")) {
    window.location.replace(link.href);
  }
}

window.addEventListener("hashchange", followMovedLink);
followMovedLink();
