// Idee dce2e57f: "Mehr"-Menü der Kopfzeile auf dem Handy (<= 480 px). Reine
// Logik ohne eigenes DOM-Bauen, damit tests/nav-more.test.mjs sie mit
// Attrappen prüfen kann; header.js baut die Elemente.

// Einträge des Menüs: nur `more`-Links, für die die Rolle reicht. Ohne
// Einträge gibt es keinen Knopf.
export function moreMenuState(links, hasRole) {
  const entries = links.filter((l) => l.more && (!l.gated || hasRole(l.gated)));
  return { entries, showButton: entries.length > 0 };
}

// Dropdown mit .popover-Muster: aria-expanded am Knopf, erster Link
// bekommt beim Öffnen den Fokus, Escape schließt und gibt den Fokus an den
// Knopf zurück, Klick außerhalb schließt.
export function initMoreMenu({ doc, wrapper, button, menu }) {
  const setOpen = (open) => {
    menu.hidden = !open;
    button.setAttribute('aria-expanded', open);
  };
  setOpen(false);
  button.addEventListener('click', () => {
    const open = menu.hidden;
    setOpen(open);
    if (open) menu.querySelector('a')?.focus();
  });
  doc.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || menu.hidden) return;
    setOpen(false);
    button.focus();
  });
  doc.addEventListener('click', (e) => {
    if (!menu.hidden && !wrapper.contains(e.target)) setOpen(false);
  });
  return { close: () => setOpen(false) };
}
