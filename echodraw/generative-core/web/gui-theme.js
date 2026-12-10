// Embedded in the NejeDraw GUI (same origin), this page wears the GUI's tokens instead of its
// standalone cream: it stood as a cream island inside a grey screen (audit 2026-12-10 F-031).
// Opened on its own nothing here applies and the page keeps its own colours.
(() => {
  let host;
  try {
    host = window.parent !== window && getComputedStyle(window.parent.document.documentElement);
  } catch (error) { // a parent on another origin is not the GUI
    return;
  }
  const token = (name) => (host ? host.getPropertyValue(`--${name}`).trim() : '');
  if (!token('accent')) return;
  const names = ['bg', 'surface', 'sunken', 'border', 'text', 'text-mid', 'text-muted', 'accent', 'danger', 'radius-sm'];
  const t = Object.fromEntries(names.map((name) => [name, token(name)]));
  window.GUI_THEME = t; // nodes.js draws its canvas from this
  const style = document.createElement('style');
  style.textContent = `
    body { background-color: ${t.bg}; color: ${t.text}; }
    button { background-color: ${t.surface}; color: ${t['text-mid']}; border-color: ${t.border}; border-radius: ${t['radius-sm']}; }
    button:hover { background-color: ${t.surface}; border-color: ${t.accent}; color: ${t.accent}; }
    button:active { background-color: ${t.sunken}; }
    button:disabled, #add-layer-btn:disabled, .layer-remove-btn:disabled { color: ${t['text-muted']}; background-color: ${t.sunken}; border-color: ${t.border}; }
    select, input, .layer-row select { background-color: ${t.surface}; color: ${t.text}; border-color: ${t.border}; border-radius: ${t['radius-sm']}; }
    input, input[type=checkbox] { accent-color: ${t.accent}; }
    canvas, #preview-image { border-color: ${t.border}; }
    #graph-canvas, .panel, .layer-row { background-color: ${t.surface}; border-color: ${t.border}; }
    .panel h2 { color: ${t.text}; }
    #status, #node-help, #cost { color: ${t['text-mid']}; }
    .hint { color: ${t['text-muted']}; }
  `;
  document.head.appendChild(style);
})();
