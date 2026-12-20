// The session page's Files panel: drop a file on it, or paste an image anywhere on the page, to add it.
(function () {
  var drop = document.getElementById("drop");
  if (!drop) return;
  var input = drop.querySelector("input[type=file]"), form = drop.closest("form");
  var put = function (files) {
    if (!files || !files.length) return;
    var dt = new DataTransfer();
    dt.items.add(files[0]);
    input.files = dt.files;
    form.submit();
  };
  ["dragenter", "dragover"].forEach(function (e) {
    drop.addEventListener(e, function (ev) { ev.preventDefault(); drop.classList.add("over"); });
  });
  ["dragleave", "drop"].forEach(function (e) {
    drop.addEventListener(e, function (ev) { ev.preventDefault(); drop.classList.remove("over"); });
  });
  drop.addEventListener("drop", function (ev) { put(ev.dataTransfer && ev.dataTransfer.files); });
  document.addEventListener("paste", function (ev) {
    var t = ev.target;
    if (t && (t.tagName === "TEXTAREA" || t.tagName === "INPUT")) return;
    var f = ev.clipboardData && ev.clipboardData.files;
    if (f && f.length) { ev.preventDefault(); put(f); }
  });
})();
