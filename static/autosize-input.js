// Backlog #184: Ausgangshöhe EINMALIG beim Laden messen (das Feld ist zu
// diesem Zeitpunkt garantiert leer) - dient als Schwelle, ab der ein
// eingegebener Text als "größer als das initiale Feld" gilt und das
// Formular in den zweizeiligen Layout-Modus wechselt (siehe .question-form
// --expanded in style.css). Als expliziter Inline-Wert statt "auto"
// gesetzt, damit die CSS-Transition beim späteren Wachsen/Schrumpfen
// zwischen zwei konkreten Pixelwerten animiert, nicht zu/von "auto".
export function createAutosize(form, input, expandedClass) {
  const baseHeight = input.scrollHeight;
  input.style.height = `${baseHeight}px`;
  return function autosize() {
    // Die Ausklapp-Entscheidung IMMER an der eingeklappten (schmaleren)
    // Breite treffen, auch wenn das Feld gerade schon ausgeklappt ist - dafür
    // die Klasse hier zuerst entfernen und NEU messen. Sonst würde das
    // Ausklappen selbst (das laut style.css die Breite vergrößert) den
    // Zeilenumbruch u.U. wieder aufheben, was sofort zum Wieder-Einklappen
    // führt und umgekehrt: ein sich an der Umbruch-Grenze selbst
    // verstärkendes Zittern zwischen beiden Zuständen.
    form.classList.remove(expandedClass);
    input.style.height = 'auto';
    const collapsedScrollHeight = input.scrollHeight;
    const expanded = collapsedScrollHeight > baseHeight;
    form.classList.toggle(expandedClass, expanded);
    if (!expanded) {
      input.style.height = `${baseHeight}px`;
      return;
    }
    // Jetzt an der tatsächlichen (durch die Klasse ggf. breiteren) Zielbreite
    // messen, damit die Boxhöhe zur wirklich benötigten Zeilenzahl passt.
    input.style.height = 'auto';
    // Obergrenze aus dem CSS (max-height): darüber scrollt das Feld selbst.
    const maxHeight = parseFloat(getComputedStyle(input).maxHeight) || Infinity;
    const needed = input.scrollHeight;
    input.style.height = `${Math.min(needed, maxHeight)}px`;
    input.style.overflowY = needed > maxHeight ? 'auto' : 'hidden';
  };
}

// Nutzerwunsch (2026-08-26, creative.js; seit Idee f92ffd8c hier, damit auch die Antwortbewertung es nutzt): Textfeld wächst mit dem
// Inhalt mit, statt intern zu scrollen. Standard-Auto-Grow-Muster; field-sizing ist noch nicht überall unterstützt.
export function autoGrowTextarea(el) {
  el.style.height = 'auto';
  // box-sizing: border-box (siehe input, textarea in style.css) heißt: die
  // gesetzte Höhe muss den Rahmen mit einschließen, scrollHeight tut das
  // nicht - ohne den Zuschlag bliebe die letzte Zeile um genau die
  // Rahmenbreite abgeschnitten.
  const borderHeight =
    parseFloat(getComputedStyle(el).borderTopWidth) + parseFloat(getComputedStyle(el).borderBottomWidth);
  el.style.height = `${el.scrollHeight + borderHeight}px`;
}
