from __future__ import annotations

import itertools
import json
import queue
import subprocess
import sys
import threading
import tkinter as tk
from dataclasses import dataclass
from pathlib import Path
from tkinter import filedialog
from typing import Callable, Optional

import customtkinter as ctk

from . import jobs, standalone_translate
from .extractors import get_extractor_for_url
from .storage import LIBRARY_ROOT

OUTPUT_ROOT = LIBRARY_ROOT.parent / "output"

ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")

QUEUE_STATE_PATH = LIBRARY_ROOT / "gui_queue.json"

STATUS_QUEUED = "Na fila"
STATUS_RUNNING = "Baixando"
STATUS_DONE = "Concluído"
STATUS_ERROR = "Erro"
STATUS_CANCELLED = "Cancelado"

# Statuses that mean "not finished successfully" -> re-persisted across restarts.
PERSISTABLE_STATUSES = {STATUS_QUEUED, STATUS_ERROR, STATUS_CANCELLED}
# Statuses eligible for "Reenfileirar" / "Limpar concluídos".
REQUEUABLE_STATUSES = {STATUS_ERROR, STATUS_CANCELLED}
FINISHED_STATUSES = {STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED}

# Each value is a (light, dark) tuple, matched to customtkinter's own
# appearance-mode system so the whole UI (including these pills) reacts
# correctly when the user flips the "Tema" switch.
STATUS_STYLES: dict[str, dict[str, tuple[str, str]]] = {
    STATUS_QUEUED: {"bg": ("#e5e7eb", "#374151"), "fg": ("#374151", "#d1d5db")},
    STATUS_RUNNING: {"bg": ("#dbeafe", "#1e3a5f"), "fg": ("#1d4ed8", "#93c5fd")},
    STATUS_DONE: {"bg": ("#d1fae5", "#14532d"), "fg": ("#047857", "#86efac")},
    STATUS_ERROR: {"bg": ("#fee2e2", "#7f1d1d"), "fg": ("#b91c1c", "#fca5a5")},
    STATUS_CANCELLED: {"bg": ("#e5e7eb", "#312e2e"), "fg": ("#6b7280", "#9ca3af")},
}

SECONDARY_BTN = dict(
    fg_color=("gray80", "gray30"), hover_color=("gray70", "gray25"), text_color=("gray10", "gray90")
)

CHAPTER_MODE_ALL = "Todos os capítulos"
CHAPTER_MODE_CUSTOM = "Capítulos específicos"

_id_counter = itertools.count(1)


@dataclass
class QueueEntry:
    id: int
    url: str = ""
    kind: str = "url"  # "url" (novel download) or "file" (standalone epub to translate)
    file_path: str = ""
    chapter_selection: str = "todos"
    translate_to_pt: bool = False
    status: str = STATUS_QUEUED
    detail: str = ""
    title: str = ""
    progress_done: int = 0
    progress_total: int = 0


def _entry_source(entry: QueueEntry) -> str:
    """URL or file path, whichever this entry is driven by."""
    return entry.file_path if entry.kind == "file" else entry.url


def _entry_label(entry: QueueEntry) -> str:
    if entry.title:
        return entry.title
    source = _entry_source(entry)
    return Path(source).name if entry.kind == "file" else source


class QueueRow:
    """One card in the scrollable queue list, owning its own widgets."""

    def __init__(self, parent: ctk.CTkFrame, entry: QueueEntry) -> None:
        self.entry_id = entry.id
        self.frame = ctk.CTkFrame(parent, corner_radius=10, fg_color=("gray92", "gray17"))
        self.frame.grid_columnconfigure(1, weight=1)

        self.select_var = tk.BooleanVar(value=False)
        ctk.CTkCheckBox(self.frame, text="", variable=self.select_var, width=20).grid(
            row=0, column=0, rowspan=3, padx=(14, 4), pady=14, sticky="n"
        )

        self.title_label = ctk.CTkLabel(
            self.frame, text="", anchor="w", font=ctk.CTkFont(size=13, weight="bold")
        )
        self.title_label.grid(row=0, column=1, sticky="ew", padx=(0, 10), pady=(14, 0))

        self.status_pill = ctk.CTkLabel(
            self.frame, text="", corner_radius=999, width=92, height=22,
            font=ctk.CTkFont(size=11, weight="bold"),
        )
        self.status_pill.grid(row=0, column=2, padx=(0, 14), pady=(14, 0))

        self.url_label = ctk.CTkLabel(
            self.frame, text="", anchor="w", text_color=("gray40", "gray60"), font=ctk.CTkFont(size=11)
        )
        self.url_label.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=(2, 0))

        self.progress_bar = ctk.CTkProgressBar(self.frame, height=6)
        self.progress_bar.set(0)
        self.progress_label = ctk.CTkLabel(
            self.frame, text="", font=ctk.CTkFont(size=11), text_color=("gray40", "gray60"), width=90
        )
        self.progress_bar.grid(row=2, column=1, sticky="ew", padx=(0, 8), pady=(6, 12))
        self.progress_label.grid(row=2, column=2, sticky="w", pady=(6, 12))
        self.progress_bar.grid_remove()
        self.progress_label.grid_remove()

        self.detail_label = ctk.CTkLabel(
            self.frame, text="", anchor="w", font=ctk.CTkFont(size=11), text_color=("gray40", "gray60"),
            wraplength=560, justify="left",
        )
        self.detail_label.grid(row=3, column=1, columnspan=2, sticky="ew", padx=(0, 14), pady=(0, 12))
        self.detail_label.grid_remove()

        self.update(entry)

    def update(self, entry: QueueEntry) -> None:
        self.title_label.configure(text=_entry_label(entry))
        subtitle = _entry_source(entry) if entry.title else ""
        self.url_label.configure(text=subtitle)
        self.url_label.grid() if subtitle else self.url_label.grid_remove()

        self.status_pill.configure(text=entry.status)
        style = STATUS_STYLES.get(entry.status, STATUS_STYLES[STATUS_QUEUED])
        self.status_pill.configure(fg_color=style["bg"], text_color=style["fg"])

        if entry.status == STATUS_RUNNING and entry.progress_total:
            pct = int(entry.progress_done * 100 / entry.progress_total)
            self.progress_bar.set(entry.progress_done / entry.progress_total)
            self.progress_label.configure(text=f"{entry.progress_done}/{entry.progress_total} ({pct}%)")
            self.progress_bar.grid()
            self.progress_label.grid()
        else:
            self.progress_bar.grid_remove()
            self.progress_label.grid_remove()

        if entry.detail:
            self.detail_label.configure(
                text=entry.detail,
                text_color=("#b91c1c", "#fca5a5") if entry.status == STATUS_ERROR else ("gray40", "gray60"),
            )
            self.detail_label.grid()
        else:
            self.detail_label.grid_remove()


class NovelQueueApp:
    def __init__(self, root: ctk.CTk) -> None:
        self.root = root
        self.root.title("Novel Extractor — EPUB Studio")
        self.root.geometry("1100x760")
        self.root.minsize(960, 620)

        self.entries: dict[int, QueueEntry] = {}
        self.rows: dict[int, QueueRow] = {}
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker_thread: Optional[threading.Thread] = None

        self._build_widgets()
        self._load_queue_state()
        self._update_summary()
        self.root.after(150, self._poll_events)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- UI construction ------------------------------------------------

    def _build_widgets(self) -> None:
        header = ctk.CTkFrame(self.root, corner_radius=0, height=84, fg_color=("gray85", "gray14"))
        header.pack(fill="x", side="top")
        header.pack_propagate(False)

        title_box = ctk.CTkFrame(header, fg_color="transparent")
        title_box.pack(side="left", padx=24, pady=14)
        ctk.CTkLabel(title_box, text="📚 Novel Extractor", font=ctk.CTkFont(size=22, weight="bold")).pack(
            anchor="w"
        )
        ctk.CTkLabel(
            title_box,
            text="Baixe novels da web e gere EPUBs prontos para o Kindle",
            font=ctk.CTkFont(size=12),
            text_color=("gray30", "gray70"),
        ).pack(anchor="w")

        appearance_box = ctk.CTkFrame(header, fg_color="transparent")
        appearance_box.pack(side="right", padx=24)
        ctk.CTkLabel(appearance_box, text="Tema:", font=ctk.CTkFont(size=12)).pack(side="left", padx=(0, 8))
        self.appearance_menu = ctk.CTkOptionMenu(
            appearance_box, values=["Escuro", "Claro", "Sistema"], command=self._on_appearance_change, width=100
        )
        self.appearance_menu.set("Escuro")
        self.appearance_menu.pack(side="left")

        body = ctk.CTkScrollableFrame(self.root, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=20, pady=16)
        # This scroll container mainly gives us "the window can shrink
        # below the content's natural size without clipping it"; the queue
        # list below has its own nested scroll area for long queues.

        # -- add-to-queue card -------------------------------------------
        add_card = ctk.CTkFrame(body, corner_radius=12)
        add_card.pack(fill="x", pady=(0, 14))
        ctk.CTkLabel(
            add_card, text="➕ Adicionar novels à fila", font=ctk.CTkFont(size=15, weight="bold")
        ).pack(anchor="w", padx=18, pady=(16, 4))
        ctk.CTkLabel(
            add_card,
            text="Cole os links das novels, um por linha:",
            font=ctk.CTkFont(size=12),
            text_color=("gray30", "gray70"),
        ).pack(anchor="w", padx=18)
        self.url_text = ctk.CTkTextbox(add_card, height=80)
        self.url_text.pack(fill="x", padx=18, pady=(6, 12))

        options_row = ctk.CTkFrame(add_card, fg_color="transparent")
        options_row.pack(fill="x", padx=18, pady=(0, 16))

        self.translate_var = tk.BooleanVar(value=False)
        ctk.CTkSwitch(options_row, text="Traduzir para PT-BR", variable=self.translate_var).pack(side="left")

        self.chapter_mode_var = tk.StringVar(value=CHAPTER_MODE_ALL)
        ctk.CTkSegmentedButton(
            options_row,
            values=[CHAPTER_MODE_ALL, CHAPTER_MODE_CUSTOM],
            variable=self.chapter_mode_var,
            command=self._on_chapter_mode_change,
        ).pack(side="left", padx=(24, 0))

        self.chapters_var = tk.StringVar(value="")
        self.chapters_entry = ctk.CTkEntry(
            options_row, textvariable=self.chapters_var, width=140, placeholder_text="ex: 10-100, 1,5,20-30"
        )
        # Hidden until "Capítulos específicos" is picked — the default path
        # (all chapters) needs no typing at all.

        ctk.CTkLabel(options_row, text="Workers:").pack(side="left", padx=(24, 6))
        self.workers_var = tk.StringVar(value="")
        ctk.CTkEntry(options_row, textvariable=self.workers_var, width=60, placeholder_text="auto").pack(
            side="left"
        )
        ctk.CTkLabel(
            options_row, text="(vazio = automático por site)", font=ctk.CTkFont(size=11),
            text_color=("gray40", "gray60"),
        ).pack(side="left", padx=(6, 0))

        ctk.CTkButton(options_row, text="➕ Adicionar à fila", command=self._on_add_clicked).pack(side="right")

        # -- queue card ----------------------------------------------------
        queue_header = ctk.CTkFrame(body, fg_color="transparent")
        queue_header.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(queue_header, text="📋 Fila de novels", font=ctk.CTkFont(size=15, weight="bold")).pack(
            side="left"
        )
        self.summary_var = tk.StringVar(value="")
        ctk.CTkLabel(
            queue_header, textvariable=self.summary_var, font=ctk.CTkFont(size=12),
            text_color=("gray30", "gray70"),
        ).pack(side="right")

        self.queue_scroll = ctk.CTkScrollableFrame(body, corner_radius=12, height=280)
        self.queue_scroll.pack(fill="both", expand=True, pady=(0, 14))

        self.empty_label = ctk.CTkLabel(
            self.queue_scroll,
            text="Nenhuma novel na fila. Cole um link acima para começar.",
            text_color=("gray40", "gray60"),
        )
        self.empty_label.pack(pady=40)

        buttons_row = ctk.CTkFrame(body, fg_color="transparent")
        buttons_row.pack(fill="x", pady=(0, 14))

        self.start_button = ctk.CTkButton(
            buttons_row, text="▶ Iniciar fila", command=self._on_start_clicked,
            fg_color="#2563eb", hover_color="#1d4ed8",
        )
        self.start_button.pack(side="left")

        self.cancel_button = ctk.CTkButton(
            buttons_row, text="⏹ Cancelar", command=self._on_cancel_clicked,
            fg_color="#dc2626", hover_color="#b91c1c", state="disabled",
        )
        self.cancel_button.pack(side="left", padx=(8, 0))

        ctk.CTkButton(
            buttons_row, text="↻ Reenfileirar", command=self._on_requeue_clicked, **SECONDARY_BTN
        ).pack(side="left", padx=(20, 0))
        ctk.CTkButton(
            buttons_row, text="🗑 Remover", command=self._on_remove_clicked, **SECONDARY_BTN
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            buttons_row, text="🧹 Limpar concluídos", command=self._on_clear_finished_clicked, **SECONDARY_BTN
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            buttons_row, text="🔍 Verificar traduções", command=self._on_verify_translations_clicked,
            **SECONDARY_BTN,
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            buttons_row, text="🌐 Traduzir baixados", command=self._on_translate_downloaded_clicked,
            **SECONDARY_BTN,
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            buttons_row, text="📁 Adicionar arquivo(s) para traduzir...", command=self._on_add_files_clicked,
            **SECONDARY_BTN,
        ).pack(side="left", padx=(8, 0))
        ctk.CTkButton(
            buttons_row, text="📂 Abrir pasta de saída", command=self._on_open_output, **SECONDARY_BTN
        ).pack(side="right")

        # -- log card --------------------------------------------------------
        ctk.CTkLabel(body, text="🖥 Log", font=ctk.CTkFont(size=15, weight="bold")).pack(anchor="w", pady=(0, 6))
        self.log_text = ctk.CTkTextbox(
            body, height=160,
            font=ctk.CTkFont(family="Menlo" if sys.platform == "darwin" else "Consolas", size=12),
            fg_color=("gray95", "gray10"),
        )
        self.log_text.pack(fill="both", expand=False)
        self.log_text.configure(state="disabled")

    def _on_appearance_change(self, choice: str) -> None:
        mapping = {"Escuro": "dark", "Claro": "light", "Sistema": "system"}
        ctk.set_appearance_mode(mapping.get(choice, "dark"))

    def _on_chapter_mode_change(self, value: str) -> None:
        if value == CHAPTER_MODE_CUSTOM:
            self.chapters_entry.pack(side="left", padx=(8, 0))
        else:
            self.chapters_entry.pack_forget()
            self.chapters_var.set("")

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
                url=item.get("url", ""),
                kind=item.get("kind", "url"),
                file_path=item.get("file_path", ""),
                chapter_selection=item.get("chapter_selection", "todos"),
                translate_to_pt=item.get("translate_to_pt", False),
                title=item.get("title", ""),
                status=STATUS_QUEUED,
            )
            self._insert_entry(entry)

    def _save_queue_state(self) -> None:
        data = [
            {
                "url": e.url,
                "kind": e.kind,
                "file_path": e.file_path,
                "chapter_selection": e.chapter_selection,
                "translate_to_pt": e.translate_to_pt,
                "title": e.title,
            }
            for e in self.entries.values()
            if e.status in PERSISTABLE_STATUSES
        ]
        QUEUE_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
        QUEUE_STATE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # -- queue manipulation --------------------------------------------------

    def _insert_entry(self, entry: QueueEntry) -> None:
        self.entries[entry.id] = entry
        if not self.rows:
            self.empty_label.pack_forget()
        row = QueueRow(self.queue_scroll, entry)
        row.frame.pack(fill="x", padx=4, pady=(0, 8))
        self.rows[entry.id] = row

    def _remove_row(self, entry_id: int) -> None:
        row = self.rows.pop(entry_id, None)
        if row is not None:
            row.frame.destroy()
        self.entries.pop(entry_id, None)
        if not self.rows:
            self.empty_label.pack(pady=40)

    def _update_row(self, entry_id: int) -> None:
        self.rows[entry_id].update(self.entries[entry_id])

    def _update_summary(self) -> None:
        counts: dict[str, int] = {}
        for entry in self.entries.values():
            counts[entry.status] = counts.get(entry.status, 0) + 1
        total = len(self.entries)
        parts = [f"{total} no total"]
        for status in (STATUS_QUEUED, STATUS_RUNNING, STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED):
            if counts.get(status):
                parts.append(f"{counts[status]} {status.lower()}")
        self.summary_var.set(" · ".join(parts))

    def _selected_entry_ids(self) -> list[int]:
        return [eid for eid, row in self.rows.items() if row.select_var.get()]

    def _on_add_clicked(self) -> None:
        raw = self.url_text.get("1.0", "end").strip()
        if not raw:
            return
        if self.chapter_mode_var.get() == CHAPTER_MODE_CUSTOM:
            chapter_selection = self.chapters_var.get().strip() or "todos"
        else:
            chapter_selection = "todos"
        urls = [line.strip() for line in raw.splitlines() if line.strip()]
        for url in urls:
            entry = QueueEntry(
                id=next(_id_counter),
                url=url,
                chapter_selection=chapter_selection,
                translate_to_pt=self.translate_var.get(),
            )
            self._insert_entry(entry)
        self.url_text.delete("1.0", "end")
        self._save_queue_state()
        self._update_summary()

    def _on_remove_clicked(self) -> None:
        entry_ids = self._selected_entry_ids()
        if not entry_ids:
            return
        skipped_running = False
        for entry_id in entry_ids:
            entry = self.entries.get(entry_id)
            if entry is None:
                continue
            if entry.status == STATUS_RUNNING:
                skipped_running = True
                continue
            self._remove_row(entry_id)
        if skipped_running:
            self._log("Não é possível remover um item que está baixando agora.")
        self._save_queue_state()
        self._update_summary()

    def _on_requeue_clicked(self) -> None:
        entry_ids = self._selected_entry_ids()
        if not entry_ids:
            return
        requeued = 0
        for entry_id in entry_ids:
            entry = self.entries.get(entry_id)
            if entry is None or entry.status not in REQUEUABLE_STATUSES:
                continue
            entry.status = STATUS_QUEUED
            entry.detail = ""
            entry.progress_done = 0
            entry.progress_total = 0
            self._update_row(entry_id)
            requeued += 1
        if requeued:
            self._log(f"{requeued} item(ns) reenfileirado(s).")
        self._save_queue_state()
        self._update_summary()

    def _on_clear_finished_clicked(self) -> None:
        to_remove = [eid for eid, e in self.entries.items() if e.status in FINISHED_STATUSES]
        for entry_id in to_remove:
            self._remove_row(entry_id)
        self._save_queue_state()
        self._update_summary()

    def _on_open_output(self) -> None:
        OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            subprocess.run(["open", str(OUTPUT_ROOT)], check=False)
        elif sys.platform.startswith("linux"):
            subprocess.run(["xdg-open", str(OUTPUT_ROOT)], check=False)
        else:
            subprocess.run(["explorer", str(OUTPUT_ROOT)], check=False)

    @staticmethod
    def _resolve_slug(url: str) -> Optional[str]:
        extractor = get_extractor_for_url(url)
        if extractor is None:
            return None
        try:
            return extractor.slug_from_url(url)
        except Exception:
            return None

    @staticmethod
    def _chapter_numbers(slug: str) -> tuple[set[int], set[int]]:
        """(original chapter numbers on disk, translated chapter numbers on disk)."""
        chapters_dir = LIBRARY_ROOT / slug / "chapters"
        if not chapters_dir.exists():
            return set(), set()
        orig = {int(p.stem.split("_")[1]) for p in chapters_dir.glob("chapter_" + "[0-9]" * 5 + ".json")}
        pt = {int(p.name.split("_")[1].split(".")[0]) for p in chapters_dir.glob("chapter_*.pt.json")}
        return orig, pt

    def _on_verify_translations_clicked(self) -> None:
        if not self.entries:
            self._log("Fila vazia — nada para verificar.")
            return
        self._log(f"Verificando tradução/epub de {len(self.entries)} item(ns) da fila...")
        for entry in self.entries.values():
            self._log(self._verify_entry(entry))
        self._log("Verificação concluída.")

    def _verify_entry(self, entry: QueueEntry) -> str:
        """Check disk state for one queue entry: how many chapters are
        downloaded/translated, and whether the corresponding EPUB(s) actually
        exist in output/ right now — not just whether the app thinks the job
        finished, since the user may have moved/renamed the file since."""
        label = _entry_label(entry)

        if entry.kind == "file":
            if not entry.file_path:
                return f"[{label}] caminho de arquivo inválido."
            src = Path(entry.file_path)
            pt_path = src.with_name(src.stem + ".pt.epub")
            status = str(pt_path) if pt_path.exists() else "NÃO encontrado"
            return f"[{label}] epub traduzido: {status}"

        slug = self._resolve_slug(entry.url)
        if slug is None:
            return f"[{label}] site não reconhecido ou URL inválida; não verificado."

        orig_numbers, pt_numbers = self._chapter_numbers(slug)
        if not orig_numbers:
            return f"[{label}] nenhum capítulo baixado ainda."

        orig_epubs = sorted(
            p.name for p in OUTPUT_ROOT.glob(f"{slug}*.epub") if not p.name.endswith(".pt.epub")
        )
        pt_epubs = sorted(p.name for p in OUTPUT_ROOT.glob(f"{slug}*.pt.epub"))

        parts = [f"{len(orig_numbers)} capítulo(s) baixado(s)"]
        parts.append("epub em output/: " + (", ".join(orig_epubs) if orig_epubs else "NÃO encontrado"))
        if entry.translate_to_pt:
            missing_pt = len(orig_numbers - pt_numbers)
            translated_note = f"{len(pt_numbers)}/{len(orig_numbers)} capítulo(s) traduzido(s)"
            if missing_pt:
                translated_note += f" ({missing_pt} pendente(s))"
            parts.append(translated_note)
            parts.append(
                "epub traduzido em output/: " + (", ".join(pt_epubs) if pt_epubs else "NÃO encontrado")
            )

        return f"[{label}] " + " · ".join(parts)

    def _on_translate_downloaded_clicked(self) -> None:
        """For the checked (selected) queue entries that already have
        chapters downloaded but are missing some/all of their PT
        translation, mark them for translation and re-queue them — same
        mechanism as 'Reenfileirar', so 'Iniciar fila' picks them up and
        jobs.run_job resumes+translates+rebuilds the epub for just what's
        missing, without re-downloading anything."""
        entry_ids = self._selected_entry_ids()
        if not entry_ids:
            self._log("Marque o checkbox dos itens da fila que você quer traduzir.")
            return

        marked = 0
        for entry_id in entry_ids:
            entry = self.entries.get(entry_id)
            if entry is None:
                continue
            label = _entry_label(entry)
            if entry.kind == "file":
                self._log(
                    f"[{label}] é um arquivo avulso — já é traduzido integralmente ao rodar na fila; "
                    "reenfileire com '↻ Reenfileirar' se precisar tentar de novo."
                )
                continue
            if entry.status == STATUS_RUNNING:
                self._log(f"[{label}] está baixando agora; não pode ser reenfileirado para tradução.")
                continue
            slug = self._resolve_slug(entry.url)
            if slug is None:
                self._log(f"[{label}] site não reconhecido ou URL inválida; ignorado.")
                continue
            orig_numbers, pt_numbers = self._chapter_numbers(slug)
            if not orig_numbers:
                self._log(f"[{label}] nenhum capítulo baixado ainda; não é possível traduzir.")
                continue
            missing = orig_numbers - pt_numbers
            if not missing:
                self._log(f"[{label}] já está totalmente traduzido.")
                continue

            entry.translate_to_pt = True
            entry.status = STATUS_QUEUED
            entry.detail = ""
            self._update_row(entry_id)
            marked += 1
            self._log(f"[{label}] marcado para tradução ({len(missing)} capítulo(s) pendente(s)) e reenfileirado.")

        if marked:
            self._log(f"{marked} item(ns) reenfileirado(s) para tradução. Clique em 'Iniciar fila' para rodar.")
        self._save_queue_state()
        self._update_summary()

    def _on_add_files_clicked(self) -> None:
        """Add one or more standalone EPUB files (picked from disk, not the
        library/queue) to the queue as translation-only entries. They show
        up as regular rows and only actually get translated once 'Iniciar
        fila' runs them — same as any other queued entry."""
        paths = filedialog.askopenfilenames(
            title="Selecione o(s) epub(s) para traduzir", filetypes=[("Arquivos EPUB", "*.epub")]
        )
        if not paths:
            return

        added = 0
        for path in paths:
            if path.endswith(".pt.epub"):
                self._log(f"'{path}' já parece ser uma tradução; ignorado.")
                continue
            entry = QueueEntry(id=next(_id_counter), kind="file", file_path=path)
            self._insert_entry(entry)
            added += 1

        if added:
            self._save_queue_state()
            self._update_summary()
            self._log(f"{added} arquivo(s) adicionado(s) à fila para tradução. Clique em 'Iniciar fila' para rodar.")

    # -- worker thread control -----------------------------------------------

    def _on_start_clicked(self) -> None:
        if self.worker_thread is not None and self.worker_thread.is_alive():
            return
        workers_input = self.workers_var.get().strip()
        max_workers: Optional[int] = None
        if workers_input:
            try:
                max_workers = int(workers_input)
                if max_workers <= 0:
                    raise ValueError
            except ValueError:
                self._log("Valor inválido em 'Workers'; usando automático.")
                max_workers = None

        self.cancel_event.clear()
        self.start_button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        self.worker_thread = threading.Thread(target=self._run_queue, args=(max_workers,), daemon=True)
        self.worker_thread.start()

    def _on_cancel_clicked(self) -> None:
        self.cancel_event.set()
        self.cancel_button.configure(state="disabled")

    def _run_queue(self, max_workers: Optional[int]) -> None:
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

            def on_progress(done: int, total: int, entry_id=entry_id) -> None:
                self.events.put(("progress", entry_id, done, total))

            def on_title(title: str, entry_id=entry_id) -> None:
                self.events.put(("title", entry_id, title))

            if entry.kind == "file":
                try:
                    standalone_translate.translate_epub_file(
                        entry.file_path, log=log, on_progress=on_progress, on_title=on_title,
                        should_cancel=should_cancel,
                    )
                except standalone_translate.StandaloneTranslateCancelled as exc:
                    self.events.put(("status", entry_id, STATUS_CANCELLED, str(exc)))
                except Exception as exc:  # noqa: BLE001 - surface any failure in the UI, don't crash the queue
                    self.events.put(("status", entry_id, STATUS_ERROR, str(exc)))
                else:
                    self.events.put(("status", entry_id, STATUS_DONE, "Epub traduzido gerado"))
                continue

            options = jobs.JobOptions(
                chapter_selection=entry.chapter_selection,
                translate_to_pt=entry.translate_to_pt,
                max_workers=max_workers,
            )
            callbacks = jobs.JobCallbacks(
                log=log, should_cancel=should_cancel, on_progress=on_progress, on_title=on_title
            )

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
            label = _entry_label(self.entries[entry_id]) if entry_id in self.entries else "?"
            self._log(f"[{label}] {message}")
        elif kind == "title":
            _, entry_id, title = event
            if entry_id in self.entries:
                self.entries[entry_id].title = title
                self._update_row(entry_id)
        elif kind == "progress":
            _, entry_id, done, total = event
            if entry_id in self.entries:
                self.entries[entry_id].progress_done = done
                self.entries[entry_id].progress_total = total
                self._update_row(entry_id)
        elif kind == "status":
            _, entry_id, status, detail = event
            if entry_id in self.entries:
                self.entries[entry_id].status = status
                self.entries[entry_id].detail = detail
                if status in FINISHED_STATUSES:
                    self.entries[entry_id].progress_done = 0
                    self.entries[entry_id].progress_total = 0
                self._update_row(entry_id)
                self._save_queue_state()
                self._update_summary()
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
    root = ctk.CTk()
    NovelQueueApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
