#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlparse


ROOT = Path(__file__).resolve().parent
STATIC_DIR = ROOT / "static"
ASSETS_DIR = ROOT / "assets"
RUNS_DIR = ROOT / "runs"

DEFAULT_VIEWPORT_WIDTH = 1261
DEFAULT_WAIT_MS = 5000
DEFAULT_HEIGHT_PADDING = 8.0


CHROME_CANDIDATES = [
    os.environ.get("CHROME_PATH"),
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    shutil.which("google-chrome"),
    shutil.which("chromium"),
    shutil.which("chromium-browser"),
]


ECHARTS_CDN_RE = re.compile(
    r"<script\s+src=(['\"])https://cdn\.jsdelivr\.net/npm/echarts@5/dist/echarts\.min\.js\1\s*></script>",
    re.IGNORECASE,
)


ANIMATION_PATCH_SCRIPT = """<script>
if (window.echarts) {
  const originalInit = window.echarts.init;
  window.echarts.init = function (...args) {
    const chart = originalInit.apply(this, args);
    const originalSetOption = chart.setOption;
    chart.setOption = function (option, ...setOptionArgs) {
      const printOption = Object.assign({}, option, { animation: false });
      return originalSetOption.call(this, printOption, ...setOptionArgs);
    };
    return chart;
  };
}
</script>"""


MEASURE_SCRIPT = """<script>
setTimeout(() => {
  const root = document.documentElement;
  root.dataset.codexWidth = String(Math.ceil(root.scrollWidth));
  root.dataset.codexHeight = String(Math.ceil(root.scrollHeight));
}, {wait_ms});
</script>"""


DESKTOP_PRINT_OVERRIDES = """
  .cards-grid { grid-template-columns: repeat(3, 1fr) !important; }
  .dim-content { grid-template-columns: 260px 1fr !important; }
  .model-profile-layout { grid-template-columns: minmax(0, 1fr) 390px !important; }
  .dim-cards-grid { grid-template-columns: repeat(3, 1fr) !important; }
  .chart-row { grid-template-columns: 1fr 1fr !important; }
  .chart-row-3 { grid-template-columns: 1fr 1fr 1fr !important; }
  .trend-cards-grid { grid-template-columns: 1fr 1fr !important; }
  .news-grid { grid-template-columns: repeat(auto-fill, minmax(340px, 1fr)) !important; }
"""


@dataclass
class ConversionResult:
    pdf_path: Path
    page_count: int | None
    pdf_width_pt: float | None
    pdf_height_pt: float | None
    measured_width_px: int | None
    measured_height_px: int | None
    paper_width_px: int | None
    paper_height_px: int | None
    attempts: int
    stderr_tail: str


def find_chrome() -> str:
    for candidate in CHROME_CANDIDATES:
        if candidate and Path(candidate).exists():
            return str(candidate)
    raise RuntimeError(
        "Cannot find Chrome. Set CHROME_PATH, or install Google Chrome/Chromium."
    )


def safe_name(name: str, default: str = "document") -> str:
    stem = Path(name or default).stem or default
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", stem).strip("-._")
    return cleaned or default


def run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:8]


def as_file_uri(path: Path) -> str:
    return path.resolve().as_uri()


def insert_before_end_tag(text: str, tag: str, snippet: str) -> str:
    pattern = re.compile(rf"</{tag}\s*>", re.IGNORECASE)
    match = pattern.search(text)
    if not match:
        return text + "\n" + snippet + "\n"
    return text[: match.start()] + snippet + "\n" + text[match.start() :]


def insert_after_start_tag(text: str, tag: str, snippet: str) -> str:
    pattern = re.compile(rf"<{tag}\b[^>]*>", re.IGNORECASE)
    match = pattern.search(text)
    if not match:
        return snippet + "\n" + text
    return text[: match.end()] + "\n" + snippet + text[match.end() :]


def copy_local_assets(run_dir: Path) -> str | None:
    source = ASSETS_DIR / "echarts.min.js"
    if not source.exists():
        return None
    dest = run_dir / "echarts.min.js"
    if not dest.exists():
        shutil.copy2(source, dest)
    return as_file_uri(dest)


def add_base_tag(text: str, source_path: Path | None) -> str:
    if source_path is None or re.search(r"<base\b", text, re.IGNORECASE):
        return text
    base_uri = source_path.resolve().parent.as_uri() + "/"
    return insert_after_start_tag(text, "head", f'<base href="{base_uri}">')


def replace_known_assets(text: str, run_dir: Path) -> str:
    echarts_uri = copy_local_assets(run_dir)
    if not echarts_uri:
        return text

    replacement = f'<script src="{echarts_uri}"></script>\n{ANIMATION_PATCH_SCRIPT}'
    text, count = ECHARTS_CDN_RE.subn(replacement, text, count=1)
    if count:
        return text

    # If the HTML already uses a local ECharts path, leave it alone. The animation
    # patch is intentionally not guessed into arbitrary script order.
    return text


def single_page_css(width_px: int, height_px: int) -> str:
    return f"""<style id="html-pdf-tool-print">
@page {{
  size: {width_px}px {height_px}px;
  margin: 0;
}}
@media print {{
  * {{
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}
  html,
  body {{
    width: {width_px}px !important;
    min-width: {width_px}px !important;
    margin: 0 !important;
  }}
{DESKTOP_PRINT_OVERRIDES}
}}
</style>"""


def paged_css(paper: str, margin: str) -> str:
    safe_paper = paper if paper in {"A4", "Letter", "Legal"} else "A4"
    safe_margin = margin if re.fullmatch(r"[0-9.]+(mm|cm|in|px)", margin) else "12mm"
    return f"""<style id="html-pdf-tool-print">
@page {{
  size: {safe_paper};
  margin: {safe_margin};
}}
@media print {{
  * {{
    -webkit-print-color-adjust: exact;
    print-color-adjust: exact;
  }}
}}
</style>"""


def prepare_html(
    raw_html: str,
    run_dir: Path,
    *,
    source_path: Path | None = None,
    print_css: str | None = None,
    measure_wait_ms: int | None = None,
) -> str:
    text = add_base_tag(raw_html, source_path)
    text = replace_known_assets(text, run_dir)

    if print_css:
        text = insert_before_end_tag(text, "head", print_css)
    if measure_wait_ms is not None:
        text = insert_before_end_tag(
            text, "body", MEASURE_SCRIPT.replace("{wait_ms}", str(measure_wait_ms))
        )
    return text


def run_chrome(args: list[str], timeout: int = 45) -> tuple[int | None, str, str, bool]:
    proc = subprocess.Popen(
        args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return proc.returncode, stdout, stderr, False
    except subprocess.TimeoutExpired:
        proc.kill()
        stdout, stderr = proc.communicate()
        return proc.returncode, stdout, stderr, True


def chrome_base_args(user_data_dir: Path, viewport_width: int) -> list[str]:
    chrome = find_chrome()
    return [
        chrome,
        "--headless=new",
        "--disable-gpu",
        "--disable-background-networking",
        "--disable-component-update",
        "--no-first-run",
        "--no-default-browser-check",
        "--allow-file-access-from-files",
        f"--user-data-dir={user_data_dir}",
        f"--window-size={viewport_width},900",
    ]


def measure_page(html_path: Path, run_dir: Path, viewport_width: int, wait_ms: int) -> tuple[int, int, str]:
    user_data_dir = run_dir / "chrome-measure-profile"
    args = chrome_base_args(user_data_dir, viewport_width) + [
        f"--virtual-time-budget={wait_ms + 1500}",
        "--dump-dom",
        as_file_uri(html_path),
    ]
    _code, stdout, stderr, _timed_out = run_chrome(args, timeout=max(20, wait_ms // 1000 + 20))
    match = re.search(
        r'data-codex-width="(\d+)"\s+data-codex-height="(\d+)"', stdout
    )
    if not match:
        raise RuntimeError("Chrome rendered the page, but measurement markers were not found.")
    return int(match.group(1)), int(match.group(2)), stderr


def print_pdf(
    html_path: Path,
    output_path: Path,
    run_dir: Path,
    viewport_width: int,
    wait_ms: int,
) -> str:
    user_data_dir = run_dir / ("chrome-print-profile-" + uuid.uuid4().hex[:6])
    args = chrome_base_args(user_data_dir, viewport_width) + [
        f"--virtual-time-budget={wait_ms + 5000}",
        "--run-all-compositor-stages-before-draw",
        "--no-pdf-header-footer",
        f"--print-to-pdf={output_path}",
        as_file_uri(html_path),
    ]
    _code, _stdout, stderr, _timed_out = run_chrome(args, timeout=max(35, wait_ms // 1000 + 35))
    if not output_path.exists() or output_path.stat().st_size == 0:
        raise RuntimeError("Chrome did not create a PDF file.")
    return stderr


def pdf_page_count(pdf_path: Path) -> int | None:
    data = pdf_path.read_bytes()
    matches = list(
        re.finditer(rb"/Type\s*/Pages\b[\s\S]{0,300}?/Count\s+(\d+)", data)
    )
    if not matches:
        return None
    return int(matches[-1].group(1))


def pdf_media_box(pdf_path: Path) -> tuple[float | None, float | None]:
    data = pdf_path.read_bytes()
    matches = list(
        re.finditer(
            rb"/MediaBox\s*\[\s*0\s+0\s+([0-9.]+)\s+([0-9.]+)\s*\]", data
        )
    )
    if not matches:
        return None, None
    return float(matches[-1].group(1)), float(matches[-1].group(2))


def convert_html(
    raw_html: str,
    *,
    output_path: Path,
    original_name: str,
    source_path: Path | None = None,
    mode: str = "single",
    viewport_width: int = DEFAULT_VIEWPORT_WIDTH,
    wait_ms: int = DEFAULT_WAIT_MS,
    height_padding: float = DEFAULT_HEIGHT_PADDING,
    paper: str = "A4",
    margin: str = "12mm",
) -> ConversionResult:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    run_dir = RUNS_DIR / run_id()
    run_dir.mkdir(parents=True, exist_ok=True)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    stderr_parts: list[str] = []
    measured_width: int | None = None
    measured_height: int | None = None
    paper_width: int | None = None
    paper_height: int | None = None
    attempts = 1

    if mode == "single":
        measure_html = prepare_html(
            raw_html,
            run_dir,
            source_path=source_path,
            measure_wait_ms=wait_ms,
        )
        measure_path = run_dir / f"{safe_name(original_name)}-measure.html"
        measure_path.write_text(measure_html, encoding="utf-8")
        measured_width, measured_height, stderr = measure_page(
            measure_path, run_dir, viewport_width, wait_ms
        )
        stderr_parts.append(stderr)

        paper_width = measured_width
        paper_height = max(
            measured_height + 200,
            math.ceil(measured_height * (1 + max(height_padding, 0) / 100)),
        )

        for attempts in range(1, 5):
            print_html = prepare_html(
                raw_html,
                run_dir,
                source_path=source_path,
                print_css=single_page_css(paper_width, paper_height),
            )
            print_path = run_dir / f"{safe_name(original_name)}-print.html"
            print_path.write_text(print_html, encoding="utf-8")
            stderr = print_pdf(print_path, output_path, run_dir, viewport_width, wait_ms)
            stderr_parts.append(stderr)
            count = pdf_page_count(output_path)
            if count is None or count <= 1:
                break
            paper_height = math.ceil(paper_height * 1.15)
    else:
        print_html = prepare_html(
            raw_html,
            run_dir,
            source_path=source_path,
            print_css=paged_css(paper, margin),
        )
        print_path = run_dir / f"{safe_name(original_name)}-paged.html"
        print_path.write_text(print_html, encoding="utf-8")
        stderr = print_pdf(print_path, output_path, run_dir, viewport_width, wait_ms)
        stderr_parts.append(stderr)

    width_pt, height_pt = pdf_media_box(output_path)
    return ConversionResult(
        pdf_path=output_path,
        page_count=pdf_page_count(output_path),
        pdf_width_pt=width_pt,
        pdf_height_pt=height_pt,
        measured_width_px=measured_width,
        measured_height_px=measured_height,
        paper_width_px=paper_width,
        paper_height_px=paper_height,
        attempts=attempts,
        stderr_tail="\n".join(stderr_parts)[-1600:],
    )


def json_response(handler: BaseHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


class HtmlPdfHandler(BaseHTTPRequestHandler):
    server_version = "HtmlPdfTool/1.0"

    def log_message(self, fmt: str, *args: object) -> None:
        print("[%s] %s" % (self.log_date_time_string(), fmt % args), file=sys.stderr)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/":
            return self.serve_file(STATIC_DIR / "index.html")
        if path.startswith("/static/"):
            return self.serve_file(STATIC_DIR / path.removeprefix("/static/"))
        if path.startswith("/assets/"):
            return self.serve_file(ASSETS_DIR / path.removeprefix("/assets/"))
        if path.startswith("/download/"):
            rel = path.removeprefix("/download/")
            return self.serve_file((RUNS_DIR / rel).resolve(), download=True)
        json_response(self, 404, {"error": "Not found"})

    def do_HEAD(self) -> None:
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if path == "/":
            return self.serve_file(STATIC_DIR / "index.html", send_body=False)
        if path.startswith("/static/"):
            return self.serve_file(
                STATIC_DIR / path.removeprefix("/static/"), send_body=False
            )
        if path.startswith("/assets/"):
            return self.serve_file(
                ASSETS_DIR / path.removeprefix("/assets/"), send_body=False
            )
        if path.startswith("/download/"):
            rel = path.removeprefix("/download/")
            return self.serve_file((RUNS_DIR / rel).resolve(), download=True, send_body=False)
        self.send_response(404)
        self.end_headers()

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/api/convert":
            return json_response(self, 404, {"error": "Not found"})
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if length <= 0 or length > 120 * 1024 * 1024:
                raise ValueError("Request body is empty or too large.")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            result = self.handle_convert(payload)
            json_response(self, 200, result)
        except Exception as exc:
            json_response(self, 400, {"error": str(exc)})

    def handle_convert(self, payload: dict) -> dict:
        mode = payload.get("mode", "single")
        if mode not in {"single", "paged"}:
            raise ValueError("mode must be single or paged")

        html_text = payload.get("html") or ""
        original_name = payload.get("filename") or "document.html"
        source_path = None
        html_path = payload.get("htmlPath") or ""
        if html_path.strip():
            source_path = Path(html_path).expanduser().resolve()
            if not source_path.exists():
                raise ValueError(f"HTML path does not exist: {source_path}")
            html_text = source_path.read_text(encoding="utf-8")
            original_name = source_path.name
        if not html_text.strip():
            raise ValueError("Upload an HTML file or provide a local HTML path.")

        run = run_id()
        out_name = safe_name(original_name) + ".pdf"
        output_path = RUNS_DIR / run / out_name
        result = convert_html(
            html_text,
            output_path=output_path,
            original_name=original_name,
            source_path=source_path,
            mode=mode,
            viewport_width=int(payload.get("viewportWidth") or DEFAULT_VIEWPORT_WIDTH),
            wait_ms=int(payload.get("waitMs") or DEFAULT_WAIT_MS),
            height_padding=float(payload.get("heightPadding") or DEFAULT_HEIGHT_PADDING),
            paper=payload.get("paper") or "A4",
            margin=payload.get("margin") or "12mm",
        )
        return {
            "ok": True,
            "downloadUrl": f"/download/{run}/{out_name}",
            "filename": out_name,
            "pageCount": result.page_count,
            "pdfWidthPt": result.pdf_width_pt,
            "pdfHeightPt": result.pdf_height_pt,
            "measuredWidthPx": result.measured_width_px,
            "measuredHeightPx": result.measured_height_px,
            "paperWidthPx": result.paper_width_px,
            "paperHeightPx": result.paper_height_px,
            "attempts": result.attempts,
            "stderrTail": result.stderr_tail,
        }

    def serve_file(self, path: Path, download: bool = False, send_body: bool = True) -> None:
        root = ROOT.resolve()
        resolved = path.resolve()
        if not str(resolved).startswith(str(root)) or not resolved.exists() or not resolved.is_file():
            json_response(self, 404, {"error": "File not found"})
            return
        content = resolved.read_bytes()
        ctype = mimetypes.guess_type(resolved.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(content)))
        if download:
            self.send_header(
                "Content-Disposition", f'attachment; filename="{resolved.name}"'
            )
        self.end_headers()
        if send_body:
            self.wfile.write(content)


def run_server(host: str, port: int) -> None:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    address = (host, port)
    httpd = ThreadingHTTPServer(address, HtmlPdfHandler)
    print(f"HTML PDF Tool running at http://{host}:{port}")
    print("Press Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


def cli_convert(args: argparse.Namespace) -> None:
    source = Path(args.input).expanduser().resolve()
    if not source.exists():
        raise SystemExit(f"Input does not exist: {source}")
    output = Path(args.output or source.with_suffix(".pdf")).expanduser().resolve()
    html_text = source.read_text(encoding="utf-8")
    result = convert_html(
        html_text,
        output_path=output,
        original_name=source.name,
        source_path=source,
        mode=args.mode,
        viewport_width=args.viewport_width,
        wait_ms=args.wait_ms,
        height_padding=args.height_padding,
        paper=args.paper,
        margin=args.margin,
    )
    print(f"PDF: {result.pdf_path}")
    print(f"pages: {result.page_count}")
    if result.pdf_width_pt and result.pdf_height_pt:
        print(f"page size: {result.pdf_width_pt:.2f} x {result.pdf_height_pt:.2f} pt")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Local HTML to PDF web tool")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="start the web UI")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8787)

    convert = sub.add_parser("convert", help="convert one HTML file from the CLI")
    convert.add_argument("input")
    convert.add_argument("--output")
    convert.add_argument("--mode", choices=["single", "paged"], default="single")
    convert.add_argument("--viewport-width", type=int, default=DEFAULT_VIEWPORT_WIDTH)
    convert.add_argument("--wait-ms", type=int, default=DEFAULT_WAIT_MS)
    convert.add_argument("--height-padding", type=float, default=DEFAULT_HEIGHT_PADDING)
    convert.add_argument("--paper", choices=["A4", "Letter", "Legal"], default="A4")
    convert.add_argument("--margin", default="12mm")
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.command == "convert":
        cli_convert(args)
    else:
        run_server(
            getattr(args, "host", "127.0.0.1"),
            getattr(args, "port", 8787),
        )


if __name__ == "__main__":
    main()
