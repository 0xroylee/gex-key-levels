"""Network diagnostics dialog. Only the UI thread touches Tk."""
from datetime import datetime
import tkinter as tk

from .diagnostics import Scan, checks, report_lines
from .model import NY


class DiagnosticsPanel:
    def __init__(self, viewer):
        self.viewer = viewer
        self.dialog = None
        self.scan = None

    def open(self):
        if self.dialog and self.dialog.winfo_exists():
            self.dialog.lift()
            return
        root = self.viewer.window
        self.dialog = tk.Toplevel(root)
        self.dialog.transient(root)
        self.dialog.geometry(f"{min(790, root.winfo_screenwidth()-60)}x{min(625, root.winfo_screenheight()-95)}")
        self.dialog.bind("<Escape>", lambda event, dialog=self.dialog: dialog.destroy())
        if not self.scan or self.scan.done:
            self.start()
        self.render_dialog()

    def start(self):
        if self.scan and not self.scan.done:
            return
        v = self.viewer
        self.now = datetime.now(NY)
        self.provider = v.provider
        jobs = checks(v.config, v.provider, v.sentiment_feed is not None, self.now)
        self.scan = Scan(jobs)

    def retry(self):
        self.start()
        self.paint()

    def render_dialog(self):
        if not self.dialog or not self.dialog.winfo_exists():
            return
        v = self.viewer
        c = v.colors
        self.dialog.title(v.t("diag.title"))
        self.dialog.configure(bg=c.ground)
        for child in self.dialog.winfo_children():
            child.destroy()
        actions = tk.Frame(self.dialog, bg=c.ground)
        actions.pack(side="bottom", fill="x", padx=15, pady=(0, 12))
        self.copy = v.button(actions, v.t("diag.copy"), self.copy_report, primary=True)
        self.copy.pack(side="right")
        self.retry_button = v.button(actions, v.t("diag.retry"), self.retry)
        self.retry_button.pack(side="right", padx=8)
        self.status = v.label(actions, bg=c.ground, size=9)
        self.status.pack(side="left")
        area = tk.Frame(self.dialog, bg=c.panel, highlightbackground=c.rule, highlightthickness=1)
        area.pack(fill="both", expand=True, padx=15, pady=12)
        scroll = tk.Scrollbar(area)
        scroll.pack(side="right", fill="y")
        self.body = tk.Text(area, wrap="word", bg=c.panel, fg=c.text, relief="flat", padx=14, pady=12,
                            spacing3=6, font=(v.font, 10), yscrollcommand=scroll.set)
        scroll.configure(command=self.body.yview)
        self.body.pack(fill="both", expand=True)
        self.body.tag_configure("ok", foreground=c.up_text)
        self.body.tag_configure("error", foreground=c.down_text)
        self.body.tag_configure("muted", foreground=c.muted)
        self.body.tag_configure("heading", font=(v.font, 11, "bold"))
        self.paint()

    def paint(self):
        t = self.viewer.t
        if self.scan is None:
            return
        results = self.scan.results
        self.body.configure(state="normal")
        self.body.delete("1.0", "end")
        for role, line in report_lines(t, self.now, self.provider, results):
            self.body.insert("end", line + "\n", role)
        self.body.configure(state="disabled")
        completed = sum(value is not None for value in results.values())
        self.status.configure(text=f"{t('diag.title')}  {completed}/{len(results)}")
        self.retry_button.configure(state="normal" if self.scan.done else "disabled")
        self.copy.configure(text=t("diag.copy"), state="normal" if self.scan.done else "disabled")

    def tick(self):
        if self.scan and not self.scan.done and self.scan.poll():
            if self.dialog and self.dialog.winfo_exists():
                self.paint()

    def copy_report(self):
        v = self.viewer
        try:
            v.window.clipboard_clear()
            v.window.clipboard_append(self.body.get("1.0", "end-1c").strip())
        except tk.TclError:
            self.status.configure(text=v.t("status.clipboard_failed"))
        else:
            self.copy.configure(text=v.t("ui.copied"))
