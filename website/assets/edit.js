/* Review-mode text editing. "Edit text" makes the page directly editable;
   "Save page" downloads the edited HTML (replace the file in website/ to keep it).
   Refreshing without saving discards edits — the build script stays source of truth. */
(function () {
  var bar = document.createElement("div");
  bar.id = "editbar";
  bar.innerHTML =
    '<button id="edtoggle">✎ Edit text</button>' +
    '<button id="edsave" style="display:none">⬇ Save page</button>';
  var css = document.createElement("style");
  css.textContent =
    "#editbar{position:fixed;bottom:18px;right:18px;z-index:999;display:flex;gap:8px}" +
    "#editbar button{font:600 12.5px 'Helvetica Neue',Helvetica,Arial,sans-serif;" +
    "padding:9px 14px;border-radius:20px;border:1px solid rgba(23,195,178,.5);" +
    "background:rgba(7,10,34,.9);color:#5fe6d8;cursor:pointer}" +
    "#editbar button:hover{background:#0d3b3f}" +
    "body.editing [contenteditable]{outline:1px dashed rgba(23,195,178,.5);outline-offset:2px}";
  document.head.appendChild(css);
  document.body.appendChild(bar);

  var on = false;
  var toggle = document.getElementById("edtoggle");
  var save = document.getElementById("edsave");
  var SEL = "h1,h2,h3,h4,p,li,span.go,span.tag,.chip,.ribbon span,footer span,a.btn";

  toggle.onclick = function () {
    on = !on;
    document.body.classList.toggle("editing", on);
    document.querySelectorAll(SEL).forEach(function (el) {
      if (el.closest("#editbar")) return;
      if (on) el.setAttribute("contenteditable", "true");
      else el.removeAttribute("contenteditable");
    });
    toggle.textContent = on ? "✓ Done editing" : "✎ Edit text";
    save.style.display = on ? "" : "none";
  };

  save.onclick = function () {
    var clone = document.documentElement.cloneNode(true);
    var b = clone.querySelector("#editbar"); if (b) b.remove();
    clone.querySelectorAll("[contenteditable]").forEach(function (el) {
      el.removeAttribute("contenteditable");
    });
    var cb = clone.querySelector("body"); if (cb) cb.classList.remove("editing");
    var html = "<!DOCTYPE html>\n" + clone.outerHTML;
    var blob = new Blob([html], { type: "text/html" });
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = location.pathname.split("/").pop() || "index.html";
    a.click();
    URL.revokeObjectURL(a.href);
  };
})();
