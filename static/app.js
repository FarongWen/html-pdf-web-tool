const fileInput = document.querySelector("#fileInput");
const pickButton = document.querySelector("#pickButton");
const dropzone = document.querySelector("#dropzone");
const fileLabel = document.querySelector("#fileLabel");
const form = document.querySelector("#convertForm");
const convertButton = document.querySelector("#convertButton");
const resultCard = document.querySelector("#resultCard");
const resultTitle = document.querySelector("#resultTitle");
const resultMeta = document.querySelector("#resultMeta");
const downloadLink = document.querySelector("#downloadLink");
const logCard = document.querySelector("#logCard");
const logOutput = document.querySelector("#logOutput");

let selectedFile = null;

function setMode(mode) {
  document.querySelectorAll(".single-only").forEach((el) => {
    el.classList.toggle("hidden", mode !== "single");
  });
  document.querySelectorAll(".paged-only").forEach((el) => {
    el.classList.toggle("hidden", mode !== "paged");
  });
}

function activeMode() {
  return new FormData(form).get("mode") || "single";
}

function readFileAsText(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result || ""));
    reader.onerror = () => reject(reader.error || new Error("读取文件失败"));
    reader.readAsText(file, "utf-8");
  });
}

function updateFile(file) {
  selectedFile = file;
  if (!file) {
    fileLabel.textContent = "适合自包含报告，也可在下方填写本机文件路径。";
    return;
  }
  const sizeMb = (file.size / 1024 / 1024).toFixed(2);
  fileLabel.textContent = `${file.name} · ${sizeMb} MB`;
}

function setBusy(isBusy) {
  convertButton.disabled = isBusy;
  convertButton.querySelector("span").textContent = isBusy ? "正在导出..." : "导出 PDF";
}

function showLog(text) {
  if (!text) {
    logCard.hidden = true;
    logOutput.textContent = "";
    return;
  }
  logCard.hidden = false;
  logOutput.textContent = text.trim();
}

function formatMeta(data) {
  const parts = [];
  if (data.pageCount) parts.push(`${data.pageCount} 页`);
  if (data.measuredWidthPx && data.measuredHeightPx) {
    parts.push(`网页 ${data.measuredWidthPx} × ${data.measuredHeightPx}px`);
  }
  if (data.paperWidthPx && data.paperHeightPx) {
    parts.push(`纸张 ${data.paperWidthPx} × ${data.paperHeightPx}px`);
  }
  if (data.pdfWidthPt && data.pdfHeightPt) {
    parts.push(`PDF ${data.pdfWidthPt.toFixed(1)} × ${data.pdfHeightPt.toFixed(1)}pt`);
  }
  if (data.attempts && data.attempts > 1) parts.push(`自动重试 ${data.attempts} 次`);
  return parts.join(" · ");
}

pickButton.addEventListener("click", () => fileInput.click());

fileInput.addEventListener("change", () => {
  updateFile(fileInput.files && fileInput.files[0]);
});

dropzone.addEventListener("dragover", (event) => {
  event.preventDefault();
  dropzone.classList.add("dragging");
});

dropzone.addEventListener("dragleave", () => {
  dropzone.classList.remove("dragging");
});

dropzone.addEventListener("drop", (event) => {
  event.preventDefault();
  dropzone.classList.remove("dragging");
  const file = event.dataTransfer.files && event.dataTransfer.files[0];
  if (file) updateFile(file);
});

form.addEventListener("change", (event) => {
  if (event.target.name === "mode") setMode(activeMode());
});

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  resultCard.hidden = true;
  showLog("");
  setBusy(true);

  try {
    const formData = new FormData(form);
    const htmlPath = String(formData.get("htmlPath") || "").trim();
    let html = "";
    let filename = "document.html";

    if (selectedFile) {
      html = await readFileAsText(selectedFile);
      filename = selectedFile.name;
    }

    const payload = {
      html,
      htmlPath,
      filename,
      mode: formData.get("mode"),
      viewportWidth: Number(formData.get("viewportWidth")),
      waitMs: Number(formData.get("waitMs")),
      heightPadding: Number(formData.get("heightPadding")),
      paper: formData.get("paper"),
      margin: formData.get("margin"),
    };

    const response = await fetch("/api/convert", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || "转换失败");

    resultTitle.textContent = "转换完成";
    resultMeta.textContent = formatMeta(data);
    downloadLink.href = data.downloadUrl;
    downloadLink.download = data.filename || "document.pdf";
    resultCard.hidden = false;
    showLog(data.stderrTail);
  } catch (error) {
    resultTitle.textContent = "转换失败";
    resultMeta.textContent = error.message;
    downloadLink.removeAttribute("href");
    resultCard.hidden = false;
    showLog("");
  } finally {
    setBusy(false);
  }
});

setMode(activeMode());
