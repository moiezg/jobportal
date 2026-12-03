// Filter dropdowns apply as soon as they change (the Apply button still works without JS).
document.addEventListener("change", (e) => {
  const el = e.target;
  if (el.matches("form[data-autosubmit] select, form[data-autosubmit] input[data-mm]")) el.form.requestSubmit();
});

// Min match slider: show the value while dragging; the form submits when you let go (change event above).
document.addEventListener("input", (e) => {
  const el = e.target;
  if (!el.matches("input[data-mm]")) return;
  const out = el.parentElement.querySelector("[data-mm-out]");
  if (out) out.textContent = el.value + "%";
});

// Warn before leaving a settings form with unsaved edits (e.g. a pasted API key).
let dirty = false;
document.addEventListener("input", (e) => { if (e.target.closest("form[data-warn-unsaved]")) dirty = true; });
document.addEventListener("submit", () => { dirty = false; });
window.addEventListener("beforeunload", (e) => { if (dirty) { e.preventDefault(); e.returnValue = ""; } });

// Bulk apply: select all / none per group, live "N of M selected", no actions with nothing selected.
// Without JS every job starts ticked and the server acts on whatever is posted.
function syncGroup(form) {
  const picks = [...form.querySelectorAll("input[data-pick]")];
  const n = picks.filter((p) => p.checked).length;
  const all = form.querySelector("input[data-pick-all]");
  if (all) {
    all.checked = n === picks.length;
    all.indeterminate = n > 0 && n < picks.length;
  }
  const count = form.querySelector("[data-count]");
  if (count) count.textContent = `${n} of ${picks.length} selected`;
  form.querySelectorAll("[data-needs-pick]").forEach((b) => { b.disabled = n === 0; });
}
document.addEventListener("change", (e) => {
  const el = e.target;
  const form = el.closest("form[data-group]");
  if (!form) return;
  if (el.matches("input[data-pick-all]")) {
    form.querySelectorAll("input[data-pick]").forEach((p) => { p.checked = el.checked; });
  }
  if (el.matches("input[data-pick], input[data-pick-all]")) syncGroup(form);
});
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("form[data-group]").forEach(syncGroup);
});

// Gap -> Fix card: a jump link to a bullet (or the "add a fact" form) inside a closed <details> opens it first,
// so the :target highlight is visible. Without JS the recent roles are open anyway.
function openTarget() {
  const id = decodeURIComponent(location.hash.slice(1));
  const el = id && document.getElementById(id);
  if (!el) return;
  for (let d = el.closest("details"); d; d = d.parentElement && d.parentElement.closest("details")) d.open = true;
  if (el.matches("details")) el.open = true;
  el.scrollIntoView({ block: "center" });
}
window.addEventListener("hashchange", openTarget);
document.addEventListener("DOMContentLoaded", openTarget);
