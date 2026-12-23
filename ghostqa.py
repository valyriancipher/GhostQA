"""GhostQA — Record Once, Test Forever Visual QA & Regression Tester.

Record real desktop/web test flows (clicks, keystrokes, URLs + baseline screenshots),
replay them automatically before every release, compute visual regression diffs,
and export a clean HTML Visual QA Report.
"""

from __future__ import annotations

import base64
import ctypes
import io
import json
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from PIL import Image, ImageChops, ImageGrab, ImageStat

APP_NAME = "GhostQA"
APP_VERSION = "1.0.0"


def image_to_b64_png(img: Image.Image, max_dim: int = 960) -> str:
    work = img.convert("RGB")
    if max(work.width, work.height) > max_dim:
        work.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    work.save(buf, format="PNG", optimize=True)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def b64_to_image(data: str) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(data)))


def compute_visual_diff(baseline: Image.Image, current: Image.Image) -> tuple[float, Image.Image]:
    """Compare baseline vs current screenshot and return (diff_percent, highlighted_diff_image)."""
    a = baseline.convert("RGB")
    b = current.convert("RGB").resize(a.size, Image.Resampling.LANCZOS)
    diff = ImageChops.difference(a, b)
    gray = diff.convert("L")
    mean_diff = (ImageStat.Stat(gray).mean[0] / 255.0) * 100.0
    # Boost visibility of changed regions
    highlight = diff.point(lambda p: min(255, p * 4))
    return round(mean_diff, 2), highlight


def render_html_report(flow_name: str, results: list[dict]) -> str:
    rows = []
    for r in results:
        badge_bg = "#dcfce7" if r["passed"] else "#fee2e2"
        badge_fg = "#166534" if r["passed"] else "#991b1b"
        status = "PASS" if r["passed"] else "REGRESSION"
        rows.append(
            f"<tr><td>{r['step']}</td><td>{r['label']}</td>"
            f"<td><span style='background:{badge_bg};color:{badge_fg};padding:3px 8px;border-radius:99px;font-weight:700;font-size:12px'>{status}</span></td>"
            f"<td>{r['diff_pct']}%</td></tr>"
        )
    passed = sum(1 for r in results if r["passed"])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8"><title>GhostQA Report — {flow_name}</title>
<style>
body{{font-family:Segoe UI,system-ui,sans-serif;background:#f8fafc;color:#0f172a;margin:32px}}
.card{{background:#fff;border:1px solid #e2e8f0;border-radius:16px;padding:24px;max-width:900px;margin:auto}}
table{{width:100%;border-collapse:collapse;margin-top:16px}}
th,td{{text-align:left;padding:10px;border-bottom:1px solid #e2e8f0;font-size:14px}}
th{{background:#f1f5f9}}
</style></head><body><div class="card">
<h1>GhostQA Visual Regression Report</h1>
<p><strong>Flow:</strong> {flow_name} &nbsp;|&nbsp; <strong>Passed:</strong> {passed}/{len(results)} &nbsp;|&nbsp; <strong>Run:</strong> {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}</p>
<table><thead><tr><th>#</th><th>Step</th><th>Status</th><th>Visual Diff</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div></body></html>"""


class GhostQAApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title(f"{APP_NAME} {APP_VERSION} — Visual QA & Regression Tester")
        self.root.geometry("740x520")
        self.root.configure(bg="#f8fafc")

        self.steps: list[dict] = []
        self.last_results: list[dict] = []
        self.recording = False
        self._stop_rec = threading.Event()
        self._build_ui()

    def _build_ui(self) -> None:
        bar = ttk.Frame(self.root, padding=10)
        bar.pack(fill="x")
        self.rec_btn = ttk.Button(bar, text="Record Clicks", command=self._toggle_record)
        self.rec_btn.pack(side="left")
        ttk.Button(bar, text="+ Add URL Step", command=self._add_url_step).pack(side="left", padx=4)
        ttk.Button(bar, text="+ Add Type Step", command=self._add_type_step).pack(side="left")
        ttk.Button(bar, text="Run Regression Test", command=self._run_test).pack(side="left", padx=(12, 4))
        ttk.Button(bar, text="Export HTML Report", command=self._export_report).pack(side="right")
        ttk.Button(bar, text="Save Flow", command=self._save_flow).pack(side="right", padx=4)
        ttk.Button(bar, text="Load Flow", command=self._load_flow).pack(side="right")

        self.tree = ttk.Treeview(self.root, columns=("type", "detail", "baseline", "status"), show="headings", height=16)
        for col, text, w in [("type", "Action", 90), ("detail", "Target / Details", 340), ("baseline", "Baseline", 90), ("status", "Last Run", 170)]:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=w)
        self.tree.pack(fill="both", expand=True, padx=10, pady=(0, 8))

        bot = ttk.Frame(self.root, padding=(10, 0, 10, 8))
        bot.pack(fill="x")
        ttk.Label(bot, text="Max Visual Diff Threshold (%):").pack(side="left")
        self.thresh_var = tk.StringVar(value="4.0")
        ttk.Entry(bot, textvariable=self.thresh_var, width=6).pack(side="left", padx=6)
        ttk.Button(bot, text="Clear Steps", command=self._clear_steps).pack(side="right")

        self.status_var = tk.StringVar(value="Ready — Click 'Record Clicks' or add steps to build a visual QA flow.")
        ttk.Label(self.root, textvariable=self.status_var, relief="sunken", anchor="w", padding=(10, 4)).pack(fill="x", side="bottom")

    def _refresh_tree(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        for i, st in enumerate(self.steps):
            has_base = "Captured" if st.get("baseline_b64") else "None"
            self.tree.insert("", "end", values=(st["type"], st["label"], has_base, st.get("last_status", "Pending")))

    def _add_url_step(self) -> None:
        url = simpledialog.askstring(APP_NAME, "Enter URL to open (https://...):")
        if url and url.strip():
            self.steps.append({"type": "open_url", "url": url.strip(), "label": f"Open {url.strip()}", "baseline_b64": ""})
            self._refresh_tree()

    def _add_type_step(self) -> None:
        txt = simpledialog.askstring(APP_NAME, "Enter text to type:")
        if txt:
            self.steps.append({"type": "type", "text": txt, "label": f"Type '{txt[:40]}'", "baseline_b64": ""})
            self._refresh_tree()

    def _toggle_record(self) -> None:
        if self.recording:
            self._stop_rec.set()
            self.recording = False
            self.rec_btn.configure(text="Record Clicks")
            self.status_var.set(f"Recorded {len(self.steps)} step(s).")
            return
        if not sys.platform.startswith("win"):
            messagebox.showinfo(APP_NAME, "Live click recording uses Windows mouse state; add steps manually on non-Windows.")
            return
        self._stop_rec.clear()
        self.recording = True
        self.rec_btn.configure(text="Stop Recording")
        self.status_var.set("Recording left-clicks + baseline screenshots... Click 'Stop Recording' when done.")
        threading.Thread(target=self._record_clicks_loop, daemon=True).start()

    def _record_clicks_loop(self) -> None:
        import pyautogui
        user32 = ctypes.windll.user32
        was_down = False
        while not self._stop_rec.is_set():
            down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
            if down and not was_down:
                pos = pyautogui.position()
                time.sleep(0.25)
                shot = ImageGrab.grab()
                self.steps.append({
                    "type": "click",
                    "x": pos.x,
                    "y": pos.y,
                    "label": f"Click ({pos.x}, {pos.y})",
                    "baseline_b64": image_to_b64_png(shot),
                })
                self.root.after(0, self._refresh_tree)
            was_down = down
            time.sleep(0.04)

    def _run_test(self) -> None:
        if not self.steps:
            messagebox.showinfo(APP_NAME, "Add or record at least one step first.")
            return
        try:
            threshold = float(self.thresh_var.get())
        except ValueError:
            threshold = 4.0
        self.status_var.set("Running visual regression test...")
        threading.Thread(target=self._replay_worker, args=(threshold,), daemon=True).start()

    def _replay_worker(self, threshold: float) -> None:
        import pyautogui
        results: list[dict] = []
        for idx, st in enumerate(self.steps, start=1):
            t = st["type"]
            if t == "open_url":
                webbrowser.open(st["url"])
                time.sleep(2.0)
            elif t == "click":
                pyautogui.click(st["x"], st["y"])
                time.sleep(0.6)
            elif t == "type":
                pyautogui.write(st["text"], interval=0.02)
                time.sleep(0.4)
            shot = ImageGrab.grab()
            if not st.get("baseline_b64"):
                st["baseline_b64"] = image_to_b64_png(shot)
                diff_pct, passed = 0.0, True
                st["last_status"] = "Baseline Captured"
            else:
                diff_pct, _ = compute_visual_diff(b64_to_image(st["baseline_b64"]), shot)
                passed = diff_pct <= threshold
                st["last_status"] = f"{'PASS' if passed else 'FAIL'} ({diff_pct}% diff)"
            results.append({"step": idx, "label": st["label"], "diff_pct": diff_pct, "passed": passed})
            self.root.after(0, self._refresh_tree)
        self.last_results = results
        passed_cnt = sum(1 for r in results if r["passed"])
        self.root.after(0, lambda: self.status_var.set(f"Test finished: {passed_cnt}/{len(results)} steps passed (threshold {threshold}%)."))

    def _export_report(self) -> None:
        if not self.last_results:
            messagebox.showinfo(APP_NAME, "Run a regression test first.")
            return
        path = filedialog.asksaveasfilename(defaultextension=".html", filetypes=[("HTML Report", "*.html")])
        if path:
            Path(path).write_text(render_html_report("Desktop QA Flow", self.last_results), encoding="utf-8")
            webbrowser.open(Path(path).resolve().as_uri())

    def _save_flow(self) -> None:
        path = filedialog.asksaveasfilename(defaultextension=".json", filetypes=[("GhostQA Flow", "*.json")])
        if path:
            Path(path).write_text(json.dumps(self.steps, indent=2), encoding="utf-8")
            self.status_var.set(f"Saved flow to {Path(path).name}")

    def _load_flow(self) -> None:
        path = filedialog.askopenfilename(filetypes=[("GhostQA Flow", "*.json")])
        if path:
            self.steps = json.loads(Path(path).read_text(encoding="utf-8"))
            self._refresh_tree()
            self.status_var.set(f"Loaded {len(self.steps)} step(s) from {Path(path).name}")

    def _clear_steps(self) -> None:
        self.steps.clear()
        self.last_results.clear()
        self._refresh_tree()


def main() -> None:
    root = tk.Tk()
    GhostQAApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
