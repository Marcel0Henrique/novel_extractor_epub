from __future__ import annotations

import itertools
import json
import queue
import subprocess
import sys
import threading
import tkinter as tk
from dataclasses import dataclass, field
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
from typing import Optional

from . import jobs
from .storage import LIBRARY_ROOT

QUEUE_STATE_PATH = LIBRARY_ROOT / "gui_queue.json"

STATUS_QUEUED = "Na fila"
STATUS_RUNNING = "Baixando"
STATUS_DONE = "Concluído"
STATUS_ERROR = "Erro"
STATUS_CANCELLED = "Cancelado"

# Statuses that mean "not finished successfully" -> re-persisted across restarts.
PERSISTABLE_STATUSES = {STATUS_QUEUED, STATUS_ERROR, STATUS_CANCELLED}

_id_counter = itertools.count(1)


@dataclass
class QueueEntry:
    id: int
    url: str
    chapter_selection: str = "todos"
    translate_to_pt: bool = False
    status: str = STATUS_QUEUED
    detail: str = ""


class NovelQueueApp:
    def __init__(self, root: tk.Tk) -> None:
        self.root = root
        self.root.title("Novel Extractor -> EPUB")
        self.root.geometry("880x620")

        self.entries: dict[int, QueueEntry] = {}
        self.row_ids: dict[int, str] = {}
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker_thread: Optional[threading.Thread] = None

        self._build_widgets()
        self._load_queue_state()
        self.root.after(150, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- UI construction ---------------------------------------------------

    def _build_widgets(self) -> None:
        pad = {"padx": 8, "pady": 6}

        input_frame = ttk.LabelFrame(self.root, text="Adicionar links (um por linha)")
        input_frame.pack(fill="x", **pad)

        self.url_text = tk.Text(input_frame, height=4)
        self.url_text.pack(fill="x", padx=8, pady=(8, 4), side="left", expand=True)

        add_button = ttk.Button(input_frame, text="Adicionar à fila", command=self._on_add_clicked)
        add_button.pack(padx=8, pady=8, side="left")

        options_frame = ttk.Frame(self.root)
        options_frame.pack(fill="x", **pad)

        self.translate_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            options_frame, text="Traduzir para PT-BR", variable=self.translate_var
        ).pack(side="left")

        ttk.Label(options_frame, text="Capítulos (ex: 'todos', '10-100'):").pack(side="left", padx=(16, 4))
        self.chapters_var = tk.StringVar(value="todos")
        ttk.Entry(options_frame, textvariable=self.chapters_var, width=16).pack(side="left")

        ttk.Label(options_frame, text="Workers paralelos:").pack(side="left", padx=(16, 4))
        self.workers_var = tk.StringVar(value=str(jobs.MAX_WORKERS))
        ttk.Entry(options_frame, textvariable=self.workers_var, width=6).pack(side="left")

        queue_frame = ttk.LabelFrame(self.root, text="Fila de novels")
        queue_frame.pack(fill="both", expand=True, **pad)

        columns = ("url", "status", "detail")
        self.tree = ttk.Treeview(queue_frame, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("url", text="URL")
        self.tree.heading("status", text="Status")
        self.tree.heading("detail", text="Detalhes")
        self.tree.column("url", width=380)
        self.tree.column("status", width=100, anchor="center")
        self.tree.column("detail", width=320)
        self.tree.pack(fill="both", expand=True, padx=8, pady=8)

        buttons_frame = ttk.Frame(self.root)
        buttons_frame.pack(fill="x", **pad)

        self.start_button = ttk.Button(buttons_frame, text="Iniciar fila", command=self._on_start_clicked)
        self.start_button.pack(side="left")

        self.cancel_button = ttk.Button(
            buttons_frame, text="Cancelar", command=self._on_cancel_clicked, state="disabled"
        )
        self.cancel_button.pack(side="left", padx=(8, 0))

        ttk.Button(buttons_frame, text="Remover selecionado", command=self._on_remove_clicked).pack(
            side="left", padx=(8, 0)
        )
        ttk.Button(buttons_frame, text="Abrir pasta de saída", command=self._on_open_output).pack(
            side="left", padx=(8, 0)
        )

        log_frame = ttk.LabelFrame(self.root, text="Log")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_text = ScrolledText(log_frame, height=10, state="disabled")
        self.log_text.pack(fill="both", expand=True, padx=8, pady=8)

    # -- queue state persistence --------------------------------------------

    def _load_queue_state(self) -> None:
        if not QUEUE_STATE_PATH.exists():
            return
        try:
            data = json.loads(QUEUE_STATE_PATH.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return
        for item in data:
            entry = QueueEntry(
                id=next(_id_counter),
                url=item["url"],
                chapter_selection=item.get("chapter_selection", "todos"),
                translate_to_pt=item.get("translate_to_pt", False),
                status=STATUS_QUEUED,
            )
            self._insert_entry(entry)

    def _save_queue_state(self) -> None:
        data = [
            {
                "url": e.url,
                "chapter_selection": e.chapter_selection,
                "translate_to_pt": e.translate_to_pt,
            }
            for e in self.entries.values()
            if e.status in PERSISTABLE_STATUSES
        ]
        QUEUE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        QUEUE_STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # -- queue manipulation --------------------------------------------------

    def _insert_entry(self, entry: QueueEntry) -> None:
        self.entries[entry.id] = entry
        row_id = self.tree.insert("", "end", values=(entry.url, entry.status, entry.detail))
        self.row_ids[entry.id] = row_id

    def _update_row(self, entry_id: int) -> None:
        entry = self.entries[entry_id]
        self.tree.item(self.row_ids[entry_id], values=(entry.url, entry.status, entry.detail))

    def _on_add_clicked(self) -> None:
        raw = self.url_text.get("1.0", "end").strip()
        if not raw:
            return
        urls = [line.strip() for line in raw.splitlines() if line.strip()]
        for url in urls:
            entry = QueueEntry(
                id=next(_id_counter),
                url=url,
                chapter_selection=self.chapters_var.get().strip() or "todos",
                translate_to_pt=self.translate_var.get(),
            )
            self._insert_entry(entry)
        self.url_text.delete("1.0", "end")
        self._save_queue_state()

    def _on_remove_clicked(self) -> None:
        selection = self.tree.selection()
        if not selection:
            return
        row_id = selection[0]
        entry_id = next(eid for eid, rid in self.row_ids.items() if rid == row_id)
        if self.entries[entry_id].status == STATUS_RUNNING:
            self._log("Não é possível remover um item que está baixando agora.")
            return
        self.tree.delete(row_id)
        del self.row_ids[entry_id]
        del self.entries[entry_id]
        self._save_queue_state()

    def _on_open_output(self) -> None:
        output_dir = LIBRARY_ROOT.parent / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.run(["open", str(output_dir)], check=False)
        elif sys.platform.startswith("linux"):
            subprocess.run(["xdg-open", str(output_dir)], check=False)
        else:
            subprocess.run(["explorer", str(output_dir)], check=False)

    # -- worker thread control -----------------------------------------------

    def _on_start_clicked(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            return
        try:
            max_workers = int(self.workers_var.get())
            if max_workers <= 0:
                raise ValueError
        except ValueError:
            self._log("Valor inválido em 'Workers paralelos', usando o padrão.")
            max_workers = jobs.MAX_WORKERS

        self.cancel_event.clear()
        self.start_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.worker_thread = threading.Thread(
            target=self._run_queue, args=(max_workers,), daemon=True
        )
        self.worker_thread.start()

    def _on_cancel_clicked(self) -> None:
        self.cancel_event.set()
        self.cancel_button.configure(state="disabled")

    def _run_queue(self, max_workers: int) -> None:
        for entry_id in list(self.entries.keys()):
            if self.cancel_event.is_set():
                break
            entry = self.entries.get(entry_id)
            if entry is None or entry.status != STATUS_QUEUED:
                continue

            self.events.put(("status", entry_id, STATUS_RUNNING, ""))

            def log(message: str, entry_id=entry_id) -> None:
                self.events.put(("log", entry_id, message))

            def should_cancel() -> bool:
                return self.cancel_event.is_set()

            options = jobs.JobOptions(
                chapter_selection=entry.chapter_selection,
                translate_to_pt=entry.translate_to_pt,
                max_workers=max_workers,
            )
            callbacks = jobs.JobCallbacks(log=log, should_cancel=should_cancel)

            try:
                jobs.run_job(entry.url, options, callbacks)
            except jobs.JobCancelled as exc:
                self.events.put(("status", entry_id, STATUS_CANCELLED, str(exc)))
            except jobs.JobError as exc:
                self.events.put(("status", entry_id, STATUS_ERROR, str(exc)))
            except Exception as exc:  # noqa: BLE001 - surface unexpected errors in the UI, don't crash the queue
                self.events.put(("status", entry_id, STATUS_ERROR, str(exc)))
            else:
                self.events.put(("status", entry_id, STATUS_DONE, "Epub gerado"))

        self.events.put(("queue_finished", None, None))

    # -- event pump (runs on the Tk main thread) -----------------------------

    def _poll_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        self.root.after(150, self._poll_events)

    def _handle_event(self, event: tuple) -> None:
        kind = event[0]
        if kind == "log":
            _, entry_id, message = event
            url = self.entries[entry_id].url if entry_id in self.entries else "?"
            self._log(f"[{url}] {message}")
        elif kind == "status":
            _, entry_id, status, detail = event
            if entry_id in self.entries:
                self.entries[entry_id].status = status
                self.entries[entry_id].detail = detail
                self._update_row(entry_id)
                self._save_queue_state()
        elif kind == "queue_finished":
            self.start_button.configure(state="normal")
            self.cancel_button.configure(state="disabled")
            self.worker_thread = None
            self._log("Fila finalizada.")

    def _log(self, message: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", message + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _on_close(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            self.cancel_event.set()
        self._save_queue_state()
        self.root.destroy()


def main() -> None:
    root = tk.Tk()
    NovelQueueApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
